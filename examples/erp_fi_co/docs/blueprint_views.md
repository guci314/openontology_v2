# 企业财务总账、管理会计与固定资产（ERP FI/CO/AA）（`erp_fi_co`）确定性业务蓝图

> 由 OpenOntology v4 内核确定性投影生成（SHA-256: `ba92ae2713145386`）。

## 视图：`service_boundary`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph CORE["业务系统核心 · 采购到付款三单匹配与付…"]
        INT_S_ProcureToPayService["⚙ 采购到付款三单匹配…（内部服务）"]
        INT_R_BuyerRole["👤 BuyerRole（内部岗位 · 1 条指引）"]
        INT_R_ApClerkRole["👤 ApClerkRole（内部岗位 · 1 条指引）"]
        INT_R_PaymentOfficerRole["👤 PaymentOfficerRo<br/>le<br/>（内部岗位 · 1 条指引）"]
        DOM_CORE[("📦 领域模型<br/>Supplier · PaymentPolicy<br/>PurchaseOrder · GoodsReceipt 等6类<br/>2 条业务红线")]
    end
    INT_S_ProcureToPayService --> DOM_CORE
    INT_R_BuyerRole -->|调用| INT_S_ProcureToPayService
    INT_R_BuyerRole -.->|委派| INT_R_ApClerkRole
    INT_R_ApClerkRole -->|调用| INT_S_ProcureToPayService
    INT_R_ApClerkRole -.->|委派| INT_R_PaymentOfficerRole
    INT_R_PaymentOfficerRole -->|调用| INT_S_ProcureToPayService
    INT_R_PaymentOfficerRole -.->|委派| INT_R_ApClerkRole
```

## 视图：`domain_model`

```mermaid
classDiagram
    class Supplier {
        +文本 供应商编号 [主键]
        +文本 供应商名称
        +文本 纳税人识别号
        +小数 信用额度
        +时间 建档时间
    }
    class PaymentPolicy {
        +文本 政策编号 [主键]
        +小数 三单金额容差率
        +小数 单笔付款上限
        +是否 付款前必须验收
        +是否 是否生效
    }
    class PurchaseOrder {
        +文本 采购订单号 [主键]
        +关联_Supplier 供应商
        +整数 订购数量
        +小数 订单金额
        +文本 订单状态
        +时间 下发时间
    }
    class GoodsReceipt {
        +文本 收货单号 [主键]
        +关联_PurchaseOrder 采购订单
        +整数 到货数量
        +小数 到货金额
        +是否 是否验收合格
        +时间 到货时间
    }
    class VendorInvoice {
        +文本 发票编号 [主键]
        +关联_PurchaseOrder 采购订单
        +关联_GoodsReceipt 到货验收单
        +小数 发票金额
        +文本 发票状态
        +文本 退回原因
    }
    class PaymentLedger {
        +文本 付款流水号 [主键]
        +关联_VendorInvoice 发票
        +小数 付款金额
        +时间 付款时间
    }
    class BusinessInvariants["业务红线"] {
        <<业务红线>>
        +INVARIANT_VIOLATION inv_no_overpayment
        +INVARIANT_VIOLATION inv_payment_requires_paid_invoice
    }
    PurchaseOrder --> Supplier : 供应商
    GoodsReceipt --> PurchaseOrder : 采购订单
    VendorInvoice --> PurchaseOrder : 采购订单
    VendorInvoice --> GoodsReceipt : 到货验收单
    PaymentLedger --> VendorInvoice : 发票
```

## 视图：`happy_path.mermaid`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    HP_START(("● 开始"))
    subgraph HP_LANE_BuyerRole["👤 BuyerRole"]
        HP_OP_ProcureToPayService_create_po["⚡ 创建采购订单<br/>初始：草稿"]
        HP_OP_ProcureToPayService_close_po["⚡ 关闭采购订单<br/>已收货 → 已关闭"]
        HP_OP_ProcureToPayService_receive_goods["⚡ 登记到货验收"]
    end
    subgraph HP_LANE_ApClerkRole["👤 ApClerkRole"]
        HP_OP_ProcureToPayService_submit_invoice["⚡ 登记供应商发票<br/>初始：待匹配"]
        HP_OP_ProcureToPayService_match_invoice["⚡ 执行三单匹配<br/>待匹配 → 已匹配"]
        HP_OP_ProcureToPayService_approve_invoice["⚡ 审批匹配发票<br/>已匹配 → 已审批"]
    end
    subgraph HP_LANE_PaymentOfficerRole["👤 PaymentOfficerRole"]
        HP_OP_ProcureToPayService_post_payment["⚡ 执行付款入账<br/>已审批 → 已付款"]
    end
    HP_END(("● 结束"))
    HP_START --> HP_OP_ProcureToPayService_close_po
    HP_START --> HP_OP_ProcureToPayService_create_po
    HP_OP_ProcureToPayService_submit_invoice --> HP_OP_ProcureToPayService_match_invoice
    HP_OP_ProcureToPayService_match_invoice --> HP_OP_ProcureToPayService_approve_invoice
    HP_OP_ProcureToPayService_approve_invoice --> HP_OP_ProcureToPayService_post_payment
    HP_OP_ProcureToPayService_close_po --> HP_OP_ProcureToPayService_receive_goods
    HP_OP_ProcureToPayService_receive_goods --> HP_OP_ProcureToPayService_submit_invoice
    HP_OP_ProcureToPayService_create_po --> HP_END
    HP_OP_ProcureToPayService_post_payment --> HP_END
    classDef hpEndNode stroke-width:3px;
    class HP_END hpEndNode;
```

## 视图：`happy_path.omitted_summary`

```mermaid
已省略非主干分支：作废与异常分支（取消采购订单、退回异常发票）；基础档案与台账维护（登记供应商主档、设定付款政策）
```

## 视图：`business_process`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart TB
    BP_START(("●"))
    subgraph LANE_BuyerRole["👤 BuyerRole"]
        BP_OP_ProcureToPayService_create_po["⚡ 创建采购订单<br/>初始：草稿"]
        BP_OP_ProcureToPayService_receive_goods["⚡ 登记到货验收"]
        BP_OP_ProcureToPayService_close_po["⚡ 关闭采购订单<br/>已收货 → 已关闭"]
        BP_OP_ProcureToPayService_cancel_po["⚡ 取消采购订单<br/>草稿/已下发… → 已取消"]
        BP_SOP_BuyerRole["📋 指引：采购员日常操作指引"]
        BP_END_PurchaseOrder_closed(("结束<br/>已关闭"))
        BP_END_PurchaseOrder_cancelled(("结束<br/>已取消"))
    end
    subgraph LANE_ApClerkRole["👤 ApClerkRole"]
        BP_OP_ProcureToPayService_submit_invoice["⚡ 登记供应商发票<br/>初始：待匹配"]
        BP_OP_ProcureToPayService_match_invoice["⚡ 执行三单匹配<br/>待匹配 → 已匹配"]
        BP_OP_ProcureToPayService_approve_invoice["⚡ 审批匹配发票<br/>已匹配 → 已审批"]
        BP_OP_ProcureToPayService_reject_invoice["⚡ 退回异常发票<br/>待匹配/已匹配… → 已退回"]
        BP_SOP_ApClerkRole["📋 指引：应付会计日常操作指引"]
        BP_END_VendorInvoice_rejected(("结束<br/>已退回"))
    end
    subgraph LANE_PaymentOfficerRole["👤 PaymentOfficerRole"]
        BP_OP_ProcureToPayService_post_payment["⚡ 执行付款入账<br/>已审批 → 已付款"]
        BP_SOP_PaymentOfficerRole["📋 指引：付款主管日常操作指引"]
        BP_END_VendorInvoice_paid(("结束<br/>已付款"))
    end
    BP_OP_ProcureToPayService_create_po --> BP_OP_ProcureToPayService_submit_invoice
    BP_OP_ProcureToPayService_receive_goods --> BP_OP_ProcureToPayService_submit_invoice
    BP_OP_ProcureToPayService_create_po --> BP_OP_ProcureToPayService_match_invoice
    BP_OP_ProcureToPayService_create_po --> BP_OP_ProcureToPayService_post_payment
    BP_OP_ProcureToPayService_create_po --> BP_OP_ProcureToPayService_cancel_po
    BP_OP_ProcureToPayService_submit_invoice --> BP_OP_ProcureToPayService_match_invoice
    BP_OP_ProcureToPayService_submit_invoice --> BP_OP_ProcureToPayService_reject_invoice
    BP_OP_ProcureToPayService_match_invoice --> BP_OP_ProcureToPayService_approve_invoice
    BP_OP_ProcureToPayService_match_invoice --> BP_OP_ProcureToPayService_reject_invoice
    BP_OP_ProcureToPayService_approve_invoice --> BP_OP_ProcureToPayService_reject_invoice
    BP_OP_ProcureToPayService_approve_invoice --> BP_OP_ProcureToPayService_post_payment
    BP_OP_ProcureToPayService_close_po --> BP_END_PurchaseOrder_closed
    BP_OP_ProcureToPayService_cancel_po --> BP_END_PurchaseOrder_cancelled
    BP_OP_ProcureToPayService_reject_invoice --> BP_END_VendorInvoice_rejected
    BP_OP_ProcureToPayService_post_payment --> BP_END_VendorInvoice_paid
    BP_SOP_BuyerRole -.-> BP_OP_ProcureToPayService_create_po
    BP_SOP_BuyerRole -.->|可委派 / SOP| BP_SOP_ApClerkRole
    BP_SOP_ApClerkRole -.-> BP_OP_ProcureToPayService_submit_invoice
    BP_SOP_ApClerkRole -.->|可委派 / SOP| BP_SOP_PaymentOfficerRole
    BP_SOP_PaymentOfficerRole -.-> BP_OP_ProcureToPayService_post_payment
    BP_SOP_PaymentOfficerRole -.->|可委派 / SOP| BP_SOP_ApClerkRole
    BP_START --> BP_OP_ProcureToPayService_create_po
    BP_START --> BP_OP_ProcureToPayService_receive_goods
    BP_START --> BP_OP_ProcureToPayService_close_po
    classDef finalNode stroke-width:3px;
    class BP_END_PurchaseOrder_closed,BP_END_PurchaseOrder_cancelled,BP_END_VendorInvoice_rejected,BP_END_VendorInvoice_paid finalNode;
```

## 视图：`overview`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph ENT["核心业务实体"]
        E_Supplier["Supplier<br/>(实体)"]
        E_PaymentPolicy["PaymentPolicy<br/>(实体)"]
        E_PurchaseOrder["PurchaseOrder<br/>(实体)"]
        E_GoodsReceipt["GoodsReceipt<br/>(实体)"]
        E_VendorInvoice["VendorInvoice<br/>(实体)"]
        E_PaymentLedger["PaymentLedger<br/>(实体)"]
    end
    subgraph SRVS["业务服务"]
        SV_ProcureToPayService["采购到付款三单匹配与…<br/>(内部服务)"]
    end
    subgraph ROLES["组织岗位"]
        R_BuyerRole["BuyerRole<br/>(内部岗位 · 1指引)"]
        R_ApClerkRole["ApClerkRole<br/>(内部岗位 · 1指引)"]
        R_PaymentOfficerRole["PaymentOfficerRole<br/>(内部岗位 · 1指引)"]
    end
    E_PurchaseOrder -->|供应商| E_Supplier
    E_GoodsReceipt -->|采购订单| E_PurchaseOrder
    E_VendorInvoice -->|采购订单| E_PurchaseOrder
    E_VendorInvoice -->|到货验收单| E_GoodsReceipt
    E_PaymentLedger -->|发票| E_VendorInvoice
    R_BuyerRole -->|调用| SV_ProcureToPayService
    R_BuyerRole -->|派单协作| R_ApClerkRole
    R_ApClerkRole -->|调用| SV_ProcureToPayService
    R_ApClerkRole -->|派单协作| R_PaymentOfficerRole
    R_PaymentOfficerRole -->|调用| SV_ProcureToPayService
    R_PaymentOfficerRole -->|派单协作| R_ApClerkRole
```

## 视图：`class_diagram`

```mermaid
classDiagram
    class Supplier {
        +str supplier_id [PK]
        +str name
        +str tax_no
        +Decimal credit_limit
        +datetime created_at
    }
    class PaymentPolicy {
        +str policy_id [PK]
        +Decimal tolerance_pct
        +Decimal max_payment_amount
        +bool require_receipt
        +bool active
    }
    class PurchaseOrder {
        +str po_id [PK]
        +Ref_Supplier supplier_id
        +int ordered_qty
        +Decimal total_amount
        +str status
        +datetime issued_at
    }
    class GoodsReceipt {
        +str receipt_id [PK]
        +Ref_PurchaseOrder po_id
        +int received_qty
        +Decimal received_amount
        +bool accepted
        +datetime received_at
    }
    class VendorInvoice {
        +str invoice_id [PK]
        +Ref_PurchaseOrder po_id
        +Ref_GoodsReceipt receipt_id
        +Decimal invoice_amount
        +str status
        +str reject_reason
    }
    class PaymentLedger {
        +str payment_id [PK]
        +Ref_VendorInvoice invoice_id
        +Decimal amount
        +datetime paid_at
    }
    class ProcureToPayService {
        <<Service>>
        +register_supplier()
        +setup_policy()
        +create_po()
        +receive_goods()
        +close_po()
        +cancel_po()
        +submit_invoice()
        +match_invoice()
        +approve_invoice()
        +reject_invoice()
        +post_payment()
        +invoice_board() [readonly]
    }
    PurchaseOrder --> Supplier : supplier_id
    GoodsReceipt --> PurchaseOrder : po_id
    VendorInvoice --> PurchaseOrder : po_id
    VendorInvoice --> GoodsReceipt : receipt_id
    PaymentLedger --> VendorInvoice : invoice_id
```

## 视图：`state_diagrams.PurchaseOrder`

```mermaid
stateDiagram-v2
    state "草稿" as draft
    state "已下发" as issued
    state "已取消" as cancelled
    state "部分到货" as partially_received
    state "已收货" as received
    state "已关闭" as closed
    [*] --> draft
    draft --> issued
    draft --> cancelled : 取消采购…
    issued --> partially_received
    issued --> received
    issued --> cancelled : 取消采购…
    partially_received --> received
    partially_received --> cancelled : 取消采购…
    received --> closed : 关闭采购订单
    closed --> [*]
    cancelled --> [*]
```

## 视图：`state_diagrams.VendorInvoice`

```mermaid
stateDiagram-v2
    state "待匹配" as submitted
    state "已匹配" as matched
    state "已退回" as rejected
    state "已审批" as approved
    state "已付款" as paid
    [*] --> submitted
    submitted --> matched : 执行三单匹配
    submitted --> rejected : 退回异常…
    matched --> approved : 审批匹配发票
    matched --> rejected : 退回异常…
    approved --> paid : 执行付款入账
    approved --> rejected : 退回异常…
    paid --> [*]
    rejected --> [*]
```

## 视图：`master_data_governance`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph MASTER_GOV["📚 主数据治理（独立于交易主干流）"]
        MG_Supplier["🗂 Supplier<br/>登记供应商主档"]
        MG_PaymentPolicy["🗂 PaymentPolicy<br/>设定付款政策"]
    end
```
