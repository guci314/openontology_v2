# OpenOntology v4 研发与 Agent 工程手册

> **面向读者**：领域建模 Agent（`oo-builder`）、前线部署 Agent（`oo-fde`）、人类研发工程师，以及黑盒建模/集成裁判（`eval-domain`、`eval-fde`）。  
> **文档边界**：
> - 给最终业务人员及黑盒业务客户裁判（`eval-ops` / `M0 Customer`）看的是**零代码业务版**：[docs/user_manual.md](user_manual.md)；
> - 平台内核底层设计、波普尔证伪理论与 QA 评审团细则见：[docs/architecture.md](architecture.md) · [docs/correctness_assurance_methodology.md](correctness_assurance_methodology.md) · [qa/swarm_sops/README.md](../qa/swarm_sops/README.md)。

---

## 一、两层分离与标准目录布局

OpenOntology v4 将企业应用物理切分为纯业务大脑（**PIM · `domain/`**）、运行态身体（**PSM · `runtime/`**）与双端运行态工作台（**Antigravity MCP Apps** 与 **DSH 右侧边栏直调插件 `dsh-openontology-m0`**）：

```text
<workspace>/<ontology_slug>/
├── domain/                 # 纯 PIM：仅允许导入 openontology 与 Python 标准库（严禁 sqlalchemy/runtime/HTTP/IO）
│   ├── __init__.py         # 多文件拆包时导出 onto 及子模块，Gate 1 递归扫描全包纯净度
│   └── <biz>_domain.py     # 小本体可单文件；>6 实体建议按 onto.module(...) 拆多文件
├── runtime/                # PSM 装配：持久化库、人类/AI 岗位绑定、外部适配器、SyncRule、RuntimeGateway
│   ├── __init__.py
│   └── <biz>_runtime.py    # 必须导出兼容零参调用的 build_runtime(*, db_url=None, adapter_state_dir=None)
├── data/                   # 运行期持久化数据（.gitignore，严禁提交 Git）
│   ├── brain.sqlite3       # 业务状态、WorkItem、不可篡改账本、ActorDirectory、ontology_sync_links
│   └── adapters.sqlite3    # BidirectionalSyncAdapter Crosswalk 与 LastSyncedShadow
├── tests/
│   ├── test_<biz>_domain.py
│   └── test_<biz>_runtime.py
└── .env                    # 本地外部凭证（chmod 600，.gitignore）
```

- **Python 环境**：Python 3.13，测试统一执行 `python3.13 -m pytest`。
- **内部 AI 岗位与脑内推演模型**：默认使用 DeepSeek + 官方 OpenAI Agents SDK（物理零文件/Shell 工具），自动读取 `~/.openontology/.env`、`~/.gemini/config/plugins/openontology/.env` 或 `~/.dsh/.env` 中的 `DEEPSEEK_API_KEY` / `OO_SIM_API_KEY`。

---

## 二、9 节全栈实战教程（与 `docs/user_manual.md` 教程 1~9 严格一一对应）

---

### 教程 1 · 纯 PIM 领域建模（主数据、单据、状态机、红线与岗位）

#### 1.1 核心建模红线
1. **Gate 1 纯 PIM 纯净度**：`domain/` 下只允许导入 `openontology` 与 Python 标准库；多文件拆包时 `check_pim_gates` 会递归扫描全部子模块并在干净子进程中验证零 `sqlalchemy`/`openontology.runtime` 导入。
2. **PSM 透明宪法（第 6 条）**：严禁在 PIM 实体混入 `external_doc_no`、`sync_status`、`erp_*_id` 等旧系统同步字段，严禁编写 `record_external_doc_no` 或 `upsert_*_from_external` 孪生动作（`Gate3_PIM_Sync_Pollution_Advisory` 静态告警）。
3. **优先复用标准本体库**：新建通用企业业务前，先用 `openontology_stdlib.default_stdlib_registry().list_packs()` 盘点内置 17 个纯净 L1/L2 标准包，经 `compose_ontology(...)` 菱形去重拼装底座，再通过 `Ontology(..., extends=(base,))` 叠加企业专属增量（详见 1.3 节）。
4. **中文可读性**：所有 `Entity` docstring 首句、`field(description=...)`、`__state_labels__`、`choice_labels`、`@action`、`@op`、`@role`、`@sop` 与 `@invariant` 均写简明中文，内核自动投影出纯中文 Mermaid 图与 M0 四卡片。

#### 1.2 完整纯 PIM 范例（`domain/repair_domain.py`）

```python
from __future__ import annotations

from datetime import datetime, timedelta
from typing import ClassVar
from openontology import (
    Actor,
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

    @action(roles=("DispatcherRole", "admin"), description="修改商铺租户或联系方式")
    def update_profile(self, tenant_name: str = "", contact_phone: str = "") -> None:
        if self.status != "active":
            raise InvariantError("已停用单元不可修改档案", code="UNIT_ARCHIVED")
        if tenant_name.strip():
            self.tenant_name = tenant_name.strip()
        if contact_phone.strip():
            self.contact_phone = contact_phone.strip()

    @action(roles=("DispatcherRole", "admin"), description="停用归档商铺单元")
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

    @action(roles=("DispatcherRole", "admin"), description="派单给维修工")
    def dispatch(self, technician_name: str) -> None:
        if not technician_name.strip():
            raise InvariantError("派单必须填写维修工姓名", code="MISSING_TECHNICIAN")
        self.technician_name = technician_name.strip()
        self.status = "dispatched"

    @action(roles=("DispatcherRole", "admin"), description="登记维修完工说明")
    def mark_resolved(self, repair_note: str) -> None:
        if not repair_note.strip():
            raise InvariantError("完工登记必须填写维修说明", code="MISSING_REPAIR_NOTE")
        self.repair_note = repair_note.strip()
        self.status = "resolved"

    @action(roles=("DispatcherRole", "admin"), description="验收通过并关单")
    def close(self) -> None:
        self.status = "closed"

    @action(roles=("DispatcherRole", "admin"), description="取消未完工报修")
    def cancel(self) -> None:
        self.status = "cancelled"


@onto.service
class RepairService(Service):
    """园区设施报修核心业务服务。"""

    @op(roles=("DispatcherRole", "admin"), description="登记园区商铺档案")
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

    @op(roles=("DispatcherRole", "admin"), description="受理新报修并创建待处理工单")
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

#### 1.3 引入与组合标准本体库（`openontology_stdlib` + `extends` 增量扩展）

无需从零重造通用企业实体与复式记账/库存/税票红线：直接通过 `openontology_stdlib` 组合内置标准包，再用 `Ontology(..., extends=(...))` 在企业域内声明专属扩展实体、规则与岗位（菱形依赖如共享的 `party_catalog` 自动拓扑去重，严禁修改标准库源码）。

- **内置 17 个纯 PIM 标准包**：
  - **L1 法域无关标准包（15 个）**：`party_catalog`（共享主数据根包）、`order_to_cash`（销售到回款 O2C）、`procure_to_pay`（采购到付款 P2P）、`inventory_ledger`（分仓实物库存台账）、`production_bom`（生产制造 BOM）、`general_ledger`（总账与复式记账 R2R）、`org_authority`（组织人事与授权治理 H2R）、`crm_pipeline`（客户商机与售后工单）、`service_dispatch`（服务派单与现场运维）、`workforce_payroll`（用工与薪酬）、`capital_equity`（资本股权与分红）、`clearing_bank`（双录清算与担保托管）、`household_economy`（居民消费部门）、`public_treasury`（公共财政与税收）、`regulatory_audit`（合规稽核与信用核验）；
  - **L2 法域覆层包（2 个）**：`cn_vat_invoicing`（中国增值税发票与价税分离）、`cn_e_archive`（中国电子会计档案 10 年法定保管红线）。

```python
from __future__ import annotations
from decimal import Decimal
from openontology import Entity, InvariantError, Ontology, ReadContext, field
from openontology_stdlib import compose_ontology, default_stdlib_registry
from openontology_stdlib.l1.procure_to_pay import P2PPurchaseOrder

# 1. 盘点内置标准包目录（或用 stdlib_prompt_catalog() 生成给建模 Agent 的清单）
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

> **两层正交构造型提示（RFC-0004 §5.1.1）**：`kind` 保持极简三类（`master` / `document` / `ledger`）驱动工作台与 Mermaid；主数据实体可按需追加 `archetype="party" | "spec" | "asset" | "policy"`（区分制度主体、抽象理念/品目 `ResourceType`、具体物理实体与规则标准），具体实体或库存批次台账可通过 `satisfies=CatalogItem` 显式声明对抽象理念的满足关系，并经 `check_pim_gates` 的 `Gate_Stereotype_Satisfies_Target` 自动验真。

#### 1.4 Builder 验真工具链（`openontology_builder` MCP，一律传绝对路径）
1. `check_pim_gates(module_path)`：覆盖 Gate 1–7、FSM 活性与边可达性、`Gate3_PIM_Sync_Pollution_Advisory`、`Gate_Ledger_Invariant_Advisory`、**`Gate_Mermaid_Topology`（禁止任何活跃岗位在业务图中出度为 0）**、**`Gate_Public_Ref_Reachability_Advisory`（公开岗必填 `Ref[T]` 须配公开只读目录查询）**。
2. `inspect_ontology(module_path)`：导出 `overview_brief`、OpenAPI 3.1、A2A Cards 与确定性 Mermaid（含 `service_boundary`、`domain_model`、`state_diagrams`、`happy_path`、`business_process`；多模块本体自动生成 L1 `module_overview` / `value_stream_overview` 与 L2 `process_flows` / `module_class_diagrams` / `master_data_governance`）。
3. `simulate_scenario(module_path, steps=[...], advance_clock_seconds=...)` + `run_domain_tests(test_path)` + `run_brain_simulation(module_path, scenarios=[...])`。

---

### 教程 2 · 持久化运行态装配、主数据与实名人员目录（`ActorDirectory` & RLS）

```python
from __future__ import annotations
from pathlib import Path
from openontology.runtime import OntologyRuntime
import domain.repair_domain as dom


def build_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    # 无参调用必须保持 sqlite:///:memory:（供离线测试与 FDE 证伪零污染复用）
    rt = OntologyRuntime(dom.onto, db_url=db_url or "sqlite:///:memory:")
    # 人类操作岗位用 bind_human_role（绝不自动触发 LLM 代批）
    rt.bind_human_role(dom.DispatcherRole)
    return rt
```

- **实名人员注册（运行态 IAM，无需修改 `domain/`）**：
  ```python
  rt.actors.register(display_name="刘德华", target_name="DispatcherRole", actor_type="human", rls_tags={"building": "A座"})
  rt.actors.register(display_name="刘亦菲", target_name="DispatcherRole", actor_type="human", rls_tags={"building": "B座"})
  ```
- **零信任 RLS 红线**：内核物理禁止非 `admin` 岗位、`RuntimeGateway` 或 `ActorDirectory` 使用通配符 `rls_tags={"building": "*"}`（`WILDCARD_RLS_FORBIDDEN`）。
- **防匿名会话分裂**：当岗位下已有实名注册员工而未传 `actor_id` 打开 `surface="role"` 时，`open_session` 返回 `registered_actors_hint` 列出在册员工；`OO_M0_SWITCHER_MODE` 支持 `directory`（演示分组名录，>5 人折叠，惰性激活，LRU 回收 `OO_M0_MAX_WORKERS=8`）与 `production`（生产单员工硬锁）。

---

### 教程 3 · 对外公开接待岗（`public=True`）与公开只读目录闭环

**核心规范**：只要公开接待岗的建单动作依赖必填 `Ref[T]`，必须配套提供只读 `ServiceInterface`（仅返回脱敏 `Value` DTO，遵守 Gate 6 严禁暴露内部 `Entity` / `Ref`），否则 `check_pim_gates` 会触发 `Gate_Public_Ref_Reachability_Advisory`。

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
    """园区公开查询契约。"""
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

# 同时支持 @onto.role(public=True) 与类属性 public: ClassVar[bool] = True
# 同步在 RepairService.create_ticket 的 roles 中加入 "ReceptionDeskRole"
@onto.role(public=True)
class ReceptionDeskRole(Role):
    """外部接待岗：面向租户与访客的对外公开接待窗口，仅允许代提交新报修，不能派单或关单。"""
    allowed_actions = (RepairService.create_ticket,)

    @sop(trigger="收到租户或访客的新报修诉求")
    def receive_request(self) -> str:
        """先通过公开商铺目录核对商铺编号，再登记待处理报修单并告知单号。"""
```

- **Runtime 装配与公开访问面**：
  ```python
  rt.bind_human_role(dom.ReceptionDeskRole)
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
- **M0 `surface="public"` 行为**：支持 `open_session(..., surface="public", role="ReceptionDeskRole")`（或不传 `role` 展示全部公开服务与公开岗位）；同时呈现 `public_services` 只读/写操作与 `public_roles` 允许动作和 SOP，并物理拒绝 `query_objects`（`PUBLIC_SURFACE_QUERY_FORBIDDEN`）、`work_items`（`PUBLIC_SURFACE_WORKITEM_FORBIDDEN`）及一切私有动作（`PUBLIC_BOUNDARY_REQUIRED`）。
- **Mermaid 投影保证**：共享创建动作优先归属 `public=True` 入口岗位，`happy_path` 与 `business_process` 均完整展示公开接待岗泳道且零断头。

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
          extract_external_id=lambda res: str(res.get("erp_no") or ""),  # 自动回绑 ontology_sync_links Crosswalk
          dead_letter_role="DispatcherRole",
      )
  )
  ```
- **反审核/逆向冲销同步**：同一单据允许声明逆向 `SyncRule`（`on_transition=(("approved",), ("draft",))`, `on_acknowledged="mark_not_synced"`），在 `build_payload(ctx)` 内通过 `ctx.external_id` 读取已绑定的外部单号执行冲销；回调确认后链接态自动转为 `NOT_SYNCED` 且保留 `external_id` 供重推。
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
  rt.bind_sync_channel("legacy_erp_shops", sync_adapter)  # 挂载通道以支持双向推回与 FDE 验真
  report = sync_adapter.sync_from_external(rt, external_rows, external_id_field="ext_id")
  # report.pushed_to_brain / report.skipped_echo_or_unchanged / report.failed_rows
  ```

#### 4.2 轨道 B：真实商业外部承诺（`ServiceInterface` + `ServiceOutbox`）与 `@webhook`
- PIM 中 `onto.use(VendorBillingApi)` + `@action` 内 `tx.emit_service_call(VendorBillingApi, "pay_vendor", params={...}, idempotency_key=..., dead_letter_role="DispatcherRole")`（`origin="domain_commitment"`，在 M0 `dry_run` 预演卡清晰展示供双哈希确认）。
- 外部回调：在独立公开 `ServiceInterface` / `Service` 声明 `@webhook(idempotency_field="event_id")`（**严禁与人类公开自助服务混写或暴露在 `surface="public"` 交互按钮中**，否则 `surface="public"` 会以 `WEBHOOK_PUBLIC_SURFACE_FORBIDDEN` 硬拦截）；真 HTTP 联调通过 `from openontology.serve import create_http_gateway_server`（`server, gw = create_http_gateway_server(rt, host="127.0.0.1", port=0, resolve_actor=..., require_auth_header=False)`）测试 `POST /webhooks/<Service>/<op>` 幂等去重与 `OPTIONS` CORS 预检；瞬时 503 耗尽进入 `DEAD_LETTER` 后，恢复调用 `rt.requeue_outbox(call_id, dispatch=True)` 重放。

#### 4.3 FDE 7 项验真闭环与波普尔差分证伪探针（`openontology_fde` MCP）
1. `list_unbound_targets(runtime_module)` → `verify_wiring` → `verify_sync_adapter` → `verify_push_flow` → `inspect_ledger` → `inspect_sync_links`（传入现网 `db_path` 时内核以只读克隆打开，严禁改写原库 SHA-256）。
2. **`verify_differential_falsification(runtime_module, steps=..., db_path=..., require_probe=True)`**：
   - 凡对接真实外部系统，必须在 `runtime/<biz>_runtime.py` 导出 **`build_reconciliation_probe(rt)`**，返回 `SQLiteFootprintProbe(db_path=ext_db_path, snapshot_m0_fn=lambda conn: {...}, expected_tables=(...))` 或 `CallableSnapshotProbe(snapshot_m0_fn=..., brain_aggregates_fn=..., physical_snapshot_fn=..., expected_tables=...)`；
   - 传入现网 `db_path` 时内核自动将主库与同目录全部外围 `*.sqlite3`/`*.db` 只读克隆至临时隔离目录执行证伪，且每步 `ScenarioStep(advance_clock_seconds=...)` 均在证伪沙盒中忠实推进虚拟时钟；
   - `snapshot_m0_fn` 返回字典键仅允许**实体类名**（支持经 PSM `ontology_sync_links` 自动以 `external_id` 核对）或精确保留键 **`"__aggregates__"`**；
   - 自动串联：有界 BFS 状态边覆盖探索 + 越权红队 + `ΔS_ext` 外部物理落盘与双世界同态总账差分 + `ontology_outbox` / `ontology_sync_links` 零静默失败门禁，返回 `CORROBORATED` / `FALSIFIED` 与覆盖率 X 光报告（`analyze_ledger_coverage`）。

---

### 教程 5 · 外周人工终端与结构化回执收件箱（`AgentInterface` & `WorkItem`）

```python
from openontology import AgentInterface, Value, WorkItem, skill
from openontology.runtime import OrganAdapter  # 或通用 AgentAdapter

class RepairReceiptForm(Value):
    repair_note: str = field(description="现场维修说明")
    parts_used: str = field(default="", description="更换配件明细")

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
```

- **内置 `WorkItem` 基类字段速查**：所有 `WorkItem` 子类自动继承 `item_id`（主键）、`from_role`、`reply_role`、`to_target`、`operation`、`summary`、`payload`、`result_payload`（结构化回执字典）、`resolution`（处理/驳回文字说明）、`status`（`OPEN`/`IN_PROGRESS`/`COMPLETED`/`REJECTED`/`CANCELLED`）、`claimed_by` 与 `assignee_actor_id`；建单时通过 `tx.generate_id(DispatchWorkOrder)`（**必传实体类，不可传字符串**）生成主键。
- Runtime 装配：`rt.bind(dom.FieldTechnicianOrgan, OrganAdapter(executor=None, channel="a2a/mobile-terminal"))`（同步/自动外部 Agent 用 `AgentAdapter(handler=lambda req: AgentResult(ok=True, message=..., payload=...))`）。
- 登记外勤人员：`rt.actors.register(display_name="张三", target_name="FieldTechnicianOrgan", target_kind="organ", rls_tags={"building": "A座"})`。
- Mailbox 运行机制：`open_session(..., surface="mailbox", role="FieldTechnicianOrgan", actor_id="张三")` 打开严格对本体无知的收件箱卡片；`start` 写入 `claimed_by` 防抢单（`WORK_ITEM_CLAIMED_BY_OTHER`）、`release` 释放回池、`complete` 按 `__result_model__` 校验后自动路由回 `reply_role`。严禁将 `AgentInterface` 写进内部实体的 `@action(roles=...)`（Gate 7 硬拦截）。

---

### 教程 6 · AI 数字员工上岗（`bind_role`）、脑内仿真与人机接管

```python
# 1. 生产环境（自动读取 ~/.openontology/.env 的 DEEPSEEK_API_KEY + OpenAI Agents SDK，物理零文件/Shell工具）
rt.bind_role(dom.DispatcherRole, rls_tags={"building": "A座"}, max_turns=8)

# 2. 离线单元测试注入确定性桩 LLM（精确签名：LLMResponse(text=..., tool_calls=(ToolCall(name=..., arguments=...),))）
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

- 数字员工所有写操作均经 Actor 绑定 OSDK，受同一套 `allowed_actions`、`rls_tags`、`masked=True` 与 `@invariant` 约束，并 100% 记入 `rt.ledger()`。
- 纯 PIM 阶段可先调用 `run_brain_simulation(module_path, scenarios=[...])` 枚举外部 `ok/error/timeout` 与 `accept/reject/timeout` 验证 `@sop` 完备性。

---

### 教程 7 · 增量演进、隔离沙盘、虚拟时钟与热重载

- **定时任务**：`@onto.action(roles=("ClockDaemon",), schedule_every=timedelta(hours=2))`，领域内一律用 `tx.now`（UTC-aware）。
- **隔离沙盘**：`open_session(..., mode="sandbox")` 拷贝现网库快照并激活 `rt.enable_sandbox_isolation(allow_readonly=True)`（所有外部写与 `SyncRule` 均熔断拦截，经 `world_ops(op="sandbox_intercepts")` 审计）；多岗位共享同一沙盘传 `sandbox_peer_session_id=<已有沙盘 session_id>`；推进时间调 `world_ops(op="advance_clock", advance_seconds=...)`。
- **热重载**：改完蓝图与接线并通过门禁后，调 `world_ops(op="reload")` 热刷新会话。
- **表结构演进**：新增 `Entity` 重启自动建表；已有 `Entity` 加列/改列上线前执行标准 SQL `ALTER TABLE`。

---

### 教程 8 · 上线前自动化客户验收闭环（神经-符号双循环 + 双端并发实测）

任何业务本体上线或平台里程碑演进前，严禁靠人肉点测或生成者自评放行，必须执行**确定性对抗证伪（下限轴）× 异构黑盒客户验收（上限轴）× 独立只读 Meta-Auditor 终审与双层棘轮**闭环（对应 `/correctness-loop` 与 `oo-team` 阶段三）：

1. **下限轴 · 确定性硬预言机与覆盖率 X 光（任一失败直接一票否决）**：
   - 纯 PIM 门禁：`check_pim_gates(..., check_subprocess_isolation=True)` 确认 0 violation、0 advisory warning；
   - 视觉几何硬检：用本地 `mmdc` / Chromium 真渲染全部 Mermaid 蓝图，经 DOM `getBoundingClientRect()` 量化验证文字溢出、节点重叠、子图标题碰撞与画布宽高比，并多模态看图复核；
   - 脑内仿真与波普尔外部差分：实跑 `run_brain_simulation`（检验 `@sop` 自主闭环）与 `verify_differential_falsification(..., require_probe=True)`，确认 `CORROBORATED`、`ΔS_ext` 物理外写零漂移、`ontology_outbox` / `ontology_sync_links` 零静默死信，并导出 `analyze_ledger_coverage` 覆盖率 X 光底片；
   - 增量演进回环（`Build → Verify → Mutate → Re-Verify`）：原地修改规则或新增公开能力后重载复验，专抓缓存撕裂、投影退化与旧库迁移残留。
2. **上限轴 · Antigravity & DSH 双界面并发黑盒客户验收**：
   - **先验物理隔离**：业务客户裁判（`eval-ops` / Black-Box Customer）**只允许阅读 `docs/user_manual.md`**，严禁接触任何 `openontology/` / `plugins/` 源码、Diff 或遥测日志；架构/集成裁判（`eval-domain` / `eval-fde`）只读本工程手册与 `SPEC.md`；
   - **双端并发拉起**：同时启动 Antigravity 4-Card 工作台（`python3.13 -m openontology.mcp.workbench_harness --runtime <rt.py> --port <p1> --db <db>`）与 DSH Web 端（`dsh web --no-open --host 127.0.0.1 --port <p2>`），**并行派出**两名独立黑盒客户在真实浏览器中完成冷启动全链、公开接待窗口（`surface="public"`）、外周收件箱（`surface="mailbox"`）、AI 数字员工（`🤖`）、PSM 透明边界、跨租户隐私刺探、并发 TOCTOU 冲突恢复与沙盘演练，输出全窗口实景截图与 `P0/P1/P2` 缺陷清单。
3. **独立只读 Meta-Auditor 终审签字与双层棘轮（Double Meta-Ratchet）**：
   - 独立只读审查员手持「覆盖率 X 光 + 双端客户报告 + 全窗口截图」执行四问元审计（覆盖面 / 感官对齐 / 证据真实性与先验边界 / SOP 升级），仅输出 **`SIGN_OFF`** 或 **`VETO_BACKFILL`**（退回 1~3 条零剧透纯中文业务线索定向补测）；
   - **双层棘轮**：每修 1 个真实软件缺陷，必须沉淀为永久确定性 TDD / UI 回归测试；凡 Meta-Auditor 抓出的裁判漏检，必须同步回写 `qa/swarm_sops/*.md`，并在预设轮次上限（2~3 轮）内收敛至 `P0/P1 = 0` + `SIGN_OFF`。

---

### 教程 9 · 多世界模型联邦、语义坍缩、双边主数据对齐与中国最小社会包

完整集成原理见 [docs/integration_principles.md](integration_principles.md)。跨自治世界模型互联严格遵守**零共享库、零内部 UUID 泄露、零跨组织 2PC**与「连续/联结侧只召回起草 → 离散/符号侧坍缩落账」公理：

#### 9.1 统一协议族（消除标准协议包与 REA 重叠）
- **REA 经济价值交换标准协议族（`family="rea_exchange"`）**：`PROTO_EXCHANGE_V1`（双边承诺）、`PROTO_CUSTODY_V1`（实物交割事件）、`PROTO_CLEARING_V1`（资金清算与托管事件）、`PROTO_LABOR_V1`（劳务交付事件）、`PROTO_FISCAL_V1`（法定税费转移），统一受 `check_federation_physics(...)` 三条 L0 物理守恒律校验；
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
# 强制经过语义坍缩闸门：阻断内部字段/主键锚点泄露、提示词注入与零数量伪对偶
res = collapse_rea_proposal(proposal)
assert res.collapsed is True

cp_adapter = CounterpartyAdapter(
    negotiator=lambda env: CounterpartyResponse(accepted=True, message="确认签认", counter_terms={}),
    require_semantic_collapse=True,
)
cp_adapter.invoke_rea_negotiation("negotiate_terms", proposal)
```

#### 9.3 惰性 4 原语双边主数据对齐子协议（归一化向量召回 + 硬排异 + 双向 Echo-Check 写 `Crosswalk`）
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
            masked_keys=("internal_cost",),  # 物理剥离，绝不出境
        ),
    ],
    state_store=SQLiteAdapterStateStore("data/seller_adapters.sqlite3"),
)
# Tier 1（权威编码/Crosswalk 0 轮直通）-> Tier 2（多候选绝不盲猜，有界多轮 CLARIFY）-> Tier 3（双向 Echo-Check 落本端 Crosswalk）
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
- 严格位于 `openontology_stdlib/`（M2 内核 100% 法域无关），一键拉起 `cn_aic_registry`（GB 32100 18 位 USCC 校验）、`cn_clearing_bank`（CNY 担保清算 + `UNAUTHORIZED_PAYER_DEBIT` 越权扣划拦截）、`cn_tax_bureau`（法定增值税率 + 10 年电子归档红线 + 只读 `CN_PUBLIC_CODEBOOKS`）：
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
# 仿真期通过 society.connect_enterprise_runtime("buyer_cn", buyer_rt) 即插即用，
# 并可调用 society.file_and_settle_cn_vat(taxpayer_org="buyer_cn", remittance_ref="VAT-2026-01", period="2026-04", taxable_base=Decimal("10000.00"), vat_rate=Decimal("0.13"), tax_amount=Decimal("1300.00")) 完成税费申报与清算；
# 正式上线只需将 runtime 中的适配器替换为真实工商/数电票/银行 HttpOpenApiServiceAdapter，PIM 一行不改！
assert society.verify_physics().ok is True
society.close()
```

---

## 三、开发与双端 UI 速查表

### 3.1 DSL 与 OSDK 常用原语速查

| 能力 | 精确写法 |
| :--- | :--- |
| 自动发号（支持 `{YYYY}`/`{MM}`） | `field(primary_key=True, auto_generate=True, id_prefix="PO-{YYYY}-")` + `tx.generate_id(Order)` |
| 精确金额 | `from decimal import Decimal` |
| 多行明细表单（实时汇总） | `class LineIn(Value): ...` + 服务入参 `Annotated[list[LineIn], field(description="明细行")]` |
| 条件筛选外键 / 安全选价 | `Ref.where(Supplier, status="active")` / `Ref.with_price(Product, "sale_price", status="active")` |
| 注入当前调用者 | 动作签名声明 `actor: Actor` |
| 多文件模块化 + 价值流切片 | `m = onto.module("sales", label="销售")`（支持 `m.entity`/`m.service`/`m.role(label=...)`/`m.service_interface`/`m.agent_interface`）+ `onto.flow("sales_flow", entities=(...), roles=(...))` |
| OSDK 单元测试调用 | `sdk = rt.osdk(Actor(actor_id=..., role=..., rls_tags=...))` → `sdk.actions.invoke(...)` / `sdk.objects(Cls).get(pk)` / `sdk.services.invoke(SvcCls, "op", ...)` / `rt.clock.advance(...)` |

### 3.2 Antigravity 与 DSH 双界面同源构建与并发验证命令

凡改动 `plugins/antigravity-openontology/ui/src/` 或 `plugins/dsh-openontology-m0/`，必须**并发执行**双端构建与测试：

```bash
# 1. Antigravity MCP Apps 界面构建与测试
cd /Users/guci/work/openontology_v2/plugins/antigravity-openontology/ui && bun build.mjs && node --test test/render.test.mjs

# 2. DSH 右侧边栏直调插件构建、同步与测试
cd /Users/guci/work/openontology_v2/plugins/dsh-openontology-m0 && bun build.mjs \
  && cp lib/client.js /Users/guci/.dsh/profiles/web/node_modules/dsh-openontology-m0/lib/client.js \
  && node --test test/render.test.mjs
```

### 3.3 精确错误码与排错表

| 错误码 / 告警 | 根因 | 正确修法 |
| :--- | :--- | :--- |
| `Gate_Mermaid_Topology` | 某拥有活跃动作的 `Role` 在 `business_process` 中出度为 0 | 检查 `allowed_actions` 与动作 `roles` 声明匹配 |
| `Gate_Public_Ref_Reachability_Advisory` | 公开岗位动作含必填 `Ref[T]`，但无公开只读查询服务 | 按教程 3 补充只读 `ServiceInterface` 目录服务 |
| `Gate3_PIM_Sync_Pollution_Advisory` | PIM 混入了 `external_doc_no`/`sync_status`/`upsert_*_from_external` | 移交 `runtime/` 的 `SyncRule` 与零孪生 `BidirectionalSyncAdapter` |
| `Gate7_Action_Role_Advisory` | `@action(roles=...)` 写了内部 `Service` 类名或未声明角色 | `roles` 仅填已声明 `Role`、`"admin"`、`"ClockDaemon"` 或外部同步源 |
| `WILDCARD_RLS_FORBIDDEN` | 对非 `admin` 岗位、`RuntimeGateway` 或 `ActorDirectory` 传入 `rls_tags={"*"}` | 零信任红线严禁通配符；跨区操作按具体租户切换或用受控 `admin` 审计会话 |
| `PUBLIC_BOUNDARY_REQUIRED` | 在 `surface="public"` 或 `RuntimeGateway` 调用了私有动作/角色 | 确认目标已声明 `public=True` 或经公开 `ServiceInterface` 暴露 |
| `WEBHOOK_PUBLIC_SURFACE_FORBIDDEN` | 试图在 `surface="public"` 公开服务台直接触发 `@webhook` 机器回调 | `@webhook` 仅允许经 `RuntimeGateway.deliver_webhook` / 验签 HTTP 通道推送，绝不向匿名人类暴露 |
| `UNKNOWN_RLS_TAG_KEY` | `open_session` 传入了本体未声明的 `rls_tags` 字段名（如把 `region_tag` 误写成 `site`） | 优先直接传入在册 `actor_id` 自动绑定，或严格按蓝图声明的 `rls_tag` 字段名传参 |
| `MISSING_RECONCILIATION_PROBE` | `verify_differential_falsification(..., require_probe=True)` 未找到对账探针 | 在 `runtime/` 导出 `build_reconciliation_probe(rt)` |
| `SideChannelViolationError` | 在 `where()` / `order_by()` 中使用了 `masked=True` 字段 | 改用非脱敏主键或名称检索 |
