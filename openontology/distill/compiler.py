"""Stage 2B: Pure-PIM Code Compiler, Anti-EAV & Complexity Scanner, and Deterministic Gate Self-Heal Loop."""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
from typing import Any, Sequence

from pydantic import BaseModel, Field

from openontology.mcp.builder_tools import check_pim_gates, inspect_ontology
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier
from openontology.runtime.loader import load_fresh_runtime_module

from .llm import DistillLLMRouter, extract_python_code
from .models import (
    ClassifiedRule,
    GateCheckSnapshot,
    IndustrySpec,
    ProbedScenario,
    StratificationPlan,
)

# Exact OpenOntology v4 Pure PIM syntax guide so the LLM never hallucinates DSL APIs.
OPENONTOLOGY_V4_DSL_SPEC = """
【OpenOntology v4 纯 PIM Python DSL 精确规范（务必 100% 严格遵循，严禁臆造 API）】
1. 导入白名单（严禁导入 sqlalchemy/sqlite3/requests/httpx/os/subprocess/openontology.runtime）：
   from __future__ import annotations
   from datetime import datetime, timezone
   from decimal import Decimal, ROUND_HALF_UP
   from typing import Annotated, Any, ClassVar
   from pydantic import Field
   from openontology import (
       AgentInterface, Entity, InvariantError, Ontology, ReadContext, Ref, Role,
       Service, ServiceInterface, TxContext, Value, WorkItem, action, field, op, skill, sop,
   )
   可选导入跨行业标准值原语与水平协议包（纯 PIM，零 IO）：
   from openontology import Money, Quantity, DateRange, ExternalIdentifier, ProtocolEnvelope
   from openontology.protocols import (
       ExchangeCounterpartyProtocol, ExchangeNegotiationAgent,
       CustodyCarrierProtocol, CustodyDisputeAgent,
       ClearingHouseProtocol, AttestationRegistryProtocol,
       LaborSupplyProtocol, PublicFiscalProtocol,
   )
   可选继承共享标准主数据根包（避免跨行业主数据撞名，支持菱形 extends 拼装）：
   from openontology_stdlib.l1.party_catalog import (
       party_catalog, BusinessParty, CatalogItem, StorageSite, CashAccount,
   )
   可选导入 M1.5 组合模式库（纯 PIM，零 IO）：
   from openontology.patterns import (
       bind_header_lines_invariant,
       bind_non_negative_ledger_invariant,
       bind_policy_effective_window_invariant,
       bind_recusal_invariant,
       bind_sod_invariant,
   )

2. 声明本体与模块（支持单文件导出一个顶级 Ontology 变量，如 `onto = Ontology("<slug>", description="...")`）：
   - 推荐用 `@onto.entity(kind="master" | "document" | "ledger")` 显式标注实体原型：
     - `master`：主数据档案、Policy 参数实体、业务对象主档（如科目/物料/客户/供应商/设备/BOM）
     - `document`：核心交易单据/业务凭证/申请审批单/履约单/质检单/争议单
     - `ledger`：资金/库存/额度/余额/成本台账（**注意：任何 `kind="ledger"` 实体都必须被至少一条直接写明该实体类名的 `@onto.invariant` 引用守护！**）
   - 仅当当前目标行业**真实存在**密封报价/暗箱保密等状态依赖可见性需求时，才使用 M1「作用域密文信封 + 解封销毁（Shred-on-Declassify）」模式（普通会计、采购、销售、制造等无暗标需求的行业**切勿凭空造 `Sealed*`/`Opened*` 实体**！）：
     - 密封期写入密文实体，仅设机构级 `org_scope: str = field(default="...", rls_tag=True)`，并把敏感内容打包进单个 `masked=True` 字段，严禁对 `masked=True` 字段设置 `index=True`！
     - 解封后由受控 `Service.@op` 原子写入公开实体，并立刻清空原密文字段（`= None`）。
   - 严禁对 `masked=True` 字段设置 `index=True`（Gate 5 禁止脱敏字段索引）！
   - 严禁出现任何遗留同步字段名：`external_id`, `external_doc_no`, `sync_status`, `sync_revision`, `*_sync_status`！

3. 字段、时间与状态机规范：
   - 主键：`id_field: str = field(primary_key=True, auto_generate=True, id_prefix="XXX-", description="...")`
   - 外键：`doc_id: Ref[MainDoc] = field(description="...")`（前向引用用 `Ref["Target"]`）
   - 金额一律用 `Decimal`（`default=Decimal("0.00")`），严禁用 `float` 记钱！
   - **时间字段确定性铁律（严防虚拟时钟与预演 TOCTOU 失配）**：
     - 自动记录时间字段（如 `effective_from`、`created_at`、`posted_at`）声明为 `datetime | None = field(default=None, nullable=True, description="...")` 并在 `@op` 内用 `_as_utc(tx.now)` 赋值，**严禁在实体字段上写 `default_factory=lambda: datetime.now(timezone.utc)`**！
     - 业务截止/排期时间比较一律先经 `_as_utc(dt)` 归一化（`dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)`），避免前端表单传入本地时间时抛出 naive/aware `TypeError`。
   - 任何带 FSM 的实体必须声明：
     `__transitions__: ClassVar[dict[str, tuple[str, ...]]] = { ... }`
     `__state_labels__: ClassVar[dict[str, str]] = { ... }`
     `status: str = field(default="<init>", choices=(...), choice_labels={...}, description="状态")`
   - **FSM 活性与可达性硬门禁（极其重要！）**：
     - 每个声明在 `__transitions__` 里的状态都必须至少有一条路径能到达终态 `()`（零死胡同/纯循环陷阱）！
     - **每一个作为转移目标的 `dst` 状态，都必须在某个 `@action` 或 `Service.@op` 代码体里存在字面量 `.status = "<dst>"` 赋值**（否则触发 `FSM_Edge_Reachability` 告警）！
     - 必须包含真实的逆向/取消/退回/红字冲销/冻结/拒收路径，不能只有单向快乐链。

4. Service / Role / Action / Interface / WorkItem 规范：
   - `ServiceInterface`：外部确定性机器系统（如银行清算、税控、设备检测接口），方法用 `@op(readonly=True|False, description="...")`，**所有参数均用 `Annotated[T, field(description="中文业务名")]` 标注中文**（避免外发指令预演暴露英文参数名），**定义类后必须在模块顶层显式调用 `onto.use(ExternalApi)` 注册！**事务内通过 `tx.emit_service_call(ExternalApi, "op_name", params={...}, idempotency_key=..., dead_letter_role="...")` 异步发件箱调用（**严禁向 ServiceInterface 派发 WorkItem！**）。
   - `AgentInterface`：外部人类/组织终端（如外部审批总监、质检官、独立审计员），方法用裸 `@skill()`（**注意：`@skill()` 严禁传 `description=...` 参数，说明写在方法 docstring 中！**），**定义类后必须在模块顶层显式调用 `onto.use(SupervisorTerminal, trust="organ")` 或 `trust="counterparty"` 注册，否则 Gate 7 会报 `undeclared target`！****严禁把外部 AgentInterface 放进内部非 WorkItem 的 `@action(roles=...)` 里！** 必须通过 `WorkItem` 子类（带 `__result_model__: ClassVar[type[Value]] = ...` 且务必用**裸 `@onto.entity` 装饰器注册，严禁给 WorkItem 子类传 `kind=...`！**）协作，终态回执由内部 `Role` 调 `Service.@op` 消费。
   - **WorkItem 完整路由与个人实名绑定铁律**：
     - 每次实例化任何 `WorkItem` 子类（`tx.add(MyWorkItem(...))`）**必须显式传入 `item_id=tx.generate_id(MyWorkItem)`、`from_role=tx.actor.role`、`to_target="<目标Role或Organ>"`、`reply_role="<回执接收Role>"`、`operation="<技能或协作动作名>"`、`summary="中文摘要"` 以及纯中文键 `payload={...}`**（严禁裸建无 `to_target`/`summary` 的孤儿待办！）；
     - 凡涉及个人实名问责（如指定审批人、质检官、利益回避声明）必须显式传入 `assignee_actor_id` 参数定向派发，禁止无主广播给他人误认领；
     - 当上游审批/复核单据在内部闭环结案时，同步将关联的复核 `WorkItem` 推进至 `COMPLETED`（零僵尸 `OPEN` 待办）。
   - `@onto.service` 装饰 `class XxxService(Service):`（**注意：`@onto.service` 无任何参数，禁止写 `@onto.service(description=...)`，服务说明写在类 docstring 里！**），方法用 `@op(readonly=False, roles=(...))`（入参首参 `self, tx: TxContext, *, ...`）或 `@op(readonly=True, roles=(...))`（入参首参 `self, ctx: ReadContext, *, ...`）。
   - **对外公开只读门户（如涉及对外查验/公示/客户对账）**：可声明 `class PublicPortal(Service): public: ClassVar[bool] = True` 提供只读公开查询，严禁泄露草稿或脱敏机密明文，且入参/出参只用基本类型或 `dict`（不得暴露内部 `Entity` / `Ref`）。
   - **空库可达创建硬铁律（极关键！）**：每一个核心主数据/政策/单据/台账实体，都必须至少有一个 `Service.@op` 或 `@onto.action` 通过 `tx.add(EntityCls(...))` 创建实例，确保系统可以从**完全空白的数据库**走完整个端到端业务闭环！
   - 注意：`TxContext` 支持 `tx.get(Cls, pk)`、`tx.require(Cls, pk)`、`tx.query(Cls, **filters)`、`tx.add(obj)`、`tx.delete(*objs)`、`tx.generate_id(Cls)`、`tx.now`、`tx.actor`、`tx.emit_service_call(...)`。`ReadContext` 支持 `ctx.get(Cls, pk)`、`ctx.query(Cls, **filters)`、`ctx.now`、`ctx.actor`。
   - `@onto.role` 装饰 `class XxxRole(Role):`，声明 `allowed_actions: ClassVar[tuple[str, ...]] = (...)`（**仅列写操作动作名，勿列 `readonly=True` 查询，且必须严格匹配真实声明的动作名**！）和 `can_delegate_to: ClassVar[tuple[str, ...]] = (...)`。
   - **SOP 可读性铁律**：每个 Role 必须声明 `@sop(trigger="<中文岗位操作指引标题>")`（**严禁裸写 `@sop` 暴露英文函数名 `guide`**），并把完整的分步中文操作指引与职责红线写在方法 docstring 中！
   - 每个非公开写 `@action` / `@op` 都必须显式声明 `roles=(...)` 且严守**二道防线职责分离（SoD）**：合规/审计/风控/质检岗不得兼办一线业务制单或直接放行拨付。
   - **M0 表单与按钮排版铁律**：
     - 凡引用已有实体的参数一律使用 `Annotated[Ref[Entity], field(description="中文名")]` 或按业务阶段预过滤 `Annotated[Ref.where(Entity, status="..."), field(description="中文名")]`（严禁裸用 `doc_id: str` 导致 M0 界面失去下拉选择器！）；
     - 每个 `@op` docstring 的冒号 `：` 之前写成简短完整的 6～14 字中文动宾短语（**冒号前严禁出现未闭合括号 `（`**），确保 M0 卡片标题、面包屑和快捷按钮永不截断；
     - 返回值必须可 JSON 序列化（`dict` / `Value` / `str` / `None`）。
   - **法定政策红线真校验铁律（禁止装饰性字段！）**：
     - 凡在 `Policy` 参数实体上声明的法定门槛/容差/限额/开关（如审批阈值、容差率、信用上限、强制质检开关），**必须在下游决策/审批/过账 `@op` 中真实执行强校验**，严禁只存表不拦截；
     - 凡存在前置核验/质检/多人会签门槛的业务，必须校验全部必要前置环节已完成，严禁跳过放行；
     - 凡审批人/审核人拒单退回或触发利益回避，必须阻断放行并保留完整审计追踪。
   - **严禁在 `WorkItem` 子类中重新声明 `status` 字段或覆盖 `__transitions__`**（`WorkItem` 基类已内置 `item_id` 主键与 `OPEN -> IN_PROGRESS -> COMPLETED|REJECTED|CANCELLED` 状态机；**注意：WorkItem 主键永远叫 `item_id` 而不是 `id`！创建时传 `item_id=tx.generate_id(MyWorkItem)`，访问时用 `wi.item_id`！**）。
   - **严禁使用 `tx.actor.role` 以外的伪造属性**；`tx.actor` 只有 `actor_id`, `role`, `rls_tags`, `unmasked` 四个字段。
   - **重要避坑**：`@onto.invariant` 函数签名必须是 `def inv_name(ctx: ReadContext) -> None:`，检查不通过时抛出 `InvariantError("中文说明", code="UPPER_CODE")`；且对 `kind="ledger"` 的台账守恒检查，请在直接装饰的 `@onto.invariant` 中显式写出 `ctx.query(YourLedgerClass)` 以便静态门禁确认该台账已被红线守护！
"""

_EAV_SUSPECT_TOKENS = (
    "dynamicentity",
    "dynamicfield",
    "entityschema",
    "fielddefinition",
    "ruletable",
    "rulenode",
    "ruleexpression",
    "eavvalue",
    "genericattribute",
)


def scan_anti_eav_and_complexity(py_file: Path) -> tuple[list[str], list[str]]:
    """Static AST check catching EAV / inner-platform anti-patterns and RFC-0004 cognitive overload."""
    eav_violations: list[str] = []
    complexity_warnings: list[str] = []
    source = py_file.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        eav_violations.append(f"Python SyntaxError at line {exc.lineno}: {exc.msg} (possible output truncation)")
        return eav_violations, complexity_warnings

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            low = node.name.lower()
            if any(tok in low for tok in _EAV_SUSPECT_TOKENS):
                eav_violations.append(f"Suspected EAV/inner-platform meta-table class {node.name!r}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec", "compile"):
                eav_violations.append(f"Forbidden dynamic rule execution call {node.func.id}() in PIM")
            elif (
                isinstance(node.func, ast.Name)
                and node.func.id == "type"
                and len(node.args) == 3
            ):
                eav_violations.append("Forbidden dynamic 3-arg type(...) class creation in PIM (breaks AST transparency)")

    line_count = len(source.splitlines())
    if line_count > 1200:
        complexity_warnings.append(f"Single domain file is large ({line_count} lines > 1200); consider splitting via onto.module()")
    return eav_violations, complexity_warnings


def find_ontology_in_module(mod: Any) -> Any:
    from openontology.mcp.builder_tools import _find_ontology

    return _find_ontology(mod)


def _check_creation_reachability(domain_file: Path, onto: Any) -> list[dict[str, str]]:
    """Verify every non-WorkItem entity has at least one creation path (`tx.add(EntityCls(...))`) in actions/ops.

    Scans both ``domain_file`` and any parent-ontology modules contributing inherited actions/services
    so ``Ontology(..., extends=(parent,))`` packs cleanly recognize inherited creation operations.
    """
    source_files: list[Path] = [domain_file.resolve()]
    seen_files: set[Path] = {source_files[0]}
    for obj in (
        *(getattr(a, "fn", None) for a in getattr(onto, "actions", {}).values()),
        *(getattr(s, "cls", s) for s in getattr(onto, "services", {}).values()),
    ):
        if obj is None:
            continue
        try:
            sf = inspect.getsourcefile(obj)
        except TypeError:
            sf = None
        if sf:
            p = Path(sf).resolve()
            if p.is_file() and p not in seen_files:
                seen_files.add(p)
                source_files.append(p)

    created_names: set[str] = set()
    # Track both direct `tx.add(Cls(...))` and variable assignment `x = Cls(...); tx.add(x)`
    for src_path in source_files:
        try:
            tree = ast.parse(src_path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            var_types: dict[str, str] = {}
            has_tx_add = False
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                    callee = node.value.func
                    cname = callee.id if isinstance(callee, ast.Name) else (callee.attr if isinstance(callee, ast.Attribute) else "")
                    if cname:
                        for tgt in node.targets:
                            if isinstance(tgt, ast.Name):
                                var_types[tgt.id] = cname
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "tx"
                ):
                    has_tx_add = True
                    for arg in node.args:
                        if isinstance(arg, ast.Call):
                            callee = arg.func
                            cname = callee.id if isinstance(callee, ast.Name) else (callee.attr if isinstance(callee, ast.Attribute) else "")
                            if cname:
                                created_names.add(cname)
                        elif isinstance(arg, ast.Name) and arg.id in var_types:
                            created_names.add(var_types[arg.id])
            if has_tx_add:
                # Also catch list-comprehension/loop `for item in created_list: tx.add(item)`
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call):
                        callee = node.func
                        cname = callee.id if isinstance(callee, ast.Name) else ""
                        if cname in onto.entities:
                            created_names.add(cname)

    issues: list[dict[str, str]] = []
    for ename in sorted(onto.entities.keys()):
        if ename in ("WorkItem", "WorkItemGroup"):
            continue
        if ename not in created_names:
            issues.append(
                {
                    "gate": "Gate_Distill_Creation_Reachability",
                    "detail": (
                        f"实体 {ename!r} 缺少任何通过 tx.add({ename}(...)) 创建实例的 Service.@op 或 @onto.action，"
                        "空数据库无法初始化该实体（请补充建档/新建/提交服务动作）"
                    ),
                }
            )
    return issues


def _check_m0_operational_readiness(domain_file: Path, onto: Any) -> list[dict[str, str]]:
    """Deterministic M0 operational readiness gates ratcheted from real-browser UAT.

    1. ``Gate_Distill_WorkItem_Routing``: every WorkItem subclass instantiation must specify
       ``to_target`` and ``summary`` so tasks never vanish into an unrouted void.
    2. ``Gate_Distill_SOP_Readability``: every declared internal Role must expose a ``@sop``
       with an explicit non-empty ``trigger`` (never bare ``@sop`` showing English method names)
       and actionable docstring instructions.
    3. ``Gate_Distill_WallClock_DefaultFactory``: entity fields must not use ``datetime.now`` in
       ``default_factory`` (use ``default=None, nullable=True`` populated via ``tx.now`` to stay
       deterministic under virtual clocks and dry-run TOCTOU).
    """
    from openontology.dsl import WorkItem as _WorkItem

    issues: list[dict[str, str]] = []
    source = domain_file.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return issues

    wi_names = {
        ename
        for ename, ecls in onto.entities.items()
        if ename != "WorkItem" and isinstance(ecls, type) and issubclass(ecls, _WorkItem)
    }

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            callee = node.func
            cname = (
                callee.id
                if isinstance(callee, ast.Name)
                else (callee.attr if isinstance(callee, ast.Attribute) else "")
            )
            if cname in wi_names:
                kw_names = {kw.arg for kw in node.keywords if kw.arg}
                missing = [k for k in ("to_target", "summary") if k not in kw_names]
                if missing:
                    issues.append(
                        {
                            "gate": "Gate_Distill_WorkItem_Routing",
                            "detail": (
                                f"协作待办 {cname}(...) 实例化缺少必填路由参数 {missing}（第 {getattr(node, 'lineno', '?')} 行）："
                                "必须显式传入 to_target 与 summary（建议同时传入 from_role/reply_role/operation/中文payload）"
                            ),
                        }
                    )
            if cname == "field":
                for kw in node.keywords:
                    if kw.arg == "default_factory":
                        src_seg = ast.unparse(kw.value) if hasattr(ast, "unparse") else ""
                        if "datetime.now" in src_seg or "datetime.utcnow" in src_seg:
                            issues.append(
                                {
                                    "gate": "Gate_Distill_WallClock_DefaultFactory",
                                    "detail": (
                                        f"第 {getattr(node, 'lineno', '?')} 行字段使用了 wall-clock default_factory ({src_seg})，"
                                        "请改为 default=None, nullable=True 并在 @op 内用 tx.now 赋值以保证虚拟时钟与预演 TOCTOU 确定性"
                                    ),
                                }
                            )

    for rname, rspec in onto.roles.items():
        if getattr(rspec, "public", False):
            continue
        sops = tuple(getattr(rspec, "sops", ()) or ())
        if not sops:
            issues.append(
                {
                    "gate": "Gate_Distill_SOP_Readability",
                    "detail": f"内部岗位 {rname!r} 缺少 @sop(trigger='...') 岗位操作指引",
                }
            )
            continue
        for s in sops:
            trig = str(getattr(s, "trigger", "") or "").strip()
            instr = str(getattr(s, "instructions", "") or "").strip()
            if not trig or trig == getattr(s, "name", ""):
                issues.append(
                    {
                        "gate": "Gate_Distill_SOP_Readability",
                        "detail": (
                            f"内部岗位 {rname!r} 的 @sop 方法 {getattr(s, 'name', '')!r} 未声明显式中文 trigger，"
                            "M0 工作台将直接暴露英文函数名，请改写为 @sop(trigger='...操作指引')"
                        ),
                    }
                )
            elif len(instr) < 8:
                issues.append(
                    {
                        "gate": "Gate_Distill_SOP_Readability",
                        "detail": f"内部岗位 {rname!r} 的 @sop docstring 操作指引过短，请在方法 docstring 中写明清晰业务步骤",
                    }
                )

    return issues


def _extract_error_context_lines(domain_file: Path, violations: Sequence[dict[str, str]]) -> str:
    """Pull matching line numbers from source when NameError/SyntaxError occurs so healer fixes in 1 shot."""
    import re as _re

    lines = domain_file.read_text(encoding="utf-8").splitlines()
    snippets: list[str] = []
    for v in violations:
        detail = str(v.get("detail") or "")
        m_name = _re.search(r"name '([^']+)' is not defined", detail)
        if m_name:
            tok = m_name.group(1)
            hits = [f"L{idx+1}: {ln}" for idx, ln in enumerate(lines) if tok in ln][:8]
            if hits:
                snippets.append(f"Lines mentioning undefined {tok!r}:\n" + "\n".join(hits))
        m_line = _re.search(r"line (\d+)", detail)
        if m_line:
            ln_no = max(1, int(m_line.group(1)))
            lo = max(0, ln_no - 4)
            hi = min(len(lines), ln_no + 3)
            snippets.append(
                f"Context around L{ln_no}:\n" + "\n".join(f"L{i+1}: {lines[i]}" for i in range(lo, hi))
            )
    return "\n\n".join(snippets)


def evaluate_pim_gates(
    domain_file: Path,
    *,
    strict_warnings: bool = True,
    run_falsifier: bool = True,
) -> GateCheckSnapshot:
    """Run all deterministic mathematical & architectural gates on a compiled PIM file."""
    eav_violations, complexity_warnings = scan_anti_eav_and_complexity(domain_file)

    try:
        gate_res = check_pim_gates(str(domain_file), check_subprocess_isolation=True)
    except Exception as exc:
        return GateCheckSnapshot(
            passed=False,
            pim_gate_ok=False,
            pim_violations=[{"gate": "ImportOrSyntaxError", "detail": f"{type(exc).__name__}: {exc}"}],
            eav_violations=eav_violations,
            complexity_warnings=complexity_warnings,
        )

    violations = list(gate_res.get("violations") or [])
    warnings = list(gate_res.get("warnings") or [])

    # In distillation mode, upgrade critical RFC-0004/FSM advisories to hard blockers
    hard_warning_gates = {
        "Gate3_PIM_Sync_Pollution_Advisory",
        "FSM_Edge_Reachability",
        "Gate_Ledger_Invariant_Advisory",
        "Gate7_WorkItem_A2A_Purity",
        "Gate7_Action_Role_Advisory",
    }
    if strict_warnings:
        remaining_warnings: list[dict[str, str]] = []
        for w in warnings:
            if w.get("gate") in hard_warning_gates:
                violations.append(w)
            else:
                remaining_warnings.append(w)
        warnings = remaining_warnings

    pim_ok = len(violations) == 0 and len(eav_violations) == 0

    if not pim_ok:
        return GateCheckSnapshot(
            passed=False,
            pim_gate_ok=False,
            pim_violations=violations,
            pim_warnings=warnings,
            eav_violations=eav_violations,
            complexity_warnings=complexity_warnings,
        )

    # Load ontology and verify ORM compilation + DifferentialFalsifier (BFS + unauthorized red-team)
    try:
        mod = load_fresh_runtime_module(str(domain_file))
        onto = find_ontology_in_module(mod)
        desc = onto.describe()
        entity_count = len([e for e in onto.entities if e not in ("WorkItem", "WorkItemGroup")])
        action_count = len(onto.actions)
        inv_count = len(onto.invariants)
        role_count = len(onto.roles)
        svc_count = len(onto.services)

        if entity_count > 18:
            complexity_warnings.append(f"Single-domain entity count {entity_count} > 18; check fractal split / MDL compression")

        # Verify every non-WorkItem entity is creatable from an empty database (Gate_Distill_Creation_Reachability)
        # plus M0 operational readiness gates ratcheted from real-browser black-box UAT.
        if strict_warnings:
            violations.extend(_check_creation_reachability(domain_file, onto))
            violations.extend(_check_m0_operational_readiness(domain_file, onto))

        # Verify Mermaid deterministic projection succeeds cleanly
        _ = onto.to_mermaid()

        rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    except Exception as exc:
        violations.append({"gate": "RuntimeCompileOrMermaidError", "detail": f"{type(exc).__name__}: {exc}"})
        return GateCheckSnapshot(
            passed=False,
            pim_gate_ok=False,
            pim_violations=violations,
            pim_warnings=warnings,
            eav_violations=eav_violations,
            complexity_warnings=complexity_warnings,
        )

    falsifier_verdict = "SKIPPED"
    bfs_steps = 0
    action_cov = 0.0
    trans_cov = 0.0
    adv_escapes = 0
    dirty_writes = 0
    dead_ends: list[dict[str, str]] = []

    if run_falsifier:
        falsifier = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25)
        frep = falsifier.evaluate(rt, run_bfs_exploration=True, run_adversarial=True)
        falsifier_verdict = frep.verdict
        bfs_steps = frep.bfs_steps_executed
        action_cov = frep.coverage.action_coverage_ratio
        trans_cov = frep.coverage.transition_coverage_ratio
        adv_escapes = frep.adversarial_escapes
        dirty_writes = frep.dirty_external_writes
        dead_ends = [{"entity": e, "state": s} for e, s in frep.coverage.dead_end_states]

        if bfs_steps == 0 and strict_warnings and action_count > 0:
            violations.append(
                {
                    "gate": "Gate_Distill_Zero_BFS_Progress",
                    "detail": (
                        "DifferentialFalsifier BFS 从空库推进了 0 步：请确保根实体（如 Policy / Project / Master）"
                        "存在带基础必填参数的创建 Service.@op 或 @onto.action，并授权给已声明内部 Role"
                    ),
                }
            )

        for ce in frep.counterexamples:
            if ce.severity == "P0":
                violations.append({"gate": f"Falsifier_{ce.kind}", "detail": f"{ce.target}: {ce.message}"})
            else:
                warnings.append({"gate": f"Falsifier_{ce.kind}", "detail": f"{ce.target}: {ce.message}"})

    passed = len(violations) == 0 and len(eav_violations) == 0 and adv_escapes == 0 and dirty_writes == 0
    return GateCheckSnapshot(
        passed=passed,
        pim_gate_ok=len(violations) == 0,
        pim_violations=violations,
        pim_warnings=warnings,
        eav_violations=eav_violations,
        complexity_warnings=complexity_warnings,
        falsifier_verdict=falsifier_verdict,
        bfs_steps=bfs_steps,
        action_coverage_ratio=action_cov,
        transition_coverage_ratio=trans_cov,
        adversarial_escapes=adv_escapes,
        dirty_external_writes=dirty_writes,
        dead_end_states=dead_ends,
        entity_count=entity_count,
        action_count=action_count,
        invariant_count=inv_count,
        role_count=role_count,
        service_count=svc_count,
    )


class _CodeEdit(BaseModel):
    target: str = Field(description="Exact existing code substring from current file to be replaced (include 1-2 surrounding lines for uniqueness)")
    replacement: str = Field(description="Exact drop-in replacement code block")


class _CodePatchBatch(BaseModel):
    summary: str = Field(default="", description="Brief summary of changes")
    edits: list[_CodeEdit] = Field(default_factory=list)


def apply_code_edits(source: str, edits: Sequence[_CodeEdit]) -> tuple[str, list[str]]:
    """Apply ordered search-and-replace edits atomically, with trailing-whitespace tolerance."""
    updated = source
    errors: list[str] = []
    for idx, ed in enumerate(edits):
        tgt = ed.target
        rep = ed.replacement
        if not tgt:
            errors.append(f"edit[{idx}]: empty target")
            continue
        if tgt in updated:
            updated = updated.replace(tgt, rep, 1)
            continue
        # Whitespace-trimmed line-block fallback (handles minor trailing space drift)
        src_lines = updated.splitlines()
        tgt_lines = [ln.rstrip() for ln in tgt.splitlines()]
        matched_at = -1
        if tgt_lines:
            n = len(tgt_lines)
            for i in range(len(src_lines) - n + 1):
                if [src_lines[i + j].rstrip() for j in range(n)] == tgt_lines:
                    matched_at = i
                    break
        if matched_at != -1:
            rep_lines = rep.splitlines()
            src_lines[matched_at : matched_at + len(tgt_lines)] = rep_lines
            updated = "\n".join(src_lines) + ("\n" if updated.endswith("\n") else "")
        else:
            errors.append(f"edit[{idx}]: target snippet not found ({tgt[:80]!r}...)")
    if errors:
        return source, errors
    return updated, []


_OFF_DOMAIN_STEMS = ("tender", "sealedbid", "openedbid", "bidbond", "biddeposit", "biddingpolicy")


def _is_bidding_domain(spec: IndustrySpec) -> bool:
    hay = f"{spec.slug} {spec.industry_name} {spec.description}".lower()
    return any(tok in hay for tok in ("bid", "tender", "auction", "招投标", "招标", "投标", "竞拍"))


def check_domain_template_contamination(spec: IndustrySpec, onto: Any) -> list[dict[str, str]]:
    """Reject cross-domain boilerplate contamination leaking into non-bidding domains."""
    if _is_bidding_domain(spec):
        return []
    declared = sorted(set(onto.entities.keys()) | set(onto.services.keys()))
    leaked = [name for name in declared if any(stem in name.lower() for stem in _OFF_DOMAIN_STEMS)]
    if not leaked:
        return []
    return [
        {
            "gate": "Gate_Distill_Domain_Template_Contamination",
            "detail": (
                f"目标行业为 {spec.industry_name!r} (slug={spec.slug!r})，但生成的代码混入了无关的招投标模板符号 {leaked}！"
                "必须彻底删除无关模板实体/服务，100% 围绕目标行业自身的核心主数据、单据、台账与服务重新建模。"
            ),
        }
    ]


class PimCompiler:
    """Stage 2B compiler: synthesizes, patches, MDL-compresses, and gate-heals Pure PIM Python code."""

    def __init__(self, router: DistillLLMRouter) -> None:
        self.router = router

    def compile_initial(
        self,
        spec: IndustrySpec,
        plan: StratificationPlan,
        train_scenarios: Sequence[ProbedScenario],
        classified_rules: Sequence[ClassifiedRule],
        output_file: Path,
        *,
        max_heal_attempts: int = 4,
    ) -> GateCheckSnapshot:
        system = (
            "你是 OpenOntology v4 顶尖领域建模编译专家。请输出一份完整、可直接运行、100% 通过全部确定性门禁的纯 PIM Python 模块。\n"
            f"{OPENONTOLOGY_V4_DSL_SPEC}\n"
            "额外工程质量硬要求：\n"
            "1. 【100% 忠实于当前目标行业（最高红线！）】：所有实体、台账、单据、岗位、服务、动作与不变量必须 100% 源于当前目标行业规格、语境坍缩规划与分类规则！**严禁照抄任何与目标行业无关的招投标/暗标/保证金样板实体或服务！**\n"
            "2. 【严控篇幅防 8K Token 截断！】总代码精炼控制在 280~420 行以内，保留清晰的一行中文 docstring 即可；同时保证结构高内聚：约 6~12 个属于目标行业自身的核心实体（1 个 Policy 参数实体 + 2~4 个主数据实体 + 2~4 个核心业务单据实体 + 1~2 个 `kind='ledger'` 守恒台账实体 + 1~2 个裸 `@onto.entity` 的 WorkItem 协作待办子类），3~5 个贴合目标行业的内部 Role（带明确中文 `@sop(trigger=...)`），1~2 个核心写 Service + 可选 1 个对外公开只读门户 Service，1~2 个 `ServiceInterface` + 1~2 个 `AgentInterface`（全部 `onto.use(...)` 注册）。\n"
            "3. 严格落实三元规则分类结果：hard_symbolic -> @invariant/FSM/masked/rls_tag；policy_entity -> 可配置 Policy 实体（含建档与阈值调整，核心 Service 真实读取并强校验该 Policy！）；connectionist_sop -> Role @sop + WorkItem。\n"
            "4. 若目标行业声明了命名空间前缀或模块名（如 Fi/Co/Fa、Mm、Sd、Pp/Qm），务必严格遵守以便后续跨模块 `extends` 菱形总装零撞名。\n"
            "5. 每个非 WorkItem 实体都必须有至少一个 `Service.@op` 通过 `tx.add(...)` 创建实例，保证从空库即可跑通全链路与目标行业自身的逆向/冲销/退回/冻结/作废边。\n"
            "6. 只输出完整 Python 代码（放在 ```python ... ``` 中），严禁省略方法体或中途截断。"
        )
        rules_json = json.dumps([r.model_dump() for r in classified_rules], ensure_ascii=False, indent=2)
        scen_json = json.dumps([s.model_dump() for s in train_scenarios], ensure_ascii=False, indent=2)
        base_user = (
            f"目标行业：{spec.industry_name}（slug={spec.slug}）\n"
            f"行业范围描述：{spec.description}\n"
            f"语境坍缩规划：\n{plan.model_dump_json(indent=2)}\n\n"
            f"经三元分类器裁决的规则清单（必须全部忠实落盘）：\n{rules_json}\n\n"
            f"建模训练集场景（用于指导完整动作与逆向路径设计）：\n{scen_json}\n\n"
            f"请生成完整的纯 PIM 模块（顶级 Ontology 变量名请用 `{spec.slug}`）。"
        )
        output_file.parent.mkdir(parents=True, exist_ok=True)
        last_snap: GateCheckSnapshot | None = None
        extra_guard = ""
        for gen_try in range(2):
            user = base_user if not extra_guard else f"{base_user}\n\n【严重纠偏（上次生成被拒）】：\n{extra_guard}"
            raw = self.router.complete_text("generator", system=system, user=user, temperature=0.25, max_tokens=8192)
            code = extract_python_code(raw)
            output_file.write_text(code, encoding="utf-8")
            snap = self.heal_until_green(output_file, max_attempts=max_heal_attempts)
            last_snap = snap
            if snap.passed:
                try:
                    mod = load_fresh_runtime_module(str(output_file))
                    onto = find_ontology_in_module(mod)
                    contam = check_domain_template_contamination(spec, onto)
                except Exception:
                    contam = []
                if not contam:
                    return snap
                extra_guard = "\n".join(c["detail"] for c in contam)
                last_snap = snap.model_copy(
                    update={"passed": False, "pim_gate_ok": False, "pim_violations": list(snap.pim_violations) + contam}
                )
                print(f"[distill:compile] {extra_guard} — regenerating clean module (attempt {gen_try + 2}/2)...", flush=True)
                continue
            return snap
        assert last_snap is not None
        return last_snap

    def patch_and_compress(
        self,
        *,
        domain_file: Path,
        spec: IndustrySpec,
        plan: StratificationPlan,
        new_classified_rules: Sequence[ClassifiedRule],
        holdout_gaps: Sequence[str],
        blind_judge_notes: Sequence[str],
        mdl_notes: Sequence[str],
        max_heal_attempts: int = 5,
    ) -> GateCheckSnapshot:
        """Apply adversarial findings + MDL compression via incremental Search/Replace patches (zero 8K truncation!)."""
        current_code = domain_file.read_text(encoding="utf-8")
        backup_code = current_code
        system = (
            "你是 OpenOntology v4 领域模型演进与奥卡姆剃刀重构专家。\n"
            "你必须以**精炼聚焦的局部 Search/Replace 补丁列表（JSON edits）**修改现有纯 PIM 代码，**绝不重写整个文件**！\n"
            "【防 8K 输出截断硬约束（极其重要！）】：\n"
            "- 本次补丁**严格限制为 2~5 条小型精准 edit，每条 edit 的 replacement 不超过 45 行，总改动严格控制在 150 行以内**！\n"
            "- 优先彻底修复最致命的 Top 3 P0 问题（例如 WorkItem.item_id 主键修复、关键红队漏洞守卫、缺失的核心状态/动作），不要试图一次性堆砌十几个新实体。\n"
            "其他严格规则：\n"
            "1. 每个 edit 的 `target` 必须是从下方当前源码中**原样逐字复制**的连续代码块（带 1~2 行上下文确保唯一）。\n"
            "2. `replacement` 必须是语法完整、缩进严格正确的 Python 代码。\n"
            "3. 必须遵守全部 OpenOntology v4 规范：新增实体必须有 `tx.add(...)` 创建路径、所有 FSM 目标状态必须有字面量 `.status = '...'` 赋值、新增动作必须加入对应 `Role.allowed_actions`、WorkItem 子类用裸 `@onto.entity` 且主键永远是 `item_id`（严禁写 `.id`！）。\n"
            f"{OPENONTOLOGY_V4_DSL_SPEC}\n"
            "输出严格 JSON，符合 _CodePatchBatch Schema。"
        )
        # Keep patch prompt laser-focused on top priorities so edits stay compact & never truncate
        top_rules = [r.model_dump() for r in list(new_classified_rules)[:4]]
        top_gaps = list(holdout_gaps)[:3]
        top_judge = list(blind_judge_notes)[:4]
        top_mdl = list(mdl_notes)[:3]
        user = (
            f"行业：{spec.industry_name}（slug={spec.slug}）\n"
            f"本轮最高优先级规则（Top {len(top_rules)}）：\n{json.dumps(top_rules, ensure_ascii=False, indent=2)}\n\n"
            f"Hold-out 核心阻塞缺口（Top {len(top_gaps)}）：\n{json.dumps(top_gaps, ensure_ascii=False, indent=2)}\n\n"
            f"第三方盲审官最高优 P0 问题（Top {len(top_judge)}）：\n{json.dumps(top_judge, ensure_ascii=False, indent=2)}\n\n"
            f"MDL 精简约束（Top {len(top_mdl)}）：\n{json.dumps(top_mdl, ensure_ascii=False, indent=2)}\n\n"
            f"当前完整源码：\n```python\n{current_code}\n```\n\n"
            f"请输出 2~5 条精炼精准增量补丁 JSON（总改动 ≤150 行，Schema：{json.dumps(_CodePatchBatch.model_json_schema(), ensure_ascii=False)}）。"
        )
        patched_ok = False
        last_patch_err = ""
        for p_try in range(2):
            prompt_user = user if p_try == 0 else f"{user}\n\n上次补丁匹配失败（请原样复制源码行）：{last_patch_err}"
            try:
                batch = self.router.complete_model(
                    "generator",
                    _CodePatchBatch,
                    system=system,
                    user=prompt_user,
                    temperature=0.15,
                    max_tokens=8192,
                )
            except Exception as exc:
                last_patch_err = str(exc)
                continue
            if not batch.edits:
                last_patch_err = "edits list was empty"
                continue
            updated, errs = apply_code_edits(current_code, batch.edits)
            if errs:
                last_patch_err = "; ".join(errs)
                continue
            try:
                ast.parse(updated)
            except SyntaxError as exc:
                upd_lines = updated.splitlines()
                ln = max(1, int(exc.lineno or 1))
                ctx = "\n".join(f"L{i+1}: {upd_lines[i]}" for i in range(max(0, ln - 5), min(len(upd_lines), ln + 4)))
                last_patch_err = f"Patched code has {type(exc).__name__} at line {ln}: {exc.msg}\n{ctx}"
                continue
            domain_file.write_text(updated, encoding="utf-8")
            print(f"[distill:patch] applied {len(batch.edits)} incremental edits: {batch.summary[:120]}", flush=True)
            patched_ok = True
            break

        if not patched_ok:
            print(f"[distill:patch] incremental patch failed ({last_patch_err}); keeping verified baseline", flush=True)
            return evaluate_pim_gates(domain_file, strict_warnings=True, run_falsifier=True)

        snap = self.heal_until_green(domain_file, max_attempts=max_heal_attempts)
        if not snap.passed:
            print(f"[distill:patch] heal failed after {max_heal_attempts} attempts; rolling back to verified baseline", flush=True)
            domain_file.write_text(backup_code, encoding="utf-8")
            return evaluate_pim_gates(domain_file, strict_warnings=True, run_falsifier=True)
        return snap

    def heal_until_green(self, domain_file: Path, *, max_attempts: int = 6) -> GateCheckSnapshot:
        """Deterministically check all PIM gates & DifferentialFalsifier; auto-heal via incremental edits when valid AST."""
        snap = evaluate_pim_gates(domain_file, strict_warnings=True, run_falsifier=True)
        attempt = 0
        while not snap.passed and attempt < max_attempts:
            attempt += 1
            print(
                f"[distill:heal] attempt {attempt}/{max_attempts}: "
                f"violations={len(snap.pim_violations)} eav={len(snap.eav_violations)} "
                f"escapes={snap.adversarial_escapes} -> {snap.pim_violations[:3]}",
                flush=True,
            )
            current_code = domain_file.read_text(encoding="utf-8")
            err_report = {
                "pim_violations": snap.pim_violations,
                "eav_violations": snap.eav_violations,
                "pim_warnings": snap.pim_warnings,
                "adversarial_escapes": snap.adversarial_escapes,
                "dirty_external_writes": snap.dirty_external_writes,
                "dead_end_states": snap.dead_end_states,
            }
            total_lines = len(current_code.splitlines())
            is_eof_truncated = False
            try:
                ast.parse(current_code)
            except SyntaxError as exc:
                is_eof_truncated = (exc.lineno or 0) >= max(1, total_lines - 3)
            err_ctx = _extract_error_context_lines(domain_file, snap.pim_violations)

            # Use incremental Search/Replace edits whenever file is NOT EOF-truncated & > 150 lines
            # (fixes local IndentationError / NameError / Gate violations without ever hitting 8K truncation!)
            if not is_eof_truncated and total_lines > 150:
                sys_inc = (
                    "你是 OpenOntology v4 静态门禁精准修复专家。\n"
                    "请以**局部 Search/Replace 补丁 JSON（_CodePatchBatch）**精准修复下面报错项，严禁重写整个文件！\n"
                    "每个 edit.target 必须是原文件中逐字匹配的代码块，且替换后必须保持正确的 Python 缩进与语法。\n"
                    f"{OPENONTOLOGY_V4_DSL_SPEC}\n"
                    "输出严格 JSON。"
                )
                usr_inc = (
                    f"第 {attempt} 次门禁校验失败报告：\n{json.dumps(err_report, ensure_ascii=False, indent=2)}\n\n"
                    + (f"定位到的错误上下文行：\n{err_ctx}\n\n" if err_ctx else "")
                    + f"当前完整源码：\n```python\n{current_code}\n```\n\n"
                    + f"请输出最小精准修复补丁 JSON（Schema：{json.dumps(_CodePatchBatch.model_json_schema(), ensure_ascii=False)}）。"
                )
                try:
                    batch = self.router.complete_model(
                        "generator", _CodePatchBatch, system=sys_inc, user=usr_inc, temperature=0.1, max_tokens=6144
                    )
                    if batch.edits:
                        updated, errs = apply_code_edits(current_code, batch.edits)
                        if not errs:
                            domain_file.write_text(updated, encoding="utf-8")
                            snap = evaluate_pim_gates(domain_file, strict_warnings=True, run_falsifier=True)
                            continue
                except Exception:
                    pass

            # Full-file fallback ONLY when genuinely EOF-truncated or short module
            trunc_hint = (
                "\n【严重警告：上次输出因篇幅过长触发 8K Token 截断导致末尾 SyntaxError！本次必须大幅精简注释与冗余参数注解，将总代码严格压缩到 320 行以内并确保文件末尾完整闭合！】\n"
                if is_eof_truncated
                else ""
            )
            system = (
                "你是 OpenOntology v4 静态门禁与形式化修复专家。\n"
                "根据下面的确定性门禁报错报告，精准修复纯 PIM 代码中的全部违规项，保持业务语义完整，绝不偷懒删除关键业务红线或状态。\n"
                "注意：务必保持简洁编码风格（总行数 ≤ 380 行），避免输出截断！\n"
                f"{OPENONTOLOGY_V4_DSL_SPEC}\n"
                "输出修复后的完整 Python 文件（放在 ```python ... ``` 中）。"
            )
            user = (
                f"第 {attempt} 次门禁校验失败报告：\n{json.dumps(err_report, ensure_ascii=False, indent=2)}\n"
                f"{trunc_hint}\n"
                + (f"定位到的错误上下文行：\n{err_ctx}\n\n" if err_ctx else "")
                + f"当前源码：\n```python\n{current_code}\n```\n\n"
                "请精准修复上述所有报错，输出完整且紧凑的纯 PIM 代码。"
            )
            raw = self.router.complete_text("generator", system=system, user=user, temperature=0.1, max_tokens=8192)
            domain_file.write_text(extract_python_code(raw), encoding="utf-8")
            snap = evaluate_pim_gates(domain_file, strict_warnings=True, run_falsifier=True)
        return snap
