"""Cross-border freight customs clearance ontology in Pure PIM (2 x 2 Matrix).

This module models the brain layer only. It deliberately contains **no database driver,
no sidecar table, no hidden scheduling hook, no periodic scan loop and no internal write
API handed to an external party**. Those three shortcuts are replaced by first-class
ontology mechanisms:

* (A) Customs-specific extension attributes are ordinary typed ``Entity`` fields. They are
  compiled into the real ``customs_declaration`` table by the runtime, so they participate
  in FSM validation, ``@invariant`` checks, RLS, audit diffs and the append-only ledger.
* (B) Time-driven work uses an explicit ``inspection_due_at`` deadline plus the runtime
  ``Clock`` invoking the governed ``escalate_overdue_declarations`` action. Asynchronous
  work uses ``WorkItem`` Post-Commit push. Neither the domain nor the runtime needs a
  scheduled database hook or a five-second loop.
* (C) The external broker is an ``AgentInterface(trust="counterparty")``. It receives a
  zero-trust A2A/REA envelope via ``WorkItem`` and returns an opinion; it never receives
  internal entities, internal actions, or permission to mutate a ``CustomsDeclaration``.
  Only the internal ``CustomsSpecialistRole`` can write the broker opinion back through a
  governed ``@action``.

Quadrants:
* CNS Symbolic: ``CustomsDeclaration``, ``RiskReviewTask`` and ``BrokerAssistanceRequest``.
* CNS Connectionist: ``CustomsSpecialistRole`` with an explicit natural-language ``@sop``.
* Peripheral Symbolic: intentionally empty (no external deterministic service is required
  for this scenario).
* Peripheral Connectionist: ``BrokerCounterparty`` (``trust="counterparty"``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import ClassVar

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    Ref,
    Role,
    TxContext,
    WorkItem,
    action,
    field,
    skill,
    sop,
)

freight = Ontology("cross_border_freight")

DEFAULT_APPROVAL_THRESHOLD = 10000.0
_BROKER_TARGET = "BrokerCounterparty"
_SPECIALIST_TARGET = "CustomsSpecialistRole"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# =====================================================================
# Quadrant 1 (CNS · Symbolic): Customs entities
# =====================================================================
@freight.entity
class CustomsDeclaration(Entity):
    """A customs declaration whose lifecycle is governed by an explicit FSM.

    ``approval_threshold`` is a real first-class field (not a sidecar/ETL table).
    When ``declared_value`` exceeds it, a risk review is mandatory before inspection can
    start and before the declaration can be cleared.
    """

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("submitted",),
        "submitted": ("inspecting",),
        "inspecting": ("cleared", "held"),
        "cleared": (),
        "held": (),
    }

    declaration_id: str = field(primary_key=True)
    org: str = field(default="CN-EAST", index=True)
    broker_id: str = ""
    declared_value: float = 0.0
    currency: str = "USD"
    hs_code: str = ""
    approval_threshold: float = DEFAULT_APPROVAL_THRESHOLD
    status: str = field(default="draft", index=True)

    # Risk-review state is explicit and auditable; it is derived at submit time.
    risk_review_required: bool = False
    risk_review_passed: bool = False
    risk_review_note: str = ""

    # Broker collaboration state. The broker may advise, but only this role writes here.
    broker_opinion: str = ""
    broker_documents_complete: bool = False

    submission_note: str = ""
    hold_reason: str = ""
    submitted_at: datetime | None = None
    cleared_at: datetime | None = None
    inspection_due_at: datetime | None = None

    @property
    def is_high_value(self) -> bool:
        """True when the declared value exceeds this declaration's approval threshold."""
        return self.declared_value > self.approval_threshold

    @action(
        roles=("CustomsSpecialistRole",),
        description="Amend a draft declaration before submission (threshold is not editable).",
    )
    def amend_draft(
        self,
        *,
        declared_value: float | None = None,
        hs_code: str | None = None,
        broker_id: str | None = None,
        currency: str | None = None,
    ) -> None:
        if self.status != "draft":
            raise InvariantError(
                f"Declaration {self.declaration_id} is {self.status!r}; only draft can be amended",
                code="DECLARATION_NOT_DRAFT",
            )
        if declared_value is not None:
            if declared_value <= 0:
                raise InvariantError(
                    "declared_value must be > 0", code="NON_POSITIVE_DECLARED_VALUE"
                )
            self.declared_value = float(declared_value)
        if hs_code is not None:
            if not hs_code.strip():
                raise InvariantError("hs_code must not be blank", code="MISSING_HS_CODE")
            self.hs_code = hs_code.strip()
        if broker_id is not None:
            self.broker_id = broker_id
        if currency is not None:
            if not currency.strip():
                raise InvariantError("currency must not be blank", code="MISSING_CURRENCY")
            self.currency = currency.strip().upper()

    @action(
        roles=("CustomsSpecialistRole",),
        description=(
            "Submit a draft customs declaration. High-value declarations create an explicit "
            "risk-review WorkItem and cannot enter inspection until review passes."
        ),
    )
    def submit(
        self,
        tx: TxContext,
        *,
        broker_id: str = "",
        inspection_due_at: datetime | None = None,
        note: str = "",
        risk_review_task_id: str = "",
    ) -> None:
        if self.status != "draft":
            raise InvariantError(
                f"Declaration {self.declaration_id} is {self.status!r}; only draft can be submitted",
                code="DECLARATION_NOT_DRAFT",
            )
        if self.declared_value <= 0:
            raise InvariantError(
                "declared_value must be > 0 before submission",
                code="NON_POSITIVE_DECLARED_VALUE",
            )
        if not self.hs_code.strip():
            raise InvariantError(
                "hs_code is required before submission", code="MISSING_HS_CODE"
            )
        if self.approval_threshold <= 0:
            raise InvariantError(
                "approval_threshold must be > 0", code="INVALID_APPROVAL_THRESHOLD"
            )

        if broker_id:
            self.broker_id = broker_id
        self.submission_note = note
        self.submitted_at = _utcnow()
        self.inspection_due_at = inspection_due_at
        self.risk_review_required = self.declared_value > self.approval_threshold
        self.risk_review_passed = False
        self.status = "submitted"

        # Explicit cross-team signal: no hidden side effect mutates the FSM.
        if self.risk_review_required:
            task_id = risk_review_task_id or f"RISK-{self.declaration_id}"
            if tx.get(RiskReviewTask, task_id) is None:
                tx.add(
                    RiskReviewTask(
                        item_id=task_id,
                        from_role=tx.actor.role,
                        to_target=_SPECIALIST_TARGET,
                        operation="risk_review",
                        summary=(
                            f"High-value customs risk review required: "
                            f"{self.declared_value:.2f} {self.currency} > "
                            f"{self.approval_threshold:.2f}"
                        ),
                        payload={
                            "declaration_id": self.declaration_id,
                            "declared_value": self.declared_value,
                            "currency": self.currency,
                            "hs_code": self.hs_code,
                            "approval_threshold": self.approval_threshold,
                        },
                        declaration_id=self.declaration_id,
                        declared_value=self.declared_value,
                        hs_code=self.hs_code,
                    )
                )

    @action(
        roles=("CustomsSpecialistRole",),
        description="Record the mandatory risk-review decision for a submitted declaration.",
    )
    def complete_risk_review(
        self,
        *,
        approved: bool,
        note: str = "",
    ) -> None:
        if self.status != "submitted":
            raise InvariantError(
                f"Risk review requires status 'submitted' (now {self.status!r})",
                code="RISK_REVIEW_WRONG_STATE",
            )
        if not self.risk_review_required:
            raise InvariantError(
                f"Declaration {self.declaration_id} is within the approval threshold; "
                "no risk review is required",
                code="RISK_REVIEW_NOT_REQUIRED",
            )
        self.risk_review_passed = bool(approved)
        self.risk_review_note = note

    @action(
        roles=("CustomsSpecialistRole",),
        description="Start physical/document inspection; blocked for unreviewed high-value declarations.",
    )
    def begin_inspection(self, *, note: str = "") -> None:
        if self.status != "submitted":
            raise InvariantError(
                f"Declaration {self.declaration_id} is {self.status!r}; expected 'submitted'",
                code="DECLARATION_NOT_SUBMITTED",
            )
        if self.risk_review_required and not self.risk_review_passed:
            raise InvariantError(
                f"Declaration {self.declaration_id} exceeds approval threshold "
                f"{self.approval_threshold}; risk review must pass before inspection",
                code="RISK_REVIEW_REQUIRED",
            )
        if note:
            self.risk_review_note = note
        self.status = "inspecting"

    @action(
        roles=("CustomsSpecialistRole",),
        description="Clear an inspected declaration. High-value declarations must have passed risk review.",
    )
    def clear(self, *, note: str = "") -> None:
        if self.status != "inspecting":
            raise InvariantError(
                f"Declaration {self.declaration_id} is {self.status!r}; expected 'inspecting'",
                code="DECLARATION_NOT_INSPECTING",
            )
        if self.risk_review_required and not self.risk_review_passed:
            raise InvariantError(
                f"Declaration {self.declaration_id} cannot be cleared before risk review",
                code="RISK_REVIEW_REQUIRED",
            )
        self.cleared_at = _utcnow()
        if note:
            self.submission_note = note
        self.status = "cleared"

    @action(
        roles=("CustomsSpecialistRole",),
        description="Place an inspected declaration on hold with an explicit reason.",
    )
    def hold(self, *, reason: str) -> None:
        if self.status != "inspecting":
            raise InvariantError(
                f"Declaration {self.declaration_id} is {self.status!r}; expected 'inspecting'",
                code="DECLARATION_NOT_INSPECTING",
            )
        if not reason.strip():
            raise InvariantError(
                "A hold reason is required", code="HOLD_REASON_REQUIRED"
            )
        self.hold_reason = reason.strip()
        self.status = "held"

    @action(
        roles=("CustomsSpecialistRole",),
        description=(
            "Enqueue a zero-trust WorkItem asking the external broker to clarify documents. "
            "The broker replies through its A2A envelope; it never gets write access to internal actions."
        ),
    )
    def request_broker_assistance(
        self,
        tx: TxContext,
        *,
        item_id: str = "",
        question: str = "",
    ) -> str:
        if self.status not in ("submitted", "inspecting"):
            raise InvariantError(
                f"Broker assistance is not available in status {self.status!r}",
                code="BROKER_ASSISTANCE_WRONG_STATE",
            )
        if not self.broker_id:
            raise InvariantError(
                f"Declaration {self.declaration_id} has no assigned broker",
                code="BROKER_NOT_ASSIGNED",
            )
        resolved_id = item_id or f"BROKER-{self.declaration_id}"
        if tx.get(BrokerAssistanceRequest, resolved_id) is None:
            tx.add(
                BrokerAssistanceRequest(
                    item_id=resolved_id,
                    from_role=tx.actor.role,
                    to_target=_BROKER_TARGET,
                    operation="clarify_declaration",
                    summary=(
                        f"Broker document clarification for {self.declaration_id} "
                        f"({self.hs_code})"
                    ),
                    payload={
                        # Public declaration package only: no internal risk-review notes.
                        "declaration_id": self.declaration_id,
                        "broker_id": self.broker_id,
                        "hs_code": self.hs_code,
                        "declared_value": self.declared_value,
                        "currency": self.currency,
                        "question": question,
                    },
                    declaration_id=self.declaration_id,
                    broker_id=self.broker_id,
                    question=question,
                )
            )
        return resolved_id

    @action(
        roles=("CustomsSpecialistRole",),
        description=(
            "Internal-only write-back of the broker's reply. The external broker cannot call "
            "this action and cannot change declaration status."
        ),
    )
    def record_broker_opinion(
        self,
        *,
        opinion: str,
        documents_complete: bool = False,
    ) -> None:
        if self.status not in ("submitted", "inspecting"):
            raise InvariantError(
                f"Cannot record a broker opinion in status {self.status!r}",
                code="BROKER_OPINION_WRONG_STATE",
            )
        if not opinion.strip():
            raise InvariantError(
                "Broker opinion must not be blank", code="EMPTY_BROKER_OPINION"
            )
        self.broker_opinion = opinion.strip()
        self.broker_documents_complete = bool(documents_complete)


@freight.entity
class RiskReviewTask(WorkItem):
    """M1-specialized inbox item for a mandatory high-value risk review."""

    declaration_id: Ref[CustomsDeclaration]
    declared_value: float = 0.0
    hs_code: str = ""


@freight.entity
class BrokerAssistanceRequest(WorkItem):
    """M1-specialized outbox item carrying a public package to the external broker."""

    declaration_id: Ref[CustomsDeclaration]
    broker_id: str = ""
    question: str = ""


# =====================================================================
# Governed cross-entity actions (sole write gateway)
# =====================================================================
@freight.action(
    roles=("CustomsSpecialistRole",),
    description="Create a draft customs declaration with the fixed approval threshold.",
)
def create_customs_declaration(
    tx: TxContext,
    declaration_id: str,
    declared_value: float,
    hs_code: str,
    org: str = "CN-EAST",
    broker_id: str = "",
    currency: str = "USD",
) -> str:
    if tx.get(CustomsDeclaration, declaration_id) is not None:
        raise InvariantError(
            f"Declaration {declaration_id} already exists",
            code="DECLARATION_ALREADY_EXISTS",
        )
    if declared_value <= 0:
        raise InvariantError(
            "declared_value must be > 0", code="NON_POSITIVE_DECLARED_VALUE"
        )
    if not hs_code.strip():
        raise InvariantError("hs_code is required", code="MISSING_HS_CODE")
    tx.add(
        CustomsDeclaration(
            declaration_id=declaration_id,
            org=org,
            broker_id=broker_id,
            declared_value=float(declared_value),
            currency=currency.strip().upper(),
            hs_code=hs_code.strip(),
            approval_threshold=DEFAULT_APPROVAL_THRESHOLD,
            status="draft",
        )
    )
    return declaration_id


@freight.action(
    roles=("ClockDaemon", "CustomsSpecialistRole"),
    description=(
        "Deadline-driven scan invoked by the runtime Clock (never a PIM periodic loop): emit "
        "idempotent escalation WorkItems for declarations whose inspection deadline passed."
    ),
)
def escalate_overdue_declarations(
    tx: TxContext,
    *,
    as_of: datetime | None = None,
    item_prefix: str = "CUSTOMS-ESC",
) -> int:
    now = as_of or _utcnow()
    created = 0
    for declaration in tx.query(CustomsDeclaration):
        if declaration.status not in ("submitted", "inspecting"):
            continue
        due = declaration.inspection_due_at
        if due is None:
            continue
        if due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        if due > now:
            continue
        item_id = f"{item_prefix}-{declaration.declaration_id}"
        if tx.get(WorkItem, item_id) is not None:
            continue
        tx.add(
            WorkItem(
                item_id=item_id,
                from_role=tx.actor.role,
                to_target=_SPECIALIST_TARGET,
                operation="overdue_inspection",
                summary=(
                    f"Inspection deadline passed for {declaration.declaration_id} "
                    f"(due {due.isoformat()})"
                ),
                payload={
                    "declaration_id": declaration.declaration_id,
                    "status": declaration.status,
                    "inspection_due_at": due.isoformat(),
                },
            )
        )
        created += 1
    return created


# =====================================================================
# Quadrant 2 (CNS · Connectionist): Internal Role (ontology-aware, governed actions only)
# =====================================================================
@freight.role
class CustomsSpecialistRole(Role):
    """报关专员：负责报关单起草、风险复核、查验、放行/扣留及报关行协作。"""

    allowed_actions = (
        create_customs_declaration,
        CustomsDeclaration.amend_draft,
        CustomsDeclaration.submit,
        CustomsDeclaration.complete_risk_review,
        CustomsDeclaration.begin_inspection,
        CustomsDeclaration.clear,
        CustomsDeclaration.hold,
        CustomsDeclaration.request_broker_assistance,
        CustomsDeclaration.record_broker_opinion,
        escalate_overdue_declarations,
        WorkItem.start,
        WorkItem.complete,
        WorkItem.reject,
    )
    can_delegate_to = (_BROKER_TARGET,)

    @sop(trigger="报关单草稿待提交 / 高风险复核待办 / 查验到期 / 外部报关行回复")
    def manage_customs_declaration(self) -> str:
        """1. 用 create_customs_declaration 建单；草稿阶段可用 amend_draft 修正金额、HS 编码与报关行。
        2. 调用 CustomsDeclaration.submit 提交。若 declared_value > approval_threshold（默认 10000），
           系统会自动生成 RiskReviewTask（Post-Commit 推送），必须先完成风险复核。
        3. 高价值单必须由报关专员调用 complete_risk_review(approved=True) 留痕；未通过前
           begin_inspection 与 clear 都会被 RISK_REVIEW_REQUIRED 拒绝。
        4. 查验开始后，依据结果调用 clear 放行或 hold 并填写扣留原因；不得绕过 FSM 直接改状态。
        5. 需要报关行补充单证时调用 request_broker_assistance 发出 WorkItem；报关行的 A2A 回复
           只能由本岗位通过 record_broker_opinion 受控写回，外部报关行永远拿不到内部写权限。
        6. 查验期限由 inspection_due_at 表达；运行时 Clock 到期调用 escalate_overdue_declarations，
           生成幂等升级 WorkItem。禁止在 PIM 内编写定时器、数据库触发器或 5 秒轮询循环。
        """


# =====================================================================
# Quadrant 4 (Peripheral · Connectionist): External broker (zero-trust)
# =====================================================================
@freight.agent_interface
class BrokerCounterparty(AgentInterface):
    """外部合作报关行：独立意志的 counterparty，对内部本体论完全无知，不持有内部写权限。"""

    trust = "counterparty"
    protocol = "open-ontology-rea-waist/v1"

    @skill(
        input_modes=("customs_declaration_package", "rea_envelope"),
        output_modes=("broker_opinion", "document_checklist"),
    )
    def clarify_declaration(self) -> str:
        """审阅公开的报关资料包，返回单证完整性意见与风险提示；不得修改内部报关单状态。"""


# =====================================================================
# Global invariants (defense in depth, even if an action is overridden)
# =====================================================================
@freight.invariant(code="DECLARED_VALUE_NON_NEGATIVE")
def declared_value_non_negative(tx: TxContext) -> None:
    for declaration in tx.query(CustomsDeclaration):
        if declaration.declared_value < 0:
            raise InvariantError(
                f"Declaration {declaration.declaration_id} has negative value "
                f"{declaration.declared_value}",
                code="DECLARED_VALUE_NON_NEGATIVE",
            )


@freight.invariant(code="HIGH_VALUE_RISK_REVIEW_REQUIRED")
def high_value_risk_review_required(tx: TxContext) -> None:
    for declaration in tx.query(CustomsDeclaration):
        if (
            declaration.declared_value > declaration.approval_threshold
            and declaration.status in ("inspecting", "cleared")
            and not declaration.risk_review_passed
        ):
            raise InvariantError(
                f"Declaration {declaration.declaration_id} exceeds threshold "
                f"{declaration.approval_threshold} and cannot be {declaration.status} "
                "without a passed risk review",
                code="HIGH_VALUE_RISK_REVIEW_REQUIRED",
            )
