# 政府财政专项资金申报、评审与国库拨付治理（`fiscal_grant`）确定性业务蓝图

> 由 OpenOntology v4 内核确定性投影生成（SHA-256: `e11c54b20116f74f`）。

## 视图：`service_boundary`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph INBOUND["对外提供 · 服务窗口"]
        PUB_S_PublicPortal["⚡ 对外公开公示查询门户（只读服务）<br/>查询项目公示…"]
    end
    subgraph CORE["业务系统核心 · 政府财政专项资金申报…"]
        INT_S_GrantService["⚙ 财政专项资金全生命…（内部服务）"]
        INT_R_PolicyAdminRole["👤 财政业务处室政策<br/>制…<br/>（内部岗位 · 1 条指引）"]
        INT_R_AcceptanceRole["👤 财政受理初审岗<br/>（内部岗位 · 1 条指引）"]
        INT_R_ReviewOrganizerRole["👤 评审组织与计票岗<br/>（内部岗位 · 1 条指引）"]
        INT_R_ApprovalRole["👤 批复与公示管理岗<br/>（内部岗位 · 1 条指引）"]
        INT_R_GROUP["👤 其他业务岗位（4个）<br/>绩效核查岗 · 追缴<br/>执行岗 · 国库支…"]
        DOM_CORE[("📦 领域模型<br/>财政专项资金政策参数实体 · 财政专项资金立项项目主档<br/>密封投标/申报密文信封 · 开标后公开投标信息 等8类<br/>2 条业务红线")]
    end
    subgraph OUTBOUND["外部依赖 · 系统与协作者"]
        EXT_S_TreasuryPaymentApi["🔌 国库集中支付系统接口（外部系统）"]
        EXT_S_ExpertPoolApi["🔌 专家库管理系统接口（外部只读）"]
        EXT_A_ExpertTerminal["🤝 评审专家终端（外部对手方）"]
        EXT_A_ApplicantTerminal["🤝 申报单位经办人终端（外部对手方）"]
    end
    INT_S_GrantService -->|派单：专家提交实名…| EXT_A_ExpertTerminal
    INT_S_GrantService ==>|异步外发：发送支付指令| EXT_S_TreasuryPaymentApi
    INT_S_GrantService -->|协作：确认支付| INT_R_GROUP
    INT_S_GrantService --> DOM_CORE
    PUB_S_PublicPortal --> DOM_CORE
    INT_R_PolicyAdminRole -->|调用| INT_S_GrantService
    INT_R_AcceptanceRole -->|调用| INT_S_GrantService
    INT_R_ReviewOrganizerRole -->|调用| INT_S_GrantService
    INT_R_ApprovalRole -->|调用| INT_S_GrantService
    INT_R_GROUP -->|调用| INT_S_GrantService
```

## 视图：`domain_model`

```mermaid
classDiagram
    class GrantPolicy["财政专项资金政策参数实体"] {
        +文本 政策编号 [主键]
        +文本 政策名称
        +整数 评审专家法定人数下限
        +小数 单笔拨付上限
        +小数 法定配套资金比例
        +文本 政策状态
        +时间 生效时间
    }
    class TenderProject["财政专项资金立项项目主档"] {
        +文本 项目编号 [主键]
        +关联_财政专项资金政策参数实体 适用政策
        +文本 申报单位
        +文本 项目名称
        +小数 批复总额
        +小数 已支付金额
        +小数 冻结金额
        +文本 项目状态
    }
    class SealedBid["密封投标/申报密文信封"] {
        +文本 密封件编号 [主键]
        +关联_财政专项资金立项项目主档 所属项目
        +文本 管理机构 [数据范围]
        +文本 密封载荷 [脱敏]
        +文本 密封状态
    }
    class OpenedBid["开标后公开投标信息"] {
        +文本 开标记录编号 [主键]
        +关联_财政专项资金立项项目主档 所属项目
        +文本 投标单位
        +小数 报价金额
        +时间 开标时间
    }
    class ExpertScore["专家评审评分记录"] {
        +文本 评分编号 [主键]
        +关联_财政专项资金立项项目主档 所属项目
        +文本 专家编号
        +小数 评分
        +是否 是否回避
        +是否 是否有效
        +文本 评分状态
    }
    class BudgetLedger["预算额度与拨付台账"] {
        +文本 台账编号 [主键]
        +关联_财政专项资金立项项目主档 所属项目
        +文本 台账类型
        +小数 金额
        +文本 额度版本号
        +时间 记账时间
    }
    class ExpertRecusalWorkItem["专家回避声明待办"] {
        <<协作待办>>
        +开始处理待办()
        +释放已认领待办()
        +标记待办完成()
        +驳回待办()
        +取消待办()
    }
    class PaymentReviewWorkItem["国库支付复核待办"] {
        <<协作待办>>
        +开始处理待办()
        +释放已认领待办()
        +标记待办完成()
        +驳回待办()
        +取消待办()
    }
    class Value {
        <<回执契约>>
    }
    class BusinessInvariants["业务红线"] {
        <<业务红线>>
        +红线1 预算额度守恒：已支付+冻结不得超过批复总额。
        +红线2 评审有效专家人数不得低于政策法定下限。
    }
    TenderProject --> GrantPolicy : 适用政策
    SealedBid --> TenderProject : 所属项目
    OpenedBid --> TenderProject : 所属项目
    ExpertScore --> TenderProject : 所属项目
    BudgetLedger --> TenderProject : 所属项目
    ExpertRecusalWorkItem ..> Value : 回执契约
    PaymentReviewWorkItem ..> Value : 回执契约
```

## 视图：`business_process`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    EXT_USER(["🌐 外部调用方 / 客户"])
    subgraph LANE_PUB_SVC["⚡ 公开服务"]
        BP_OP_PublicPortal_query_project["⚡ 查询项目公示信息 (只读)"]
    end
    subgraph LANE_PolicyAdminRole["👤 财政业务处室政策…"]
        BP_OP_GrantService_publish_policy["⚡ 发布政策生效"]
        BP_OP_GrantService_update_threshold["⚡ 调整政策门槛"]
        BP_OP_GrantService_retire_policy["⚡ 废止政策"]
        BP_SOP_PolicyAdminRole["📋 指引：政策配置与发布操作指<br/>引"]
    end
    subgraph LANE_AcceptanceRole["👤 财政受理初审岗"]
        BP_OP_GrantService_accept_project["⚡ 受理立项申请"]
        BP_OP_GrantService_reject_project["⚡ 不予受理"]
        BP_SOP_AcceptanceRole["📋 指引：立项受理初审操作指引"]
    end
    subgraph LANE_ReviewOrganizerRole["👤 评审组织与计票岗"]
        BP_OP_GrantService_seal_bid["⚡ 密封投标件<br/>初始：密封"]
        BP_OP_GrantService_open_bids["⚡ 原子解封投标"]
        BP_OP_GrantService_create_recusal_workitem["⚡ 创建回避声明待办"]
        BP_OP_GrantService_record_score["⚡ 登记专家评分<br/>初始：已提交"]
        BP_OP_GrantService_void_score["⚡ 作废评分"]
        BP_OP_GrantService_shred_bid["⚡ 销毁密封件"]
        BP_OP_GrantService_cancel_review["⚡ 流标中止评审"]
        BP_SOP_ReviewOrganizerRole["📋 指引：专家评审组织与计票操<br/>作指引"]
    end
    subgraph LANE_ApprovalRole["👤 批复与公示管理岗"]
        BP_OP_GrantService_approve_project["⚡ 批复预算"]
        BP_OP_GrantService_publish_project["⚡ 发布批复公示"]
        BP_OP_GrantService_suspend_project["⚡ 异议暂停拨付"]
        BP_OP_GrantService_resume_project["⚡ 解除异议暂停"]
        BP_SOP_ApprovalRole["📋 指引：批复公示与异议暂停操<br/>作指引"]
    end
    subgraph LANE_TreasuryMakerRole["👤 国库支付制单岗"]
        BP_OP_GrantService_submit_payment["⚡ 提交支付指令"]
        BP_OP_GrantService_create_payment_review_workitem["⚡ 创建支付复核待办"]
        BP_SOP_TreasuryMakerRole["📋 指引：国库支付制单操作指引"]
    end
    subgraph LANE_TreasuryReviewerRole["👤 国库支付复核岗"]
        BP_OP_GrantService_confirm_payment["⚡ 确认支付"]
        BP_OP_GrantService_reject_payment["⚡ 退回支付指令"]
        BP_OP_GrantService_close_project["⚡ 结项归档"]
        BP_SOP_TreasuryReviewerRole["📋 指引：国库支付复核操作指引"]
        BP_RECV_TreasuryReviewerRole_confirm_payment["📨 国库支付复核岗<br/>confirm_payment"]
    end
    subgraph LANE_PerformanceRole["👤 绩效核查岗"]
        BP_OP_GrantService_freeze_budget["⚡ 绩效冻结额度"]
        BP_OP_GrantService_unfreeze_budget["⚡ 绩效解冻额度"]
        BP_SOP_PerformanceRole["📋 指引：绩效核查冻结解锁操作<br/>指引"]
    end
    subgraph LANE_RecoveryRole["👤 追缴执行岗"]
        BP_OP_GrantService_recover_funds["⚡ 违规资金追缴"]
        BP_SOP_RecoveryRole["📋 指引：违规资金追缴操作指引"]
    end
    subgraph LANE_ExpertTerminal["🤝 评审专家终端"]
        BP_RECV_ExpertTerminal_declare_recusal["🤝 评审专家终端<br/>专家提交实名回避…"]
    end
    subgraph LANE_TreasuryPaymentApi["🔌 国库集中支付系统…"]
        BP_RECV_TreasuryPaymentApi_send_payment["🔌 国库集中支付系统…<br/>发送支付指令"]
    end
    BP_OP_GrantService_record_score --> BP_OP_GrantService_void_score
    BP_OP_GrantService_seal_bid --> BP_OP_GrantService_shred_bid
    BP_OP_GrantService_create_recusal_workitem ==>|异步派单：专家提交实名…| BP_RECV_ExpertTerminal_declare_recusal
    BP_RECV_ExpertTerminal_declare_recusal -.->|回执回报| BP_SOP_ReviewOrganizerRole
    BP_OP_GrantService_submit_payment ==>|异步外发：发送支付指令| BP_RECV_TreasuryPaymentApi_send_payment
    BP_OP_GrantService_create_payment_review_workitem ==>|异步交接| BP_RECV_TreasuryReviewerRole_confirm_payment
    BP_SOP_PolicyAdminRole -.-> BP_OP_GrantService_publish_policy
    BP_SOP_AcceptanceRole -.-> BP_OP_GrantService_accept_project
    BP_SOP_ReviewOrganizerRole -.-> BP_OP_GrantService_seal_bid
    BP_SOP_ApprovalRole -.-> BP_OP_GrantService_approve_project
    BP_SOP_TreasuryMakerRole -.-> BP_OP_GrantService_submit_payment
    BP_SOP_TreasuryReviewerRole -.-> BP_OP_GrantService_confirm_payment
    BP_SOP_PerformanceRole -.-> BP_OP_GrantService_freeze_budget
    BP_SOP_RecoveryRole -.-> BP_OP_GrantService_recover_funds
    EXT_USER --> BP_OP_PublicPortal_query_project
```

## 视图：`overview`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph ENT["核心业务实体"]
        E_GrantPolicy["财政专项资金政策参数…<br/>(实体)"]
        E_TenderProject["财政专项资金立项项目…<br/>(实体)"]
        E_SealedBid["密封投标/申报密文信封<br/>(实体)"]
        E_OpenedBid["开标后公开投标信息<br/>(实体)"]
        E_ExpertScore["专家评审评分记录<br/>(实体)"]
        E_BudgetLedger["预算额度与拨付台账<br/>(实体)"]
        E_ExpertRecusalWorkItem["专家回避声明待办<br/>(协作待办)"]
        E_PaymentReviewWorkItem["国库支付复核待办<br/>(协作待办)"]
    end
    subgraph SRVS["业务服务"]
        SV_GrantService["财政专项资金全生命周…<br/>(内部服务)"]
        SV_PublicPortal["对外公开公示查询门户<br/>(公开服务)"]
    end
    subgraph ROLES["组织岗位"]
        R_PolicyAdminRole["财政业务处室政策制…<br/>(内部岗位 · 1指引)"]
        R_AcceptanceRole["财政受理初审岗<br/>(内部岗位 · 1指引)"]
        R_ReviewOrganizerRole["评审组织与计票岗<br/>(内部岗位 · 1指引)"]
        R_ApprovalRole["批复与公示管理岗<br/>(内部岗位 · 1指引)"]
        R_TreasuryMakerRole["国库支付制单岗<br/>(内部岗位 · 1指引)"]
        R_TreasuryReviewerRole["国库支付复核岗<br/>(内部岗位 · 1指引)"]
        R_PerformanceRole["绩效核查岗<br/>(内部岗位 · 1指引)"]
        R_RecoveryRole["追缴执行岗<br/>(内部岗位 · 1指引)"]
    end
    subgraph SVCS["外部系统接口"]
        S_TreasuryPaymentApi["国库集中支付系统接口<br/>(系统接口)"]
        S_ExpertPoolApi["专家库管理系统接口<br/>(只读接口)"]
    end
    subgraph AGENTS["外部协作者终端"]
        A_ExpertTerminal["评审专家终端<br/>(外部对手方)"]
        A_ApplicantTerminal["申报单位经办人终端<br/>(外部对手方)"]
    end
    E_TenderProject -->|适用政策| E_GrantPolicy
    E_SealedBid -->|所属项目| E_TenderProject
    E_OpenedBid -->|所属项目| E_TenderProject
    E_ExpertScore -->|所属项目| E_TenderProject
    E_BudgetLedger -->|所属项目| E_TenderProject
    R_PolicyAdminRole -->|调用| SV_GrantService
    R_AcceptanceRole -->|调用| SV_GrantService
    R_ReviewOrganizerRole -->|调用| SV_GrantService
    R_ApprovalRole -->|调用| SV_GrantService
    R_TreasuryMakerRole -->|调用| SV_GrantService
    R_TreasuryReviewerRole -->|调用| SV_GrantService
    R_PerformanceRole -->|调用| SV_GrantService
    R_RecoveryRole -->|调用| SV_GrantService
    SV_GrantService -->|派单协作| A_ExpertTerminal
    SV_GrantService ==>|异步外发| S_TreasuryPaymentApi
```

## 视图：`class_diagram`

```mermaid
classDiagram
    class GrantPolicy {
        +str policy_id [PK]
        +str name
        +int min_experts
        +Decimal max_single_payment
        +Decimal matching_ratio
        +str status
        +datetime effective_from
    }
    class TenderProject {
        +str proj_id [PK]
        +Ref_GrantPolicy policy_id
        +str applicant_org
        +str title
        +Decimal approved_amount
        +Decimal paid_amount
        +Decimal frozen_amount
        +str status
    }
    class SealedBid {
        +str bid_id [PK]
        +Ref_TenderProject proj_id
        +str agency_org
        +str sealed_payload [masked]
        +str status
    }
    class OpenedBid {
        +str opened_id [PK]
        +Ref_TenderProject proj_id
        +str submitter_org
        +Decimal quote_amount
        +datetime opened_at
    }
    class ExpertScore {
        +str score_id [PK]
        +Ref_TenderProject proj_id
        +str expert_id
        +Decimal score
        +bool recused
        +bool valid
        +str status
    }
    class BudgetLedger {
        +str ledger_id [PK]
        +Ref_TenderProject proj_id
        +str entry_type
        +Decimal amount
        +str version_no
        +datetime created_at
    }
    class ExpertRecusalWorkItem {
        <<WorkItem>>
        +start()
        +release()
        +complete()
        +reject()
        +cancel()
    }
    class PaymentReviewWorkItem {
        <<WorkItem>>
        +start()
        +release()
        +complete()
        +reject()
        +cancel()
    }
    class GrantService {
        <<Service>>
        +create_policy()
        +publish_policy()
        +update_threshold()
        +retire_policy()
        +create_project()
        +accept_project()
        +reject_project()
        +seal_bid()
        +open_bids()
        +create_recusal_workitem()
        +record_score()
        +void_score()
        +shred_bid()
        +cancel_review()
        +approve_project()
        +publish_project()
        +suspend_project()
        +resume_project()
        +submit_payment()
        +create_payment_review_workitem()
        +confirm_payment()
        +reject_payment()
        +freeze_budget()
        +unfreeze_budget()
        +recover_funds()
        +close_project()
    }
    class PublicPortal {
        <<public Service>>
        +query_project() [readonly]
    }
    TenderProject --> GrantPolicy : policy_id
    SealedBid --> TenderProject : proj_id
    OpenedBid --> TenderProject : proj_id
    ExpertScore --> TenderProject : proj_id
    BudgetLedger --> TenderProject : proj_id
    WorkItem <|-- ExpertRecusalWorkItem
    WorkItem <|-- PaymentReviewWorkItem
```

## 视图：`state_diagrams.GrantPolicy`

```mermaid
stateDiagram-v2
    state "草稿" as DRAFT
    state "生效" as EFFECTIVE
    state "废止" as RETIRED
    [*] --> DRAFT
    DRAFT --> EFFECTIVE
    EFFECTIVE --> RETIRED
    RETIRED --> [*]
```

## 视图：`state_diagrams.TenderProject`

```mermaid
stateDiagram-v2
    state "已提交" as SUBMITTED
    state "已受理" as ACCEPTED
    state "不予受理" as REJECTED
    state "评审中" as REVIEWING
    state "已取消" as CANCELLED
    state "已批复" as APPROVED
    state "已公示" as PUBLISHED
    state "拨付中" as PAYING
    state "异议暂停" as SUSPENDED
    state "绩效冻结" as FROZEN
    state "已结项" as CLOSED
    [*] --> SUBMITTED
    SUBMITTED --> ACCEPTED
    SUBMITTED --> REJECTED
    ACCEPTED --> REVIEWING
    ACCEPTED --> CANCELLED
    REVIEWING --> APPROVED
    REVIEWING --> CANCELLED
    APPROVED --> PUBLISHED
    APPROVED --> CANCELLED
    PUBLISHED --> PAYING
    PUBLISHED --> SUSPENDED
    PUBLISHED --> FROZEN
    PUBLISHED --> CANCELLED
    SUSPENDED --> PUBLISHED
    SUSPENDED --> CANCELLED
    FROZEN --> PAYING
    FROZEN --> CANCELLED
    PAYING --> FROZEN
    PAYING --> SUSPENDED
    PAYING --> CLOSED
    CLOSED --> [*]
    REJECTED --> [*]
    CANCELLED --> [*]
```

## 视图：`state_diagrams.SealedBid`

```mermaid
stateDiagram-v2
    state "密封" as SEALED
    state "已解封" as OPENED
    state "已销毁" as SHREDDED
    [*] --> SEALED
    SEALED --> OPENED
    SEALED --> SHREDDED
    OPENED --> SHREDDED
    SHREDDED --> [*]
```

## 视图：`state_diagrams.ExpertScore`

```mermaid
stateDiagram-v2
    state "已提交" as SUBMITTED
    state "已作废" as VOIDED
    [*] --> SUBMITTED
    SUBMITTED --> VOIDED
    VOIDED --> [*]
```

## 视图：`state_diagrams.ExpertRecusalWorkItem`

```mermaid
stateDiagram-v2
    state "待处理" as OPEN
    state "处理中" as IN_PROGRESS
    state "已完成" as COMPLETED
    state "已驳回" as REJECTED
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

## 视图：`state_diagrams.PaymentReviewWorkItem`

```mermaid
stateDiagram-v2
    state "待处理" as OPEN
    state "处理中" as IN_PROGRESS
    state "已完成" as COMPLETED
    state "已驳回" as REJECTED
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
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    VS_ReviewOrganizerRole_SealedBid["👤 评审组织与计票岗<br/>📄 密封投标/申报密…<br/>密封投标件"]
    VS_ReviewOrganizerRole_OpenedBid["👤 评审组织与计票岗<br/>📄 开标后公开投标信息<br/>原子解封投标"]
    VS_ReviewOrganizerRole_ExpertScore["👤 评审组织与计票岗<br/>📄 专家评审评分记录<br/>登记专家评分"]
```

## 视图：`master_data_governance`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph MASTER_GOV["📚 主数据治理（独立于交易主干流）"]
        MG_GrantPolicy["🗂 财政专项资金政策参…<br/>创建政策草稿"]
        MG_TenderProject["🗂 财政专项资金立项项…<br/>创建立项申请"]
    end
```
