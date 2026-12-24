"""OpenOntology Standard Library — L2 China Minimal Virtual Society Default Profile (``cn_minimal_society``).

Implements Section 5 of ``docs/integration_principles.md`` strictly OUTSIDE the M2 kernel
(``openontology/`` remains 100% jurisdiction-agnostic):
* Composes the 3 irreducible institutional protocol roles using existing pure-PIM L1 packs:
  1. ``cn_aic_registry``  -- China Business Registry & Credit Attestation (18-char GB 32100 USCC, ``PROTO_ATTESTATION_V1``)
  2. ``cn_clearing_bank`` -- China CNY Double-Entry Clearing & Delivery-Gated Escrow (``PROTO_CLEARING_V1``)
  3. ``cn_tax_bureau``    -- China VAT / Public Fiscal Authority + 10-year e-archive metadata (``PROTO_FISCAL_V1``)
* Hosts ONLY public institutional registries and read-only standard codebooks (measures/units/tax
  codes) — NEVER private enterprise SKUs, BOMs, or commercial prices.
* Enterprises connect strictly via the jurisdiction-agnostic standard protocols, so cutting over
  from offline simulation to real production AIC / e-fapiao / bank APIs requires ZERO PIM edits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from openontology import Actor, InvariantError
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    PROTO_CLEARING_V1,
    PROTO_FISCAL_V1,
    CashPosition,
    FederationChaosPolicy,
    FederationNode,
    FederationPhysicsReport,
    FederationTrustPolicy,
    InProcessFederationBus,
    NodePhysicsSnapshot,
    ProtocolPackSpec,
    check_federation_physics,
)
from openontology.protocols import (
    AttestationRegistryProtocol,
    ClearingHouseProtocol,
    PublicFiscalProtocol,
)
from openontology.runtime import OntologyRuntime

from .l1.clearing_bank import ClearingAccount, clearing_bank
from .l1.public_treasury import public_treasury
from .l1.regulatory_audit import regulatory_audit


# ---------------------------------------------------------------------------
# 1. GB 32100-2015 China 18-Char Unified Social Credit Code (USCC) Validation
# ---------------------------------------------------------------------------
_USCC_ALPHABET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_CHAR_TO_VAL = {ch: idx for idx, ch in enumerate(_USCC_ALPHABET)}
_USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)


def compute_uscc_check_digit(prefix17: str) -> str:
    """Compute the GB 32100-2015 check character (position 18) for a 17-character USCC prefix."""
    p = str(prefix17 or "").strip().upper()
    if len(p) != 17:
        raise ValueError(f"USCC prefix must be exactly 17 characters, got {len(p)}")
    total = 0
    for ch, w in zip(p, _USCC_WEIGHTS):
        if ch not in _USCC_CHAR_TO_VAL:
            raise ValueError(f"Invalid GB 32100 USCC character {ch!r} in {p!r}")
        total += _USCC_CHAR_TO_VAL[ch] * w
    c18 = 31 - (total % 31)
    if c18 == 31:
        c18 = 0
    return _USCC_ALPHABET[c18]


def validate_cn_uscc(uscc: str) -> bool:
    """Validate an 18-character China Unified Social Credit Code (GB 32100-2015)."""
    code = str(uscc or "").strip().upper()
    if len(code) != 18:
        return False
    if any(ch not in _USCC_CHAR_TO_VAL for ch in code):
        return False
    # Position 1: registration department (1,5,9,Y), Position 2: org category
    if code[0] not in ("1", "5", "9", "Y"):
        return False
    return compute_uscc_check_digit(code[:17]) == code[17]


# ---------------------------------------------------------------------------
# 2. Read-Only China Public Institutional Codebooks ("度量衡", zero private SKUs)
# ---------------------------------------------------------------------------
CN_STATUTORY_VAT_RATES: tuple[Decimal, ...] = (
    Decimal("0.00"),
    Decimal("0.01"),
    Decimal("0.03"),
    Decimal("0.06"),
    Decimal("0.09"),
    Decimal("0.13"),
)
CN_E_ARCHIVE_MIN_RETENTION_YEARS: int = 10

CN_PUBLIC_CODEBOOKS: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "units": MappingProxyType(
            {
                "EA": "件/个",
                "BOX": "盒/箱",
                "KG": "千克",
                "TON": "吨",
                "L": "升",
                "ML": "毫升",
                "HR": "小时",
                "SET": "套",
            }
        ),
        "tax_classification": MappingProxyType(
            {
                "1060512": "电子通信终端设备（适用 13% 增值税）",
                "1080207": "金属紧固件与标准件（适用 13% 增值税）",
                "1070301": "化学药品与制剂（适用 13% 增值税）",
                "3040201": "研发与技术服务（适用 6% 增值税）",
                "3010101": "货物运输服务（适用 9% 增值税）",
            }
        ),
        "industry_sectors": MappingProxyType(
            {
                "C": "制造业",
                "F": "批发和零售业",
                "G": "交通运输、仓储和邮政业",
                "I": "信息传输、软件和信息技术服务业",
                "M": "科学研究和技术服务业",
            }
        ),
    }
)


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CNRegisteredEnterprise:
    """Public registration record stored in ``cn_aic_registry`` (zero private enterprise data)."""

    org_id: str
    uscc: str
    entity_name: str
    initial_cny_balance: Decimal = Decimal("0.00")
    shared_secret: str = ""


@dataclass
class CNMinimalSociety:
    """Plug-and-play L2 China Minimal Virtual Society built over jurisdiction-agnostic protocols."""

    bus: InProcessFederationBus
    aic_node: FederationNode
    bank_node: FederationNode
    tax_node: FederationNode
    fiscal_year: str = "2026"
    budget_id: str = "FY2026_CN_PUBLIC_BUDGET"
    treasury_org_id: str = "cn_tax_bureau"
    codebooks: Mapping[str, Mapping[str, str]] = field(default_factory=lambda: CN_PUBLIC_CODEBOOKS)
    registered_enterprises: dict[str, CNRegisteredEnterprise] = field(default_factory=dict)
    _initial_cash_snapshots: list[NodePhysicsSnapshot] = field(default_factory=list)
    _owned_runtimes: list[OntologyRuntime] = field(default_factory=list)

    def _grant_institutional_access(self, org_id: str, shared_secret: str) -> None:
        """Grant least-privilege zero-trust caller access to all 3 institutional gateways."""
        actor = Actor(actor_id=f"fed:{org_id}", role="public")
        for node in (self.aic_node, self.bank_node, self.tax_node):
            node.trust_policy.org_actor_map[org_id] = actor
            if shared_secret:
                node.trust_policy.shared_secrets[org_id] = shared_secret

    def register_enterprise(
        self,
        org_id: str,
        *,
        uscc: str,
        entity_name: str,
        initial_cny_balance: Decimal = Decimal("0.00"),
        shared_secret: str = "",
    ) -> CNRegisteredEnterprise:
        """Register an enterprise's public USCC standing & CNY clearing account in the society."""
        uscc_clean = str(uscc or "").strip().upper()
        if not validate_cn_uscc(uscc_clean):
            raise InvariantError(
                f"无效的中国 18 位统一社会信用代码（GB 32100-2015 校验未通过）: {uscc!r}",
                code="INVALID_CN_USCC",
            )
        bal = _q2(initial_cny_balance)
        if bal < Decimal("0.00"):
            raise InvariantError("企业初始清算账户余额不可为负", code="NEGATIVE_INITIAL_BALANCE")

        # 1. Register public legal standing in cn_aic_registry (by BOTH org_id and USCC)
        aic_admin = self.aic_node.runtime.osdk(Actor(actor_id="sys:cn_aic", role="admin"))
        aic_admin.actions.invoke(
            "RegulatoryAuditService.register_standing",
            subject_ref=org_id,
            entity_name=f"{entity_name} ({uscc_clean})",
            issuer_org="cn_aic_registry",
        )
        aic_admin.actions.invoke(
            "RegulatoryAuditService.register_standing",
            subject_ref=uscc_clean,
            entity_name=entity_name,
            issuer_org="cn_aic_registry",
        )

        # 2. Open CNY clearing account in cn_clearing_bank
        bank_admin = self.bank_node.runtime.osdk(Actor(actor_id="sys:cn_bank", role="admin"))
        bank_admin.actions.invoke(
            "ClearingBankAdminService.open_member_account",
            org_id=org_id,
            currency="CNY",
            opening_balance=bal,
        )

        # 3. Grant least-privilege zero-trust credentials on the 3 institutional nodes
        secret = shared_secret or f"cn_soc_secret::{org_id}"
        self._grant_institutional_access(org_id, secret)

        rec = CNRegisteredEnterprise(
            org_id=org_id,
            uscc=uscc_clean,
            entity_name=entity_name,
            initial_cny_balance=bal,
            shared_secret=secret,
        )
        self.registered_enterprises[org_id] = rec
        # Refresh baseline conservation snapshot after capitalizing a newly registered member
        self._initial_cash_snapshots = [self.snapshot_clearing_physics()]
        return rec

    def connect_enterprise_runtime(
        self,
        org_id: str,
        runtime: OntologyRuntime,
        *,
        trust_policy: FederationTrustPolicy | None = None,
        protocols: Sequence[ProtocolPackSpec] = (),
        bind_attestation: bool = True,
        bind_clearing: bool = True,
        bind_fiscal: bool = True,
    ) -> FederationNode:
        """Plug an autonomous enterprise ``OntologyRuntime`` into the minimal China society.

        Binds any declared standard protocol interfaces on ``runtime.ontology`` (Attestation,
        Clearing, Fiscal) to the society's institutional nodes over zero-trust gateways.
        """
        if org_id not in self.registered_enterprises:
            raise InvariantError(
                f"企业 {org_id!r} 尚未在工商登记节点注册，请先调用 register_enterprise",
                code="ENTERPRISE_NOT_REGISTERED",
            )
        rec = self.registered_enterprises[org_id]
        policy = trust_policy or FederationTrustPolicy(
            org_actor_map={
                "cn_aic_registry": Actor(actor_id="fed:cn_aic_registry", role="public"),
                "cn_clearing_bank": Actor(actor_id="fed:cn_clearing_bank", role="public"),
                "cn_tax_bureau": Actor(actor_id="fed:cn_tax_bureau", role="public"),
            },
            shared_secrets={},
            require_signature=False,
        )
        node = self.bus.register_node(
            org_id,
            runtime,
            trust_policy=policy,
            protocols=tuple(protocols),
        )
        # Share secret with institutional gateways so bus signs outbound calls automatically
        for inst_node in (self.aic_node, self.bank_node, self.tax_node):
            inst_node.trust_policy.shared_secrets[org_id] = rec.shared_secret

        onto = runtime.ontology
        if bind_attestation and "AttestationRegistryProtocol" in onto.service_interfaces:
            runtime.bind(
                AttestationRegistryProtocol,
                self.bus.make_service_adapter(
                    caller_org=org_id,
                    target_org="cn_aic_registry",
                    target_service="StdAttestationRegistryService",
                    operations=("verify_standing",),
                    protocol_id=PROTO_ATTESTATION_V1.protocol_id,
                ),
            )
        if bind_clearing and "ClearingHouseProtocol" in onto.service_interfaces:
            runtime.bind(
                ClearingHouseProtocol,
                self.bus.make_service_adapter(
                    caller_org=org_id,
                    target_org="cn_clearing_bank",
                    target_service="StdClearingHouseService",
                    operations=("lock_escrow", "release_escrow", "refund_escrow", "transfer_direct", "get_balance"),
                    protocol_id=PROTO_CLEARING_V1.protocol_id,
                ),
            )
        if bind_fiscal and "PublicFiscalProtocol" in onto.service_interfaces:
            runtime.bind(
                PublicFiscalProtocol,
                self.bus.make_service_adapter(
                    caller_org=org_id,
                    target_org="cn_tax_bureau",
                    target_service="StdPublicFiscalService",
                    operations=("file_tax_remittance", "request_public_transfer", "get_fiscal_receipt"),
                    protocol_id=PROTO_FISCAL_V1.protocol_id,
                ),
            )
        return node

    def verify_standing(self, caller_org: str, subject_ref: str) -> dict[str, Any]:
        """Verify legal standing via ``cn_aic_registry`` (supports org_id or 18-char USCC)."""
        res = self.bus.invoke_service(
            caller_org=caller_org,
            target_org="cn_aic_registry",
            service_name="StdAttestationRegistryService",
            operation="verify_standing",
            payload={"subject_ref": subject_ref},
            protocol_id=PROTO_ATTESTATION_V1.protocol_id,
        )
        if res.status != "OK":
            raise InvariantError(f"工商信用核验失败: {res.error_code} {res.error_message}", code=res.error_code or "AIC_CHECK_FAILED")
        return dict(res.result)

    def file_and_settle_cn_vat(
        self,
        *,
        taxpayer_org: str,
        remittance_ref: str,
        period: str,
        taxable_base: Decimal,
        vat_rate: Decimal,
        tax_amount: Decimal,
        archive_retention_years: int = CN_E_ARCHIVE_MIN_RETENTION_YEARS,
    ) -> dict[str, Any]:
        """File China VAT return against ``cn_tax_bureau`` and settle CNY atomically via ``cn_clearing_bank``."""
        rate = Decimal(str(vat_rate))
        if rate not in CN_STATUTORY_VAT_RATES:
            raise InvariantError(f"不支持的中国法定增值税率: {rate}", code="CN_VAT_INVALID_RATE")
        if archive_retention_years < CN_E_ARCHIVE_MIN_RETENTION_YEARS:
            raise InvariantError(
                f"中国电子会计档案法定保管年限不得少于 {CN_E_ARCHIVE_MIN_RETENTION_YEARS} 年",
                code="CN_E_ARCHIVE_RETENTION_TOO_SHORT",
            )
        base = _q2(taxable_base)
        tax = _q2(tax_amount)
        expected_tax = _q2(base * rate)
        if abs(tax - expected_tax) > Decimal("0.01"):
            raise InvariantError(
                f"中国增值税价税核对不平：税基 {base} × 税率 {rate} 应为 {expected_tax}，实报 {tax}",
                code="CN_VAT_AMOUNT_MISMATCH",
            )

        # 1. File tax assessment receipt via PROTO_FISCAL_V1
        filing = self.bus.invoke_service(
            caller_org=taxpayer_org,
            target_org="cn_tax_bureau",
            service_name="StdPublicFiscalService",
            operation="file_tax_remittance",
            payload={
                "remittance_ref": remittance_ref,
                "taxpayer_org": taxpayer_org,
                "tax_type": f"CN_VAT_{int(rate * 100)}PCT",
                "period": period,
                "taxable_base": base,
                "tax_amount": tax,
                "currency": "CNY",
            },
            protocol_id=PROTO_FISCAL_V1.protocol_id,
        )
        if filing.status != "OK":
            raise InvariantError(f"税务申报失败: {filing.error_code} {filing.error_message}", code=filing.error_code or "TAX_FILING_FAILED")

        # 2. Transfer CNY from taxpayer to treasury via PROTO_CLEARING_V1 (preserving L0 cash conservation!)
        transfer = self.bus.invoke_service(
            caller_org=taxpayer_org,
            target_org="cn_clearing_bank",
            service_name="StdClearingHouseService",
            operation="transfer_direct",
            payload={
                "transfer_ref": f"TAX_PAY:{remittance_ref}",
                "commitment_ref": remittance_ref,
                "from_org": taxpayer_org,
                "to_org": self.treasury_org_id,
                "amount": tax,
                "currency": "CNY",
            },
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        if transfer.status != "OK":
            raise InvariantError(f"税款清算划转失败: {transfer.error_code} {transfer.error_message}", code=transfer.error_code or "TAX_CLEARING_FAILED")

        # 3. Treasury marks receipt collected in public_treasury budget ledger
        tax_admin = self.tax_node.runtime.osdk(Actor(actor_id="sys:cn_tax", role="admin"))
        tax_admin.actions.invoke("TaxAssessmentReceipt.collect", remittance_ref=remittance_ref)

        return {
            "remittance_ref": remittance_ref,
            "taxpayer_org": taxpayer_org,
            "vat_rate": str(rate),
            "taxable_base": str(base),
            "tax_amount": str(tax),
            "archive_retention_years": archive_retention_years,
            "clearing_transfer_ref": f"TAX_PAY:{remittance_ref}",
            "status": "collected",
        }

    def get_cny_balance(self, caller_org: str, target_org: str | None = None) -> Decimal:
        """Query an organization's available CNY balance through ``cn_clearing_bank``."""
        res = self.bus.invoke_service(
            caller_org=caller_org,
            target_org="cn_clearing_bank",
            service_name="StdClearingHouseService",
            operation="get_balance",
            payload={"org_id": target_org or caller_org, "currency": "CNY"},
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        if res.status != "OK":
            raise InvariantError(f"余额查询失败: {res.error_code} {res.error_message}", code=res.error_code or "BALANCE_QUERY_FAILED")
        return _q2(Decimal(str(res.result)))

    def snapshot_clearing_physics(self) -> NodePhysicsSnapshot:
        """Build an L0 cash-conservation snapshot across all clearing accounts in ``cn_clearing_bank``."""
        admin = self.bank_node.runtime.osdk(Actor(actor_id="sys:physics", role="admin"))
        accounts = admin.objects(ClearingAccount).all()
        positions = tuple(
            CashPosition(
                org_id=a.org_id,
                currency=a.currency,
                balance=_q2(a.available_balance + a.escrow_locked_balance),
            )
            for a in accounts
        )
        return NodePhysicsSnapshot(org_id="cn_clearing_bank", cash_positions=positions)

    def verify_physics(self) -> FederationPhysicsReport:
        """Verify L0 conservation laws (cash conservation across all members + treasury)."""
        final_snap = self.snapshot_clearing_physics()
        return check_federation_physics(self._initial_cash_snapshots, [final_snap])

    def close(self) -> None:
        for rt in self._owned_runtimes:
            rt.close()
        self._owned_runtimes.clear()


def build_cn_minimal_society(
    *,
    start_time: datetime | None = None,
    fiscal_year: str = "2026",
    initial_enterprises: Sequence[CNRegisteredEnterprise] = (),
    chaos: FederationChaosPolicy | None = None,
    require_signature: bool = True,
) -> CNMinimalSociety:
    """Instantiate a ready-to-run L2 China Minimal Virtual Society (AIC + Clearing Bank + Tax Bureau)."""
    bus = InProcessFederationBus(
        start_time=start_time or datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc),
        chaos=chaos,
    )

    # 1. Build 3 autonomous institutional M0 runtimes on jurisdiction-agnostic L1 packs
    aic_rt = OntologyRuntime(regulatory_audit, db_url="sqlite:///:memory:")
    aic_rt.bind_human_role(regulatory_audit.roles["ComplianceAuditor"].cls)

    bank_rt = OntologyRuntime(clearing_bank, db_url="sqlite:///:memory:")
    bank_rt.bind_human_role(clearing_bank.roles["ClearingOfficer"].cls)

    tax_rt = OntologyRuntime(public_treasury, db_url="sqlite:///:memory:")
    tax_rt.bind_human_role(public_treasury.roles["TreasuryOfficer"].cls)

    # Seed treasury account & active budget in cn_tax_bureau + clearing account in cn_clearing_bank
    tax_admin = tax_rt.osdk(Actor(actor_id="sys:cn_tax_init", role="admin"))
    tax_admin.actions.invoke(
        "CatalogAdminService.open_cash_account",
        account_id="CN_TREASURY_CNY",
        name="中国公共财政国库人民币户",
        currency="CNY",
        opening_balance=Decimal("0.00"),
    )
    budget_id = f"FY{fiscal_year}_CN_PUBLIC_BUDGET"
    tax_admin.actions.invoke(
        "PublicTreasuryAdminService.open_budget",
        budget_id=budget_id,
        fiscal_year=fiscal_year,
        program_code="CN_GENERAL_PUBLIC_SERVICES",
        treasury_account_id="CN_TREASURY_CNY",
    )

    bank_admin = bank_rt.osdk(Actor(actor_id="sys:cn_bank_init", role="admin"))
    bank_admin.actions.invoke(
        "ClearingBankAdminService.open_member_account",
        org_id="cn_tax_bureau",
        currency="CNY",
        opening_balance=Decimal("0.00"),
    )

    aic_node = bus.register_node(
        "cn_aic_registry",
        aic_rt,
        trust_policy=FederationTrustPolicy(org_actor_map={}, shared_secrets={}, require_signature=require_signature),
        protocols=(PROTO_ATTESTATION_V1,),
    )
    bank_node = bus.register_node(
        "cn_clearing_bank",
        bank_rt,
        trust_policy=FederationTrustPolicy(org_actor_map={}, shared_secrets={}, require_signature=require_signature),
        protocols=(PROTO_CLEARING_V1,),
    )
    tax_node = bus.register_node(
        "cn_tax_bureau",
        tax_rt,
        trust_policy=FederationTrustPolicy(org_actor_map={}, shared_secrets={}, require_signature=require_signature),
        protocols=(PROTO_FISCAL_V1,),
    )

    society = CNMinimalSociety(
        bus=bus,
        aic_node=aic_node,
        bank_node=bank_node,
        tax_node=tax_node,
        fiscal_year=fiscal_year,
        budget_id=budget_id,
        _owned_runtimes=[aic_rt, bank_rt, tax_rt],
    )
    # Allow cn_tax_bureau to query/settle against cn_clearing_bank & cn_aic_registry
    society._grant_institutional_access("cn_tax_bureau", "cn_soc_secret::cn_tax_bureau")
    society._initial_cash_snapshots = [society.snapshot_clearing_physics()]

    for ent in initial_enterprises:
        society.register_enterprise(
            ent.org_id,
            uscc=ent.uscc,
            entity_name=ent.entity_name,
            initial_cny_balance=ent.initial_cny_balance,
            shared_secret=ent.shared_secret,
        )
    return society


__all__ = [
    "CN_STATUTORY_VAT_RATES",
    "CN_E_ARCHIVE_MIN_RETENTION_YEARS",
    "CN_PUBLIC_CODEBOOKS",
    "compute_uscc_check_digit",
    "validate_cn_uscc",
    "CNRegisteredEnterprise",
    "CNMinimalSociety",
    "build_cn_minimal_society",
]
