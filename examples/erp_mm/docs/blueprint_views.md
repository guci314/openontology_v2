# 企业物料管理、采购与三单校验（ERP MM）（`erp_mm`）确定性业务蓝图

> 由 OpenOntology v4 内核确定性投影生成（SHA-256: `d61e0596ba5041a8`）。

## 视图：`service_boundary`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph CORE["业务系统核心 · 采购验收质量门禁与应付…"]
        INT_S_ProcurementService["⚙ 采购质量门禁与应付…（内部服务）"]
        INT_R_Buyer["👤 采购员岗位（内部岗位 · 1 条指引）"]
        INT_R_ProcurementManager["👤 采购经理岗位<br/>（内部岗位 · 1 条指引）"]
        INT_R_QualityInspector["👤 质检员岗位（内部岗位 · 1 条指引）"]
        INT_R_Finance["👤 应付会计岗位<br/>（内部岗位 · 1 条指引）"]
        DOM_CORE[("📦 领域模型<br/>供应商主档 · 质量政策参数档<br/>采购订单单据 · 应付台账分录 等5类<br/>2 条业务红线")]
    end
    subgraph OUTBOUND["外部依赖 · 系统与协作者"]
        EXT_A_SupervisorTerminal["🤝 外部质量总监终端（外部对手方）"]
    end
    INT_S_ProcurementService -->|派单：外部质量总监…| EXT_A_SupervisorTerminal
    INT_S_ProcurementService --> DOM_CORE
    INT_R_Buyer -->|调用| INT_S_ProcurementService
    INT_R_Buyer -->|操作| DOM_CORE
    INT_R_ProcurementManager -->|调用| INT_S_ProcurementService
    INT_R_ProcurementManager -->|操作| DOM_CORE
    INT_R_ProcurementManager -.->|委派| INT_R_Buyer
    INT_R_QualityInspector -->|调用| INT_S_ProcurementService
    INT_R_QualityInspector -->|操作| DOM_CORE
    INT_R_Finance -->|调用| INT_S_ProcurementService
    INT_R_Finance -->|操作| DOM_CORE
```

## 视图：`domain_model`

```mermaid
classDiagram
    class Supplier["供应商主档"] {
        +文本 供应商编号 [主键]
        +文本 供应商名称
        +小数 授信额度
        +是否 是否列入黑名单
    }
    class QualityPolicy["质量政策参数档"] {
        +文本 质量政策编号 [主键]
        +小数 最低质检合格率
        +小数 总监复核金额阈值
        +小数 结算金额容差
        +是否 启用总监复核
    }
    class PurchaseOrder["采购订单单据"] {
        +文本 采购订单编号 [主键]
        +关联_供应商主档 供应商
        +关联_质量政策参数档 适用质量政策
        +文本 采购物料名称
        +整数 采购数量
        +小数 采购单价
        +小数 订单总金额
        +文本 订单状态
        +时间 提交时间
        +文本 审批人
        +时间 审批时间
        +小数 质检合格率
        +文本 总监复核结论
        +文本 复核待办编号
        +时间 过账时间
    }
    class PayableLedger["应付台账分录"] {
        +文本 应付分录编号 [主键]
        +关联_采购订单单据 来源采购订单
        +关联_供应商主档 供应商
        +小数 入账应付金额
        +小数 已付金额
        +小数 应付余额
        +时间 过账时间
    }
    class DirectorReviewWorkItem["大额订单外部质量总监复核待办"] {
        <<协作待办>>
        +开始处理待办()
        +释放已认领待办()
        +标记待办完成()
        +驳回待办()
        +取消待处理协作待办()
    }
    class DirectorReviewResult["外部质量总监复核回执"] {
        <<回执契约>>
        +文本 采购订单编号
        +文本 复核结论
        +文本 复核意见
    }
    class DomainActions["领域动作"] {
        <<领域动作>>
        +列入供应商黑名单()
        +撤销采购订单()
        +消费总监复核回执()
        +创建采购订单()
        +创建质量政策()
        +审批阈值内订单()
        +否决采购订单()
        +录入质检结论()
        +登记供应商主档()
        +结算过账应付()
        +发起到货质检()
        +提交采购订单()
    }
    class BusinessInvariants["业务红线"] {
        <<业务红线>>
        +红线1 应付台账必须非负且余额自洽。
        +红线2 已审批订单必须留存审批人。
    }
    PurchaseOrder --> Supplier : 供应商
    PurchaseOrder --> QualityPolicy : 适用质量政策
    PayableLedger --> PurchaseOrder : 来源采购订单
    PayableLedger --> Supplier : 供应商
    DirectorReviewWorkItem ..> DirectorReviewResult : 回执契约
```

## 视图：`happy_path.mermaid`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart TB
    HP_START(("● 开始"))
    subgraph HP_LANE_Buyer["👤 采购员岗位"]
        HP_OP_ProcurementService_create_order["⚡ 创建采购订单<br/>初始：草稿"]
        HP_OP_ProcurementService_submit_order["⚡ 提交采购订单<br/>草稿 → 已提交"]
    end
    subgraph HP_LANE_SupervisorTerminal["🤝 外部质量总监终端"]
        HP_RECV_SupervisorTerminal["🤖 外部质量总监终端"]
    end
    subgraph HP_LANE_ProcurementManager["👤 采购经理岗位"]
        HP_OP_ProcurementService_manager_approve["⚡ 审批阈值内订单<br/>已提交 → 已审批"]
        HP_OP_ProcurementService_consume_director_review["⚡ 消费总监复核回执<br/>待总监复核 → 已审批"]
    end
    subgraph HP_LANE_QualityInspector["👤 质检员岗位"]
        HP_OP_ProcurementService_start_inspection["⚡ 发起到货质检<br/>已审批 → 质检中"]
        HP_OP_ProcurementService_record_inspection["⚡ 录入质检结论<br/>质检中 → 质检合格"]
    end
    subgraph HP_LANE_Finance["👤 应付会计岗位"]
        HP_OP_ProcurementService_settle_order["⚡ 结算过账应付<br/>质检合格 → 已结算"]
    end
    HP_END(("● 结束"))
    HP_START --> HP_OP_ProcurementService_create_order
    HP_OP_ProcurementService_create_order --> HP_OP_ProcurementService_submit_order
    HP_OP_ProcurementService_submit_order ==>|异步派单| HP_RECV_SupervisorTerminal
    HP_RECV_SupervisorTerminal -.->|回执推进| HP_OP_ProcurementService_manager_approve
    HP_RECV_SupervisorTerminal -.->|回执推进| HP_OP_ProcurementService_consume_director_review
    HP_OP_ProcurementService_manager_approve --> HP_OP_ProcurementService_start_inspection
    HP_OP_ProcurementService_consume_director_review --> HP_OP_ProcurementService_start_inspection
    HP_OP_ProcurementService_start_inspection --> HP_OP_ProcurementService_record_inspection
    HP_OP_ProcurementService_record_inspection --> HP_OP_ProcurementService_settle_order
    HP_OP_ProcurementService_settle_order --> HP_END
    classDef hpEndNode stroke-width:3px;
    class HP_END hpEndNode;
```

## 视图：`happy_path.omitted_summary`

```mermaid
已省略非主干分支：修改与改派（登记供应商主档、创建采购订单、提交采购订单、创建质量政策、列入供应商黑名单、审批阈值内订单、消费总监复核回执、发起到货质检、录入质检结论、结算过账应付）；作废与异常分支（撤销采购订单、否决采购订单）；基础档案与台账维护（登记供应商主档、创建质量政策）
```

## 视图：`business_process`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    BP_START(("●"))
    subgraph LANE_Buyer["👤 采购员岗位"]
        BP_OP_register_supplier["⚡ 登记供应商主档"]
        BP_OP_create_order["⚡ 创建采购订单"]
        BP_OP_submit_order["⚡ 提交采购订单"]
        BP_OP_cancel_order["⚡ 撤销采购订单"]
        BP_OP_ProcurementService_create_order["⚡ 创建采购订单<br/>初始：草稿"]
        BP_OP_ProcurementService_submit_order["⚡ 提交采购订单<br/>草稿 → 已提交"]
        BP_OP_ProcurementService_cancel_order["⚡ 撤销采购订单<br/>草稿/已提交… → 已撤销"]
        BP_SOP_Buyer["📋 指引：采购员建档下单操作指<br/>引"]
        BP_END_PurchaseOrder_CANCELLED(("结束<br/>已撤销"))
    end
    subgraph LANE_ProcurementManager["👤 采购经理岗位"]
        BP_OP_create_policy["⚡ 创建质量政策"]
        BP_OP_block_supplier["⚡ 列入供应商黑名单"]
        BP_OP_manager_approve["⚡ 审批阈值内订单"]
        BP_OP_manager_reject["⚡ 否决采购订单"]
        BP_OP_consume_director_review["⚡ 消费总监复核回执"]
        BP_OP_ProcurementService_block_supplier["⚡ 列入供应商黑名单"]
        BP_OP_ProcurementService_manager_approve["⚡ 审批阈值内订单<br/>已提交 → 已审批"]
        BP_OP_ProcurementService_manager_reject["⚡ 否决采购订单<br/>已提交 → 已否决"]
        BP_OP_ProcurementService_consume_director_review["⚡ 消费总监复核回执<br/>待总监复核 → 已审批"]
        BP_SOP_ProcurementManager["📋 指引：采购经理审批复核操作<br/>指引"]
        BP_END_PurchaseOrder_REJECTED(("结束<br/>已否决"))
    end
    subgraph LANE_QualityInspector["👤 质检员岗位"]
        BP_OP_start_inspection["⚡ 发起到货质检"]
        BP_OP_record_inspection["⚡ 录入质检结论"]
        BP_OP_ProcurementService_start_inspection["⚡ 发起到货质检<br/>已审批 → 质检中"]
        BP_OP_ProcurementService_record_inspection["⚡ 录入质检结论<br/>质检中/质检不合格 → 质检合格"]
        BP_SOP_QualityInspector["📋 指引：质检员验收作业指引"]
    end
    subgraph LANE_Finance["👤 应付会计岗位"]
        BP_OP_settle_order["⚡ 结算过账应付"]
        BP_OP_ProcurementService_settle_order["⚡ 结算过账应付<br/>质检合格 → 已结算"]
        BP_SOP_Finance["📋 指引：应付会计结算过账指引"]
        BP_END_PurchaseOrder_SETTLED(("结束<br/>已结算"))
    end
    subgraph LANE_SupervisorTerminal["🤝 外部质量总监终端"]
        BP_RECV_SupervisorTerminal_review_order["🤝 外部质量总监终端<br/>外部质量总监复核…"]
    end
    BP_OP_ProcurementService_create_order --> BP_OP_ProcurementService_submit_order
    BP_OP_ProcurementService_create_order --> BP_OP_ProcurementService_cancel_order
    BP_OP_ProcurementService_submit_order --> BP_OP_ProcurementService_manager_approve
    BP_OP_ProcurementService_submit_order --> BP_OP_ProcurementService_manager_reject
    BP_OP_ProcurementService_submit_order --> BP_OP_ProcurementService_cancel_order
    BP_OP_ProcurementService_submit_order --> BP_OP_ProcurementService_consume_director_review
    BP_OP_ProcurementService_manager_approve --> BP_OP_ProcurementService_cancel_order
    BP_OP_ProcurementService_manager_approve --> BP_OP_ProcurementService_start_inspection
    BP_OP_ProcurementService_consume_director_review --> BP_OP_ProcurementService_cancel_order
    BP_OP_ProcurementService_consume_director_review --> BP_OP_ProcurementService_start_inspection
    BP_OP_ProcurementService_start_inspection --> BP_OP_ProcurementService_record_inspection
    BP_OP_ProcurementService_record_inspection --> BP_OP_ProcurementService_settle_order
    BP_OP_ProcurementService_record_inspection --> BP_OP_ProcurementService_cancel_order
    BP_OP_ProcurementService_manager_reject --> BP_END_PurchaseOrder_REJECTED
    BP_OP_ProcurementService_consume_director_review --> BP_END_PurchaseOrder_REJECTED
    BP_OP_ProcurementService_cancel_order --> BP_END_PurchaseOrder_CANCELLED
    BP_OP_ProcurementService_settle_order --> BP_END_PurchaseOrder_SETTLED
    BP_OP_ProcurementService_submit_order ==>|异步派单：外部质量总监…| BP_RECV_SupervisorTerminal_review_order
    BP_RECV_SupervisorTerminal_review_order -.->|回执回报| BP_SOP_Buyer
    BP_SOP_Buyer -.-> BP_OP_register_supplier
    BP_SOP_ProcurementManager -.-> BP_OP_create_policy
    BP_SOP_ProcurementManager -.->|可委派 / SOP| BP_SOP_Buyer
    BP_SOP_QualityInspector -.-> BP_OP_start_inspection
    BP_SOP_Finance -.-> BP_OP_settle_order
    BP_START --> BP_OP_register_supplier
    BP_START --> BP_OP_create_order
    BP_START --> BP_OP_submit_order
    BP_START --> BP_OP_cancel_order
    BP_START --> BP_OP_create_policy
    BP_START --> BP_OP_block_supplier
    BP_START --> BP_OP_manager_approve
    BP_START --> BP_OP_manager_reject
    BP_START --> BP_OP_consume_director_review
    BP_START --> BP_OP_start_inspection
    BP_START --> BP_OP_record_inspection
    BP_START --> BP_OP_settle_order
    BP_START --> BP_OP_ProcurementService_block_supplier
    BP_START --> BP_OP_ProcurementService_create_order
    classDef finalNode stroke-width:3px;
    class BP_END_PurchaseOrder_REJECTED,BP_END_PurchaseOrder_CANCELLED,BP_END_PurchaseOrder_SETTLED finalNode;
```

## 视图：`overview`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph ENT["核心业务实体"]
        E_Supplier["供应商主档<br/>(实体)"]
        E_QualityPolicy["质量政策参数档<br/>(实体)"]
        E_PurchaseOrder["采购订单单据<br/>(实体)"]
        E_PayableLedger["应付台账分录<br/>(实体)"]
        E_DirectorReviewWorkItem["大额订单外部质量总监…<br/>(协作待办)"]
    end
    subgraph SRVS["业务服务"]
        SV_ProcurementService["采购质量门禁与应付结…<br/>(内部服务)"]
    end
    subgraph ROLES["组织岗位"]
        R_Buyer["采购员岗位<br/>(内部岗位 · 1指引)"]
        R_ProcurementManager["采购经理岗位<br/>(内部岗位 · 1指引)"]
        R_QualityInspector["质检员岗位<br/>(内部岗位 · 1指引)"]
        R_Finance["应付会计岗位<br/>(内部岗位 · 1指引)"]
    end
    subgraph AGENTS["外部协作者终端"]
        A_SupervisorTerminal["外部质量总监终端<br/>(外部对手方)"]
    end
    E_PurchaseOrder -->|供应商| E_Supplier
    E_PurchaseOrder -->|适用质量政策| E_QualityPolicy
    E_PayableLedger -->|来源采购订单| E_PurchaseOrder
    E_PayableLedger -->|供应商| E_Supplier
    R_Buyer -->|调用| SV_ProcurementService
    R_ProcurementManager -->|调用| SV_ProcurementService
    R_ProcurementManager -->|派单协作| R_Buyer
    R_QualityInspector -->|调用| SV_ProcurementService
    R_Finance -->|调用| SV_ProcurementService
    SV_ProcurementService -->|派单协作| A_SupervisorTerminal
```

## 视图：`class_diagram`

```mermaid
classDiagram
    class Supplier {
        +str supplier_id [PK]
        +str name
        +Decimal credit_limit
        +bool blocked
    }
    class QualityPolicy {
        +str policy_id [PK]
        +Decimal min_pass_rate
        +Decimal director_review_threshold
        +Decimal tolerance_amount
        +bool require_director_review
    }
    class PurchaseOrder {
        +str order_id [PK]
        +Ref_Supplier supplier_id
        +Ref_QualityPolicy quality_policy_id
        +str material_name
        +int quantity
        +Decimal unit_price
        +Decimal total_amount
        +str status
        +datetime submitted_at
        +str approved_by
        +datetime approved_at
        +Decimal inspection_pass_rate
        +str director_review_result
        +str review_work_item_id
        +datetime settled_at
    }
    class PayableLedger {
        +str entry_id [PK]
        +Ref_PurchaseOrder order_id
        +Ref_Supplier supplier_id
        +Decimal accounted_amount
        +Decimal paid_amount
        +Decimal balance
        +datetime posted_at
    }
    class DirectorReviewWorkItem {
        <<WorkItem>>
        +start()
        +release()
        +complete()
        +reject()
        +cancel()
    }
    class ProcurementService {
        <<Service>>
        +register_supplier()
        +create_policy()
        +block_supplier()
        +create_order()
        +submit_order()
        +manager_approve()
        +manager_reject()
        +consume_director_review()
        +cancel_order()
        +start_inspection()
        +record_inspection()
        +settle_order()
        +order_overview() [readonly]
    }
    class DomainActions {
        <<actions>>
        +block_supplier()
        +cancel_order()
        +consume_director_review()
        +create_order()
        +create_policy()
        +manager_approve()
        +manager_reject()
        +record_inspection()
        +register_supplier()
        +settle_order()
        +start_inspection()
        +submit_order()
    }
    PurchaseOrder --> Supplier : supplier_id
    PurchaseOrder --> QualityPolicy : quality_policy_id
    PayableLedger --> PurchaseOrder : order_id
    PayableLedger --> Supplier : supplier_id
    WorkItem <|-- DirectorReviewWorkItem
```

## 视图：`state_diagrams.PurchaseOrder`

```mermaid
stateDiagram-v2
    state "草稿" as DRAFT
    state "已提交" as SUBMITTED
    state "已撤销" as CANCELLED
    state "已审批" as APPROVED
    state "已否决" as REJECTED
    state "待总监复核" as AWAITING_REVIEW
    state "质检中" as INSPECTING
    state "质检合格" as PASSED
    state "质检不合格" as FAILED
    state "已结算" as SETTLED
    [*] --> DRAFT
    [*] --> AWAITING_REVIEW
    DRAFT --> SUBMITTED : 提交采购订单
    DRAFT --> CANCELLED : 撤销采购…
    SUBMITTED --> APPROVED : 审批阈值…
    SUBMITTED --> REJECTED : 否决采购…
    SUBMITTED --> CANCELLED : 撤销采购…
    AWAITING_REVIEW --> APPROVED : 消费总监…
    AWAITING_REVIEW --> REJECTED : 消费总监…
    AWAITING_REVIEW --> CANCELLED : 撤销采购…
    APPROVED --> INSPECTING : 发起到货…
    APPROVED --> CANCELLED : 撤销采购…
    INSPECTING --> PASSED : 录入质检结论
    INSPECTING --> FAILED : 录入质检结论
    PASSED --> SETTLED : 结算过账应付
    FAILED --> INSPECTING
    FAILED --> CANCELLED : 撤销采购…
    REJECTED --> [*]
    CANCELLED --> [*]
    SETTLED --> [*]
```

## 视图：`state_diagrams.DirectorReviewWorkItem`

```mermaid
stateDiagram-v2
    state "待处理" as OPEN
    state "处理中" as IN_PROGRESS
    state "已完成" as COMPLETED
    state "已退回" as REJECTED
    state "已取消" as CANCELLED
    [*] --> OPEN
    OPEN --> IN_PROGRESS
    OPEN --> COMPLETED
    OPEN --> REJECTED
    OPEN --> CANCELLED
    IN_PROGRESS --> OPEN
    IN_PROGRESS --> COMPLETED
    IN_PROGRESS --> REJECTED
    IN_PROGRESS --> CANCELLED
    COMPLETED --> [*]
    REJECTED --> [*]
    CANCELLED --> [*]
```

## 视图：`value_stream_overview`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    VS_Buyer_PurchaseOrder["👤 采购员岗位<br/>📄 采购订单单据<br/>创建采购订单 · 提交采购<br/>订单 · 撤销采购订单"]
    VS_ProcurementManager_PurchaseOrder["👤 采购经理岗位<br/>📄 采购订单单据<br/>审批阈值内订单 · 否决采<br/>购订单 · 消费总监复核…"]
    VS_QualityInspector_PurchaseOrder["👤 质检员岗位<br/>📄 采购订单单据<br/>发起到货质检 · 录入质检<br/>结论"]
    VS_Finance_PurchaseOrder["👤 应付会计岗位<br/>📄 采购订单单据<br/>结算过账应付"]
    VS_Buyer_PurchaseOrder -->|交接| VS_ProcurementManager_PurchaseOrder
    VS_ProcurementManager_PurchaseOrder -->|交接| VS_Buyer_PurchaseOrder
    VS_ProcurementManager_PurchaseOrder -->|交接| VS_QualityInspector_PurchaseOrder
    VS_QualityInspector_PurchaseOrder -->|交接| VS_Finance_PurchaseOrder
    VS_QualityInspector_PurchaseOrder -->|交接| VS_Buyer_PurchaseOrder
    VS_EXT_SupervisorTerminal["🤝 外部质量总监终端"]
    VS_Buyer_PurchaseOrder ==>|异步派单| VS_EXT_SupervisorTerminal
```

## 视图：`master_data_governance`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph MASTER_GOV["📚 主数据治理（独立于交易主干流）"]
        MG_Supplier["🗂 供应商主档<br/>登记供应商主档"]
        MG_QualityPolicy["🗂 质量政策参数档<br/>创建质量政策"]
    end
```
