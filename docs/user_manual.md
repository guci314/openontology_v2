# OpenOntology v4 使用手册

> **适用版本**：OpenOntology v4（Antigravity + 原生 MCP Apps 版）  
> **核心理念**：两层严格分离（**设计心灵 `domain/`** × **设计身体 `runtime/`**）+ 统一业务运行态（**Agent 对话 + 原生三卡片界面 `oo-run`**）。  
> **面向读者**：业务建模师（Builder）、前线集成工程师（AI-FDE）与最终业务操作员（M0 用户）。

---

## 一、平台全景：两层一界面

OpenOntology v4 将企业应用拆解为三个职责清晰、物理隔离的层次：

| 层次 | 负责角色 | 目录位置 | 工具与运行界面 | 核心职责 |
| :--- | :--- | :--- | :--- | :--- |
| **设计心灵（业务蓝图 / PIM）** | 领域建模师（`oo-builder`） | `<项目>/<本体名>/domain/` | `openontology_builder` MCP | 用纯 Python 定义业务对象、状态机、不变量、业务服务、岗位与操作规程，**零数据库/网络耦合**，经静态门禁与脑内推演验真 |
| **设计身体（系统接线 / PSM）** | 前线部署工程师（`oo-fde`） | `<项目>/<本体名>/runtime/` | `openontology_fde` MCP | 装配持久化数据库、人类/AI 岗位绑定、外部系统同步与推送适配器、虚拟时钟、对外公开网关（`RuntimeGateway`），经接线体检与证伪验真 |
| **业务运行态（M0 工作台）** | 业务操作员 / `oo-run` | `<项目>/<本体名>/data/` | `openontology_m0` MCP + 原生三卡片 UI | 在正式环境（`live`）或隔离沙盘（`sandbox`）中按岗位权限办业务：高频确定性操作走**三卡片**，复杂分析与多步编排走**自然语言对话** |

### 1.1 标准目录结构

一个独立的业务本体存放在工作区子目录 `<workspace>/<ontology_slug>/` 下：

```text
<workspace>/<ontology_slug>/
├── domain/                    # 纯 PIM 业务蓝图（只导入 openontology 与标准库；支持单文件或按 onto.module 拆多文件）
│   ├── __init__.py            # 多文件拆包时导出 onto 及全部子模块，Gate 1 递归扫描全包纯净度
│   ├── _onto.py               # （多文件模式）共享 Ontology 实例声明
│   ├── master_data.py         # （多文件模式）onto.module("master_data", ...) 基础档案子模块
│   └── orders.py              # （多文件模式）onto.module("orders", ...) 交易单据子模块（小本体可合为 <biz>_domain.py）
├── runtime/
│   ├── __init__.py
│   └── <biz>_runtime.py       # 企业运行态装配：提供 build_runtime(db_url=..., adapter_state_dir=...)
├── data/                      # 运行期持久化数据（加入 .gitignore，严禁提交 Git）
│   ├── brain.sqlite3          # 本体业务状态、待办、不可篡改账本与 PSM 透明同步链接表（ontology_sync_links）
│   └── adapters.sqlite3       # 外部系统 ID 映射（Crosswalk）与同步影子（LastSyncedShadow）
├── tests/
│   ├── test_<biz>_domain.py   # 领域规则单元测试
│   └── test_<biz>_runtime.py  # 接线、同步、推送与时钟证伪测试
└── .env                       # 本地外部凭证（chmod 600，加入 .gitignore）
```

### 1.2 环境与模型配置

- **Python 运行环境**：Python 3.13（测试运行统一使用 `python3.13 -m pytest`）。
- **内部岗位与脑内推演大模型**：默认采用 DeepSeek（基于官方 OpenAI Agents SDK，物理零文件/Shell 工具）。在 `~/.openontology/.env` 或插件 `.env` 中配置 `DEEPSEEK_API_KEY`（或 `OO_SIM_API_KEY`）即可自动读取。
- **团队协作入口（`oo-team`）**：如需从零协同构建新业务系统，可使用 `oo-team` 规程：Leader 统一用中文面向客户沟通，按「先蓝图确认（Builder）→ 后系统接线（AI-FDE）→ 最后业务试运行（`oo-run`）」推进。

---

## 二、领域建模指南（Builder · 设计心灵 `domain/`）

### 2.1 纯 PIM 铁律

1. `domain/` 下的模块**只允许导入 `openontology` 与 Python 标准库**（如 `datetime`、`typing`、`decimal`）。严禁导入 `sqlalchemy`、`openontology.runtime`、HTTP 客户端、数据库驱动或第三方 SDK。当 `domain/` 按 `onto.module(...)` 拆分为多文件包时，`check_pim_gates` 会**自动递归扫描同包全部子模块**并做干净子进程导入校验。
2. **PSM 透明原则（架构宪法第 6 条）**：遗留 ERP/CRM 镜像同步、外部单号映射（Crosswalk）、发件箱重试与沙盘熔断均属于 PSM 基础设施，对 `domain/`（纯 PIM）和日常业务操作员**完全透明**：
   - **严禁**在 PIM 实体上污染 `external_doc_no`、`erp_*_id`、`sync_status`、`sync_error` 等技术同步字段；
   - **严禁**为迎合老 ERP 同步而在 PIM 编写 `record_external_doc_no`、`mark_synced` 或 `upsert_*_from_external` 孪生动作（`check_pim_gates` 的 `Gate3_PIM_Sync_Pollution_Advisory` 会主动告警）；
   - 只有**真实的外部商业承诺**（如调用银行网关打款、通知承运商发货）才声明 `ServiceInterface` 并在 `@action` 内调用 `tx.emit_service_call(...)`；纯旧系统镜像同步全部交由 `runtime/` 层的 `SyncRule` 声明式透明接管。
3. **禁止使用已废弃概念**：不要使用 `ProvidedPort`、`RequiredPort`、独立 `@query`、`overlay` 或 `Automation`。
4. **纯中文业务可读性**：为每个 `Entity`（类 docstring 首句）、`field(description="...")`、`@action`、`@op`、`@role`、`@invariant`、`ServiceInterface` 与 `AgentInterface` 编写简明中文描述。内核会自动将分层 Mermaid 蓝图和运行态卡片字段全部投影为中文。

### 2.2 核心元模型与规模化组织原语

| 概念 | 装饰器 / 基类 | 定位与职责 |
| :--- | :--- | :--- |
| **业务对象 (`Entity`)** | `@onto.entity(kind=...)` 继承 `Entity` | 支持三种封闭业务原语分类：**`kind="master"`**（主数据/基础档案）、**`kind="document"`**（业务单据/价值流核心，带状态机）、**`kind="ledger"`**（台账/余额，须受 `@invariant` 守恒保护）；省略时由 `infer_entity_kind()` 确定性兜底推断 |
| **业务模块 (`DomainModule`)** | `m = onto.module("name", label=..., description=...)` | 中大型本体（>6 个实体）按业务域静态拆包与多文件组织：`@m.entity` / `@m.service` / `@m.role` / `@m.invariant` 自动归属该模块，同时保持**单一 ACID 事务、跨模块 `Ref[T]` 与全局 `@invariant` 零折损** |
| **价值流切片 (`FlowSpec`)** | `onto.flow("id", title=..., entities=(...), roles=(...))` | （可选）显式声明核心业务协同子流程；省略时内核自动按 `document` 单据引用链切片生成 ≤15 节点的清晰 L2 子流程图 |
| **复合值对象 (`Value`)** | 继承 `Value` | 无独立主键的不可变数据结构（如订单明细行、金额摘要、对外请求/响应 DTO）；直接支持 `openontology.field(description=..., default=...)` |
| **类型化引用 (`Ref[T]`)** | `supplier_id: Ref[Supplier]` | 声明实体间强类型外键关系；M0 卡片会自动渲染**外键下拉框**与**主从关联子表** |
| **业务服务 (`Service`)** | `@onto.service` 继承 `Service` | 承载跨实体事务编排（`@op`）与只读查询（`@op(readonly=True)`）；继承某个 `ServiceInterface` 即自动成为对外公开服务（`public=True`） |
| **业务岗位 (`Role`)** | `@onto.role` 继承 `Role` | 声明内部人类或 AI 岗位的权限边界（`allowed_actions`）、委派权限（`can_delegate_to`）与操作指引（`@sop`）；继承 `AgentInterface` 即成为公开柜台岗位 |
| **外部系统契约 (`ServiceInterface`)** | 继承 `ServiceInterface` | 定义**真实业务外部承诺**或实时只读直查契约（`@op` / `@op(readonly=True)`，如银行打款、实时库存查询）；纯旧系统镜像同步无需在 PIM 写接口，直接走 `runtime/` `SyncRule` |
| **外部协作者 (`AgentInterface`)** | 继承 `AgentInterface` | 定义弱耦合的外部 Agent / 人工通道（如飞书审批、供应商门户、物流承运商），用 `@skill` 声明能力；出站依赖通过 `onto.use(MyAgent)` 声明 |
| **协作待办 (`WorkItem`)** | 内置基类 `WorkItem` | 跨岗位、跨系统的异步协作与发件箱载体（`OPEN -> IN_PROGRESS -> COMPLETED / REJECTED / CANCELLED`），事务提交后由运行态自动推送 |

### 2.3 完整建模范式（可直接参考）

```python
from __future__ import annotations

from datetime import datetime, timedelta
from typing import ClassVar

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)

onto = Ontology("procurement_demo")


# 1. 复合值对象（支持 openontology.field，且 list[OrderLineInput] 在 M0 卡片自动渲染为可增删明细表！）
class OrderLineInput(Value):
    sku_code: str = field(description="物料编码")
    item_name: str = field(description="物料名称")
    quantity: int = field(description="采购数量")
    unit_price: float = field(description="含税单价（元）")


class OrderBrief(Value):
    po_id: str = field(description="采购单号")
    status: str = field(description="状态")
    total_amount: float = field(description="采购总额（元）")


# 2. 外部接口契约：仅声明“真实商业外部承诺 / 只读直查”与外部协作者；
#    旧 ERP 单据镜像同步由 PSM 层 runtime.bind_sync_rule(...) 透明接管，严禁污染 PIM！
class BankPaymentApi(ServiceInterface):
    """外部银行支付接口：执行真实的对公打款与余额直查。"""

    @op(readonly=True)
    def query_balance(self, account_code: str) -> dict: ...

    @op
    def pay_supplier(self, po_id: str, amount: str) -> dict: ...


class SupplierPortalAgent(AgentInterface):
    """供应商门户协作者：向外部供应商发送采购单并接收确认回执。"""

    @skill
    def dispatch_order(self) -> str: ...


class PublicProcurementApi(ServiceInterface):
    """对外公开采购查询契约（Gate 6 保证不泄露内部 Entity 与 Ref）。"""

    @op(readonly=True)
    def get_order_brief(self, po_id: str) -> OrderBrief: ...


onto.use(BankPaymentApi)
onto.use(SupplierPortalAgent)


# 3. 业务对象：显式标注 kind="master" | "document" | "ledger"，零外部同步技术字段
@onto.entity(kind="master")
class Supplier(Entity):
    """供应商档案：维护合格供应商主数据与结算信息。"""

    supplier_id: str = field(primary_key=True, description="供应商编号")
    plant_code: str = field(rls_tag=True, index=True, description="所属厂区")
    name: str = field(description="供应商名称")
    bank_account: str = field(default="", masked=True, description="对公银行账号")
    status: str = field(default="active", choices=("active", "suspended", "blacklisted"), description="合作状态")

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("suspended", "blacklisted"),
        "suspended": ("active", "blacklisted"),
        "blacklisted": (),
    }

    @action(roles=("Buyer", "admin"))
    def update_profile(self, tx: TxContext, name: str = "", bank_account: str = "") -> None:
        """维护供应商基础资料（供人类与外部主数据同步共用，零 upsert 孪生动作）。"""
        if name.strip():
            self.name = name.strip()
        if bank_account.strip():
            self.bank_account = bank_account.strip()


@onto.entity(kind="document")
class PurchaseOrder(Entity):
    """采购订单：记录多行物料采购的审批与发单全生命周期。"""

    po_id: str = field(primary_key=True, auto_generate=True, id_prefix="PO-", description="采购单号")
    plant_code: str = field(rls_tag=True, index=True, description="所属厂区")
    supplier_id: Ref[Supplier] = field(description="供应商")
    total_amount: float = field(default=0.0, description="订单总额（元）")
    status: str = field(default="draft", description="订单状态")
    submitted_at: datetime | None = field(default=None, nullable=True, description="提交审批时间")
    sla_escalated: bool = field(default=False, description="是否已超时升级")

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("pending_approval", "cancelled"),
        "pending_approval": ("approved", "rejected", "cancelled"),
        "approved": ("dispatched", "cancelled"),
        "dispatched": ("acknowledged",),
        "acknowledged": (),
        "rejected": ("draft",),
        "cancelled": (),
    }

    # 注意：@action(roles=...) 只填内部岗位 Role / "admin" / "ClockDaemon"，
    # 不要把内部 Service 类名写进 roles（否则会触发 Gate 7 治理告警）！
    @action(roles=("Buyer",))
    def submit_for_approval(self, tx: TxContext) -> None:
        """提交审批：校验状态并记录提交时间。"""
        if self.total_amount <= 0:
            raise InvariantError("采购单金额必须大于 0 才能提交审批", code="INVALID_TOTAL_AMOUNT")
        self.status = "pending_approval"
        self.submitted_at = tx.now  # 使用虚拟时钟 tx.now（UTC-aware），严禁 datetime.now()

    @action(roles=("ProcurementDirector",))
    def approve(self, tx: TxContext) -> None:
        """审批通过：纯业务状态推进（底层旧 ERP 镜像同步由 PSM SyncRule 自动透明执行）。"""
        self.status = "approved"

    @action(roles=("ProcurementDirector",))
    def settle_payment(self, tx: TxContext) -> None:
        """向供应商发起银行打款（真实商业外部承诺，写入事务发件箱并在预演卡可见）。"""
        tx.emit_service_call(
            BankPaymentApi,
            "pay_supplier",
            params={"po_id": self.po_id, "amount": str(self.total_amount)},
            idempotency_key=f"PAY:{self.po_id}",
            dead_letter_role="ProcurementDirector",
        )


@onto.entity(kind="document")
class PurchaseOrderLine(Entity):
    """采购订单明细行：归属采购订单的物料行项目。"""

    line_id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-", description="明细编号")
    plant_code: str = field(rls_tag=True, index=True, description="所属厂区")
    po_id: Ref[PurchaseOrder] = field(description="所属采购单")
    sku_code: str = field(description="物料编码")
    item_name: str = field(description="物料名称")
    quantity: int = field(description="数量")
    unit_price: float = field(description="单价（元）")


# 4. 业务服务：推荐对外公开服务与内部作业服务职责分离
@onto.service
class PublicProcurementService(Service, PublicProcurementApi):
    """对外公开采购查询服务：仅暴露 PublicProcurementApi 契约方法，严禁泄露内部实体。"""

    @op(readonly=True)
    def get_order_brief(self, tx: ReadContext, po_id: str) -> OrderBrief:
        """查询采购单对外摘要。"""
        po = tx.require(PurchaseOrder, po_id)
        return OrderBrief(po_id=po.po_id, status=po.status, total_amount=po.total_amount)


@onto.service
class ProcurementService(Service):
    """内部采购业务服务：处理多行采购单创建与明细维护。"""

    @op(roles=("Buyer",))
    def create_purchase_order(
        self,
        tx: TxContext,
        supplier_id: Ref[Supplier],
        plant_code: str,
        lines: list[OrderLineInput],
        po_id: str = "",
    ) -> OrderBrief:
        """创建多行采购单：同时落盘订单主表与明细行。"""
        sup = tx.require(Supplier, supplier_id)
        if sup.status != "active":
            raise InvariantError(f"供应商 {sup.name} 当前不可下单（状态：{sup.status}）", code="SUPPLIER_INACTIVE")
        if not lines:
            raise InvariantError("采购单至少需要包含 1 条物料明细", code="EMPTY_ORDER_LINES")

        total = sum(ln.quantity * ln.unit_price for ln in lines)
        oid = po_id or tx.generate_id(PurchaseOrder)
        po = PurchaseOrder(
            po_id=oid,
            plant_code=plant_code,
            supplier_id=supplier_id,
            total_amount=total,
            status="draft",
        )
        tx.add(po)
        for idx, ln in enumerate(lines, start=1):
            tx.add(
                PurchaseOrderLine(
                    line_id=f"{oid}-L{idx:02d}",
                    plant_code=plant_code,
                    po_id=oid,
                    sku_code=ln.sku_code,
                    item_name=ln.item_name,
                    quantity=ln.quantity,
                    unit_price=ln.unit_price,
                )
            )
        return OrderBrief(po_id=oid, status="draft", total_amount=total)


# 5. 纯 PIM 定时任务：声明 schedule_every，由运行态虚拟时钟自动注册调度
@onto.action(roles=("ClockDaemon",), schedule_every=timedelta(hours=1))
def scan_overdue_approvals(tx: TxContext) -> dict:
    """扫描超过 48 小时未审批的采购单并自动发起 SLA 升级提醒。"""
    escalated: list[str] = []
    for po in tx.query(PurchaseOrder, status="pending_approval"):
        if po.submitted_at and not po.sla_escalated and (tx.now - po.submitted_at) >= timedelta(hours=48):
            po.sla_escalated = True
            tx.save(po)
            tx.add(
                WorkItem(
                    item_id=f"WI-SLA-{po.po_id}",
                    from_role="ClockDaemon",
                    to_target="ProcurementDirector",
                    operation="sla_escalation",
                    summary=f"采购单 {po.po_id} 审批已超 48 小时，请尽快处理",
                    payload={"po_id": po.po_id},
                    rls_scope={"plant_code": po.plant_code},
                )
            )
            escalated.append(po.po_id)
    return {"escalated": escalated}


# 6. 全局业务红线（每次写事务提交前自动校验）
@onto.invariant
def order_total_non_negative(tx: ReadContext) -> None:
    """采购单总额不得为负数。"""
    for po in tx.query(PurchaseOrder):
        if po.total_amount < 0:
            raise InvariantError(f"采购单 {po.po_id} 总额为负：{po.total_amount}", code="NEGATIVE_TOTAL")


# 7. 业务岗位：权限边界 + 操作指引（@sop）
@onto.role
class Buyer(Role):
    """采购专员：负责创建采购单、维护明细并提交审批。"""

    allowed_actions = (
        ProcurementService.create_purchase_order,
        PurchaseOrder.submit_for_approval,
        WorkItem.start,
        WorkItem.complete,
    )

    @sop(trigger="收到生产物料申购需求")
    def create_and_submit(self) -> str:
        """核对供应商处于合作中状态后创建多行采购单，复核金额无误后提交采购总监审批。"""


@onto.role
class ProcurementDirector(Role):
    """采购总监：负责审批采购单与处理 48 小时超时升级待办。"""

    allowed_actions = (
        PurchaseOrder.approve,
        WorkItem.start,
        WorkItem.complete,
        WorkItem.reject,
    )

    @sop(trigger="收到采购审批待办或超时升级提醒")
    def review_order(self) -> str:
        """进入待办关联的采购单详情核查明细行与供应商资质，通过后系统自动同步 ERP。"""
```

### 2.4 建模细节与避坑要点

- **何时用 `Entity.@action` vs `Service.@op`**：
  - 单实体状态流转（如 `submit_for_approval`、`approve`、`cancel`）写在 `Entity.@action`；
  - 跨多个实体的创建/编排（如主单 + 多行明细一起建单、同时扣减库存与更新订单）或对外公开查询，写在 `Service.@op`。
  - **父对象详情页自动挂接建单按钮**：只要 `Service.@op` 的建单方法（如 `create_purchase_order`）入参引用了 `Ref[Supplier]`，系统会自动在 `Supplier` 详情页呈现该快捷建单入口并预填 `supplier_id`，**无需在 `Supplier` 上重复写 `@action`**。
- **状态守卫自动控制按钮显隐**：无论是 `Entity.@action`（不改状态的更新操作，如 `if self.status not in ("approved", "acknowledged"): raise InvariantError(...)`）还是 `Service.@op`（如 `if po.status != "draft": raise ...`），M0 运行态都会静态识别这类状态守卫，在单据处于不合法状态时自动隐藏对应按钮。
- **参数中文标注、动态单号发号与自定义中文状态名**：
  - `list[MyValue]` 等服务入参可直接使用标准库 `Annotated` + `openontology.field(description="采购明细行")`（例如 `lines: Annotated[list[OrderLineInput], field(description="采购明细行")]`），无需导入任何第三方库，表单区域标题自动渲染为中文；
  - `field(primary_key=True, auto_generate=True, id_prefix="PO-{YYYY}-")` 支持动态年份/月份占位符（`{YYYY}`、`{YY}`、`{MM}`，按虚拟时钟计算）；在 `@op` / `@action` 内推荐直接调用 **`tx.generate_id(PurchaseOrder)`** 获取跨全表不撞号的顺序编号；
  - 实体字段原生支持精确金额类型 **`Decimal`**（`from decimal import Decimal`，SQLite 自动保精度落盘与读回）；
  - 领域专有状态或枚举值可通过 `field(..., choice_labels={"in_stock": "在库", "quarantined": "隔离冻结"})` 或实体类属性 `__state_labels__: ClassVar[dict[str, str]] = {...}` 声明行业中文名，自动同步生效于 Mermaid 蓝图与 M0 四卡片。
- **条件外键筛选（`Ref.where`）与上下文安全选价（`Ref.with_price`）**：
  - 当业务参数需要只展示符合特定条件的引用对象（例如采购单只选合作中供应商、销售单只选在售商品）时，使用 **`Ref.where(Partner, partner_type="supplier", status="active")`**，前端下拉框会自动过滤候选项；
  - 当同一标的实体同时拥有采购成本价、销售指导价、脱敏底价（`masked=True`）时，系统会按当前动作/服务上下文自动匹配采购价或销售价并**严格屏蔽脱敏列与底价列**（防止销售表单误填或侧信道暴露成本/底价）；也可用 **`Ref.with_price(Product, "guide_price", status="active")`** 显式钉死选价列，或传 `price_field=""` 禁用自动带价。
- **获取当前操作人上下文（`actor: Actor` 注入）**：
  - 任何 `@action` 或 `@op` 只要在方法签名中声明 `actor: Actor` 参数，内核就会自动注入当前受控调用方（`actor.actor_id`、`actor.role`、`actor.rls_tags`），无需硬编码 `from_role` 或操作人。
- **脱敏字段与出站 `WorkItem.payload` 安全红线**：
  - 标记 `masked=True` 的字段（如银行账号、手机号、支付令牌、患者标识）在默认查询与审计账本中自动脱敏为 `***`；
  - **切勿**把 `masked=True` 明文直接塞进发往外部系统的 `WorkItem.payload`，推荐仅在 `payload` 中传递脱敏引用（如 `payment_token_ref=f"tok:{tenant_id}"`）由外部适配器安全换取凭据。
- **符号主义异步（OpenAPI 3.1：`ServiceOutbox` + `@webhook`）与联结主义异步（A2A `Task`：`WorkItem`）严格切分**：
  - **纯机器外部系统异步写**：在领域 `@action` 事务内调用 `tx.emit_service_call(LegacyErpApi, "sync_po", params={...}, idempotency_key=..., dead_letter_role="OpsRole")` 写入事务发件箱 `ontology_outbox`，事务提交后自动异步可靠投递（严禁阻塞事务；超过重试次数进入 `DEAD_LETTER` 时自动生成 `WorkItem` 告警给 `dead_letter_role`）；
  - **接收外部系统异步回调**：在公开 `Service` 上使用 `@webhook(idempotency_field="event_id")` 声明强类型回调入口，内核自动导出到标准 OpenAPI 3.1 `webhooks` 段并在 `RuntimeGateway.deliver_webhook(...)` 自动幂等去重；
  - **人/Agent 协作待办（`WorkItem` = A2A `Task`）**：仅用于内部 `Role` 与外周 `AgentInterface` 之间派单/审批/外勤协作：
    - 默认投递到 `to_target`（岗位或自有外部终端）+ `rls_scope` 构成的共享收件箱；
    - 同岗/同终端多人在线时，某人点 `start()` 认领后内核自动写入 `claimed_by = actor.actor_id`，防止同事重复处理或抢单（`WORK_ITEM_CLAIMED_BY_OTHER`），认领人可通过 `release()` 释放回池；
    - 如需定向指派给特定人员，可附带 `assignee_actor_id="tech:wang"`（他人无权认领 `WORK_ITEM_ASSIGNED_TO_OTHER`）；
    - 子类可通过 `__result_model__ = MyReceiptValue` 声明结构化回执表单，**Mailbox 卡片**与 **FDE 飞书/企微卡片**平级共用同一套回执表单 Schema 并在 `complete()` 时自动校验；
    - `WorkItem` 变 `COMPLETED` / `REJECTED` 后，回执**只路由给内部 `Role` 消费**（默认 `from_role`，可用 `reply_role` 显式指定），严禁把 `AgentInterface` 写进内部实体的 `@action(roles=...)`（`check_pim_gates` Gate 7 硬拦截）；
    - `WorkItem` 内置五个受控动作：`wi.start()`、`wi.release()`、`wi.complete(resolution="...", result_payload=...)`、`wi.reject(reason="...")`、`wi.cancel(reason="...")`。
- **主数据启停类实体与 `FSM_Liveness` 门禁**：
  - 所有声明了 `__transitions__` 的实体必须至少存在一个终态（出度为 `()`），以通过 `FSM_Liveness` 活性检查；例如物料主数据可设计为 `active <-> discontinued -> archived`（其中 `archived: ()` 为终态）。
- **权限、公开边界与 `Gate 6 / Gate 7` 规范**：
  - 当 `Service` 继承某个 `ServiceInterface` 时，**仅该契约中声明的方法对外公开（`public=True`）**，同类的其他内部方法仍保持私有；为清晰起见，强烈建议将公开服务与内部作业服务拆分为两个 `Service` 类；
  - `Role.allowed_actions` 与 `@action(roles=...)` 必须一致；不要把 `Service` 类名写进 `roles`；如需供 ERP 同步适配器调用上行写动作，请允许 `"admin"` 或专门的同步服务名（如 `roles=("admin", "LegacyErpApi")`）。
- **时间一律使用 `tx.now`**：无论是实体时间字段还是定时超时判断，必须使用 `tx.now`（UTC-aware `datetime`），切勿直接调用 `datetime.now()`，否则虚拟时钟仿真与超时测试无法复现。

### 2.5 Builder 验真闭环与领域单测标准模板

每次编写或修订 `domain/<biz>_domain.py` 后，按以下顺序验证（**工具参数一律传绝对路径**）：

1. **`check_pim_gates(module_path)`**：执行 Gate 1–7 静态门禁体检（纯净度、对外契约防泄、FSM 活性、权限与治理完整性）。
2. **`inspect_ontology(module_path)`**：生成确定性中文 Mermaid 蓝图、OpenAPI 3.1 与 A2A 卡片：
   - 小本体（≤6 实体）输出标准四段式图（`service_boundary`、`domain_model`、`state_diagrams`、`business_process`）；
   - 中大型多模块本体额外自动生成分层缩放视图：**L1 `module_overview`（模块依赖地图）**、**L2 `module_class_diagrams`（单模块类图，跨模块引用用 `<<外部模块>>` 轻量桩表达）**、**L1 `value_stream_overview`（≤12 节点价值流总览）**、**L2 `process_flows`（≤15 节点/条的业务主干子流程）**与独立 **`master_data_governance`（主数据维护清单）**，彻底消除百边面条图与认知过载。
3. **`simulate_scenario(module_path, steps=[...], advance_clock_seconds=...)`**：确定性动作回放，单步支持 `advance_clock_seconds` 推进虚拟时钟与 `expect_error_code="INSUFFICIENT_STOCK"` 断言红线拦截（未知字段将被严格拒绝，绝不静默丢弃）。
4. **`run_domain_tests(test_path)`**：运行领域 `pytest` 单元测试。
5. **`run_brain_simulation(module_path, scenarios=[...])`**：基于 DeepSeek + OpenAI Agents SDK 的纯 PIM 脑内真 Agent 自主推演，验证 `@sop` 清晰度、权限完备性与异常恢复能力。

#### `tests/test_<biz>_domain.py` 标准写法速查（OSDK / 异常 / 虚拟时钟 / 脱敏）

```python
from datetime import timedelta
import pytest
from openontology import (
    Actor,
    GovernanceViolationError,
    InvariantError,
    NotFoundError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from openontology.runtime import OntologyRuntime
import domain.my_biz_domain as dom


def test_domain_happy_path_and_invariants() -> None:
    rt = OntologyRuntime(dom.onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        buyer = rt.osdk(Actor(actor_id="human:chen", role="Buyer", rls_tags={"plant_code": "HZ-01"}))
        # 1. 写动作通过 sdk.actions.invoke(...) 执行，返回 ActionResult（含 .status / .diff / .return_value）
        res = buyer.actions.invoke(
            "ProcurementService.create_purchase_order",
            supplier_id="SUP-01",
            plant_code="HZ-01",
            lines=[{"sku_code": "SKU-1", "item_name": "轴承", "quantity": 10, "unit_price": 100.0}],
        )
        assert res.status == "COMMITTED"
        po_id = res.return_value["po_id"]

        # 2. 查对象必须传实体类：sdk.objects(EntityCls).get(pk) / .where(...).all() / .all()
        po = buyer.objects(dom.PurchaseOrder).get(po_id)
        assert po is not None and po.status == "draft"
        # 只读内部服务通过 sdk.services.invoke(...) 调用，直接返回 Value 实例
        brief = buyer.services.invoke(dom.PublicProcurementService, "get_order_brief", po_id=po_id)
        assert brief.po_id == po_id

        # 3. 业务红线与安全拦截直接抛出对应异常（带 .code 属性）
        with pytest.raises(InvariantError) as ei:
            buyer.actions.invoke("ProcurementService.create_purchase_order", supplier_id="SUP-01", plant_code="HZ-01", lines=[])
        assert ei.value.code == "EMPTY_ORDER_LINES"

        with pytest.raises(SideChannelViolationError):
            buyer.objects(dom.Supplier).where(bank_account="6222").all()

        # 4. 推进虚拟时钟触发 schedule_every 定时任务
        rt.clock.advance(timedelta(hours=49))
    finally:
        rt.close()
```

---

## 三、系统接线指南（AI-FDE · 设计身体 `runtime/`）

### 3.1 `build_runtime` 标准装配协议

每个本体的 `runtime/<biz>_runtime.py` 必须提供兼容零参调用的 `build_runtime` 工厂函数，供 `openontology_fde`、`openontology_m0` 与自动化测试统一加载：

```python
from pathlib import Path
from openontology import Actor
from openontology.runtime import (
    AgentAdapter,
    AgentRequest,
    AgentResult,
    BidirectionalSyncAdapter,
    OntologyRuntime,
    RuntimeGateway,
    SQLiteAdapterStateStore,
    ServiceAdapter,
)
import my_biz_domain as dom


def build_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    # 1. 无参调用默认内存库，确保离线测试与证伪零污染
    rt = OntologyRuntime(dom.onto, db_url=db_url or "sqlite:///:memory:")

    # 2. 人类审批/操作岗位：绑定人类收件箱（保持 WorkItem 为 OPEN，绝不调用大模型！）
    rt.bind_human_role(dom.Buyer)
    rt.bind_human_role(dom.ProcurementDirector)

    # 3. 如需 AI 自主值守岗位：使用 rt.bind_role(dom.AutoDispatcherRole)
    #    默认使用 DeepSeek + OpenAI Agents SDK（物理零文件/Shell 工具）；离线单测可传 llm=...

    # 4. 绑定外部确定性系统（含瞬时网络故障重试与双向同步）
    state_store = (
        SQLiteAdapterStateStore(Path(adapter_state_dir) / "adapters.sqlite3")
        if adapter_state_dir
        else None
    )
    # ... 详见下文 3.2 与 3.3
    return rt
```

> **重要区分**：
> - **人类在环岗位**（由真人在 M0 卡片上审批或操作）务必使用 **`rt.bind_human_role(MyRole)`**（或 `HumanInboxAdapter`），这样待办会安稳留在收件箱等待人工处理，不会意外触发 LLM 自动代批；
> - **AI 自主值守岗位**才使用 **`rt.bind_role(MyRole)`**。

### 3.2 外部系统适配器、PSM 声明式同步（`SyncRule`）与透明性原则

> **PSM 透明铁律（架构宪法第 6 条）**：遗留 ERP/CRM 单据同步、外部单号映射（Crosswalk）与发件箱重放对 `domain/` 和日常 M0 业务操作员**完全不可见**——业务员在 `Entity` 卡片与 `dry_run` 预览卡中不会看到任何 `origin="psm_sync"` 技术指令或外部系统单号。仅 FDE 专属工具 **`inspect_sync_links`**、波普尔证伪器以及不可恢复 `DEAD_LETTER` 故障告警灯打开引擎盖。

#### A. 遗留系统单据透明镜像同步：`bind_sync_channel` + `SyncRule`（推荐！）

无需在 PIM 中写 `external_doc_no`、`sync_status`、`record_external_doc_no` 或 `LegacyErpApi`！直接在 `runtime/` 订阅实体的纯业务状态变迁：

```python
from openontology.runtime import ServiceAdapter, SyncRule

# 1. 注册 PSM 专属同步通道（不在 PIM 中暴露为业务 ServiceInterface）
rt.bind_sync_channel(
    "legacy_erp_sync",
    ServiceAdapter(
        {
            "push_approved_po": lambda po_id, total_amount: external_erp.post_po(po_id, total_amount),
            "revert_po": lambda po_id, external_doc_no: external_erp.unaudit_po(external_doc_no),
        },
        retryable_exceptions=(ConnectionError, TimeoutError),
    ),
)

# 2. 声明式订阅 PurchaseOrder.status 的纯业务跃迁（与主事务同 DB SAVEPOINT 原子入队！）
rt.bind_sync_rule(
    SyncRule(
        rule_id="erp_push_po_on_approve",
        entity=dom.PurchaseOrder,
        on_transition=(("pending_approval",), ("approved",)),
        target="legacy_erp_sync",
        operation="push_approved_po",
        build_payload=lambda ctx: {
            "po_id": ctx.entity_id,
            "total_amount": str(ctx.read_tx.require(dom.PurchaseOrder, ctx.entity_id).total_amount),
        },
        # 成功后内核自动将返回的外部单号静默回绑到 PSM ontology_sync_links（Crosswalk），绝不污染 PIM！
        extract_external_id=lambda res: str(res.get("erp_po_number") or ""),
        dead_letter_role="OpsRole",  # 仅耗尽重试进入 DEAD_LETTER 时亮故障灯通知运维岗
    )
)

# 3. 逆向同步（如反审核）：直接通过 ctx.external_id 从 PSM Crosswalk 取回外部单号！
rt.bind_sync_rule(
    SyncRule(
        rule_id="erp_revert_po_on_unaudit",
        entity=dom.PurchaseOrder,
        on_transition=(("approved",), ("draft",)),
        when=lambda ctx: bool(ctx.external_id),
        target="legacy_erp_sync",
        operation="revert_po",
        build_payload=lambda ctx: {"po_id": ctx.entity_id, "external_doc_no": ctx.external_id},
        on_acknowledged="mark_unsynced",
        dead_letter_role="OpsRole",
    )
)
```

核心运行机制：
1. **原子提交 + 对业务透明**：规则在 `@invariant` 校验通过后、与业务状态变更同一数据库事务中写入 `ontology_outbox(origin="psm_sync")`；`dry_run` 与正常提交返回结果自动过滤 `origin="psm_sync"`，业务操作员零感知；
2. **故障隔离与按值脱敏**：瞬时 503 绝不回滚主业务事务；耗尽重试进 `DEAD_LETTER` 后错误信息按实体 `masked=True` 字段按值清洗为 `***`，并向 `dead_letter_role` 发送脱敏故障告警待办；恢复后由运维调用 `rt.requeue_outbox(call_id, dispatch=True)` 重放；
3. **沙盘外写熔断**：在 `rt.enable_sandbox_isolation()` 下，`SyncRule` 外写同样被内核熔断拦截，链接标记为 `SANDBOX_INTERCEPTED`，真实外部 ERP 零污染。

#### B. 真实商业外部承诺适配器：`ServiceAdapter`

对于 PIM 中通过 `onto.use(BankPaymentApi)` + `tx.emit_service_call(...)` 声明的**真实商业外部承诺**（如银行打款、税务开票）或只读直查，使用 `rt.bind(dom.BankPaymentApi, ServiceAdapter(...))`：

```python
bank_adapter = ServiceAdapter(
    {
        "query_balance": lambda account_code: {"account_code": account_code, "balance": "125000.00"},
        "pay_supplier": lambda po_id, amount: bank_gateway.transfer(po_id, amount),
    },
    retryable_exceptions=(ConnectionError, TimeoutError),
)
rt.bind(dom.BankPaymentApi, bank_adapter)
```
与 `origin="psm_sync"` 不同，这类真实商业承诺（`origin="domain_commitment"`）会在 M0 `dry_run` 预演卡片上**清晰展示给业务操作员双哈希确认**。

#### C. 遗留 ERP / CRM 主数据零孪生双向同步：`BidirectionalSyncAdapter`

无需编写脆弱的 `overlay`，也**无需**在 PIM 写 `upsert_supplier_from_erp` 孪生动作！直接指定 **`create_action`** 与 **`update_action`** 复用纯业务建档/维护动作：

```python
sync_adapter = BidirectionalSyncAdapter(
    service_name="legacy_erp_suppliers",
    id_prefix="SUP-",
    ext_to_onto_transform=lambda raw: {
        "name": str(raw.get("vendor_name", "")).strip(),
        "plant_code": str(raw.get("site", "HZ-01")),
        "bank_account": str(raw.get("acct_no", "")),
    },
    onto_to_ext_transform=lambda patch: {"vendor_name": patch["name"]} if "name" in patch else {},
    read_external=lambda ext_id: erp_store.get(ext_id),
    write_external=lambda ext_id, patch: erp_store[ext_id].update(patch),
    # 零孪生动作！首次拉取调纯业务建档，后续变更调纯业务资料维护：
    create_action="MasterService.register_supplier",
    update_action="Supplier.update_profile",
    pk_param_name="supplier_id",
    actor=Actor(actor_id="adapter:erp_sync", role="admin", rls_tags={"plant_code": "*"}, unmasked=True),
    state_store=state_store,
    payload_mode="auto",
    sensitive_external_fields=("BANK_ACCT",),
)
```
内部同样完整封装：`CrosswalkTable`、`LastSyncedShadow`（含 `Decimal`/`date` 跨重启回声抑制）、单行脏数据死信隔离（DLQ + 异构敏感字段脱敏）、CAS 乐观冲突检测与超时对账。

### 3.3 外部协作者适配器（`AgentInterface`）与离线 `LLMClient`

所有外部协作者（外部 AI Agent、飞书审批卡片、供应商门户、第三方物流）统一使用 **`AgentAdapter`** 绑定：

- **`AgentRequest` 字段**：`request_id: str`、`agent_name: str`、`skill: str`（对应待办的 `operation`）、`instruction: str`（对应待办的 `summary`）、`payload: dict[str, Any]`、`protocol: str`
- **`AgentResult` 字段**：`ok: bool`、`message: str = ""`、`payload: dict[str, Any] = {}`

```python
# 同步/自动回调模式
supplier_adapter = AgentAdapter(
    handler=lambda req: AgentResult(
        ok=True,
        message=f"供应商已接收 [{req.skill}] 订单 {req.payload.get('po_id')}",
        payload={"ack_code": "ACK-001"},
    )
)
rt.bind(dom.SupplierPortalAgent, supplier_adapter)

# 离线测试 AI 自主岗位时，可注入确定性假 LLMClient：
# from openontology.runtime import LLMClient, LLMResponse, ToolCall
# class FakeLLM(LLMClient):
#     def complete(self, *, system_prompt: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
#         return LLMResponse(content="已核查完成", tool_calls=[])
# rt.bind_role(dom.AutoOpsRole, llm=FakeLLM(), max_turns=12)
```

### 3.4 对外公开网关（`RuntimeGateway`）、行级隔离（RLS）、账本与虚拟时钟

- **对外公开网关（`RuntimeGateway`）装配与调用**：
  ```python
  gateway = rt.attach_gateway(
      RuntimeGateway(
          rt,
          resolve_actor=lambda ctx: Actor(
              actor_id=f"ext:{ctx['partner_id']}",
              role="ExternalPartner",
              rls_tags={"plant_code": ctx["plant_code"]},
              unmasked=False,
          ),
          sync_agent_timeout_seconds=15.0,
      )
  )
  # 调用公开服务：返回 GatewayCallResult（含 .status == "OK" / .http_status == 200 / .result）
  # res = gateway.invoke_service(dom.PublicProcurementService, "get_order_brief", request_context={"partner_id": "P1", "plant_code": "HZ-01"}, po_id="PO-1")
  ```
  Gateway 严格执行 Gate 6：只能调用 `public=True` 契约上声明的服务操作或柜台岗位，且**物理禁止**解析出 `role="admin"` 或 `unmasked=True` 的身份（违例直接抛出 `GovernanceViolationError`）。
- **审计账本查询**：Python 侧直接调用 `rt.ledger(limit=50, unmasked=False)`（返回 JSON 安全的字典列表，`created_at` 为 UTC ISO 字符串，敏感字段默认已脱敏为 `***`）。
- **行级隔离（RLS）与零信任租户边界**：
  - 业务专员与外周接口配置精确标签：`rls_tags={"plant_code": "HZ-01"}`；
  - **严守零信任红线**：系统物理禁止对非 `admin` 岗位或 `RuntimeGateway` / `ActorDirectory` 赋予通配符 `rls_tags={"plant_code": "*"}`（任何 `*` 通配请求均按 fail-closed 拦截）；跨法人/跨厂区总部巡检与全库审计请显式按具体法人切换上下文，或使用受控的 `role="admin"` 审计会话；
  - `ClockDaemon` 仅限内核定时调度器在受控内部进程中实例化，严禁通过公开网关或 `ActorDirectory` 冒充。
- **内部工作台真实员工身份（`actor_id`）**：启动内部 M0 会话时，通过 `open_session(..., role="Buyer", actor_id="human:zhangsan", rls_tags=...)` 传入具体员工账号，所有审计账本与业务经办人字段均精确记录到个人。
- **持久化库表结构演进边界**：重启连接已有 `brain.sqlite3` 时，新增 `Entity` 实体表会自动平滑建表（`CREATE TABLE IF NOT EXISTS`），老数据零丢失；若对已有实体新增列或变更列类型，需在上线前通过标准 SQL `ALTER TABLE` 或迁移脚本平滑演进。
- **虚拟时钟与定时推进**：
  - `domain/` 中用 `@onto.action(..., schedule_every=...)` 声明的定时任务会在 `OntologyRuntime(onto)` 初始化时自动注册到 `rt.clock`；
  - 在测试或沙盘中调用 `rt.clock.advance(timedelta(hours=49))` 或 `rt.clock.advance_to(target_utc_dt)` 即可推进时间并触发到期任务（SQLite 读写自动保持 UTC-aware `datetime`）。
- **沙盘外写熔断**：调用 `rt.enable_sandbox_isolation()` 后，所有外部 `ServiceAdapter` / `AgentAdapter` 写副作用在内核级熔断拦截，绝不触达外部系统，拦截明细可通过 **`rt.sandbox_intercepts()`**（或 `rt.sandbox_intercepted_calls`）审计。

### 3.5 AI-FDE 验真闭环（`openontology_fde` MCP）

完成 `runtime/<biz>_runtime.py` 后，按顺序通过以下 7 项体检（参数一律传绝对路径）：

1. **`list_unbound_targets(runtime_module)`**：列出所有尚未绑定的内部 `Role`、外部 `ServiceInterface` 与 `AgentInterface`。
2. **`verify_wiring(runtime_module)`**：静态校验所有绑定完备性、人类/AI 岗位装配、PSM 同步通道与 `SyncRule` 目标校验、已挂接公开网关与持久化参数支持。
3. **`verify_sync_adapter(runtime_module, ...)`**：实测双向同步上行（含 `create_action`/`update_action` 零孪生）、死信脏行隔离（返回 `dead_lettered` 与脱敏后的 `failed_rows`）及回声抑制（第二次重复拉取变更数为 0）。
4. **`verify_push_flow(runtime_module, steps=[...], advance_clock_seconds=..., advance_hours=...)`**：端到端验证「写动作 → Post-Commit 自动推送 `WorkItem`/`SyncRule` → 虚拟时钟推进 → 状态闭环」；任一步骤异常或任一 `dispatch_log` 外发 `FAILED` 均立即返回 `passed=False`（除非显式测试 503 故障传入 `allow_dispatch_failures=True`），并自动折叠空跑心跳日志。
5. **`inspect_ledger(runtime_module)`**：核查不可篡改审计账本，确认默认查询视图对 `masked=True` 敏感字段严格脱敏，零明文泄露。
6. **`inspect_sync_links(runtime_module, db_path=..., entity_type=..., sync_status=...)`**：**AI-FDE 专属后台透视工具**——在遵守 PSM 透明原则（对日常业务操作员完全不可见）的前提下，供运维/集成工程师审计 `ontology_sync_links` 外部单号 Crosswalk 映射、`SYNCED / PENDING / FAILED / DEAD_LETTER / SANDBOX_INTERCEPTED` 同步状态与脱敏故障原因。
7. **`verify_differential_falsification(runtime_module, steps=..., db_path=..., require_probe=True)`**：波普尔覆盖率引导差分证伪与外部物理落盘对账门禁（`CORROBORATED` / `FALSIFIED`）：
   - 在 `runtime/<biz>_runtime.py` 中导出 **`build_reconciliation_probe(rt)`**，返回 `SQLiteFootprintProbe(ext_db_path, snapshot_m0_fn=..., expected_tables=(...))` 或 `CallableSnapshotProbe(snapshot_m0_fn=..., brain_aggregates_fn=..., physical_snapshot_fn=..., expected_tables=(...))`（均从 `openontology.runtime` 导入）；其中 `snapshot_m0_fn` 返回的字典键支持两种形式：**实体类名**（映射到规范字典列表，与本体同实体逐行比对；支持经 PSM `ontology_sync_links` 自动以 `external_id` 关联核对！）以及精确保留键 **`"__aggregates__"`**（映射到 `{指标名: 外部值}`，与 `brain_aggregates_fn(rt)` 逐项比对；切勿误写为 `"aggregates"` 或扁平键，未知键会被证伪器显式报错拦截）；
   - 当存在真实外部系统对接且传入 **`require_probe=True`** 时，缺失探针将被直接以 `MISSING_RECONCILIATION_PROBE` 硬拦截；
   - 自动串联：覆盖率引导 BFS 动作/状态边探索 + 越权角色/非法状态红队攻击 + 外部物理库表写足迹（`ΔS_ext`）与双世界同态总账对账（含检测 `SYNCED` 链接在外部系统失踪的 `claimed_synced_missing_in_external` 漂移！）+ `ontology_outbox` 与 `ontology_sync_links` 零静默失败检查，并输出完整的动作/状态边/`WorkItem`/`ledger_entities` 覆盖率 X 光报告（也可独立调 `analyze_ledger_coverage(rt)`）。

---

## 四、业务运行态指南（M0 Operator · `oo-run` + 原生四卡片）

### 4.1 交互范式：四卡片 + 对话协同

OpenOntology v4 不再让用户面对成百上千个静态 ERP 菜单，而是采用**原生四卡片 + 自然语言助手**分工协同：

- **原生四卡片（Role / Entity / Service / Mailbox）**：承接高频、确定性、强约束交互——数据列表浏览、搜索/筛选/排序、主从明细穿透、受控参数表单、双哈希试算预览与一键确认、内部岗位待办与回执处理、以及外周终端（外勤/审批人）的零本体耦合任务收件箱。
- **自然语言对话（`oo-run`）**：承接长尾需求、跨表归因、业务规则解释、多步编排与复杂 What-If 推演。

### 4.2 两种运行模式与三种访问面

| 维度 | 选项 | 行为说明 |
| :--- | :--- | :--- |
| **运行模式** | **正式环境（`live`）** | 持久化读写 `<slug>/data/brain.sqlite3`，真实生效 |
| | **沙盘模式（`sandbox`）** | 对现网数据库做在线快照拷贝，且内核熔断一切外部写副作用；支持一键模拟外部回执或在 `surface="mailbox"` 下扮演外部对手方演练 |
| **访问面** | **内部岗位（`surface="role"`，默认）** | 绑定内部岗位 `role`、具体操作员 `actor_id` 与权限范围 `rls_tags`，打开 **Role 卡片**，严禁以 `admin` 或 `unmasked=True` 启动日常会话 |
| | **外周任务收件箱（`surface="mailbox"`）** | 绑定自有外部终端 `AgentInterface(trust="organ")`（沙盘也支持 `counterparty`）与具体经办人 `actor_id`，打开严格对本体论无知的 **Mailbox 卡片**（仅能收发 `WorkItem`） |
| | **公开服务台（`surface="public"`）** | 面向外部访客/合作伙伴，只开放 `public=True` 服务与柜台岗位，不暴露内部业务对象 |

> **运行态人员名录（`ActorDirectory`）与双模式身份切换器**：具体上岗人员（例如新增两名物业调度员「刘德华」「刘亦菲」、或多名审批人/外勤终端用户）属于运行态 IAM 名录，**无需修改业务蓝图 `domain/`**。在已打开的岗位会话中可通过 `world_ops(op="register_actor" | "list_actors" | "update_actor" | "disable_actor" | "enable_actor" | "identity_directory")` 管理人员并拉取全量分组名录。
> - **双模式身份切换器（`OO_M0_SWITCHER_MODE`）**：
>   - `production`（生产单员工锁定视角）：隐藏顶部切人入口，仅展示当前登录员工与业务，且后端拒绝未授权的切人/切换目录请求；
>   - `directory`（默认，演示/管理员切换视角）：顶部单行按钮打开分组名录弹层，按「当前业务 · 内部岗位 / 外部终端」分组并按真实身份去重；支持关键字搜索、最近常用（最多 4 人）、**单岗位超过 5 人自动折叠**、共享池与个人待办角标实时展示以及点击后惰性激活会话；其他业务/沙盘隔离收纳防串台。后台自动按 `OO_M0_MAX_WORKERS`（默认 8）执行 LRU 闲置工作进程回收。
> - **同沙盘世界跨岗位共享**：调用 `open_session(..., mode="sandbox", sandbox_peer_session_id=<已有沙盘 session_id>)` 可让多个内部岗位与外部终端（`surface="mailbox"`）共享同一份隔离沙盘快照，实现零污染全链路多人协同演练；沙盘外发回执明确标识隔离状态（`🧪 沙盘隔离（未外发）`），不与真实外部同步状态混淆。

### 4.3 四张原生交互卡片详解

#### 1. 岗位工作台卡片（Role Card）
进入内部岗位会话后首先呈现你的岗位主页（标题自动使用岗位中文名，并绑定具体 `actor_id`），包含：
- **我的待办收件箱**：展示指派给当前岗位池或定向给本人的活跃待办，支持认领（`start`）、释放回池（`release`）、标记完成、驳回或一键穿透关联业务对象。
- **收到协作回执**：展示下级岗位或外周终端（如外勤维修工、飞书审批）完成/拒单后路由回本岗位的 A2A 任务回执，可直接查看回执内容并跳转原单据推进后续流转。
- **常用业务操作**：仅展示与你岗位直接相关的顶层建单与核心服务入口（系统后台定时任务与单据详情页内的状态流转按钮已自动归类隐藏，界面清爽无噪音）。
- **业务对象快查 & 只读服务**：一键打开任意业务对象列表或查询服务。对于实体数量较多的中大型本体，Role 卡片自动按 **`onto.module` 业务模块**（>6 实体且 ≥2 模块）或按 **`kind` 原语类别**（>8 实体：业务单据 / 台账余额 / 基础档案）折叠分组，基础档案组默认折叠以降低日常作业视觉噪声。
- **业务视图绝对清爽（PSM 透明）**：日常操作员在 `Entity` 详情卡、`dry_run` 预演卡与已提交结果卡中只看到纯粹业务字段与真实商业外部承诺（如银行打款），不会看到任何后台旧 ERP 同步单号、同步徽章或 `psm_sync` 底层发件箱噪音。

#### 2. 任务收件箱卡片（Mailbox Card · 面向外周 `AgentInterface`）
面向不需要理解内部本体论结构的自有外部终端经办人（如外勤维修工、仅做审批签字的负责人），通过 `open_session(surface="mailbox", role="<AgentInterface>", actor_id="<具体经办人>")` 打开：
- **严格对本体论无知**：物理禁止查询内部业务对象、调用内部领域动作或只读服务，只展示推送给该终端的任务信封（摘要 + 业务载荷）。
- **双页签视图与自动刷新**：「待办任务（公共池认领 + 定向给我的任务）」与「我的已办（本人已提交的完工/拒单历史）」，支持多人视图下按经办人筛选；从其他岗位切入 Mailbox 卡片时自动拉取最新待办，无需手工刷新。
- **与飞书/企微平级渲染及一键同意**：若 `WorkItem` 子类声明了 `__result_model__` 结构化回执模型，点击「提交完工回执」直接弹出带校验的结构化表单；对于含审批结论布尔/选择字段的简单审批待办，额外提供 **`⚡ 一键同意`** 快捷动作减少重复填写；后续上线时 FDE 可基于同一份 `WorkItem` 协议无缝切到飞书交互卡片，`domain/` 一行不改。

#### 3. 业务对象卡片（Entity Card）
- **列表视图**：
  - **搜索框**：支持按编号、名称与关联对象中文名即时检索（安全防侧信道：自动跳过脱敏字段，无法通过搜索猜解敏感数据）。
  - **快捷筛选与排序**：自动生成状态/枚举筛选标签与排序切换，支持分页浏览；关键的「状态」列始终前置展示。
  - **关联可读名称**：外键字段自动展示中文可读标签（如 `华东精密机械 (SUP-01)`），不再只显示生硬编号。
  - **点击任意行**即下钻进入该对象的详情卡片。
- **详情视图**：
  - **状态流转轨**：清晰标出当前所处状态与合法的下一步流转方向。
  - **主从关联子表**：自动发现所有指向当前对象的明细子表（如采购单下的所有物料明细行、关联待办等），无需离开当前页面即可全景查看。
  - **上下文操作区**：仅呈现**当前岗位有权执行、且符合当前单据状态**的操作按钮；终态单据或非法状态动作自动隐藏。对于无需填写额外参数的动作（如「提交审批」「审批通过」），点击按钮后**直达沙盘预演确认页**，省去多余空表单步骤。

#### 3. 业务服务与试算卡片（Service Card）
- **智能受控表单**：
  - 外键参数自动渲染为**中文下拉选择框**；
  - 支持自动编号的主键字段可留空由系统自动生成；
  - 当服务入参包含复合列表（如 `lines: list[OrderLineInput]`）时，卡片自动渲染**交互式多行明细表编辑器**，支持点击 `+ 添加明细行`、单行删除，并实时计算**预估合计金额**；
  - 带有默认值的可选高级参数自动折叠在「更多选填参数」区，保持主表单精简。
- **高风险写操作：先预演、后提交（双哈希防篡改）**：
  - 执行写入前，系统先在数据库 `SAVEPOINT` 内零副作用试算，展示字段级的 **变更前 / 变更后（Before / After）对比**；
  - 顶部置顶「确认提交执行」与「取消」操作栏，无需滚到底部即可拍板；
  - 提交成功后，系统通过参数哈希与变更哈希二次核验确保所见即所得，并在顶部立即给出**下一步快捷导航**（如直接查看刚创建的单据详情或返回工作台）。

### 4.4 沙盘 What-If 推演与热重载

- **多分支 What-If**：在沙盘模式下，可直接让 `oo-run` 基于当前真实业务快照运行多分支推演（例如模拟供应商拒单、ERP 超时或 48 小时审批延迟），观察内部岗位与业务红线的完整连锁反应。
- **热重载**：当建模师或 FDE 修改完业务蓝图或系统接线后，无需退出当前工作台，让 `oo-run` 刷新重载即可立即体验最新规则与界面。

---

## 五、常见问题排错指南

| 现象 / 报错 | 根因说明 | 正确处理方式 |
| :--- | :--- | :--- |
| **`Gate7_Action_Role_Advisory` 门禁告警** | 在 `Entity.@action(roles=...)` 中把内部 `Service` 类名写成了岗位角色，或岗位 `allowed_actions` 与动作声明不一致 | `roles` 只填内部 `Role`、`"admin"`、`"ClockDaemon"` 或外部同步源名称，并保持与 `Role.allowed_actions` 一致 |
| **`PERMISSION_DENIED` 权限拦截** | 当前岗位无权执行该动作，或试图操作非本人负责的待办 / 跨厂区数据 | 切勿尝试提权至 `admin`；请按岗位操作指引（`@sop`）交由对应岗位处理，或由 FDE 为总部岗位配置 `{"plant_code": "*"}` |
| **时间比较报错（naive vs aware datetime）** | 领域代码中直接使用了 `datetime.now()` 而非 `tx.now` | 领域代码一律使用 `tx.now`（UTC-aware）；SQLite 存取由运行态自动保持 UTC 时区一致 |
| **人类审批待办被自动批掉了** | 在 `runtime/` 中对人类岗位误用了 `rt.bind_role(HumanRole)` | 人类审批岗位改用 **`rt.bind_human_role(HumanRole)`**，仅对 AI 自主值守岗位使用 `rt.bind_role(...)` |
| **ERP 同步遇到脏数据整批中断** | 手写同步循环未做异常隔离，或未启用 `BidirectionalSyncAdapter` | 使用 `BidirectionalSyncAdapter`（默认 `isolate_errors=True` + `payload_mode="auto"`），脏行自动进入 `failed_rows` 死信队列且敏感字段自动脱敏 |
| **外部系统 503 导致业务审批回滚或状态错乱** | 在 `@action` 事务内直接发起 HTTP 请求，或自定义适配器吞掉了网络异常 | 严禁事务内网络 IO；使用 `ServiceAdapter(retryable_exceptions=(ConnectionError, TimeoutError))`，瞬时故障自动进入 `rt.failed_dispatches`，恢复后调用 `rt.retry_failed_dispatches()` 重放 |
| **在列表搜索敏感字段（如银行账号/手机号）搜不到** | 平台安全膜（Anti-side-channel）禁止搜索、排序与默认账本暴露 `masked=True` 字段 | 属于安全设计而非故障；请通过非脱敏业务主键或名称进行检索 |
