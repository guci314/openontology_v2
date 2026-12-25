# 企业销售分销、信用控制与发货开票（ERP SD）（`erp_sd`）确定性业务蓝图

> 由 OpenOntology v4 内核确定性投影生成（SHA-256: `e55bc203276faa84`）。

## 视图：`service_boundary`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph CORE["业务系统核心 · 公开招标暗标密投、集中…"]
        INT_S_TenderService["⚙ 招标业务流程服务（内部服务）"]
        DOM_CORE[("📦 领域模型<br/>招标项目主档 · 招标法定门槛政策参数<br/>密封投标文件 · 公开开标记录 等7类<br/>3 条业务红线")]
    end
    INT_S_TenderService --> DOM_CORE
```

## 视图：`domain_model`

```mermaid
classDiagram
    class TenderProject["招标项目主档"] {
        +文本 招标项目编号 [主键]
        +文本 项目名称
        +文本 招标代理机构 [数据范围]
        +时间 投标截止时间
        +整数 评标委员会法定人数
        +整数 已回避专家人数
        +文本 项目状态
    }
    class BidPolicy["招标法定门槛政策参数"] {
        +文本 政策编号 [主键]
        +整数 法定最低有效投标人家数
        +整数 评标委员会最低人数
        +是否 评标委员会须为单数
        +小数 投标保证金比例
    }
    class SealedBid["密封投标文件"] {
        +文本 密封投标编号 [主键]
        +文本 招标代理机构 [数据范围]
        +关联_招标项目主档 所属招标项目
        +文本 作用域密文载荷 [脱敏]
        +文本 信封状态
    }
    class OpenedBid["公开开标记录"] {
        +文本 开标记录编号 [主键]
        +关联_招标项目主档 所属招标项目
        +文本 投标人名称
        +小数 投标报价
        +时间 开标时间
    }
    class BidScore["评标专家评分记录"] {
        +文本 评分记录编号 [主键]
        +关联_招标项目主档 所属招标项目
        +关联_公开开标记录 对应开标记录
        +文本 评标专家工号
        +小数 综合得分
        +文本 评分说明
    }
    class BidBondLedger["投标保证金台账"] {
        +文本 保证金台账编号 [主键]
        +文本 招标代理机构 [数据范围]
        +关联_招标项目主档 所属招标项目
        +关联_密封投标文件 对应密封投标
        +文本 缴款人
        +小数 保证金金额
        +是否 是否已退还
    }
    class ExpertReviewTask["评标打分的实名协办待办"] {
        <<协作待办>>
        +开始处理待办()
        +释放已认领待办()
        +标记待办完成()
        +驳回待办()
        +取消待处理协作待办()
    }
    class ExpertReviewResult["专家评标回执"] {
        <<回执契约>>
        +文本 招标项目编号
        +是否 是否申报利害关系
        +文本 专家评标意见
    }
    class BusinessInvariants["业务红线"] {
        <<业务红线>>
        +红线1 保证金台账金额不得为负。
        +红线2 已解封信封必须彻底销毁密文载荷。
        +红线3 评标得分必须处于法定区间。
    }
    SealedBid --> TenderProject : 所属招标项目
    OpenedBid --> TenderProject : 所属招标项目
    BidScore --> TenderProject : 所属招标项目
    BidScore --> OpenedBid : 对应开标记录
    BidBondLedger --> TenderProject : 所属招标项目
    BidBondLedger --> SealedBid : 对应密封投标
    ExpertReviewTask ..> ExpertReviewResult : 回执契约
```

## 视图：`happy_path.mermaid`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    HP_START(("● 开始"))
    subgraph HP_LANE_CORE_FLOW["⚙ 公开招标暗标密投…"]
        HP_OP_TenderService_submit_sealed_bid["⚡ 投递暗标<br/>初始：密封中"]
        HP_OP_TenderService_open_bids["⚡ 集中开标解封<br/>→ 已开标"]
        HP_OP_TenderService_record_score["⚡ 录入评标得分"]
    end
    HP_END(("● 结束"))
    HP_START --> HP_OP_TenderService_open_bids
    HP_START --> HP_OP_TenderService_submit_sealed_bid
    HP_OP_TenderService_open_bids --> HP_OP_TenderService_record_score
    HP_OP_TenderService_submit_sealed_bid --> HP_END
    HP_OP_TenderService_record_score --> HP_END
    classDef hpEndNode stroke-width:3px;
    class HP_END hpEndNode;
```

## 视图：`happy_path.omitted_summary`

```mermaid
已省略非主干分支：可选协作分支（派发评标待办）；基础档案与台账维护（创建招标项目、配置招标法定门槛、发布招标公告、定标确认中标人、流标废标处置）
```

## 视图：`business_process`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart TB
    BP_START(("●"))
    subgraph LANE_CORE_FLOW["⚙ 公开招标暗标密投…"]
        BP_OP_TenderService_submit_sealed_bid["⚡ 投递暗标<br/>初始：密封中"]
        BP_OP_TenderService_open_bids["⚡ 集中开标解封<br/>→ 已开标"]
        BP_OP_TenderService_record_score["⚡ 录入评标得分"]
        BP_OP_TenderService_dispatch_review_task["⚡ 派发评标待办"]
    end
    BP_START --> BP_OP_TenderService_submit_sealed_bid
    BP_START --> BP_OP_TenderService_open_bids
    BP_START --> BP_OP_TenderService_record_score
    BP_START --> BP_OP_TenderService_dispatch_review_task
```

## 视图：`overview`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph ENT["核心业务实体"]
        E_TenderProject["招标项目主档<br/>(实体)"]
        E_BidPolicy["招标法定门槛政策参数<br/>(实体)"]
        E_SealedBid["密封投标文件<br/>(实体)"]
        E_OpenedBid["公开开标记录<br/>(实体)"]
        E_BidScore["评标专家评分记录<br/>(实体)"]
        E_BidBondLedger["投标保证金台账<br/>(实体)"]
        E_ExpertReviewTask["评标打分的实名协办待办<br/>(协作待办)"]
    end
    subgraph SRVS["业务服务"]
        SV_TenderService["招标业务流程服务<br/>(内部服务)"]
    end
    E_SealedBid -->|所属招标项目| E_TenderProject
    E_OpenedBid -->|所属招标项目| E_TenderProject
    E_BidScore -->|所属招标项目| E_TenderProject
    E_BidScore -->|对应开标记录| E_OpenedBid
    E_BidBondLedger -->|所属招标项目| E_TenderProject
    E_BidBondLedger -->|对应密封投标| E_SealedBid
```

## 视图：`class_diagram`

```mermaid
classDiagram
    class TenderProject {
        +str id [PK]
        +str name
        +str agency_org
        +datetime bid_deadline
        +int committee_size
        +int recused_count
        +str status
    }
    class BidPolicy {
        +str id [PK]
        +int min_bidders
        +int min_committee
        +bool require_odd_committee
        +Decimal bid_bond_rate
    }
    class SealedBid {
        +str id [PK]
        +str agency_org
        +Ref_TenderProject proj_id
        +str sealed_payload [masked]
        +str status
    }
    class OpenedBid {
        +str id [PK]
        +Ref_TenderProject proj_id
        +str bidder_org
        +Decimal quote
        +datetime opened_at
    }
    class BidScore {
        +str id [PK]
        +Ref_TenderProject proj_id
        +Ref_OpenedBid bid_id
        +str expert_id
        +Decimal score
        +str remark
    }
    class BidBondLedger {
        +str id [PK]
        +str agency_org
        +Ref_TenderProject proj_id
        +Ref_SealedBid bid_id
        +str payer_org
        +Decimal deposit
        +bool refunded
    }
    class ExpertReviewTask {
        <<WorkItem>>
        +start()
        +release()
        +complete()
        +reject()
        +cancel()
    }
    class TenderService {
        <<Service>>
        +create_project()
        +set_policy()
        +publish_project()
        +submit_sealed_bid()
        +award_project()
        +fail_project()
        +open_bids()
        +record_score()
        +dispatch_review_task()
    }
    SealedBid --> TenderProject : proj_id
    OpenedBid --> TenderProject : proj_id
    BidScore --> TenderProject : proj_id
    BidScore --> OpenedBid : bid_id
    BidBondLedger --> TenderProject : proj_id
    BidBondLedger --> SealedBid : bid_id
    WorkItem <|-- ExpertReviewTask
```

## 视图：`state_diagrams.TenderProject`

```mermaid
stateDiagram-v2
    state "草稿" as DRAFT
    state "已发布公告" as PUBLISHED
    state "已开标" as OPENED
    state "已流标废标" as FAILED
    state "已定标" as AWARDED
    [*] --> DRAFT
    DRAFT --> PUBLISHED : 发布招标公告
    PUBLISHED --> OPENED : 集中开标解封
    PUBLISHED --> FAILED : 流标废标…
    OPENED --> AWARDED : 定标确认中标人
    OPENED --> FAILED : 流标废标…
    AWARDED --> [*]
    FAILED --> [*]
```

## 视图：`state_diagrams.SealedBid`

```mermaid
stateDiagram-v2
    state "密封中" as SEALED
    state "已解封" as OPENED
    [*] --> SEALED
    SEALED --> OPENED
    OPENED --> [*]
```

## 视图：`state_diagrams.ExpertReviewTask`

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

## 视图：`master_data_governance`

```mermaid
%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, 'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%
flowchart LR
    subgraph MASTER_GOV["📚 主数据治理（独立于交易主干流）"]
        MG_TenderProject["🗂 招标项目主档<br/>创建招标项目 · 发布招标公<br/>告 · 定标确认中标人 · 流…"]
        MG_BidPolicy["🗂 招标法定门槛政策参数<br/>配置招标法定门槛"]
    end
```
