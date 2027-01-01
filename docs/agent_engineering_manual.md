# OpenOntology v4 研发与 Agent 工程手册

> **面向读者**：领域建模 Agent（`oo-builder`）、前线部署 Agent（`oo-fde`）、M2 平台底座工程师（`oo-m2`）、人类研发工程师，以及黑盒建模/集成裁判（`eval-domain`、`eval-fde`）。  
> **文档边界**：
> - 给最终业务人员及黑盒业务客户裁判（`eval-ops` / `M0 Customer`）看的是**100% 零代码业务版**：[docs/user_manual.md](user_manual.md)；
> - 平台总体架构宪法、分形 `WorldInstance` 元模型、波普尔证伪理论与双会话验收规程见：[docs/architecture.md](architecture.md) · [docs/correctness_assurance_methodology.md](principles/correctness_assurance_methodology.md) · [docs/qa/m2_oo_team_dual_session_playbook.md](qa/m2_oo_team_dual_session_playbook.md) · [docs/qa/m2_orthogonal_acceptance_matrix.md](qa/m2_orthogonal_acceptance_matrix.md)。

---

## 一、两层分离、M1 × M2 隔离与标准目录布局

OpenOntology v4 将企业应用与平台内核实行双重物理隔离：
1. **M1 业务本体层（心灵 × 身体）**：纯业务大脑（**PIM · `domain/`**）与运行态身体（**PSM · `runtime/`**）；
2. **M2 平台底座层（100% 领域无关）**：元模型 DSL、运行态内核、OSDK、`WorldSociety`、联邦中继、MCP 服务与 **Antigravity / DSH 双端同源情景工作台**。M2 严禁夹带任何行业词、实体特判或触碰 `examples/`，由 [tests/test_architecture_boundaries.py](../tests/test_architecture_boundaries.py) 六大自动化架构边界门禁（Gate 1–6）硬守护。

```text
<workspace>/<ontology_slug>/
├── domain/                 # 纯 PIM：仅允许导入 openontology、openontology_stdlib 与 Python 标准库（严禁 sqlalchemy/runtime/HTTP/IO）
│   ├── __init__.py         # 多文件拆包时导出 onto 及子模块，Gate 1 递归扫描全包纯净度
│   └── <biz>_domain.py     # 小本体可单文件；>6 实体建议按 onto.module(...) 拆多文件
├── runtime/                # PSM 装配：持久化库、人类/AI 岗位绑定、外部适配器、SyncRule、RuntimeGateway、对账探针
│   ├── __init__.py
│   └── <biz>_runtime.py    # 必须导出兼容零参调用的 build_runtime(*, db_url=None, adapter_state_dir=None, relay_db_path=None, instance_id=None, display_name=None, world_uri=None)
├── data/                   # 运行期持久化数据（.gitignore，严禁提交 Git）
│   ├── brain.sqlite3       # 业务状态、WorkItem、不可篡改账本、ActorDirectory、ontology_sync_links、ontology_counter_*
│   └── adapters.sqlite3    # BidirectionalSyncAdapter Crosswalk 与 LastSyncedShadow
├── tests/
│   ├── test_<biz>_domain.py
│   └── test_<biz>_runtime.py
└── .env                    # 本地外部凭证（chmod 600，.gitignore）
```

- **Python 环境**：Python 3.13，测试统一执行 `/Users/guci/miniforge3/bin/python3.13 -m pytest`（或 `python3.13 -m pytest`）。
- **AI 执行器与模型配置**：内部岗位派单（`rt.bind_role`）默认走官方 `openai-agents` SDK（物理零文件/Shell 工具），对外柜台与跨主体零知识洽谈（`counter_chat.py` / `inter_world_chat.py`）走 OpenAI 兼容同步 Tool-Calling 客户端，默认均自动读取 `~/.openontology/.env`、`~/.gemini/config/plugins/openontology/.env` 或 `~/.dsh/.env` 中的 `OO_COUNTER_API_KEY` / `OO_SIM_API_KEY` / `DEEPSEEK_API_KEY` / `OPENAI_API_KEY`。

---

## 二、10 节全栈实战教程（与 `docs/user_manual.md` 教程 1~10 严格一一对应）

---

### 教程 1 · 纯 PIM 领域建模（主数据、单据、状态机、红线、派生 KPI 与标准库组合）

#### 1.1 核心建模红线
1. **Gate 1 纯 PIM 纯净度**：`domain/` 下只允许导入 `openontology`、`openontology_stdlib` 与 Python 标准库；多文件拆包时 `check_pim_gates` 会递归扫描全部子模块并在干净子进程中验证零 `sqlalchemy`/`openontology.runtime` 导入。
2. **PSM 透明宪法（第 6 条）**：严禁在 PIM 实体混入 `external_doc_no`、`sync_status`、`erp_*_id` 等旧系统同步字段，严禁编写 `record_external_doc_no` 或 `upsert_*_from_external` 孪生动作（`Gate3_PIM_Sync_Pollution_Advisory` 静态告警）。
3. **优先复用标准本体母体库**：新建通用企业业务前，先用 `openontology_stdlib.default_stdlib_registry().list_packs()` 盘点内置 **22 个纯净 L1/L2 标准包**，经 `compose_ontology(...)` 菱形去重拼装底座，再通过 `Ontology(..., extends=(base,))` 叠加企业专属增量（详见 1.3 节）。
4. **情景工作台友好建模**：
   - 为每个 `Entity` 显式标注 `kind="master" | "document" | "ledger"`，内核自动投影左侧导航分组、空库「首次启用引导卡」与中央「此刻待处理」活态队列 + 行尾操作按钮（Action-in-Row）；
   - 动作描述首句保持 2–8 字短动词短语，避免宽屏表格行尾按钮被挤切；
   - 可在内部 `Service` 上声明 **`@op(readonly=True, kpi=True, kpi_unit=..., kpi_entity=...)`**，显式驱动情景工作台顶部的派生 KPI 指标带（自动享受 `Actor` RBAC、多租户 RLS 隔离与字段脱敏，并从「🔍 更多查询/工具」自动去重；编译期强制 3 条硬门禁：`KPI_MUST_BE_READONLY`、`KPI_MUST_BE_ZERO_ARG`、`KPI_FORBIDDEN_ON_EXTERNAL_INTERFACE`）。
5. **中文可读性**：所有 `Entity` docstring 首句、`field(description=...)`、`__state_labels__`、`choice_labels`、`@action`、`@op`、`@role`、`@sop`、`@objective` 与 `@invariant` 均写简明中文，内核自动投影出纯中文 Mermaid 图与 M0 四卡片。

#### 1.2 完整纯 PIM 范例（`domain/repair_domain.py`，含派生只读 KPI）

```python
from __future__ import annotations

from datetime import datetime
from typing import ClassVar
from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    action,
    field,
    op,
    sop,
)

onto = Ontology("park_repair", description="星光园区设施报修")


@onto.entity(kind="master")
class ShopUnit(Entity):
    """商铺与设备单元：记录园区楼栋、房号与租户基础档案。"""

    unit_code: str = field(primary_key=True, description="单元编号")
    building: str = field(rls_tag=True, index=True, description="所属楼栋")
    tenant_name: str = field(description="租户名称")
    contact_phone: str = field(default="", masked=True, description="联系电话")
    status: str = field(
        default="active",
        choices=("active", "archived"),
        choice_labels={"active": "启用中", "archived": "已停用"},
        description="档案状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("archived",),
        "archived": (),
    }

    @action(roles=("DispatcherRole", "admin"), description="修改商铺档案")
    def update_profile(self, tenant_name: str = "", contact_phone: str = "") -> None:
        if self.status != "active":
            raise InvariantError("已停用单元不可修改档案", code="UNIT_ARCHIVED")
        if tenant_name.strip():
            self.tenant_name = tenant_name.strip()
        if contact_phone.strip():
            self.contact_phone = contact_phone.strip()

    @action(roles=("DispatcherRole", "admin"), description="停用归档")
    def archive(self) -> None:
        self.status = "archived"


@onto.entity(kind="document")
class RepairTicket(Entity):
    """报修工单：记录从受理、派单、完工到验收关单的全过程。"""

    __state_labels__: ClassVar[dict[str, str]] = {
        "open": "待处理",
        "dispatched": "已派单",
        "resolved": "已完工待验收",
        "closed": "已关单",
        "cancelled": "已取消",
    }
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "open": ("dispatched", "cancelled"),
        "dispatched": ("resolved", "cancelled"),
        "resolved": ("closed",),
        "closed": (),
        "cancelled": (),
    }

    ticket_id: str = field(primary_key=True, auto_generate=True, id_prefix="RT-{YYYY}-", description="工单编号")
    building: str = field(rls_tag=True, index=True, description="所属楼栋")
    unit_id: Ref[ShopUnit] = field(description="报修商铺")
    description: str = field(description="故障描述")
    priority: str = field(
        default="normal",
        choices=("low", "normal", "urgent"),
        choice_labels={"low": "低", "normal": "普通", "urgent": "紧急"},
        description="紧急程度",
    )
    technician_name: str = field(default="", description="指派维修工")
    repair_note: str = field(default="", description="完工说明")
    created_at: datetime | None = field(default=None, nullable=True, description="报修时间")
    sla_escalated: bool = field(default=False, description="是否已超时升级")
    status: str = field(default="open", index=True, description="工单状态")

    @action(roles=("DispatcherRole", "admin"), description="派单")
    def dispatch(self, technician_name: str) -> None:
        if not technician_name.strip():
            raise InvariantError("派单必须填写维修工姓名", code="MISSING_TECHNICIAN")
        self.technician_name = technician_name.strip()
        self.status = "dispatched"

    @action(roles=("DispatcherRole", "admin"), description="登记完工")
    def mark_resolved(self, repair_note: str) -> None:
        if not repair_note.strip():
            raise InvariantError("完工登记必须填写维修说明", code="MISSING_REPAIR_NOTE")
        self.repair_note = repair_note.strip()
        self.status = "resolved"

    @action(roles=("DispatcherRole", "admin"), description="验收关单")
    def close(self) -> None:
        self.status = "closed"

    @action(roles=("DispatcherRole", "admin"), description="取消报修")
    def cancel(self) -> None:
        self.status = "cancelled"


@onto.service
class RepairService(Service):
    """园区设施报修核心业务服务。"""

    @op(roles=("DispatcherRole", "admin"), description="登记商铺")
    def register_unit(
        self,
        tx: TxContext,
        unit_code: str,
        building: str,
        tenant_name: str,
        contact_phone: str = "",
    ) -> str:
        tx.add(
            ShopUnit(
                unit_code=unit_code,
                building=building,
                tenant_name=tenant_name,
                contact_phone=contact_phone,
                status="active",
            )
        )
        return unit_code

    @op(roles=("DispatcherRole", "admin"), description="受理报修")
    def create_ticket(
        self,
        tx: TxContext,
        unit_id: Ref.where(ShopUnit, status="active"),
        description: str,
        priority: str = "normal",
        ticket_id: str = "",
    ) -> str:
        unit = tx.require(ShopUnit, unit_id)
        if unit.status != "active":
            raise InvariantError(f"单元 {unit.unit_code} 已停用", code="UNIT_INACTIVE")
        tid = ticket_id.strip() or tx.generate_id(RepairTicket)
        tx.add(
            RepairTicket(
                ticket_id=tid,
                building=unit.building,
                unit_id=unit.unit_code,
                description=description.strip(),
                priority=priority,
                created_at=tx.now,
                status="open",
            )
        )
        return tid

    @op(readonly=True, kpi=True, kpi_unit="单", kpi_entity=RepairTicket, roles=("DispatcherRole", "admin"), description="待处理工单")
    def kpi_open_tickets(self, rx: ReadContext) -> int:
        # 自动受当前 Actor 的 rls_tags（如 building="A座"）隔离；点击卡片直达 RepairTicket 列表
        return sum(1 for t in rx.query(RepairTicket) if t.status in ("open", "dispatched", "resolved"))


@onto.invariant(code="RESOLVED_NOTE_REQUIRED", description="已完工或已关单的工单必须有维修说明")
def check_resolved_note(tx: ReadContext) -> None:
    for t in tx.query(RepairTicket):
        if t.status in ("resolved", "closed") and not t.repair_note.strip():
            raise InvariantError(f"工单 {t.ticket_id} 缺少维修说明", code="RESOLVED_NOTE_REQUIRED")


@onto.role
class DispatcherRole(Role):
    """物业调度员：负责维护商铺档案、受理报修、派单跟踪与验收关单。"""

    allowed_actions = (
        RepairService.register_unit,
        ShopUnit.update_profile,
        ShopUnit.archive,
        RepairService.create_ticket,
        RepairTicket.dispatch,
        RepairTicket.mark_resolved,
        RepairTicket.close,
        RepairTicket.cancel,
    )

    @sop(trigger="收到新报修或商铺变更申请")
    def handle_daily_repairs(self) -> str:
        """先确认商铺在册并创建待处理工单，紧急故障优先派单，维修完成后核验说明再关单。"""
```

#### 1.3 引入与组合标准本体母体库（`openontology_stdlib` 22 个标准包 + `extends` 增量扩展）

无需从零重造通用企业实体、复式记账、自然人主权或税票红线：直接通过 `openontology_stdlib` 组合内置标准包，再用 `Ontology(..., extends=(...))` 在企业域内声明专属扩展（共享依赖如 `party_catalog` 自动拓扑去重，严禁修改标准库源码）。

- **内置 22 个纯 PIM 标准包**：
  - **L1 法域无关标准包（20 个）**：`party_catalog`（共享主数据根包）、`order_to_cash`（销售到回款 O2C）、`procure_to_pay`（采购到付款 P2P）、`inventory_ledger`（分仓实物库存台账）、`production_bom`（生产制造 BOM）、`general_ledger`（总账与复式记账 R2R）、`org_authority`（组织人事与授权治理 H2R）、`crm_pipeline`（客户商机与售后工单）、`service_dispatch`（服务派单与现场运维）、`workforce_payroll`（用工与薪酬）、`natural_person`（主权自然人：个人复式资产负债表、跨世界上岗、`@objective` 意志律与个人私聊柜台）、`capital_equity`（资本股权与分红）、`capital_formation`（资本形成与固定资产投资）、`clearing_bank`（双录清算与担保托管）、`credit_banking`（信贷与存贷银行）、`equity_exchange`（股权撮合交易所）、`household_economy`（居民消费部门）、`public_treasury`（公共财政与税收）、`public_goods_fiscal`（公共品供给与转移支付）、`regulatory_audit`（合规稽核与信用核验）；
  - **L2 法域覆层包（2 个）**：`cn_vat_invoicing`（中国增值税发票与价税分离）、`cn_e_archive`（中国电子会计档案 10 年法定保管红线）。

```python
from __future__ import annotations
from decimal import Decimal
from openontology import Entity, InvariantError, Ontology, ReadContext, field
from openontology_stdlib import compose_ontology, default_stdlib_registry
from openontology_stdlib.l1.procure_to_pay import P2PPurchaseOrder

# 1. 盘点全部 22 个内置标准包
available_packs = [p.pack_id for p in default_stdlib_registry().list_packs()]

# 2. 按需菱形无冲突组合多个标准包（自动解析并去重共享依赖 party_catalog）
base = compose_ontology(
    "enterprise_erp_base",
    ["procure_to_pay", "inventory_ledger", "general_ledger", "cn_vat_invoicing"],
    description="企业标准进销存与总账税票底座",
)

# 3. 继承标准底座，仅声明本企业专属的扩展实体、字段或特批红线
onto = Ontology("acme_coldchain_erp", description="星光冷链企业级进销存", extends=(base,))

@onto.entity(kind="master", archetype="spec")
class ColdChainSkuProfile(Entity):
    """企业专属冷链属性伴生档案（1:1 挂载于标准商品主数据）。"""
    sku_code: str = field(primary_key=True, description="商品编码")
    temp_zone: str = field(choices=("ambient", "chilled", "frozen"), description="温区要求")
    shelf_life_days: int = field(default=180, description="保质期天数")

@onto.invariant(code="VP_APPROVAL_OVER_50K", description="单笔采购超过 5 万元须在备注写明副总特批号")
def check_vp_threshold(tx: ReadContext) -> None:
    for po in tx.query(P2PPurchaseOrder):
        if po.status == "approved" and po.total_amount > Decimal("50000") and "副总特批" not in po.remark:
            raise InvariantError(f"采购单 {po.po_id} 超过 5 万元须附副总特批号", code="VP_APPROVAL_OVER_50K")
```

> **两层正交构造型（RFC-0004 §5.1.1）**：`kind` 保持极简三类（`master` / `document` / `ledger`）驱动情景工作台与 Mermaid；主数据实体可按需追加 `archetype="party" | "spec" | "asset" | "policy"`，具体实体或库存批次台账可通过 `satisfies=CatalogItem` 显式声明对抽象理念的满足关系，并经 `check_pim_gates` 的 `Gate_Stereotype_Satisfies_Target` 自动验真。

#### 1.4 Builder 验真工具链（`openontology_builder` MCP，一律传绝对路径）
1. `check_pim_gates(module_path)`：覆盖 Gate 1–7（已收编内核保留角色 `"system"` / `"ClockDaemon"`）、FSM 活性与边可达性、`Gate3_PIM_Sync_Pollution_Advisory`、`Gate_Ledger_Invariant_Advisory`、`Gate_Mermaid_Topology`（禁止活跃岗位在业务图中出度为 0）、`Gate_Public_Ref_Reachability_Advisory`（公开岗必填 `Ref[T]` 须配公开只读目录查询）。
2. `inspect_ontology(module_path)`：导出 `overview_brief`、OpenAPI 3.1、A2A Cards 与确定性 Mermaid（单/多模块自动分级投影）。
3. `simulate_scenario(module_path, steps=[...], advance_clock_seconds=...)` + `run_domain_tests(test_path)` + `run_brain_simulation(module_path, scenarios=[...])`。

---

### 教程 2 · 持久化运行态装配、情景工作台与实名人员目录（`ActorDirectory` & RLS）

```python
from __future__ import annotations
from pathlib import Path
from openontology.runtime import OntologyRuntime
import domain.repair_domain as dom


def build_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    relay_db_path: str | Path | None = None,
    instance_id: str = "",
    display_name: str = "",
    world_uri: str = "",
) -> OntologyRuntime:
    # 无参调用必须保持 sqlite:///:memory:（供离线测试与 FDE 证伪零污染复用）
    rt = OntologyRuntime(
        dom.onto,
        db_url=db_url or "sqlite:///:memory:",
        world_uri=world_uri or (f"world://park_repair/{instance_id}" if instance_id else ""),
    )
    rt.bind_human_role(dom.DispatcherRole)
    return rt
```

- **实名人员注册（运行态 IAM，无需修改 `domain/`）**：
  ```python
  rt.actors.register(display_name="刘德华", target_name="DispatcherRole", actor_type="human", rls_tags={"building": "A座"})
  rt.actors.register(display_name="刘亦菲", target_name="DispatcherRole", actor_type="human", rls_tags={"building": "B座"})
  ```
- **零信任 RLS 红线**：内核物理禁止非 `admin` 岗位、`RuntimeGateway` 或 `ActorDirectory` 使用通配符 `rls_tags={"building": "*"}`（`WILDCARD_RLS_FORBIDDEN`）；仅经显式声明 `rls_unscoped = True` 的内部统筹角色可跨租户汇总。
- **情景工作台自动派生（`openontology/mcp/_workbench_dashboard.py`）**：
  - 依据 `Entity.kind` 派生左侧导航分组、空世界「首次启用引导卡」（仅当所有可见实体记录数均为 0 时展示）、显式 `@op(readonly=True, kpi=True)` KPI 带（无显式 KPI 时平滑回退 `_extract_ledger_kpis`）、中央活态 `document` 队列 + Action-in-Row（仅破坏性/负向终态动作渲染 `danger`，正常 `requires_confirm=True` 跨界写保持 `primary`）、实体列表页 `[+ 新增]` 按钮，以及折叠 `? 岗位指引` 抽屉。
- **双模身份切换器**：`OO_M0_SWITCHER_MODE` 支持 `directory`（演示分组名录、跨世界关联主体发现、槽位绑定面板，>5 人折叠，惰性激活，LRU 回收 `OO_M0_MAX_WORKERS`）与 `production`（生产单员工硬锁，完全隐藏虚拟社会与跨人目录，拒绝一切 `society_*` 越权调用 `SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION`）。

---

### 教程 3 · 对外双面交互：`public Service`（自助表单）× `public Role`（多轮对话柜台与私聊 · RFC-0012）

OpenOntology v4 严格区分对外交互的两种范式：
- **符号主义对外接口（`public Service` / `ServiceInterface`）**：确定性查询与表单提交（`surface="public"`），编译期 Gate 6 严禁入参/出参泄露内部 `Entity` 或 `Ref[T]`；若公开岗位动作依赖必填 `Ref[T]`，须配套只读目录查询以避免 `Gate_Public_Ref_Reachability_Advisory`。
- **联结主义对外窗口（`@onto.role(public=True)` / `Provides: AgentInterface`）**：面向访客、客户或朋友的多轮自然语言对话柜台（企业柜台与自然人私聊同构），由 `CounterChatManager`（`openontology/runtime/counter_chat.py`）持久化在**目标世界自身的 SQLite 表**（`ontology_counter_threads` / `ontology_counter_turns` / `ontology_counter_settings`），支持 **AI 自动值守 ⇄ 人类员工接管**无缝热切换。

```python
from openontology import ServiceInterface, Value

class PublicShopItem(Value):
    unit_code: str = field(description="商铺编号")
    building: str = field(description="楼栋")
    tenant_name: str = field(description="商铺名称")

class PublicTicketStatus(Value):
    ticket_id: str = field(description="工单编号")
    status: str = field(description="当前进度")
    description: str = field(description="故障描述")

class PublicParkPortalApi(ServiceInterface):
    """园区公开查询契约（符号主义自助服务）。"""
    @op(readonly=True, description="查询当前可报修的在册商铺列表")
    def list_active_shops(self, building: str = "") -> list[PublicShopItem]: ...

    @op(readonly=True, description="按工单编号查询报修处理进度")
    def check_ticket_status(self, ticket_id: str) -> PublicTicketStatus: ...

@onto.service
class PublicParkPortalService(Service, PublicParkPortalApi):
    @op(readonly=True, description="查询当前可报修的在册商铺列表")
    def list_active_shops(self, tx: ReadContext, building: str = "") -> list[PublicShopItem]:
        rows = tx.query(ShopUnit, status="active")
        if building.strip():
            rows = [r for r in rows if r.building == building.strip()]
        return [PublicShopItem(unit_code=r.unit_code, building=r.building, tenant_name=r.tenant_name) for r in rows]

    @op(readonly=True, description="按工单编号查询报修处理进度")
    def check_ticket_status(self, tx: ReadContext, ticket_id: str) -> PublicTicketStatus:
        t = tx.require(RepairTicket, ticket_id)
        return PublicTicketStatus(ticket_id=t.ticket_id, status=t.status, description=t.description)

# 公开对话柜台：显式声明允许接管的内部岗位 staff_roles 与最小只读工具集 allowed_readonly_services
@onto.role(public=True)
class ReceptionDeskRole(Role):
    """外部接待岗：面向租户与访客的对外公开接待窗口，支持自然语言咨询与代提新报修，严禁派单或关单。"""
    staff_roles = ("DispatcherRole",)
    allowed_actions = (RepairService.create_ticket,)
    allowed_readonly_services = ("PublicParkPortalService.list_active_shops", "PublicParkPortalService.check_ticket_status")

    @sop(trigger="收到租户或访客的新报修诉求")
    def receive_request(self) -> str:
        """先通过公开商铺目录核对商铺编号，再登记待处理报修单并告知单号。"""
```

- **Runtime 装配与柜台模式设置**：
  ```python
  from openontology.runtime import RuntimeGateway, get_counter_chat, set_counter_default_mode

  rt.bind_human_role(dom.ReceptionDeskRole)
  set_counter_default_mode(rt, dom.ReceptionDeskRole, "ai")  # 默认 AI 接待，员工可随时在 UI 切回 "human"
  rt.attach_gateway(
      RuntimeGateway(
          rt,
          resolve_actor=lambda ctx: Actor(
              actor_id=f"guest:{ctx.get('visitor_id', 'anon')}",
              role="ReceptionDeskRole",
              rls_tags={"building": ctx["building"]} if ctx.get("building") else {},
              unmasked=False,
          ),
          sync_agent_timeout_seconds=15.0,
      )
  )
  ```
- **安全边界（不可松动）**：
  - `surface="public"` 物理拒绝 `query_objects`（`PUBLIC_SURFACE_QUERY_FORBIDDEN`）、`work_items`（`PUBLIC_SURFACE_WORKITEM_FORBIDDEN`）、私有动作（`PUBLIC_BOUNDARY_REQUIRED`）、一切 `@webhook`（`WEBHOOK_PUBLIC_SURFACE_FORBIDDEN`）、内部员工接管/回复（`COUNTER_STAFF_FORBIDDEN`）以及携带 `public` `session_id` 调用社会管理原语（`SURFACE_PRIVILEGE_FORBIDDEN`）；且不渲染内部切换器与 `🌐 虚拟社会` 按钮（防止独立对外门户逃逸）。
  - 同一自然人在银行柜台（银行上下文，受雇主 CRL 实时门控）与其个人私聊窗口（`PersonalReceptionRole`，自然人上下文，工具硬锁为无参公开名片，零资产泄露）彻底双上下文隔离。

---

### 教程 4 · 外部系统 Service、Webhook、PSM 透明同步与波普尔差分证伪

#### 4.1 轨道 A：老 ERP/CRM 透明镜像同步（`SyncRule` + 零孪生 `BidirectionalSyncAdapter`）
- **状态变迁声明式同步**（同事务 DB `SAVEPOINT` 写入 `ontology_outbox(origin="psm_sync")`，对日常 M0 业务卡片与 `dry_run` **100% 透明**）：
  ```python
  from openontology.runtime import BidirectionalSyncAdapter, SQLiteAdapterStateStore, ServiceAdapter, SyncRule

  rt.bind_sync_channel(
      "legacy_property_erp",
      ServiceAdapter(
          {"push_closed_ticket": lambda ticket_id, repair_note: legacy_erp.archive(ticket_id, repair_note)},
          retryable_exceptions=(ConnectionError, TimeoutError),
      ),
  )
  rt.bind_sync_rule(
      SyncRule(
          rule_id="sync_closed_ticket_to_legacy_erp",
          entity=dom.RepairTicket,
          on_transition=(("resolved",), ("closed",)),
          target="legacy_property_erp",
          operation="push_closed_ticket",
          build_payload=lambda ctx: {
              "ticket_id": ctx.entity_id,
              "repair_note": ctx.read_tx.require(dom.RepairTicket, ctx.entity_id).repair_note,
          },
          extract_external_id=lambda res: str(res.get("erp_no") or ""),
          dead_letter_role="DispatcherRole",
      )
  )
  ```
- **反审核/逆向冲销同步**：同一单据允许声明逆向 `SyncRule`（`on_transition=(("approved",), ("draft",))`, `on_acknowledged="mark_not_synced"`），在 `build_payload(ctx)` 内通过 `ctx.external_id` 读取已绑定外部单号执行冲销。
- **零孪生主数据双向同步**（直接复用纯业务 `create_action` / `update_action`，内置 `Crosswalk` + `LastSyncedShadow` 回声抑制 + DLQ 脱敏）：
  ```python
  sync_adapter = BidirectionalSyncAdapter(
      service_name="legacy_erp_shops",
      id_prefix="SHOP-",
      ext_to_onto_transform=lambda raw: {"building": str(raw["bldg"]), "tenant_name": str(raw["shop_name"]), "contact_phone": str(raw.get("phone", ""))},
      onto_to_ext_transform=lambda patch: {"shop_name": patch["tenant_name"]} if "tenant_name" in patch else {},
      read_external=lambda ext_id: erp_db.get(ext_id),
      write_external=lambda ext_id, patch: erp_db[ext_id].update(patch),
      create_action="RepairService.register_unit",
      update_action="ShopUnit.update_profile",
      pk_param_name="unit_code",
      actor=Actor(actor_id="adapter:erp_sync", role="admin", unmasked=True),
      state_store=SQLiteAdapterStateStore(Path(adapter_state_dir) / "adapters.sqlite3") if adapter_state_dir else None,
      sensitive_external_fields=("PHONE",),
  )
  rt.bind_sync_channel("legacy_erp_shops", sync_adapter)
  report = sync_adapter.sync_from_external(rt, external_rows, external_id_field="ext_id")
  ```

#### 4.2 轨道 B：真实商业外部承诺（`ServiceInterface` + `ServiceOutbox`）与 `@webhook`
- PIM 中 `onto.use(VendorBillingApi)` + `@action` 内 `tx.emit_service_call(VendorBillingApi, "pay_vendor", params={...}, idempotency_key=..., dead_letter_role="DispatcherRole")`（`origin="domain_commitment"`，在 M0 `dry_run` 预演卡清晰展示供双哈希确认；按钮样式保持温和 `primary`，不再误染红）。
- 外部回调：在独立公开 `ServiceInterface` / `Service` 声明 `@webhook(idempotency_field="event_id")`（严禁暴露在 `surface="public"`）；HTTP 联调走 `create_http_gateway_server(rt, host="127.0.0.1", port=0, resolve_actor=..., require_auth_header=False)`；死信恢复调 `rt.requeue_outbox(call_id, dispatch=True)`。

#### 4.3 FDE 7 项验真闭环与波普尔差分证伪探针（`openontology_fde` MCP）
1. `list_unbound_targets(runtime_module)` → `verify_wiring` → `verify_sync_adapter` → `verify_push_flow` → `inspect_ledger` → `inspect_sync_links`（现网 `db_path` 一律只读克隆打开，零改写原库 SHA-256）。
2. **`verify_differential_falsification(runtime_module, steps=..., db_path=..., require_probe=True)`**：
   - 凡对接真实外部系统，必须在 `runtime/<biz>_runtime.py` 导出 **`build_reconciliation_probe(rt)`**，返回 `SQLiteFootprintProbe(...)` 或 `CallableSnapshotProbe(...)`；
   - `snapshot_m0_fn` 返回键仅允许**实体类名**或精确保留键 **`"__aggregates__"`**；
   - 自动串联有界 BFS 边覆盖探索 + 越权红队 + `ΔS_ext` 外部物理落盘差分 + `ontology_outbox` / `ontology_sync_links` 零静默失败门禁，返回 `CORROBORATED` / `FALSIFIED` 与 `analyze_ledger_coverage` 覆盖率 X 光。

---

### 教程 5 · 外周人工终端与结构化回执收件箱（`AgentInterface` & `WorkItem`）

```python
from openontology import AgentInterface, AttachmentRef, Value, WorkItem, skill
from openontology.runtime import AgentAdapter

class RepairReceiptForm(Value):
    repair_note: str = field(description="现场维修说明")
    parts_used: str = field(default="", description="更换配件明细")
    photo: AttachmentRef | None = field(default=None, description="现场完工照片")

@onto.agent_interface
class FieldTechnicianOrgan(AgentInterface):
    """外勤维修工终端：接收派单并回传现场结果。"""
    trust = "organ"
    protocol = "a2a/mobile-terminal"
    @skill
    def receive_dispatch(self) -> str: ...

@onto.entity
class DispatchWorkOrder(WorkItem):
    """外勤派单任务（支持结构化回执模型与共享池抢单锁）。"""
    __result_model__ = RepairReceiptForm
    ticket_id: Ref[RepairTicket] = field(index=True, description="关联报修单")

# 运行态绑定外勤人类收件箱：rt.bind(FieldTechnicianOrgan, AgentAdapter(handler=None))
```

- **内置 `WorkItem` 基类字段**：`item_id`（主键，经 `tx.generate_id(DispatchWorkOrder)` 传实体类生成）、`from_role`、`reply_role`、`to_target`、`operation`、`summary`、`payload`、`result_payload`、`resolution`、`status`（`OPEN`/`IN_PROGRESS`/`COMPLETED`/`REJECTED`/`CANCELLED`，界面全底座统一译作「待处理 / 处理中 / 已完成 / 已退回 / 已取消」）、`claimed_by` 与 `assignee_actor_id`。
- **防僵尸单设计守则**：若外勤端允许在未认领开工时直接拒单退回，回执中继动作必须同时处理 `dispatched` 与 `in_progress` 两种前置状态，统一回退主单并清空原指派人。
- **Mailbox 安全封口**：`surface="mailbox"` 严格对本体无知（禁止 `query_objects`/`invoke_action`/`society_*`/`counter_*`，拒绝暴露内部切换器与 `🌐 虚拟社会`）；本地 `--society-only` 演示外壳在业务卡片外部 `.topbar` 提供 `🌐 虚拟社会总控台` 按钮调用无 `session_id` 的 `society_overview`（严守受限 `mailbox` 会话本身封口且防止演示死胡同）。

---

### 教程 6 · AI 数字员工上岗（`bind_role`）、`@objective` 意志律与人机接管

```python
# 1. 生产环境（自动读取 DEEPSEEK_API_KEY + 官方 openai-agents SDK，物理零文件/Shell工具）
rt.bind_role(dom.DispatcherRole, rls_tags={"building": "A座"}, max_turns=8)

# 2. 离线单元测试注入确定性桩 LLM
from openontology.runtime import LLMResponse, ToolCall
class StubLLM:
    def complete(self, *, system_prompt, messages, tools) -> LLMResponse:
        return LLMResponse(text="自动派单", tool_calls=(ToolCall(name="RepairTicket.dispatch", arguments={"ticket_id": "RT-1", "technician_name": "张三"}),))
rt.bind_role(dom.DispatcherRole, llm=StubLLM(), rls_tags={"building": "A座"}, max_turns=4)

# 3. 登记数字员工名录（Antigravity 与 DSH 双端切换器自动显示 🤖 与「数字员工」标识）
rt.actors.register(display_name="小星·AI调度员", target_name="DispatcherRole", actor_type="agent", rls_tags={"building": "A座"})

# 4. 随时零改动平滑切回人工接管
rt.bind_human_role(dom.DispatcherRole)
```

- **`@objective` 意志律目标函数**：除 `@sop` 规程外，可在 `Role`（如 `openontology_stdlib.l1.natural_person`）声明 `@objective` 表达多目标偏好与底线权重，驱动带欲望的自主权衡（详见 `openontology/objectives.py`）。
- 数字员工所有写操作均经 Actor 绑定 OSDK，受同一套 `allowed_actions`、`rls_tags`、`masked=True`、`@invariant` 与实时 CRL 约束，100% 记入不可篡改 `rt.ledger()`。

---

### 教程 7 · 增量演进、隔离沙盘、`reset_sandbox`、虚拟时钟与热重载

- **定时任务**：`@onto.action(roles=("ClockDaemon",), schedule_every=timedelta(hours=2))`，领域内一律用 `tx.now`（UTC-aware）。
- **隔离沙盘与一键重置**：
  - `open_session(..., mode="sandbox")` 经 SQLite 在线备份克隆现网快照并激活 `rt.enable_sandbox_isolation(allow_readonly=True)`（外周写与 `SyncRule` 全量熔断，回执状态统一标为 `SANDBOX_INTERCEPTED` 琥珀徽章，经 `world_ops(op="sandbox_intercepts")` 审计）；
  - 多岗位共享同一沙盘传 `sandbox_peer_session_id=<已有沙盘 session_id>`；跨世界联邦沙盘传 `federated_sandbox=True`（经 `SQLiteFederationRelay.clone_to` + `quiesce_lock` 一致性克隆参与方库与中继）；
  - 沙盘一键还原：`world_ops(session_id=..., op="reset_sandbox")`（仅沙盘允许，正式库以 `RESET_SANDBOX_FORBIDDEN_IN_LIVE` 硬拒），同步终止同沙盘目录的全部兄弟 Worker 并重新拉取当前正式库最新快照；
  - 推进时间：`world_ops(session_id=..., op="advance_clock", advance_seconds=...)`。
- **热重载、在线热备与自动平滑迁移（SQLite WAL + PostgreSQL 多节点）**：
  - 生产环境开启 `OO_AUTO_MIGRATE=1` 与 `OO_AUTO_BACKUP=1`（`prod_web_host` 默认开启）：启动前自动执行 `backup_sqlite_db`（或 PostgreSQL `backup_postgres_db`）在线一致热备，随后 `init_runtime_schema` 经 `plan_schema_migration` + `apply_safe_schema_migration` 自动安全增量建表/加列并记录 `ontology_schema_migrations`（严禁手工零散敲 `ALTER TABLE`；破坏性删列/改类型继续硬拦 `SCHEMA_DRIFT_DETECTED`）；
  - **生产多用户并发 Web 宿主（`openontology.mcp.prod_web_host`）与企业三件套**：
    ```bash
    # 单机 SQLite WAL 或多节点 PostgreSQL 水平扩展部署（内置 UserAuthStore、CSRF、防暴力破解、后台 Outbox 清扫与按访客 Cookie 隔离的 /public 服务台）
    /Users/guci/miniforge3/bin/python3.13 -m openontology.mcp.prod_web_host \
      --runtime <slug>/runtime/<app>_runtime.py \
      --db-url postgresql+psycopg://user:pass@pg:5432/app_db \
      --auth-db-url postgresql+psycopg://user:pass@pg:5432/app_db \
      --attachments-dir /mnt/shared/.attachments \
      --node-id web-01 --host 127.0.0.1 --port 8080 --trust-proxy
    ```
  - **企业三件套内核 API**（100% OSDK RBAC/RLS/脱敏受控，前端由 `enterprise_tools.js` 自动挂载）：
    - 表格导入/导出（`openontology/runtime/tabular.py`）：`build_import_template_csv`（RBAC 鉴权 + 纯中文表头）、`export_entity_tabular`（CSV/XLSX 脱敏 + 防公式注入）、`run_batch_import(dry_run=True|False, atomic=True)`（单 DB 事务全量原子提交/回滚 + 还原防公式前缀 + 跳过 `AttachmentRef` 列）；
    - 内容寻址附件（`openontology/runtime/attachments.py`）：`AttachmentRef` + `AttachmentStore`（`OO_ATTACHMENTS_DIR`，SHA-256 去重、魔数校验与跨租户 RLS 403 拦截）；
    - A4 单据打印（`openontology/runtime/print_doc.py`）：`render_entity_print_html`（纯中文标签、关联明细与隐私字段脱敏）。
  - 调 `world_ops(op="reload")` 热刷新管理员会话（`public`/`mailbox` 严禁调用）。

---

### 教程 8 · 上线前自动化客户验收闭环（M1 × M2 双会话分工 + 正交矩阵 + 硬预言机）

为杜绝“生成者自评”与“M2 重复扮演黑盒客户浪费算力”，现行验收体系分为**平台底座下限防线（M2）**与**独立业务验收闭环（`oo-team`）**两层自治协同（详见 [docs/qa/m2_oo_team_dual_session_playbook.md](qa/m2_oo_team_dual_session_playbook.md) 与 [docs/qa/m2_orthogonal_acceptance_matrix.md](qa/m2_orthogonal_acceptance_matrix.md)）：

1. **M2 平台底座确定性防线（每次改平台内核或双端 UI 必全绿）**：
   - 六大架构边界门禁：`pytest tests/test_architecture_boundaries.py`（Gate 1–6，含 Gate 5 单文件防膨胀红线）；
   - 正交 6 场景批量健康与沙盘指纹理赔：`pytest tests/test_m2_orthogonal_scenarios.py`；
   - **18–24 秒零 LLM 真实 Chromium 多场景 UI 硬预言机**：`python3.13 scripts/verify_m2_ui_oracles.py`（自动实测 1440px 行尾操作列 0px 裁切、1440px 嵌套 440px DSH `@container` 折叠、360px DSH 暗黑/浅色 WCAG 对比度 `>= 4.5:1` 与字号 `>= 11px`、0 控制台错误）；
   - 视觉几何硬检：用本地 `mmdc` / Chromium 渲染 Mermaid 蓝图，经 DOM `getBoundingClientRect()` 量化验证零文字溢出与节点碰撞。
2. **M1 业务上线与多场景黑盒客户验收闭环（由 `oo-team` 独立执行）**：
   - **下限轴**：`check_pim_gates(..., check_subprocess_isolation=True)` + `run_brain_simulation` + `verify_differential_falsification(..., require_probe=True)`（`CORROBORATED` + `ΔS_ext` 对账 + `analyze_ledger_coverage` 覆盖率 X 光）；
   - **上限轴（零剧透无头 Playwright 多视角并发黑盒验收 · 重大里程碑支持 `5-way-swarm` 档）**：生产业务验收优先拉起 `openontology.mcp.prod_web_host`（含 `/login` 多账号认证与按访客 Cookie 隔离 `/public`），本地多世界/沙盘演示可拉起 `workbench_harness` 及 DSH Web 端（`dsh web --no-open --host 127.0.0.1 --port <p2>`）；常规迭代跑双界面并发黑盒试客，大版本上线或核心升级启用 **`5-way-swarm` 五路物理隔离沙盘并发验收**（`biz` 双边 SQL 核账 / `ux` 三视口多模态看图 / `authz` 权限合规 / `chaos` 并发锁与重启演练 / `arch` 只读白盒与双端产物同步审计），经**本机无头 Playwright Chromium + 多模态看图**零人类弹窗介入完成实测；
   - **独立只读 Meta-Auditor 终审签字（`SIGN_OFF` / `VETO_BACKFILL`）与双层棘轮**：确认 `P0 = 0, P1 = 0` 方可 `SIGN_OFF`；若归因属 M2 共性底座问题，由 `oo-team` 通过 `send_message` 自动派单给独立 M2 会话，M2 修完双端重打包并过 Gate 1–6 + Chromium 硬预言机后自动回执 `oo-team` 重启复测，全程零人工中转。

---

### 教程 9 · 多世界模型联邦、语义坍缩、主数据对齐与中国最小社会包

完整集成原理见 [docs/integration_principles.md](principles/integration_principles.md)。跨自治世界模型互联严格遵守**零共享库、零内部 UUID 泄露、零跨组织 2PC**与「联结侧召回协商 → 符号侧坍缩落账」公理：

#### 9.1 统一协议族（L0 物理守恒 × 通用协作）
- **REA 经济价值交换标准协议族（`family="rea_exchange"`）**：`PROTO_EXCHANGE_V1`、`PROTO_CUSTODY_V1`、`PROTO_CLEARING_V1`、`PROTO_LABOR_V1`、`PROTO_FISCAL_V1`，统一受 `check_federation_physics(...)` 校验；
- **非价值交换通用协作协议族（`family="general"`）**：`PROTO_ATTESTATION_V1`（主体资质与信用核验）与 `PROTO_ENTITY_ALIGNMENT_V1`（惰性 4 原语双边主数据对齐子协议）。

#### 9.2 强类型 REA/A2A 协商与语义坍缩闸门（`collapse_rea_proposal`）
```python
from decimal import Decimal
from openontology.federation import REACommitmentProposal, REAResourceTerm, collapse_rea_proposal
from openontology.runtime import CounterpartyAdapter, CounterpartyResponse

proposal = REACommitmentProposal(
    proposal_ref="PROP-2026-001",
    proposer_org="buyer_cn",
    counterparty_org="seller_cn",
    give=REAResourceTerm(resource_kind="money", asset_ref="cny:settlement", quantity=Decimal("11300.00"), unit="CNY"),
    take=REAResourceTerm(resource_kind="goods", asset_ref="gtin:6901111222233", quantity=Decimal("100"), unit="BOX"),
    natural_language_summary="按含税 11300 元采购 100 盒国标件",
)
res = collapse_rea_proposal(proposal)
assert res.collapsed is True

cp_adapter = CounterpartyAdapter(
    negotiator=lambda env: CounterpartyResponse(accepted=True, message="确认签认", counter_terms={}),
    require_semantic_collapse=True,
)
cp_adapter.invoke_rea_negotiation("negotiate_terms", proposal)
```

#### 9.3 惰性 4 原语双边主数据对齐子协议（`EntityAlignmentResponder`）
```python
from openontology.federation import EntityAlignmentResponder, LocalMasterRecord, run_bilateral_alignment
from openontology.runtime import SQLiteAdapterStateStore

seller_agent = EntityAlignmentResponder(
    org_id="seller_store",
    records=[
        LocalMasterRecord(
            local_pk="SKU-XM15PRO-BLK",
            entity_kind="product",
            display_name="小米 15 Pro 智能手机",
            public_attributes={"model": "15 Pro", "storage": "16+512G", "color": "黑色", "internal_cost": "4100"},
            discriminating_keys=("model", "storage", "color"),
            unit="台",
            masked_keys=("internal_cost",),
        ),
    ],
    state_store=SQLiteAdapterStateStore("data/seller_adapters.sqlite3"),
)
align_res = run_bilateral_alignment(
    initiator=buyer_agent,
    responder=seller_agent,
    initiator_local_pk="BUY-ITEM-01",
    entity_kind="product",
    natural_description="小米 15 Pro 黑色 16+512G",
    attributes={"model": "15 Pro", "storage": "16+512G", "color": "黑色"},
    unit="台",
)
assert align_res.status == "CONFIRMED" and align_res.responder_local_pk == "SKU-XM15PRO-BLK"
```

#### 9.4 官方 L2 中国最小虚拟社会默认包（`openontology_stdlib.cn_minimal_society`）
严格位于 `openontology_stdlib/`（M2 内核 100% 法域无关），一键拉起 `cn_aic_registry`（18 位 USCC 校验）、`cn_clearing_bank`（CNY 担保清算与防越权扣划）与 `cn_tax_bureau`（法定增值税率 + 10 年电子归档）：
```python
from decimal import Decimal
from openontology_stdlib.cn_minimal_society import (
    CNRegisteredEnterprise, build_cn_minimal_society, compute_uscc_check_digit,
)

uscc_a = "91310115MA1K40011" + compute_uscc_check_digit("91310115MA1K40011")
society = build_cn_minimal_society(
    initial_enterprises=(
        CNRegisteredEnterprise(org_id="buyer_cn", uscc=uscc_a, entity_name="星链上海生物科技有限公司", initial_cny_balance=Decimal("100000.00")),
    )
)
assert society.verify_physics().ok is True
society.close()
```

---

### 教程 10 · 虚拟社会宿主、分形 `WorldInstance`、跨世界清算与零知识自然语言洽谈桥

OpenOntology v4 现已具备完整的**多世界虚拟社会运行态宿主**（RFC-0010 + RFC-0012），支持自然人、多家企业与公共机构在同一虚拟社会中共存、跨界绑定、双向清算与零知识自然语言谈判：

#### 10.1 虚拟社会宿主与 `OntologyRegistry`（`openontology/runtime/society.py`）
- 启动纯虚拟社会工作台：
  ```bash
  /Users/guci/miniforge3/bin/python3.13 -m openontology.mcp.workbench_harness \
    --society-only --society-dir /abs/path/to/society_dir --port 18770
  ```
- 核心 M0 MCP 控制面原语（`world_ops`，仅在 `directory` 模式开放；`production` 模式严格拦截 `SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION`）：
  - `list_ontology_registry`：自动发现 `openontology_stdlib` 与工作区全部可用本体蓝图（优先识别顶层复合本体，不暴露宿主机绝对路径）；
  - `instantiate_world(ontology_ids=[...], instance_id=..., display_name=..., category=...)`：支持勾选 1～N 个本体在线组合冲突校验并创建独立 `worlds/<instance_id>/brain.sqlite3`；
  - `open_society_world(instance_id=... | world_uri=..., role=..., actor_id=..., surface=...)`：一键打开企业工作台、公开服务台或池化自然人个人视角（`world://std_natural_person/<person_id>`）；
  - `delete_society_world(instance_id=..., reason=...)`：先关闭挂在该世界的全部活跃 Worker 与柜台子进程 → 对目标世界及其全部池化逻辑主体执行**零窗口 CRL 吊销**（存续端旧联邦句柄下一毫秒即被 `BINDING_REVOKED` 硬拦）→ 清理 `relay_worlds` 与 `society.json` → 经路径穿越守卫（`SOCIETY_PATH_TRAVERSAL_BLOCKED`）安全删除磁盘目录，支持原地同名重建；
  - `society_overview`：严格零私有 DB 窥探，仅从 `society.json` + `SQLiteFederationRelay` 返回：
    - `individual_hosts` / `individuals` / `enterprises` / `institutions` / `bindings` / `revocations` / `counts`；
    - **`macro_kpis`**（4 张通用社会宏观指标卡：社会主体总数、活跃跨世界绑定、跨世界已清算总额、在途清算金额）；
    - **`clearing_summary` & `clearing_flows`**（仅提取通用清算信封中的正数标量 `"amount"` 与可选 `"flow_direction"`：`"push"`/`"outbound"` 表示 `from → to`，`"pull"`/`"inbound"` 表示资金净流向 `to → from` 互换 `payer_*`/`payee_*`，彻底剥离其余敏感 `payload_json` 字段）；
    - **`negotiation_threads`**（来自 `relay_counter_threads` 的脱敏跨主体洽谈摘要，已剥离 Markdown 符号并截断 ≤ 120 字，含显式 `thread_id` 与终态 `AGREED`/`REJECTED`/`WAITING_STAFF`/`OPEN`）。

#### 10.2 共享联邦中继、权威 CRL 与 3-Way 清算（`openontology/runtime/relay.py`）
- **权威 CRL（零窗口撤权）**：`relay.revoke_in_crl(revoker_world_uri=..., host_world_uri=..., bound_world_uri=..., ...)` 仅允许 `host_world_uri` 或 `bound_world_uri` 写入（第三方伪造抛 `REVOCATION_UNAUTHORIZED`）；宿主每次 OSDK 读写与柜台调用均微秒级同步验 CRL，零异步撤权窗口。
- **3-Way 幂等服务槽位清算**：`send_service_message` / `deliver_message` / `mark_compensated` 严格区分 `delivered`（已清算）、`definite_reject`（唯一允许冲正退款态）与 `unknown_outcome`（超时/断链严禁冲正，强抛 `COMPENSATION_FORBIDDEN_ON_UNKNOWN_OUTCOME`，必须用原 `idempotency_key` 重试）；资金清算信封约定通用字段 `{"amount": "68.00", "flow_direction": "push" | "pull"}`。

#### 10.3 通用主体间零知识自然语言洽谈桥（`openontology/runtime/inter_world_chat.py`）
用于两套**Schema 完全异构、彼此零知识**的世界模型之间开展「企业 A 内部岗位 Agent ↔ 企业 B 对外公开柜台」纯自然语言多轮协作：

```python
from openontology import Actor
from openontology.runtime import run_agent_to_counter_negotiation

res = run_agent_to_counter_negotiation(
    caller_runtime=buyer_rt,
    caller_actor=Actor(actor_id="human:buyer_01", role="BuyerRole"),
    target_runtime=seller_rt,
    target_public_role="SalesCounterRole",
    goal_prompt="在不超过本地预算上限的前提下，向对方询价并采购 10 套标准件，谈妥后在本地登记承诺单。",
    caller_display_name="甲科技集团",
    target_display_name="乙精密制造",
    max_turns=8,
    relay=society.relay,
    # 离线 CI/单测可注入确定性双端桩 LLM：caller_llm=stub_a, target_llm=stub_b
)
# res -> {thread_id, thread_status ("AGREED"|"REJECTED"|...), turns_executed, outcome,
#         summary, caller_receipts, counter_receipts, transcript, elapsed_ms}
```

- **双向零知识保证**：买方 Agent 仅持有自身授权 OSDK 工具（受控写、只读服务、受限本地可见实体查询）+ 唯一跨边界纯自然语言工具 `send_message_to_counter(message)` 与 `finish_negotiation(summary, outcome)`，绝不暴露卖方任何实体/动作/服务 Schema；卖方严格走 `CounterChatManager.send_caller_message`，绝不接触买方内部状态。
- **独立守恒与实时人工接管**：双方 `@invariant` / 预算 / 库存由各自内核硬拦截；全部聊天与成交回执持久化于卖方库，同时自动同步脱敏摘要到 `relay_counter_threads` 供虚拟社会总控台「💬 主体间洽谈实录」旁观、点击「查看/接管对话」精确回放，并支持在对话详情页顶部一键点击 `👤 切换人工接管` ↔ `🤖 切回 AI 值守`（走受控 `counter_set_mode`），已达成（`AGREED`）线程仍支持顺滑补发消息续聊。

---

## 三、开发与双端 UI 速查表

### 3.1 DSL 与 OSDK 常用原语速查

| 能力 | 精确写法 |
| :--- | :--- |
| 自动发号（支持 `{YYYY}`/`{MM}`） | `field(primary_key=True, auto_generate=True, id_prefix="PO-{YYYY}-")` + `tx.generate_id(Order)` |
| 精确金额 | `from decimal import Decimal` |
| 多行明细表单（实时汇总） | `class LineIn(Value): ...` + 服务入参 `Annotated[list[LineIn], field(description="明细行")]` |
| 条件筛选外键 / 安全选价 | `Ref.where(Supplier, status="active")` / `Ref.with_price(Product, "sale_price", status="active")` |
| 附件凭证（实体 & 回执） | `AttachmentRef` + `AttachmentStore`（`OO_ATTACHMENTS_DIR`） |
| 表格导出与单事务原子批导 | `export_entity_tabular` / `build_import_template_csv` / `run_batch_import(atomic=True)` |
| A4 单据打印 | `render_entity_print_html`（`world_ops(op="render_print_doc")`） |
| 多用户生产宿主与迁移备份 | `prod_web_host`（`UserAuthStore` + `/public`）+ `OO_AUTO_MIGRATE=1` + `backup_sqlite_db` / `backup_postgres_db` |
| 情景工作台派生只读 KPI | `@op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=Order, roles=(...), description="今日营收")` |
| 公开对话柜台角色 | `@onto.role(public=True)` + `staff_roles = (...)` + `allowed_readonly_services = ("Svc.op",)` |
| 意志律目标函数 | `@objective(goal="...", weight=...)`（`openontology.objectives`） |
| 注入当前调用者 | 动作/服务签名声明 `actor: Actor` |
| 多文件模块化 + 价值流切片 | `m = onto.module("sales", label="销售")` + `onto.flow("sales_flow", entities=(...), roles=(...))` |
| OSDK 单元测试调用 | `sdk = rt.osdk(Actor(...))` → `sdk.actions.invoke(...)` / `sdk.objects(Cls).get(pk)` / `sdk.services.invoke(SvcCls, "op", ...)` / `rt.clock.advance(...)` |

### 3.2 Antigravity 与 DSH 双端同源构建、架构门禁与 UI 硬预言机命令

凡改动 `plugins/antigravity-openontology/ui/src/` 或 `plugins/dsh-openontology-m0/`，必须同步重建双端产物并全绿通过门禁：

```bash
# 1. Antigravity MCP Apps 界面重打包与单测（唯一前端源头 ui/src/）
cd /Users/guci/work/openontology_v2/plugins/antigravity-openontology/ui && bun build.mjs && node --test test/render.test.mjs

# 2. DSH 右侧边栏直调插件重打包、单测并同步至本机 DSH Profile（防双端部署漂移！）
cd /Users/guci/work/openontology_v2/plugins/dsh-openontology-m0 && bun build.mjs && node --test test/render.test.mjs
cp -f /Users/guci/work/openontology_v2/plugins/dsh-openontology-m0/lib/client.js /Users/guci/.dsh/profiles/web/node_modules/dsh-openontology-m0/lib/client.js

# 3. 六大架构边界门禁（Gate 1–6，含 Gate 5 单文件防膨胀红线）与核心回归
/Users/guci/miniforge3/bin/python3.13 -m pytest -q \
  tests/test_architecture_boundaries.py \
  tests/test_situation_workbench.py \
  tests/test_virtual_society.py \
  tests/test_inter_world_negotiation.py \
  tests/test_m2_orthogonal_scenarios.py

# 4. 零 LLM 真实 Chromium 多场景 UI 硬预言机（1440px 0px 裁切 + 440px DSH 折叠 + 360px 暗黑 WCAG >= 4.5:1）
/Users/guci/miniforge3/bin/python3.13 scripts/verify_m2_ui_oracles.py
```

### 3.3 精确错误码与排错表

| 错误码 / 告警 | 根因 | 正确修法 |
| :--- | :--- | :--- |
| `Gate_Mermaid_Topology` | 某拥有活跃动作的 `Role` 在 `business_process` 中出度为 0 | 检查 `allowed_actions` 与动作 `roles` 声明匹配 |
| `Gate_Public_Ref_Reachability_Advisory` | 公开岗位动作含必填 `Ref[T]`，但无公开只读查询服务 | 按教程 3 补充只读 `ServiceInterface` 目录服务 |
| `Gate3_PIM_Sync_Pollution_Advisory` | PIM 混入了 `external_doc_no`/`sync_status`/`upsert_*_from_external` | 移交 `runtime/` 的 `SyncRule` 与零孪生 `BidirectionalSyncAdapter` |
| `Gate7_Action_Role_Advisory` | `@action(roles=...)` 写了内部 `Service` 类名或未声明角色 | `roles` 仅填已声明 `Role`、`"admin"`、`"system"`、`"ClockDaemon"` 或外部同步源 |
| `KPI_MUST_BE_READONLY` / `KPI_MUST_BE_ZERO_ARG` / `KPI_FORBIDDEN_ON_EXTERNAL_INTERFACE` | `@op(kpi=True)` 未声明 `readonly=True`、含必填参数或错写在外部 `ServiceInterface` 上 | 仅在内部 `Service` 声明无必填参数的 `@op(readonly=True, kpi=True)` |
| `WILDCARD_RLS_FORBIDDEN` | 对非 `admin` 岗位、`RuntimeGateway` 或 `ActorDirectory` 传入 `rls_tags={"*"}` | 零信任红线严禁通配符；跨区汇总须显式声明 `rls_unscoped=True` 或按租户切换 |
| `PUBLIC_BOUNDARY_REQUIRED` | 在 `surface="public"` 或 `RuntimeGateway` 调用了私有动作/角色 | 确认目标已声明 `public=True` 或经公开 `ServiceInterface` 暴露 |
| `WEBHOOK_PUBLIC_SURFACE_FORBIDDEN` | 试图在 `surface="public"` 公开服务台直接触发 `@webhook` 机器回调 | `@webhook` 仅允许经 `RuntimeGateway.deliver_webhook` / 验签 HTTP 通道推送 |
| `COUNTER_STAFF_FORBIDDEN` / `COUNTER_RLS_FORBIDDEN` | 外部访客或跨主体/未授权角色试图接管或回复对外对话柜台 | 仅允许 `staff_roles` / `admin` 且租户 RLS 匹配的内部员工，或非生产态虚拟社会总控台操作 |
| `SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION` / `SURFACE_PRIVILEGE_FORBIDDEN` | 生产锁定模式或受限 `public`/`mailbox` 会话试图调用虚拟社会管理原语 | 生产模式物理禁社会管理；受限终端如需返回总控台仅允许由 `--society-only` 外层外壳发无 `session_id` 调用 |
| `BINDING_REVOKED` / `REVOCATION_UNAUTHORIZED` | 跨世界绑定已被权威 CRL 吊销，或非绑定双方的第三方试图伪造撤权 | CRL 零窗口即时生效；仅 `host_world_uri` 或 `bound_world_uri` 有权写入 CRL |
| `COMPENSATION_FORBIDDEN_ON_UNKNOWN_OUTCOME` | 试图对 `unknown_outcome`（超时/断链）跨世界消息执行自动冲正退款 | 仅 `definite_reject` 允许冲正；`unknown_outcome` 必须以原 `idempotency_key` 幂等重试 |
| `RESET_SANDBOX_FORBIDDEN_IN_LIVE` | 试图在正式库会话调用 `world_ops(op="reset_sandbox")` | 仅 `mode="sandbox"` 会话允许一键重置沙盘 |
| `UNKNOWN_RLS_TAG_KEY` | `open_session` 传入了本体未声明的 `rls_tags` 字段名 | 优先传入在册 `actor_id` 自动绑定，或严格按蓝图声明的 `rls_tag` 字段名传参 |
| `MISSING_RECONCILIATION_PROBE` | `verify_differential_falsification(..., require_probe=True)` 未找到对账探针 | 在 `runtime/` 导出 `build_reconciliation_probe(rt)` |
| `SideChannelViolationError` | 在 `where()` / `order_by()` 中使用了 `masked=True` 字段 | 改用非脱敏主键或名称检索 |
