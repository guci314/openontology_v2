# OpenOntology v4 使用手册

> **一句话看懂**：在 OpenOntology 里建设企业业务系统，只需把**业务规则**写成干净的 Python 蓝图，再接上**数据库与外部系统**，人类员工和 AI 数字员工就可以在同一个受控工作台里协作办公——不写繁琐的 CRUD 页面，所有红线、权限与审计由平台自动兜底。

---

## 导读：3 分钟上手地图

```mermaid
flowchart LR
    A["① 写业务蓝图\ndomain/\n定义对象、状态、红线、岗位"] --> B["② 接运行环境\nruntime/\n接数据库、外部系统、人类或数字员工"]
    B --> C["③ 上岗办公\n工作台 / 对话 / 公开窗口\n四类交互卡片 + 审计账本"]
```

### 按你的角色直接跳读

| 你是谁 | 建议先看哪几节 |
| :--- | :--- |
| **第一次接触，想完整跑通一遍** | 从「教程 1」按顺序读到「教程 7」，全部围绕同一个「商业园区报修系统」逐步演化 |
| **业务操作员（日常办业务）** | 直接看 **教程 2（日常办公与实名上岗）**、**教程 5（外勤收件箱）**、**教程 7（沙盘试跑）** |
| **业务建模师（设计业务规则）** | 重点看 **教程 1、3、5、7** + **速查表 A（业务蓝图语法）** |
| **集成工程师（接数据库与外部系统）** | 重点看 **教程 2、4、6、7** + **速查表 B（运行态与验证工具）** |

### 项目目录与运行环境

每个独立业务系统放在自己的子目录 `<工作区>/<业务名>/` 下，结构非常固定：

```text
<工作区>/park_repair/
├── domain/                 # 业务蓝图：只写纯业务规则，零数据库/网络依赖
│   └── repair_domain.py    # （中大型业务可按模块拆成多个 .py 文件）
├── runtime/                # 系统接线：接数据库、外部系统、人类/数字员工
│   └── repair_runtime.py   # 导出 build_runtime(db_url=...)
├── data/                   # 本地运行数据（勿提交 Git）
│   ├── brain.sqlite3       # 业务数据、待办、人员名录与审计账本
│   └── adapters.sqlite3    # 外部系统单号映射与同步状态
└── tests/                  # 自动化测试
    ├── test_repair_domain.py
    └── test_repair_runtime.py
```

- **Python 环境**：Python 3.13，测试统一使用 `python3.13 -m pytest`。
- **数字员工模型（可选）**：仅当使用 AI 数字员工或脑内自主演练时，在 `~/.openontology/.env` 配置 `DEEPSEEK_API_KEY`（平台默认通过 OpenAI Agents SDK 驱动，且对数字员工物理隔离文件与终端权限）。

---

## 实战教程：从零把一套业务系统做大并上线

下面 7 节教程围绕同一套「星光园区报修系统」由浅入深展开。**每一节的代码都可以直接复制运行，也对应真实上线的一类核心能力。**

---

### 教程 1 · 从零搭起第一个业务系统（主数据、单据、红线与岗位）

**目标**：用 1 个纯 Python 文件建起一套完整的报修业务蓝图——包含「商铺主数据」「报修单状态机」「防错红线」「物业调度员岗位」，自动生成中文流程图并跑通单元测试。

> **为什么业务蓝图不能引入数据库或网络代码？**  
> 让规则保持纯净，同一个蓝图既能 1 秒内做全量内存推演，又能零改动对接不同企业的数据库、飞书或老 ERP。

新建 `domain/repair_domain.py`：

```python
from __future__ import annotations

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

# 1. 主数据（kind="master"）：园区商铺档案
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

    @action(roles=("DispatcherRole",), description="修改商铺租户或联系方式")
    def update_profile(self, tenant_name: str = "", contact_phone: str = "") -> None:
        if self.status != "active":
            raise InvariantError("已停用单元不可修改档案", code="UNIT_ARCHIVED")
        if tenant_name.strip():
            self.tenant_name = tenant_name.strip()
        if contact_phone.strip():
            self.contact_phone = contact_phone.strip()

    @action(roles=("DispatcherRole",), description="停用归档商铺单元")
    def archive(self) -> None:
        self.status = "archived"


# 2. 业务单据（kind="document"）：报修工单 + 明确状态流转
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
    status: str = field(default="open", index=True, description="工单状态")

    @action(roles=("DispatcherRole",), description="派单给维修工")
    def dispatch(self, technician_name: str) -> None:
        if not technician_name.strip():
            raise InvariantError("派单必须填写维修工姓名", code="MISSING_TECHNICIAN")
        self.technician_name = technician_name.strip()
        self.status = "dispatched"

    @action(roles=("DispatcherRole",), description="登记维修完工说明")
    def mark_resolved(self, repair_note: str) -> None:
        if not repair_note.strip():
            raise InvariantError("完工登记必须填写维修说明", code="MISSING_REPAIR_NOTE")
        self.repair_note = repair_note.strip()
        self.status = "resolved"

    @action(roles=("DispatcherRole",), description="验收通过并关单")
    def close(self) -> None:
        self.status = "closed"

    @action(roles=("DispatcherRole",), description="取消未完工报修")
    def cancel(self) -> None:
        self.status = "cancelled"


# 3. 业务服务：跨对象建档与受理建单
@onto.service
class RepairService(Service):
    """园区设施报修核心业务服务。"""

    @op(roles=("DispatcherRole",), description="登记园区商铺档案")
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

    @op(roles=("DispatcherRole",), description="受理新报修并创建待处理工单")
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
            raise InvariantError(f"单元 {unit.unit_code} 已停用，不能创建报修", code="UNIT_INACTIVE")
        tid = ticket_id.strip() or tx.generate_id(RepairTicket)
        tx.add(
            RepairTicket(
                ticket_id=tid,
                building=unit.building,
                unit_id=unit.unit_code,
                description=description.strip(),
                priority=priority,
                status="open",
            )
        )
        return tid


# 4. 全局业务红线：每次保存数据前自动校验，任何途径都绕不过去
@onto.invariant(code="RESOLVED_NOTE_REQUIRED", description="已完工或已关单的工单必须有维修说明")
def check_resolved_note(tx: ReadContext) -> None:
    for t in tx.query(RepairTicket):
        if t.status in ("resolved", "closed") and not t.repair_note.strip():
            raise InvariantError(f"工单 {t.ticket_id} 缺少维修说明", code="RESOLVED_NOTE_REQUIRED")


# 5. 内部业务岗位：规定能干什么（allowed_actions）+ 怎么干（@sop）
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

#### 立刻验证你的第一份蓝图

1. **静态体检**：用蓝图检查工具 `check_pim_gates("<绝对路径>/domain/repair_domain.py")`，确认 `passed == True` 且零违规。
2. **查看中文流程图**：用 `inspect_ontology("<绝对路径>/domain/repair_domain.py")`，系统会自动输出系统边界图、数据模型图、状态流转图、**乐观主干流程图（`happy_path`）**和**完备流程图（`business_process`）**。
3. **写第一条单元测试**（`tests/test_repair_domain.py`）：

```python
import pytest
from openontology import Actor, InvariantError, SideChannelViolationError
from openontology.runtime import OntologyRuntime
import domain.repair_domain as dom

def test_first_repair_flow() -> None:
    rt = OntologyRuntime(dom.onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        alice = rt.osdk(Actor(actor_id="human:alice", role="DispatcherRole", rls_tags={"building": "A座"}))
        alice.actions.invoke("RepairService.register_unit", unit_code="A-101", building="A座", tenant_name="星光咖啡", contact_phone="13800001111")
        tid = alice.actions.invoke("RepairService.create_ticket", unit_id="A-101", description="空调漏水", priority="urgent").return_value

        # 敏感字段（masked=True）自动脱敏，且禁止按手机号反查防侧信道猜解
        assert alice.objects(dom.ShopUnit).get("A-101").contact_phone == "***"
        with pytest.raises(SideChannelViolationError):
            alice.objects(dom.ShopUnit).where(contact_phone="13800001111").all()

        alice.actions.invoke("RepairTicket.dispatch", ticket_id=tid, technician_name="张师傅")
        alice.actions.invoke("RepairTicket.mark_resolved", ticket_id=tid, repair_note="疏通冷凝水管并试机正常")
        alice.actions.invoke("RepairTicket.close", ticket_id=tid)
        assert alice.objects(dom.RepairTicket).get(tid).status == "closed"
    finally:
        rt.close()
```

> **提示 · 常见通用业务无需从零手写**：平台自带 17 个纯净标准库包（`openontology_stdlib`，覆盖往来/商品/仓库/账户主数据、销售 O2C、采购 P2P、多仓库存、生产 BOM、复式总账 R2R、组织授权 H2R、CRM 商机、服务派单、中国增值税与电子会计档案等）。通过 `from openontology_stdlib import compose_ontology` 可一行拼装底座，再增量扩展企业专属字段。

---

### 教程 2 · 装配运行态、维护主数据与实名员工上岗

**目标**：把蓝图接入本地持久化数据库，登记真实员工名录（如 A 座调度员「刘德华」、B 座调度员「刘亦菲」），并在工作台按实名上岗办公。

#### 第 1 步：编写最小运行态装配文件（`runtime/repair_runtime.py`）

所有业务系统统一导出一个支持零参调用的 `build_runtime` 函数：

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
    # 零参调用默认用内存库，方便测试；正式运行传入 sqlite:///.../data/brain.sqlite3
    rt = OntologyRuntime(dom.onto, db_url=db_url or "sqlite:///:memory:")
    # 人类操作的岗位务必用 bind_human_role（不会意外触发 AI 自动代办）
    rt.bind_human_role(dom.DispatcherRole)
    return rt
```

#### 第 2 步：登记真实员工上岗（无需改一行蓝图代码！）

员工入离职属于**运行态人员名录**，既可以在工作台对话中直接说“添加 A 座物业调度员刘德华、B 座物业调度员刘亦菲”，也可以通过代码或运行态工具登记：

```python
# 在运行态登记两名不同楼栋的实名调度员（自动绑定行级数据隔离 rls_tags）
rt.actors.register(
    display_name="刘德华",
    target_name="DispatcherRole",
    actor_type="human",
    rls_tags={"building": "A座"},
)
rt.actors.register(
    display_name="刘亦菲",
    target_name="DispatcherRole",
    actor_type="human",
    rls_tags={"building": "B座"},
)
```

- **数据隔离效果**：刘德华登录后，无论查商铺还是查工单，系统都只返回 `building == "A座"` 的数据，物理上绝对看不到 B 座的任何工单，也无法跨楼栋改单。
- **实名审计留痕**：所有建档、派单、关单操作都会在不可篡改账本里精确记录到「刘德华」本人。
- **身份切换器双模式**：
  - 演示/管理模式（`OO_M0_SWITCHER_MODE=directory`，默认）：顶部一个按钮打开分组名录弹层，支持按姓名搜索、最近常用置顶、超过 5 人的大岗位自动折叠，点到谁才激活谁的会话；
  - 生产单人锁定模式（`OO_M0_SWITCHER_MODE=production`）：隐藏切人入口，后端拒绝切换他人身份，适合真实员工日常生产办公。

#### 第 3 步：在工作台完成日常主数据维护与单据办理

用 `open_session(..., surface="role", role="DispatcherRole", actor_id="刘德华", mode="live")` 打开工作台后，你会看到直观的交互卡片：
- **岗位工作台卡（Role Card）**：显示你的待办、常用建单入口和业务对象列表。点击「商铺与设备单元」可随时维护主数据（搜索、筛选、新增、修改、停用）。
- **业务对象卡（Entity Card）**：列表支持按关键字搜索与状态筛选；点击任意一行进入详情卡，顶部有状态进度条，下方只显示**当前状态下你有权点击的按钮**。
- **业务服务卡（Service Card）**：外键字段（如 `unit_id`）自动渲染成中文下拉框，并遵循 `Ref.where(ShopUnit, status="active")` 自动过滤掉已停用商铺；提交前自动先做**零副作用试算预演**，展示「变更前 → 变更后」对比，点击「确认提交」才真正落盘。

---

### 教程 3 · 开放「外部接待岗」与客户自助窗口

**目标**：让园区前台或租户本人能直接提交新报修、查自己的报修进度，但**严禁他们派单、关单或窥探园区全部内部台账**。

> **最容易踩的坑（请务必注意）**：  
> 如果只给外部接待岗一个 `create_ticket(unit_id=...)` 动作，却不提供公开的只读查询服务，外部访客根本不知道有哪些合法的商铺编号 `unit_id` 可选，也查不到刚提工单的进度！蓝图体检工具现在也会自动提醒这个缺口。

#### 第 1 步：在 `domain/repair_domain.py` 中增加「对外公开接待岗」+「对外只读目录服务」

```python
from openontology import ServiceInterface, Value

# 1. 定义对外安全返回的只读摘要对象（只暴露公开信息，绝不泄露租户手机号或内部表结构）
class PublicShopItem(Value):
    unit_code: str = field(description="商铺编号")
    building: str = field(description="楼栋")
    tenant_name: str = field(description="商铺名称")


class PublicTicketStatus(Value):
    ticket_id: str = field(description="工单编号")
    status: str = field(description="当前进度")
    description: str = field(description="故障描述")


# 2. 定义对外公开查询契约
class PublicParkPortalApi(ServiceInterface):
    """园区公开查询服务：供外部访客与接待台查询在册商铺及报修进度。"""

    @op(readonly=True, description="查询当前可报修的在册商铺列表")
    def list_active_shops(self, building: str = "") -> list[PublicShopItem]: ...

    @op(readonly=True, description="按工单编号查询报修处理进度")
    def check_ticket_status(self, ticket_id: str) -> PublicTicketStatus: ...


@onto.service
class PublicParkPortalService(Service, PublicParkPortalApi):
    """对外公开查询服务实现（继承 ServiceInterface 后，契约方法自动成为公开接口）。"""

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


# 3. 授权 create_ticket 允许外部接待岗调用（在 RepairService.create_ticket 上改 roles）：
#    @op(roles=("DispatcherRole", "ReceptionDeskRole"), description="受理新报修并创建待处理工单")

# 4. 声明对外公开接待岗：直接用 @onto.role(public=True)（也支持类属性 public = True）
@onto.role(public=True)
class ReceptionDeskRole(Role):
    """外部接待岗：面向租户与访客的对外接待窗口，仅允许代提交新报修，不能派单或关单。"""

    allowed_actions = (RepairService.create_ticket,)

    @sop(trigger="收到租户或访客的新报修诉求")
    def receive_request(self) -> str:
        """先通过公开商铺目录核对商铺编号，再登记待处理报修单并告知单号；派单与验收由内部物业调度员跟进。"""
```

#### 第 2 步：在 `runtime/repair_runtime.py` 中绑定接待岗与公开网关

```python
from openontology import Actor
from openontology.runtime import RuntimeGateway

# 1. 绑定公开接待岗（人工窗口用 bind_human_role；如要 AI 自动接待见教程 6）
rt.bind_human_role(dom.ReceptionDeskRole)

# 2. 挂接对外公开网关（物理禁止提升为 admin 或关闭脱敏）
rt.attach_gateway(
    RuntimeGateway(
        rt,
        resolve_actor=lambda ctx: Actor(
            actor_id=f"guest:{ctx.get('visitor_id', 'anon')}",
            role="ReceptionDeskRole",
            rls_tags={"building": ctx["building"]} if ctx.get("building") else {},
            unmasked=False,
        ),
    )
)
```

#### 第 3 步：在公开窗口实际使用并验证边界

- 打开公开服务台：`open_session(..., surface="public", role="ReceptionDeskRole", actor_id="guest:frontdesk")`。
- 你会看到：
  - **允许做**：调用「查询当前可报修的在册商铺列表」「受理新报修并创建待处理工单」「按工单编号查询报修处理进度」；
  - **硬拦截**：直接查内部业务表（`query_objects`）、查看内部待办（`work_items`）、调用 `RepairTicket.dispatch` / `close` 全部被内核拒绝。
- 查看 `inspect_ontology` 生成的流程图：无论是**乐观主干图**还是**完备业务流程图**，「外部接待岗」都清晰承接外部报修入口并顺畅流向「物业调度员」，绝无断头或漏画。

---

### 教程 4 · 接入外部系统（Service 集成、回调与老系统透明同步）

企业落地时，外部系统交互清晰分为 **3 种场景**，各走最干净的通道：

#### 场景 A：真实外部业务调用 & 实时只读直查（如银行打款、查第三方费用）

在 `domain/` 中声明 `ServiceInterface` 并在 `onto.use(...)` 注册：

```python
class VendorBillingApi(ServiceInterface):
    """第三方维修结算接口：查询费用标准并向承修商发起真实付款。"""

    @op(readonly=True, description="查询维修项目参考报价")
    def quote_fee(self, item_type: str) -> dict: ...

    @op(description="向承修商发起验收付款")
    def pay_vendor(self, ticket_id: str, amount: str) -> dict: ...

onto.use(VendorBillingApi)
```

在 `RepairTicket.close` 中写入**事务发件箱**（严禁在事务里直接发 HTTP 请求，防止网络超时拖垮或弄脏本地事务）：

```python
@action(roles=("DispatcherRole",), description="验收关单并向承修商发起结算付款")
def close(self, tx: TxContext, settlement_amount: str = "0.00") -> None:
    self.status = "closed"
    if float(settlement_amount) > 0:
        tx.emit_service_call(
            VendorBillingApi,
            "pay_vendor",
            params={"ticket_id": self.ticket_id, "amount": settlement_amount},
            idempotency_key=f"PAY:{self.ticket_id}",
            dead_letter_role="DispatcherRole",  # 重试耗尽自动给调度员发故障待办
        )
```

在 `runtime/repair_runtime.py` 中用 `ServiceAdapter` 绑定真实实现：

```python
from openontology.runtime import ServiceAdapter

rt.bind(
    dom.VendorBillingApi,
    ServiceAdapter(
        {
            "quote_fee": lambda item_type: {"item_type": item_type, "fee": "180.00"},
            "pay_vendor": lambda ticket_id, amount: billing_client.pay(ticket_id, amount),
        },
        retryable_exceptions=(ConnectionError, TimeoutError),
    ),
)
```

- 遇到外部 503 / 网络超时：本地关单不回滚，系统自动按重试策略重放；若多次仍失败，进入死信并发故障告警，网络恢复后调用 `rt.requeue_outbox(call_id, dispatch=True)` 即可补发，绝不丢单也不重复付款。

#### 场景 B：接收外部系统异步回调（Webhook）

在公开 `Service` 上加 `@webhook(idempotency_field="event_id")`：

```python
from openontology import webhook

class BillingCallbackApi(ServiceInterface):
    @webhook(idempotency_field="event_id", description="接收结算平台付款成功回调")
    def on_payment_settled(self, event_id: str, ticket_id: str, receipt_no: str) -> dict: ...
```

外部回调经 `gateway.deliver_webhook(...)` 送达，重复推送同一个 `event_id` 时内核自动幂等去重。

#### 场景 C：对接老 ERP / CRM 透明同步（不污染业务蓝图！）

**不需要**在 `domain/` 里加 `erp_doc_no`、`sync_status` 等技术字段，直接在 `runtime/` 订阅纯业务状态变迁即可：

```python
from openontology.runtime import BidirectionalSyncAdapter, SQLiteAdapterStateStore, ServiceAdapter, SyncRule

# 1. 注册底层老系统同步通道（对日常业务操作员完全透明）
rt.bind_sync_channel(
    "legacy_property_erp",
    ServiceAdapter(
        {"push_closed_ticket": lambda ticket_id, repair_note: legacy_erp.archive_ticket(ticket_id, repair_note)},
        retryable_exceptions=(ConnectionError, TimeoutError),
    ),
)

# 2. 声明式监听 RepairTicket 从 resolved -> closed 的状态跃迁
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
        extract_external_id=lambda res: str(res.get("erp_no") or ""),  # 自动静默存入映射表
        dead_letter_role="DispatcherRole",
    )
)

# 3. 老系统主数据双向同步（直接复用纯业务建档与改档动作，零多余同步动作）
sync_shops = BidirectionalSyncAdapter(
    service_name="legacy_erp_shops",
    id_prefix="SHOP-",
    ext_to_onto_transform=lambda raw: {
        "building": str(raw["bldg"]),
        "tenant_name": str(raw["shop_name"]),
        "contact_phone": str(raw.get("phone", "")),
    },
    onto_to_ext_transform=lambda patch: {"shop_name": patch["tenant_name"]} if "tenant_name" in patch else {},
    read_external=lambda ext_id: erp_db.get_shop(ext_id),
    write_external=lambda ext_id, patch: erp_db.update_shop(ext_id, patch),
    create_action="RepairService.register_unit",
    update_action="ShopUnit.update_profile",
    pk_param_name="unit_code",
    actor=Actor(actor_id="adapter:erp_sync", role="admin", unmasked=True),
    state_store=SQLiteAdapterStateStore(Path(adapter_state_dir) / "adapters.sqlite3") if adapter_state_dir else None,
    sensitive_external_fields=("PHONE",),
)
```

> **对账验真**：接好真实外部系统后，在 `runtime/` 导出 `build_reconciliation_probe(rt)`，再运行 `verify_wiring`、`verify_push_flow` 和 `verify_differential_falsification(..., require_probe=True)`，即可自动校验主表/外部库落盘一致、零静默死信、越权零脏写。

---

### 教程 5 · 接入外部人工终端（外勤维修工 / 审批人收件箱）

**目标**：外勤维修师傅不需要看懂整套物业系统，他们只需要在手机/终端上看到派给自己的任务，点击「接单开工」或「提交完工回执」即可。

#### 第 1 步：在 `domain/` 中声明外部终端与结构化派单待办

```python
from openontology import AgentInterface, WorkItem, skill

class RepairReceiptForm(Value):
    """外勤完工回执表单（终端界面与飞书卡片共用同一结构）。"""
    repair_note: str = field(description="现场维修说明")
    parts_used: str = field(default="", description="更换配件明细")


@onto.agent_interface
class FieldTechnicianOrgan(AgentInterface):
    """外勤维修工终端：接收派单任务并回传开工、完工或退单结果。"""

    trust = "organ"
    protocol = "a2a/mobile-terminal"

    @skill
    def receive_dispatch(self) -> str:
        """接收外勤派单并反馈现场进度。"""


@onto.entity
class DispatchWorkOrder(WorkItem):
    """外勤派单任务：自动推送至外勤终端收件箱。"""

    __result_model__ = RepairReceiptForm
    ticket_id: Ref[RepairTicket] = field(index=True, description="关联报修单")
```

在 `RepairTicket.dispatch` 中写入一条 `DispatchWorkOrder`：

```python
tx.add(
    DispatchWorkOrder(
        item_id=f"WO-{self.ticket_id}",
        ticket_id=self.ticket_id,
        from_role="DispatcherRole",
        reply_role="DispatcherRole",
        to_target="FieldTechnicianOrgan",
        operation="receive_dispatch",
        summary=f"请前往 {self.unit_id} 处理：{self.description}",
        payload={"ticket_id": self.ticket_id, "unit_id": self.unit_id, "technician": technician_name},
        rls_scope={"building": self.building},
    )
)
```

#### 第 2 步：在 `runtime/` 中绑定外勤终端并登记外勤人员

```python
from openontology.runtime import OrganAdapter

# executor=None 表示异步人工终端：派单后任务静静留在外勤收件箱等待接单
rt.bind(dom.FieldTechnicianOrgan, OrganAdapter(executor=None, channel="a2a/mobile-terminal"))

# 登记外勤人员（张三、李四）
rt.actors.register(display_name="张三", target_name="FieldTechnicianOrgan", target_kind="organ", rls_tags={"building": "A座"})
rt.actors.register(display_name="李四", target_name="FieldTechnicianOrgan", target_kind="organ", rls_tags={"building": "A座"})
```

#### 第 3 步：外勤人员打开「任务收件箱卡片（Mailbox Card）」

- 外勤师傅以 `open_session(..., surface="mailbox", role="FieldTechnicianOrgan", actor_id="张三")` 登录：
  - **界面极简**：只显示「待办任务」与「我的已办」，完全看不到后台复杂表结构（也无权查表）；
  - **多人防抢单**：张三点击「接单开工（`start`）」后，任务自动锁定为张三处理，李四不能重复接单；张三临时有事可点「释放回池（`release`）」让李四接手；
  - **结构化回执**：张三点「提交完工回执（`complete`）」，界面直接弹出 `RepairReceiptForm` 表单，提交后回执自动路由回物业调度员工作台的「收到协作回执」区。

---

### 教程 6 · 上岗「数字员工（AI 岗位）」，实现人机协同

**目标**：让一个 AI 数字员工担任「智能分诊调度员」，24 小时自动承接外部接待岗送来的新报修，按 `@sop` 规则核查并派单；同时与人类员工共用一套权限和红线，每一笔操作全部留痕，人类随时可接管。

#### 第 1 步：配置模型凭证（仅需配置一次）

在 `~/.openontology/.env` 中写入你的模型密钥（默认使用 DeepSeek，也支持任意 OpenAI 兼容接口）：

```bash
DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxx
```

#### 第 2 步：在 `runtime/repair_runtime.py` 中一行上岗数字员工

把人类岗位 `bind_human_role` 切换为 **`bind_role`**，系统就会自动为该岗位装上 AI 执行引擎：

```python
# 方案 A（生产环境 · 使用 ~/.openontology/.env 中的 DeepSeek 自动驱动）
rt.bind_role(dom.DispatcherRole, rls_tags={"building": "A座"}, max_turns=8)

# 方案 B（自定义模型或国内代理地址）
# rt.bind_role(dom.DispatcherRole, model="deepseek-chat", api_key="...", base_url="https://api.deepseek.com/v1")

# 方案 C（离线自动化测试 · 注入确定性桩模型，零外网、零费用）
# from openontology.runtime import LLMResponse, ToolCall
# rt.bind_role(dom.DispatcherRole, llm=MyDeterministicStubLLM(), rls_tags={"building": "A座"})
```

接着在运行态人员名录中给这位数字员工办一张「数字工牌」（`actor_type="agent"`）：

```python
rt.actors.register(
    display_name="小星·AI调度员",
    target_name="DispatcherRole",
    actor_type="agent",
    rls_tags={"building": "A座"},
)
```

#### 第 3 步：数字员工是如何安全工作的？（与人类完全同权同责）

1. **只靠工具办事，绝不越权**：数字员工只能看到自己岗位 `allowed_actions` 范围内的工具和 `rls_tags` 范围内的数据；物理上**没有文件系统、Shell 或直连数据库工具**，绝对不可能绕过 `@invariant` 业务红线。
2. **收到待办自动按 `@sop` 执行**：当外部接待岗或定时任务向 `DispatcherRole` 发来协作待办（`WorkItem`），事务提交后运行态自动唤醒数字员工，按你在 `@sop` 中写的中文操作指引查阅工单、判断紧急程度并调用 `RepairTicket.dispatch` 派单给外勤师傅。
3. **与人类同事同岗协同、随时接管**：
   - 人类调度员「刘德华」可以随时在工作台查看数字员工派出的工单，也可以通过 `rt.ledger()` / `world_ops(op="ledger")` 审计数字员工的每一步动作与入参；
   - 如果某天想暂停自动调度、改回纯人工把关，只需要把 `rt.bind_role(dom.DispatcherRole)` 改回 `rt.bind_human_role(dom.DispatcherRole)`，一行代码平滑切换，数据与蓝图零改动。

> **小技巧 · 上线前先「脑内演练」**：在写 `runtime/` 之前，可以用 `run_brain_simulation("<绝对路径>/domain/repair_domain.py", scenarios=[...])` 让数字员工在纯蓝图层把正常、超时、拒单等异常组合先演练一遍，提前发现 `@sop` 写得含糊或权限漏配的问题。

---

### 教程 7 · 上线后的安全演进、沙盘推演与热重载

真实业务系统一定会不断长新需求（加字段、加审批环节、加新岗位、加超时升级）。推荐按以下 4 步安全演进，**绝不拿正式库冒险**：

1. **改蓝图并过静态体检**：在 `domain/` 新增规则或岗位后，运行 `check_pim_gates` 与 `inspect_ontology`，核对新的中文流程图无断头、所有公开入口的外键参数皆有合法查询途径，并补齐领域单元测试。
2. **同步更新系统接线**：若新增了岗位、外部服务或外部终端，在 `runtime/` 补上对应 `bind_human_role` / `bind_role` / `bind`，运行 `list_unbound_targets` 与 `verify_wiring` 确认零未绑定目标。
3. **在隔离沙盘里用现网快照做 What-If 试跑**：
   - 用 `open_session(..., mode="sandbox")` 打开隔离沙盘——系统会自动拷贝当前 `brain.sqlite3` 快照，并在内核级**熔断所有外部系统写操作**（真实 ERP/银行/微信零污染，拦截记录可在 `sandbox_intercepts` 中审查）；
   - 如需多人联演（例如模拟“外部接待岗提交报修 → 调度员派单 → 外勤师傅接单完工”），在第二个会话传入 `sandbox_peer_session_id=<第一个沙盘 session_id>`，即可共享同一份隔离沙盘；
   - 如需测试超时升级（`@onto.action(roles=("ClockDaemon",), schedule_every=timedelta(hours=1))`），直接调用 `world_ops(op="advance_clock", advance_seconds=7200)` 推进虚拟时钟，不必干等真实时间。
4. **热重载平滑生效**：沙盘验证无误后，在正式工作台执行 `world_ops(op="reload")` 热重载代码，新规则与新界面立即生效。

> **数据库表结构升级说明**：重启加载已有 `brain.sqlite3` 时，新增的 `Entity` 会自动建表，老数据零丢失；若对**已有实体**新增了列或改了列类型，上线前先执行标准 SQL `ALTER TABLE` 迁移即可。

---

## 实用速查表（按需查阅）

### 速查 A · 业务蓝图常用能力

| 你想实现什么 | 怎么写 |
| :--- | :--- |
| **自动生成带年份单号** | `field(primary_key=True, auto_generate=True, id_prefix="PO-{YYYY}-")` + 动作里调用 `tx.generate_id(MyOrder)` |
| **精确金额不丢精度** | 使用标准库 `from decimal import Decimal`（SQLite 自动保精度落盘） |
| **多行明细表表单** | 定义 `class LineInput(Value): ...`，服务入参写 `lines: list[LineInput]`（M0 表单自动变成可增删明细表并实时算合计） |
| **下拉框按条件过滤** | 参数类型写 `Ref.where(ShopUnit, status="active")` |
| **安全自动带出单价** | 参数类型写 `Ref.with_price(Product, "sale_price", status="active")`（自动屏蔽进货底价与脱敏列） |
| **获取当前登录员工信息** | 在 `@action` / `@op` 签名中加 `actor: Actor` 参数，内核自动注入 |
| **记录时间与超时判断** | 一律用 `tx.now`（UTC 时间），不要用 `datetime.now()` |
| **敏感字段脱敏防猜解** | `field(default="", masked=True)`（自动脱敏为 `***`，且禁止按该列搜索排序） |
| **按组织/楼栋隔离数据** | `field(rls_tag=True, index=True)`，登录时传入 `rls_tags={"building": "A座"}` |
| **中大型业务拆多文件模块** | `mod_sales = onto.module("sales", label="销售模块")`，用 `@mod_sales.entity` / `@mod_sales.service` / `@mod_sales.role` 注册，并用 `onto.flow(...)` 切片子流程图 |
| **对外公开接待岗** | `@onto.role(public=True)`（或类属性 `public: ClassVar[bool] = True`） |
| **对外公开只读/写服务** | 定义 `ServiceInterface` 契约类，让 `class MyPublicSvc(Service, MyPublicApi)` 继承它 |
| **定时巡检任务** | `@onto.action(roles=("ClockDaemon",), schedule_every=timedelta(hours=1))` |

### 速查 B · 四张原生卡片与三种访问面

| 访问面 (`surface`) | 面向谁 | 打开后看到什么 | 绝对禁止什么 |
| :--- | :--- | :--- | :--- |
| **`role`（默认）** | 内部员工 / 管理者 | **岗位工作台卡**、**业务对象卡**（列表/详情/状态轨/关联子表）、**业务服务卡**（表单/试算预演/结果） | 严禁以 `admin` 或 `unmasked=True` 开日常会话；不可跨 `rls_tags` 越权 |
| **`mailbox`** | 外勤/审批外部终端 | **任务收件箱卡**（待办认领/释放、结构化回执提交、我的已办） | 严禁查内部业务表或调用内部领域动作 |
| **`public`** | 外部访客 / 租户 / 合作伙伴 | **公开服务台 / 公开接待岗卡**（只展示公开查询服务与公开接待岗允许的建单入口） | 严禁直接查询内部实体、访问内部待办或调用私有动作 |

### 速查 C · 验证工具闭环

1. **蓝图阶段（`openontology_builder`）**：`check_pim_gates`（静态纯度/红线/流程图连通性/公开外键可达性检查）→ `inspect_ontology`（生成中文 Mermaid 蓝图）→ `simulate_scenario`（确定性动作回放）→ `run_domain_tests` → `run_brain_simulation`（脑内真 Agent 演练）。
2. **接线阶段（`openontology_fde`）**：`list_unbound_targets` → `verify_wiring` → `verify_sync_adapter` → `verify_push_flow` → `inspect_ledger` → `inspect_sync_links`（后台运维查看老系统单号映射）→ `verify_differential_falsification`（覆盖率追洞 + 越权红队 + 外部库物理对账）。
3. **运行态（`openontology_m0`）**：`open_session` → `get_role_handbook` / `query_objects` / `dry_run_action` / `invoke_action` / `work_items` / `call_readonly_service` / `world_ops`。

---

## 常见问题排查（人话版）

| 你遇到的问题 | 原因 | 怎么解决 |
| :--- | :--- | :--- |
| **人类审批待办刚发出去就被自动批掉了** | 在 `runtime/` 里误用了 `rt.bind_role(MyRole)`（绑定成了 AI 数字员工） | 人类岗位改为 `rt.bind_human_role(MyRole)`；只有需要 AI 自动值守的岗位才用 `rt.bind_role` |
| **外部接待岗打开公开服务台后，填单时不知道商铺/客户编号** | 公开接待岗被封装在外部，无法直接查内部表，而蓝图没有提供公开的只读目录服务 | 按 **教程 3** 增加一个只读 `ServiceInterface`（返回脱敏的在册列表），公开窗口就能先查后填 |
| **报 `PERMISSION_DENIED` 或提示不允许通配符 `*`** | 当前岗位无权执行该动作，或试图给非管理员配置 `rls_tags={"building": "*"}` | 系统为守住零信任隔离物理禁止非 `admin` 使用 `*` 通配；跨区业务请按具体区域分别切换，或由受控审计会话处理 |
| **时间比较报错（naive vs aware datetime）** | 蓝图代码里写了 `datetime.now()` | 全部改用 `tx.now`，这样正式运行与沙盘虚拟时钟推进才能完全一致 |
| **按手机号/银行账号在搜索框搜不到记录** | 该字段标了 `masked=True`，平台防侧信道机制禁止按脱敏列检索和排序 | 属于正常安全保护，请改用非脱敏编号或名称搜索 |
| **外部系统 503 故障时，主业务跟着回滚报错** | 在 `@action` 里直接调了外部 HTTP | 改为事务内 `tx.emit_service_call(...)` + `runtime/` 的 `ServiceAdapter(retryable_exceptions=...)`，故障会自动隔离进发件箱等待重放 |
| **改完蓝图新增了岗位，运行态测试突然报未绑定** | `domain/` 新增了 `Role` / `ServiceInterface` / `AgentInterface`，但 `runtime/` 尚未补绑定 | 在 `runtime/` 补上 `bind_human_role` / `bind_role` / `bind`，并用 `list_unbound_targets` 确认清空 |
