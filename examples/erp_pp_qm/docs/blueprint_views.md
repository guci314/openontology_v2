# 企业生产计划、多层 BOM 与质量管理（ERP PP/QM）（`erp_pp_qm`）确定性业务蓝图

> 由 OpenOntology v4 内核确定性投影生成（SHA-256: `73fa73358ac57c73`）。

## 视图：`service_boundary`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph CORE["业务系统核心 · 采购到付款纯 PIM 本体"]
        INT_S_ProcurementService["⚙ 采购付款查询服务（内部服务）"]
        INT_R_PolicyAdminRole["👤 政策管理员（内部岗位 · 1 条指引）"]
        INT_R_BuyerRole["👤 采购员（内部岗位 · 1 条指引）"]
        INT_R_ApproverRole["👤 审批岗（内部岗位 · 1 条指引）"]
        INT_R_QualityRole["👤 质检岗（内部岗位 · 1 条指引）"]
        INT_R_FinanceRole["👤 财务岗（内部岗位 · 1 条指引）"]
        DOM_CORE[("📦 领域模型<br/>采购政策参数 · 采购订单<br/>到货收货单 · 付款台账<br/>2 条业务红线")]
    end
    INT_S_ProcurementService --> DOM_CORE
    INT_R_PolicyAdminRole -->|操作| DOM_CORE
    INT_R_BuyerRole -->|操作| DOM_CORE
    INT_R_BuyerRole -.->|委派| INT_R_ApproverRole
    INT_R_BuyerRole -.->|委派| INT_R_QualityRole
    INT_R_ApproverRole -->|操作| DOM_CORE
    INT_R_QualityRole -->|操作| DOM_CORE
    INT_R_FinanceRole -->|操作| DOM_CORE
```

## 视图：`domain_model`

```mermaid
classDiagram
    class ProcurementPolicy["采购政策参数"] {
        +文本 政策编号 [主键]
        +小数 单一订单审批阈值
        +小数 付款金额容差率
        +是否 到货是否强制质检
        +是否 是否生效
    }
    class PurchaseOrder["采购订单"] {
        +文本 订单编号 [主键]
        +文本 供应商名称
        +小数 订单含税总额
        +文本 审批人工号
        +时间 审批时间
        +文本 单据状态
    }
    class GoodsReceipt["到货收货单"] {
        +文本 收货单编号 [主键]
        +关联_采购订单 对应采购订单
        +整数 实收数量
        +文本 质检状态
    }
    class PaymentLedger["付款台账"] {
        +文本 付款流水号 [主键]
        +关联_采购订单 对应采购订单
        +小数 本次付款金额
        +小数 该订单累计已付金额
        +时间 付款时间
    }
    class DomainActions["领域动作"] {
        <<领域动作>>
        +判定收货质检合格()
        +审批通过采购订单()
        +作废采购订单()
        +结案采购订单()
        +起草采购订单()
        +设定采购政策参数()
        +登记付款台账流水()
        +登记到货收货单()
        +退回采购订单()
        +判定收货质检不合格()
        +退回草稿重新修订()
        +撤销已审批订单()
        +提交采购订单审批()
    }
    class BusinessInvariants["业务红线"] {
        <<业务红线>>
        +INVARIANT_VIOLATION inv_payment_ledger_conservation
        +INVARIANT_VIOLATION inv_purchase_order_integrity
    }
    GoodsReceipt --> PurchaseOrder : 对应采购订单
    PaymentLedger --> PurchaseOrder : 对应采购订单
```

## 视图：`happy_path.mermaid`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart TB
    HP_START(("● 开始"))
    subgraph HP_LANE_BuyerRole["👤 采购员"]
        HP_OP_create_order["⚡ 起草采购订单<br/>初始：草稿"]
        HP_OP_submit_order["⚡ 提交采购订单审批<br/>草稿 → 已提交"]
        HP_OP_register_receipt["⚡ 登记到货收货单<br/>初始：待质检"]
    end
    subgraph HP_LANE_ApproverRole["👤 审批岗"]
        HP_OP_approve_order["⚡ 审批通过采购订单<br/>已提交 → 已审批"]
    end
    subgraph HP_LANE_QualityRole["👤 质检岗"]
        HP_OP_accept_receipt["⚡ 判定收货质检合格<br/>待质检 → 质检合格"]
    end
    subgraph HP_LANE_FinanceRole["👤 财务岗"]
        HP_OP_close_order["⚡ 结案采购订单<br/>已收货 → 已结案"]
    end
    HP_START --> HP_OP_create_order
    HP_OP_create_order --> HP_OP_submit_order
    HP_OP_submit_order --> HP_OP_approve_order
    HP_OP_approve_order --> HP_OP_accept_receipt
    HP_OP_register_receipt --> HP_OP_accept_receipt
    HP_OP_accept_receipt --> HP_OP_close_order
    HP_OP_close_order --> HP_OP_register_receipt
```

## 视图：`happy_path.omitted_summary`

```mermaid
已省略非主干分支：退回与反审（退回草稿重新修订）；作废与异常分支（作废采购订单、退回采购订单、撤销已审批订单、判定收货质检不合格）；基础档案与台账维护（设定采购政策参数、登记付款台账流水）
```

## 视图：`business_process`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    BP_START(("●"))
    subgraph LANE_PolicyAdminRole["👤 政策管理员"]
        BP_SOP_PolicyAdminRole["📋 指引：采购政策参数维护操作<br/>指引"]
    end
    subgraph LANE_BuyerRole["👤 采购员"]
        BP_OP_create_order["⚡ 起草采购订单<br/>初始：草稿"]
        BP_OP_submit_order["⚡ 提交采购订单审批<br/>草稿 → 已提交"]
        BP_OP_revise_order["⚡ 退回草稿重新修订<br/>已退回 → 草稿"]
        BP_OP_cancel_order["⚡ 作废采购订单<br/>草稿/已提交… → 已作废"]
        BP_OP_register_receipt["⚡ 登记到货收货单<br/>初始：待质检"]
        BP_SOP_BuyerRole["📋 指引：采购下单与到货登记操<br/>作指引"]
        BP_END_PurchaseOrder_CANCELLED(("结束<br/>已作废"))
    end
    subgraph LANE_ApproverRole["👤 审批岗"]
        BP_OP_approve_order["⚡ 审批通过采购订单<br/>已提交 → 已审批"]
        BP_OP_reject_order["⚡ 退回采购订单<br/>已提交 → 已退回"]
        BP_OP_revoke_order["⚡ 撤销已审批订单<br/>已审批 → 已作废"]
        BP_SOP_ApproverRole["📋 指引：采购订单审批与撤销操<br/>作指引"]
        BP_END_PurchaseOrder_CANCELLED(("结束<br/>已作废"))
    end
    subgraph LANE_QualityRole["👤 质检岗"]
        BP_OP_accept_receipt["⚡ 判定收货质检合格<br/>待质检 → 质检合格"]
        BP_OP_reject_receipt["⚡ 判定收货质检不合格<br/>待质检 → 质检不合格"]
        BP_SOP_QualityRole["📋 指引：到货质检判定操作指引"]
        BP_END_GoodsReceipt_ACCEPTED(("结束<br/>质检合格"))
        BP_END_GoodsReceipt_REJECTED(("结束<br/>质检不合格"))
    end
    subgraph LANE_FinanceRole["👤 财务岗"]
        BP_OP_record_payment["⚡ 登记付款台账流水"]
        BP_OP_close_order["⚡ 结案采购订单<br/>已收货 → 已结案"]
        BP_SOP_FinanceRole["📋 指引：付款登记与订单结案操<br/>作指引"]
        BP_END_PurchaseOrder_CLOSED(("结束<br/>已结案"))
    end
    BP_OP_create_order --> BP_OP_submit_order
    BP_OP_create_order --> BP_OP_cancel_order
    BP_OP_revise_order --> BP_OP_submit_order
    BP_OP_revise_order --> BP_OP_cancel_order
    BP_OP_submit_order --> BP_OP_cancel_order
    BP_OP_submit_order --> BP_OP_approve_order
    BP_OP_submit_order --> BP_OP_reject_order
    BP_OP_approve_order --> BP_OP_revoke_order
    BP_OP_approve_order --> BP_OP_register_receipt
    BP_OP_approve_order --> BP_OP_accept_receipt
    BP_OP_reject_order --> BP_OP_revise_order
    BP_OP_reject_order --> BP_OP_cancel_order
    BP_OP_register_receipt --> BP_OP_accept_receipt
    BP_OP_register_receipt --> BP_OP_reject_receipt
    BP_OP_accept_receipt --> BP_OP_record_payment
    BP_OP_accept_receipt --> BP_OP_close_order
    BP_OP_cancel_order --> BP_END_PurchaseOrder_CANCELLED
    BP_OP_revoke_order --> BP_END_PurchaseOrder_CANCELLED
    BP_OP_accept_receipt --> BP_END_GoodsReceipt_ACCEPTED
    BP_OP_reject_receipt --> BP_END_GoodsReceipt_REJECTED
    BP_OP_close_order --> BP_END_PurchaseOrder_CLOSED
    BP_SOP_BuyerRole -.-> BP_OP_create_order
    BP_SOP_BuyerRole -.->|可委派 / SOP| BP_SOP_ApproverRole
    BP_SOP_BuyerRole -.->|可委派 / SOP| BP_SOP_QualityRole
    BP_SOP_ApproverRole -.-> BP_OP_approve_order
    BP_SOP_QualityRole -.-> BP_OP_accept_receipt
    BP_SOP_FinanceRole -.-> BP_OP_record_payment
    BP_START --> BP_OP_create_order
    classDef finalNode stroke-width:3px;
    class BP_END_PurchaseOrder_CANCELLED,BP_END_GoodsReceipt_ACCEPTED,BP_END_GoodsReceipt_REJECTED,BP_END_PurchaseOrder_CLOSED finalNode;
```

## 视图：`overview`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph ENT["核心业务实体"]
        E_ProcurementPolicy["采购政策参数<br/>(实体)"]
        E_PurchaseOrder["采购订单<br/>(实体)"]
        E_GoodsReceipt["到货收货单<br/>(实体)"]
        E_PaymentLedger["付款台账<br/>(实体)"]
    end
    subgraph SRVS["业务服务"]
        SV_ProcurementService["采购付款查询服务<br/>(内部服务)"]
    end
    subgraph ROLES["组织岗位"]
        R_PolicyAdminRole["政策管理员<br/>(内部岗位 · 1指引)"]
        R_BuyerRole["采购员<br/>(内部岗位 · 1指引)"]
        R_ApproverRole["审批岗<br/>(内部岗位 · 1指引)"]
        R_QualityRole["质检岗<br/>(内部岗位 · 1指引)"]
        R_FinanceRole["财务岗<br/>(内部岗位 · 1指引)"]
    end
    E_GoodsReceipt -->|对应采购订单| E_PurchaseOrder
    E_PaymentLedger -->|对应采购订单| E_PurchaseOrder
    R_BuyerRole -->|派单协作| R_ApproverRole
    R_BuyerRole -->|派单协作| R_QualityRole
```

## 视图：`class_diagram`

```mermaid
classDiagram
    class ProcurementPolicy {
        +str policy_id [PK]
        +Decimal approval_threshold
        +Decimal payment_tolerance_rate
        +bool require_inspection
        +bool active
    }
    class PurchaseOrder {
        +str order_id [PK]
        +str supplier_name
        +Decimal total_amount
        +str approved_by
        +datetime approved_at
        +str status
    }
    class GoodsReceipt {
        +str receipt_id [PK]
        +Ref_PurchaseOrder order_id
        +int received_qty
        +str status
    }
    class PaymentLedger {
        +str payment_id [PK]
        +Ref_PurchaseOrder order_id
        +Decimal amount
        +Decimal cumulative_paid
        +datetime paid_at
    }
    class ProcurementService {
        <<Service>>
        +order_payment_summary() [readonly]
    }
    class DomainActions {
        <<actions>>
        +accept_receipt()
        +approve_order()
        +cancel_order()
        +close_order()
        +create_order()
        +create_policy()
        +record_payment()
        +register_receipt()
        +reject_order()
        +reject_receipt()
        +revise_order()
        +revoke_order()
        +submit_order()
    }
    GoodsReceipt --> PurchaseOrder : order_id
    PaymentLedger --> PurchaseOrder : order_id
```

## 视图：`state_diagrams.PurchaseOrder`

```mermaid
stateDiagram-v2
    state "草稿" as DRAFT
    state "已提交" as SUBMITTED
    state "已作废" as CANCELLED
    state "已审批" as APPROVED
    state "已退回" as REJECTED
    state "已收货" as RECEIVED
    state "已结案" as CLOSED
    [*] --> DRAFT
    DRAFT --> SUBMITTED : 提交采购订单审批
    DRAFT --> CANCELLED : 作废
    SUBMITTED --> APPROVED : 审批通过采购订单
    SUBMITTED --> REJECTED : 退回采购订单
    SUBMITTED --> CANCELLED : 作废
    APPROVED --> RECEIVED : 判定收货质检合格
    APPROVED --> CANCELLED : 撤销已审…
    REJECTED --> DRAFT : 退回草稿重新修订
    REJECTED --> CANCELLED : 作废
    RECEIVED --> CLOSED : 结案采购订单
    CLOSED --> [*]
    CANCELLED --> [*]
```

## 视图：`state_diagrams.GoodsReceipt`

```mermaid
stateDiagram-v2
    state "待质检" as PENDING
    state "质检合格" as ACCEPTED
    state "质检不合格" as REJECTED
    [*] --> PENDING
    PENDING --> ACCEPTED : 判定收货质检合格
    PENDING --> REJECTED : 判定收货质检不…
    ACCEPTED --> [*]
    REJECTED --> [*]
```

## 视图：`master_data_governance`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph MASTER_GOV["📚 主数据治理（独立于交易主干流）"]
        MG_ProcurementPolicy["🗂 采购政策参数<br/>设定采购政策参数"]
    end
```
