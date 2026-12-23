# 政府与国企工程招投标与暗标评标治理（`public_bidding`）确定性业务蓝图

> 由 OpenOntology v4 内核确定性投影生成（SHA-256: `35c1276c25ee85d5`）。

## 视图：`service_boundary`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph CORE["业务系统核心 · 政府与国企工程招投标暗…"]
        INT_S_BiddingService["⚙ 招投标全生命周期核…（内部服务）"]
        INT_R_TenderOwnerRole["👤 招标项目负责人<br/>（内部岗位 · 1 条指引）"]
        INT_R_ComplianceRole["👤 合规复核岗（内部岗位 · 1 条指引）"]
        INT_R_ComplaintOfficerRole["👤 投诉处理专员<br/>（内部岗位 · 1 条指引）"]
        INT_R_BidderAgentRole["👤 投标人代理岗<br/>（内部岗位 · 1 条指引）"]
        INT_R_GROUP["👤 其他业务岗位（2个）<br/>保证金托管… · 开标<br/>主持人"]
        DOM_CORE[("📦 领域模型<br/>招标评标政策参数 · 招标项目主档<br/>暗标密封标书 · 开标后公开标书 等11类<br/>3 条业务红线")]
    end
    subgraph OUTBOUND["外部依赖 · 系统与协作者"]
        EXT_S_BankEscrowApi["🔌 银行保证金托管网关（外部系统）"]
        EXT_S_GuaranteeApi["🔌 电子保函验证接口（外部系统）"]
        EXT_S_PublicPlatformApi["🔌 公共服务平台公示接口（外部系统）"]
        EXT_A_BidderTerminal["🤝 投标人终端（外部对手方）"]
        EXT_A_SupervisorTerminal["🏢 监管人员终端（自有外部终端）"]
    end
    INT_S_BiddingService ==>|异步外发：发布招标公告…| EXT_S_PublicPlatformApi
    INT_S_BiddingService ==>|异步外发：冻结投标保证…| EXT_S_BankEscrowApi
    INT_S_BiddingService ==>|异步外发：原路退还保证…| EXT_S_BankEscrowApi
    INT_S_BiddingService ==>|异步外发：注销电子保函…| EXT_S_GuaranteeApi
    INT_S_BiddingService ==>|异步外发：依法没收保证…| EXT_S_BankEscrowApi
    INT_S_BiddingService --> DOM_CORE
    INT_R_TenderOwnerRole -->|调用| INT_S_BiddingService
    INT_R_TenderOwnerRole -.->|委派| INT_R_ComplianceRole
    INT_R_ComplianceRole -->|调用| INT_S_BiddingService
    INT_R_ComplianceRole -.->|委派| INT_R_GROUP
    INT_R_GROUP -->|调用| INT_S_BiddingService
    INT_R_GROUP -.->|委派| INT_R_ComplianceRole
    INT_R_ComplaintOfficerRole -->|调用| INT_S_BiddingService
    INT_R_ComplaintOfficerRole -.->|委派| INT_R_ComplianceRole
    INT_R_BidderAgentRole -->|调用| INT_S_BiddingService
    INT_R_BidderAgentRole -.->|委派| INT_R_ComplaintOfficerRole
```

## 视图：`domain_model`

```mermaid
classDiagram
    class BiddingPolicy["招标评标政策参数"] {
        +文本 政策编号 [主键]
        +整数 最低有效投标人家数
        +整数 投标人法定下限，不可下调
        +整数 评标委员会法定人数下限
        +文本 评委会人数奇偶约束
        +是否 法定锚点锁定，禁止低于法域…
        +是否 是否允许人工继续开标
        +时间 生效时间
        +时间 失效时间
        +文本 状态
    }
    class TenderProject["招标项目主档"] {
        +文本 项目编号 [主键]
        +文本 项目名称
        +小数 控制价
        +时间 开标时间戳
        +关联_招标评标政策参数 适用政策
        +文本 状态
    }
    class SealedBid["暗标密封标书"] {
        +文本 密封标书编号 [主键]
        +关联_招标项目主档 所属项目
        +文本 提交人组织 [数据范围]
        +小数 报价 [脱敏]
        +是否 是否密封
        +文本 状态
    }
    class OpenedBid["开标后公开标书"] {
        +文本 公开标书编号 [主键]
        +关联_招标项目主档 所属项目
        +关联_暗标密封标书 来源密封标书
        +文本 投标人组织
        +小数 公开报价
        +时间 解封时间
    }
    class BidBondLedger["投标保证金台账"] {
        +文本 台账编号 [主键]
        +关联_招标项目主档 所属项目
        +文本 投标人组织
        +文本 缴纳方式
        +小数 原冻结金额
        +小数 累计退还金额
        +小数 累计没收金额
        +文本 银行流水号
        +文本 幂等键
        +文本 状态
    }
    class ExpertScore["评标专家评分记录"] {
        +文本 评分编号 [主键]
        +关联_招标项目主档 所属项目
        +文本 专家编号
        +文本 被评投标人
        +小数 评分
        +是否 是否已回避声明
        +是否 是否有效
    }
    class Complaint["质疑投诉单"] {
        +文本 投诉编号 [主键]
        +关联_招标项目主档 所属项目
        +文本 投诉人组织
        +文本 投诉理由
        +文本 状态
    }
    class RecusalDeclarationWorkItem["评标专家回避声明前置工单"] {
        <<协作待办>>
        +关联_招标项目主档 所属项目
        +文本 专家编号
        +是否 是否声明无关联
        +时间 声明时间
        +是否 关系库命中关联标记
        +时间 关系库同步时间
        +是否 声明早于关系库同步需二次校验
        +开始处理待办()
        +释放已认领待办()
        +标记待办完成()
        +驳回待办()
        +取消待办()
    }
    class ComplaintReviewWorkItem["投诉复核工单"] {
        <<协作待办>>
        +关联_招标项目主档 所属项目
        +关联_质疑投诉单 投诉单
        +开始处理待办()
        +释放已认领待办()
        +标记待办完成()
        +驳回待办()
        +取消待办()
    }
    class ExpertAssignment["评标专家抽取/改派留痕"] {
        +文本 抽取记录编号 [主键]
        +关联_招标项目主档 所属项目
        +文本 专家编号
        +文本 状态
    }
    class BondShortageNotice["保证金不足通知单"] {
        +文本 通知单编号 [主键]
        +关联_投标保证金台账 保证金台账
        +关联_招标项目主档 所属项目
        +小数 应扣划金额
        +小数 可用余额
        +小数 差额
        +文本 弃标认定书凭证
        +时间 生成时间
    }
    class BusinessInvariants["业务红线"] {
        <<业务红线>>
        +红线1 REA守恒：退还+没收不得超过冻结金额，且终态唯一。
        +红线2 政策法定下限锁定。
        +红线3 投诉未关闭前不得授标。
    }
    TenderProject --> BiddingPolicy : 适用政策
    SealedBid --> TenderProject : 所属项目
    OpenedBid --> TenderProject : 所属项目
    OpenedBid --> SealedBid : 来源密封标书
    BidBondLedger --> TenderProject : 所属项目
    ExpertScore --> TenderProject : 所属项目
    Complaint --> TenderProject : 所属项目
    RecusalDeclarationWorkItem --> TenderProject : 所属项目
    ComplaintReviewWorkItem --> TenderProject : 所属项目
    ComplaintReviewWorkItem --> Complaint : 投诉单
    ExpertAssignment --> TenderProject : 所属项目
    BondShortageNotice --> BidBondLedger : 保证金台账
    BondShortageNotice --> TenderProject : 所属项目
```

## 视图：`business_process`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    BP_START(("●"))
    subgraph LANE_TenderOwnerRole["👤 招标项目负责人"]
        BP_OP_BiddingService_publish_project["⚡ 发布招标公告"]
        BP_OP_BiddingService_start_bidding["⚡ 启动投标"]
        BP_OP_BiddingService_invite_expert["⚡ 邀请评标专家<br/>初始：已邀请"]
        BP_OP_BiddingService_reassign_expert["⚡ 专家拒单/超期后改派留痕<br/>初始：已改派"]
        BP_OP_BiddingService_award["⚡ 授标"]
        BP_SOP_TenderOwnerRole["📋 指引：guide"]
    end
    subgraph LANE_ComplianceRole["👤 合规复核岗"]
        BP_OP_BiddingService_lock_bond["⚡ 锁定保证金待核查"]
        BP_OP_BiddingService_forfeit_bond["⚡ 依法没收保证金"]
        BP_OP_BiddingService_accept_expert_invitation["⚡ 专家接受邀请"]
        BP_OP_BiddingService_decline_expert_invitation["⚡ 专家拒单"]
        BP_OP_BiddingService_expire_expert_invitation["⚡ 邀请超期未响应"]
        BP_OP_BiddingService_close_complaint["⚡ 结案投诉并恢复项目状态"]
        BP_OP_BiddingService_submit_score["⚡ 提交专家评分"]
        BP_OP_BiddingService_create_recusal_declaration["⚡ 创建评标专家回避声明工单"]
        BP_OP_BiddingService_forfeit_bond_with_shortage["⚡ 弃标没收"]
        BP_SOP_ComplianceRole["📋 指引：guide"]
    end
    subgraph LANE_OpenHostRole["👤 开标主持人"]
        BP_OP_BiddingService_open_bids["⚡ 原子开标"]
        BP_OP_BiddingService_stream_project["⚡ 流标并全额原路释放保证金"]
        BP_SOP_OpenHostRole["📋 指引：guide"]
    end
    subgraph LANE_BondCustodianRole["👤 保证金托管专员"]
        BP_OP_BiddingService_deposit_bond["⚡ 缴纳保证金并冻结<br/>初始：冻结"]
        BP_OP_BiddingService_refund_bond["⚡ 幂等退还保证金"]
        BP_SOP_BondCustodianRole["📋 指引：guide"]
    end
    subgraph LANE_ComplaintOfficerRole["👤 投诉处理专员"]
        BP_OP_BiddingService_file_complaint["⚡ 提出质疑投诉并暂停授标<br/>初始：待受理"]
        BP_OP_BiddingService_start_review["⚡ 受理投诉进入复核中"]
        BP_SOP_ComplaintOfficerRole["📋 指引：guide"]
    end
    subgraph LANE_BidderAgentRole["👤 投标人代理岗"]
        BP_OP_BiddingService_submit_sealed_bid["⚡ 提交暗标密封标书<br/>初始：密封"]
        BP_OP_BiddingService_withdraw_sealed_bid["⚡ 开标前撤回密封标书"]
        BP_SOP_BidderAgentRole["📋 指引：guide"]
    end
    subgraph LANE_PublicPlatformApi["🔌 公共服务平台公示…"]
        BP_RECV_PublicPlatformApi_publish["🔌 公共服务平台公示…<br/>发布招标公告/中…"]
    end
    subgraph LANE_BankEscrowApi["🔌 银行保证金托管网关"]
        BP_RECV_BankEscrowApi_freeze["🔌 银行保证金托管网关<br/>冻结投标保证金并…"]
        BP_RECV_BankEscrowApi_refund["🔌 银行保证金托管网关<br/>原路退还保证金并…"]
        BP_RECV_BankEscrowApi_forfeit["🔌 银行保证金托管网关<br/>依法没收保证金并…"]
    end
    subgraph LANE_GuaranteeApi["🔌 电子保函验证接口"]
        BP_RECV_GuaranteeApi_cancel["🔌 电子保函验证接口<br/>注销电子保函并返…"]
    end
    BP_OP_BiddingService_submit_sealed_bid --> BP_OP_BiddingService_withdraw_sealed_bid
    BP_OP_BiddingService_invite_expert --> BP_OP_BiddingService_accept_expert_invitation
    BP_OP_BiddingService_reassign_expert --> BP_OP_BiddingService_accept_expert_invitation
    BP_OP_BiddingService_invite_expert --> BP_OP_BiddingService_decline_expert_invitation
    BP_OP_BiddingService_reassign_expert --> BP_OP_BiddingService_decline_expert_invitation
    BP_OP_BiddingService_invite_expert --> BP_OP_BiddingService_expire_expert_invitation
    BP_OP_BiddingService_reassign_expert --> BP_OP_BiddingService_expire_expert_invitation
    BP_OP_BiddingService_file_complaint --> BP_OP_BiddingService_start_review
    BP_OP_BiddingService_file_complaint --> BP_OP_BiddingService_close_complaint
    BP_OP_BiddingService_publish_project ==>|异步外发：发布招标公告…| BP_RECV_PublicPlatformApi_publish
    BP_OP_BiddingService_deposit_bond ==>|异步外发：冻结投标保证…| BP_RECV_BankEscrowApi_freeze
    BP_OP_BiddingService_stream_project ==>|异步外发：发布招标公告…| BP_RECV_PublicPlatformApi_publish
    BP_OP_BiddingService_stream_project ==>|异步外发：原路退还保证…| BP_RECV_BankEscrowApi_refund
    BP_OP_BiddingService_stream_project ==>|异步外发：注销电子保函…| BP_RECV_GuaranteeApi_cancel
    BP_OP_BiddingService_refund_bond ==>|异步外发：原路退还保证…| BP_RECV_BankEscrowApi_refund
    BP_OP_BiddingService_refund_bond ==>|异步外发：注销电子保函…| BP_RECV_GuaranteeApi_cancel
    BP_OP_BiddingService_forfeit_bond ==>|异步外发：依法没收保证…| BP_RECV_BankEscrowApi_forfeit
    BP_OP_BiddingService_forfeit_bond_with_shortage ==>|异步外发：依法没收保证…| BP_RECV_BankEscrowApi_forfeit
    BP_OP_BiddingService_award ==>|异步外发：发布招标公告…| BP_RECV_PublicPlatformApi_publish
    BP_SOP_TenderOwnerRole -.-> BP_OP_BiddingService_publish_project
    BP_SOP_TenderOwnerRole -.->|可委派 / SOP| BP_SOP_ComplianceRole
    BP_SOP_ComplianceRole -.-> BP_OP_BiddingService_lock_bond
    BP_SOP_ComplianceRole -.->|可委派 / SOP| BP_SOP_BondCustodianRole
    BP_SOP_OpenHostRole -.-> BP_OP_BiddingService_open_bids
    BP_SOP_OpenHostRole -.->|可委派 / SOP| BP_SOP_ComplianceRole
    BP_SOP_BondCustodianRole -.-> BP_OP_BiddingService_deposit_bond
    BP_SOP_BondCustodianRole -.->|可委派 / SOP| BP_SOP_ComplianceRole
    BP_SOP_ComplaintOfficerRole -.-> BP_OP_BiddingService_file_complaint
    BP_SOP_ComplaintOfficerRole -.->|可委派 / SOP| BP_SOP_ComplianceRole
    BP_SOP_BidderAgentRole -.-> BP_OP_BiddingService_submit_sealed_bid
    BP_SOP_BidderAgentRole -.->|可委派 / SOP| BP_SOP_ComplaintOfficerRole
    BP_START --> BP_OP_BiddingService_publish_project
    BP_START --> BP_OP_BiddingService_start_bidding
    BP_START --> BP_OP_BiddingService_deposit_bond
    BP_START --> BP_OP_BiddingService_submit_sealed_bid
    BP_START --> BP_OP_BiddingService_open_bids
    BP_START --> BP_OP_BiddingService_stream_project
    BP_START --> BP_OP_BiddingService_refund_bond
    BP_START --> BP_OP_BiddingService_lock_bond
    BP_START --> BP_OP_BiddingService_forfeit_bond
    BP_START --> BP_OP_BiddingService_file_complaint
    BP_START --> BP_OP_BiddingService_invite_expert
    BP_START --> BP_OP_BiddingService_reassign_expert
    BP_START --> BP_OP_BiddingService_submit_score
    BP_START --> BP_OP_BiddingService_create_recusal_declaration
    BP_START --> BP_OP_BiddingService_forfeit_bond_with_shortage
    BP_START --> BP_OP_BiddingService_award
```

## 视图：`overview`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph ENT["核心业务实体"]
        E_BiddingPolicy["招标评标政策参数<br/>(实体)"]
        E_TenderProject["招标项目主档<br/>(实体)"]
        E_SealedBid["暗标密封标书<br/>(实体)"]
        E_OpenedBid["开标后公开标书<br/>(实体)"]
        E_BidBondLedger["投标保证金台账<br/>(实体)"]
        E_ExpertScore["评标专家评分记录<br/>(实体)"]
        E_Complaint["质疑投诉单<br/>(实体)"]
        E_RecusalDeclarationWorkItem["评标专家回避声明前置…<br/>(协作待办)"]
        E_ComplaintReviewWorkItem["投诉复核工单<br/>(协作待办)"]
        E_ExpertAssignment["评标专家抽取/改派留痕<br/>(实体)"]
        E_BondShortageNotice["保证金不足通知单<br/>(实体)"]
    end
    subgraph SRVS["业务服务"]
        SV_BiddingService["招投标全生命周期核心…<br/>(内部服务)"]
    end
    subgraph ROLES["组织岗位"]
        R_TenderOwnerRole["招标项目负责人<br/>(内部岗位 · 1指引)"]
        R_ComplianceRole["合规复核岗<br/>(内部岗位 · 1指引)"]
        R_OpenHostRole["开标主持人<br/>(内部岗位 · 1指引)"]
        R_BondCustodianRole["保证金托管专员<br/>(内部岗位 · 1指引)"]
        R_ComplaintOfficerRole["投诉处理专员<br/>(内部岗位 · 1指引)"]
        R_BidderAgentRole["投标人代理岗<br/>(内部岗位 · 1指引)"]
    end
    subgraph SVCS["外部系统接口"]
        S_BankEscrowApi["银行保证金托管网关<br/>(系统接口)"]
        S_GuaranteeApi["电子保函验证接口<br/>(系统接口)"]
        S_PublicPlatformApi["公共服务平台公示接口<br/>(系统接口)"]
    end
    subgraph AGENTS["外部协作者终端"]
        A_BidderTerminal["投标人终端<br/>(外部对手方)"]
        A_SupervisorTerminal["监管人员终端<br/>(自有终端)"]
    end
    E_TenderProject -->|适用政策| E_BiddingPolicy
    E_SealedBid -->|所属项目| E_TenderProject
    E_OpenedBid -->|所属项目| E_TenderProject
    E_OpenedBid -->|来源密封标书| E_SealedBid
    E_BidBondLedger -->|所属项目| E_TenderProject
    E_ExpertScore -->|所属项目| E_TenderProject
    E_Complaint -->|所属项目| E_TenderProject
    E_RecusalDeclarationWorkItem -->|所属项目| E_TenderProject
    E_ComplaintReviewWorkItem -->|所属项目| E_TenderProject
    E_ComplaintReviewWorkItem -->|投诉单| E_Complaint
    E_ExpertAssignment -->|所属项目| E_TenderProject
    E_BondShortageNotice -->|保证金台账| E_BidBondLedger
    E_BondShortageNotice -->|所属项目| E_TenderProject
    R_TenderOwnerRole -->|调用| SV_BiddingService
    R_TenderOwnerRole -->|派单协作| R_ComplianceRole
    R_ComplianceRole -->|调用| SV_BiddingService
    R_ComplianceRole -->|派单协作| R_BondCustodianRole
    R_OpenHostRole -->|调用| SV_BiddingService
    R_OpenHostRole -->|派单协作| R_ComplianceRole
    R_BondCustodianRole -->|调用| SV_BiddingService
    R_BondCustodianRole -->|派单协作| R_ComplianceRole
    R_ComplaintOfficerRole -->|调用| SV_BiddingService
    R_ComplaintOfficerRole -->|派单协作| R_ComplianceRole
    R_BidderAgentRole -->|调用| SV_BiddingService
    R_BidderAgentRole -->|派单协作| R_ComplaintOfficerRole
    SV_BiddingService ==>|异步外发| S_PublicPlatformApi
    SV_BiddingService ==>|异步外发| S_BankEscrowApi
    SV_BiddingService ==>|异步外发| S_GuaranteeApi
```

## 视图：`class_diagram`

```mermaid
classDiagram
    class BiddingPolicy {
        +str id [PK]
        +int min_valid_bidders
        +int legal_floor
        +int min_evaluation_committee_members
        +str committee_parity
        +bool statutory_lock
        +bool allow_manual_continue_open
        +datetime effective_from
        +datetime effective_to
        +str status
    }
    class TenderProject {
        +str id [PK]
        +str name
        +Decimal control_price
        +datetime open_at
        +Ref_BiddingPolicy policy_id
        +str status
    }
    class SealedBid {
        +str id [PK]
        +Ref_TenderProject proj_id
        +str submitter_org
        +Decimal quote [masked]
        +bool sealed
        +str status
    }
    class OpenedBid {
        +str id [PK]
        +Ref_TenderProject proj_id
        +Ref_SealedBid sealed_bid_id
        +str bidder_org
        +Decimal quote
        +datetime opened_at
    }
    class BidBondLedger {
        +str id [PK]
        +Ref_TenderProject proj_id
        +str bidder_org
        +str instrument_type
        +Decimal frozen_amount
        +Decimal refunded_amount
        +Decimal forfeited_amount
        +str bank_serial
        +str idem_key
        +str status
    }
    class ExpertScore {
        +str id [PK]
        +Ref_TenderProject proj_id
        +str expert_id
        +str bidder_org
        +Decimal score
        +bool recusal_declared
        +bool valid
    }
    class Complaint {
        +str id [PK]
        +Ref_TenderProject proj_id
        +str complainant_org
        +str reason
        +str status
    }
    class RecusalDeclarationWorkItem {
        <<WorkItem>>
        +Ref_TenderProject proj_id
        +str expert_id
        +bool declared_clear
        +datetime declared_at
        +bool relation_hit
        +datetime relation_source_sync_time
        +bool secondary_check_required
        +start()
        +release()
        +complete()
        +reject()
        +cancel()
    }
    class ComplaintReviewWorkItem {
        <<WorkItem>>
        +Ref_TenderProject proj_id
        +Ref_Complaint complaint_id
        +start()
        +release()
        +complete()
        +reject()
        +cancel()
    }
    class ExpertAssignment {
        +str id [PK]
        +Ref_TenderProject proj_id
        +str expert_id
        +str status
    }
    class BondShortageNotice {
        +str id [PK]
        +Ref_BidBondLedger ledger_id
        +Ref_TenderProject proj_id
        +Decimal required_amount
        +Decimal available_amount
        +Decimal shortfall_amount
        +str voucher
        +datetime created_at
    }
    class BiddingService {
        <<Service>>
        +create_policy()
        +create_project()
        +publish_project()
        +start_bidding()
        +deposit_bond()
        +submit_sealed_bid()
        +withdraw_sealed_bid()
        +open_bids()
        +stream_project()
        +refund_bond()
        +lock_bond()
        +forfeit_bond()
        +file_complaint()
        +invite_expert()
        +accept_expert_invitation()
        +decline_expert_invitation()
        +expire_expert_invitation()
        +reassign_expert()
        +start_review()
        +close_complaint()
        +submit_score()
        +create_recusal_declaration()
        +forfeit_bond_with_shortage()
        +award()
    }
    TenderProject --> BiddingPolicy : policy_id
    SealedBid --> TenderProject : proj_id
    OpenedBid --> TenderProject : proj_id
    OpenedBid --> SealedBid : sealed_bid_id
    BidBondLedger --> TenderProject : proj_id
    ExpertScore --> TenderProject : proj_id
    Complaint --> TenderProject : proj_id
    WorkItem <|-- RecusalDeclarationWorkItem
    RecusalDeclarationWorkItem --> TenderProject : proj_id
    WorkItem <|-- ComplaintReviewWorkItem
    ComplaintReviewWorkItem --> TenderProject : proj_id
    ComplaintReviewWorkItem --> Complaint : complaint_id
    ExpertAssignment --> TenderProject : proj_id
    BondShortageNotice --> BidBondLedger : ledger_id
    BondShortageNotice --> TenderProject : proj_id
```

## 视图：`state_diagrams.TenderProject`

```mermaid
stateDiagram-v2
    state "立项" as DRAFT
    state "已公告" as PUBLISHED
    state "投标中" as BIDDING
    state "已开标" as OPENED
    state "已流标" as STREAMED
    state "质疑暂停" as DISPUTE_PAUSE
    state "评标中" as EVALUATING
    state "已授标" as AWARDED
    [*] --> DRAFT
    DRAFT --> PUBLISHED
    PUBLISHED --> BIDDING
    BIDDING --> OPENED
    BIDDING --> STREAMED
    BIDDING --> DISPUTE_PAUSE
    OPENED --> EVALUATING
    OPENED --> STREAMED
    EVALUATING --> AWARDED
    EVALUATING --> STREAMED
    EVALUATING --> DISPUTE_PAUSE
    AWARDED --> DISPUTE_PAUSE
    DISPUTE_PAUSE --> EVALUATING
    DISPUTE_PAUSE --> AWARDED
    DISPUTE_PAUSE --> STREAMED
    STREAMED --> [*]
```

## 视图：`state_diagrams.SealedBid`

```mermaid
stateDiagram-v2
    state "密封" as SEALED
    state "已解封" as OPENED
    state "已撤回" as WITHDRAWN
    [*] --> SEALED
    SEALED --> OPENED
    SEALED --> WITHDRAWN
    OPENED --> [*]
    WITHDRAWN --> [*]
```

## 视图：`state_diagrams.BidBondLedger`

```mermaid
stateDiagram-v2
    state "冻结" as FROZEN
    state "已退还" as REFUNDED
    state "已没收" as FORFEITED
    state "锁定待核查" as LOCKED
    [*] --> FROZEN
    FROZEN --> REFUNDED
    FROZEN --> FORFEITED
    FROZEN --> LOCKED
    LOCKED --> REFUNDED
    LOCKED --> FORFEITED
    REFUNDED --> [*]
    FORFEITED --> [*]
```

## 视图：`state_diagrams.Complaint`

```mermaid
stateDiagram-v2
    state "待受理" as OPEN
    state "复核中" as REVIEWING
    state "已结案" as CLOSED
    [*] --> OPEN
    OPEN --> REVIEWING
    OPEN --> CLOSED
    REVIEWING --> CLOSED
    CLOSED --> [*]
```

## 视图：`state_diagrams.RecusalDeclarationWorkItem`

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

## 视图：`state_diagrams.ComplaintReviewWorkItem`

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

## 视图：`state_diagrams.ExpertAssignment`

```mermaid
stateDiagram-v2
    state "已邀请" as INVITED
    state "已接受" as ACCEPTED
    state "拒单" as DECLINED
    state "超期未响应" as EXPIRED
    state "已改派" as REASSIGNED
    [*] --> INVITED
    INVITED --> ACCEPTED
    INVITED --> DECLINED
    INVITED --> EXPIRED
    ACCEPTED --> REASSIGNED
    DECLINED --> REASSIGNED
    EXPIRED --> REASSIGNED
    REASSIGNED --> [*]
```

## 视图：`value_stream_overview`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    VS_BidderAgentRole_SealedBid["👤 投标人代理岗<br/>📄 暗标密封标书<br/>提交暗标密封…"]
    VS_OpenHostRole_SealedBid["👤 开标主持人<br/>📄 暗标密封标书<br/>原子开标"]
    VS_ComplaintOfficerRole_Complaint["👤 投诉处理专员<br/>📄 质疑投诉单<br/>提出质疑投诉…"]
    VS_TenderOwnerRole_ExpertAssignment["👤 招标项目负责人<br/>📄 评标专家抽取/改…<br/>邀请评标专家 · 专家拒单/<br/>超…"]
    VS_ComplianceRole_ExpertScore["👤 合规复核岗<br/>📄 评标专家评分记录<br/>提交专家评分"]
    VS_ComplianceRole_BondShortageNotice["👤 合规复核岗<br/>📄 保证金不足通知单<br/>弃标没收"]
    VS_EXT_BankEscrowApi["🔌 银行保证金托管网关"]
    VS_ComplianceRole_BondShortageNotice ==>|异步外发| VS_EXT_BankEscrowApi
```

## 视图：`master_data_governance`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 16, 'bottom': 26}, 'nodeSpacing': 44, 'rankSpacing': 56, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph MASTER_GOV["📚 主数据治理（独立于交易主干流）"]
        MG_BiddingPolicy["🗂 招标评标政策参数<br/>创建政策参数"]
        MG_TenderProject["🗂 招标项目主档<br/>立项创建招标项目"]
    end
```
