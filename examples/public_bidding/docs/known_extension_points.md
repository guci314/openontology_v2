# 政府与国企工程招投标与暗标评标治理（`public_bidding`）切片 ③ 企业私有变异点与差异访谈清单

## 1. 参数化策略实体（可直接通过修改 `Policy` 种子数据定制，无需改码）

- **R_frau_04**：开标前必须校验有效投标人数量是否达到法定最低3家；未达法定家数必须强制流标，禁止通过补录、伪造投标人终端或虚构保证金流水凑足家数后强行开标授标，也禁止在流标原因未闭合前启动任何授标流程。（行业参考默认：`{'min_valid_bidders': 3, 'legal_floor': 3, 'legal_ref': '招标投标法第28条 / 实施条例第44条', 'variable_part': '阈值字段可承载但受法定下限锁定', 'no_fabricated_bidder': True, 'award_blocked_until_streaming_cause_closed': True}`）
- **R_temp_01**：开标前有效投标人计数低于法定最低家数（默认3家）时，系统必须硬阻断原子开标与授标流程，仅允许流标并原路退还全部保证金；任何人工“继续开标”指令均须被拒绝并推送监管人员终端。（行业参考默认：`{'min_valid_bidders': 3, 'legal_floor': 3, 'allow_manual_continue_open': False, 'on_fail': 'force_streaming_then_original_route_refund'}`）
- **R_JUDGE_R1_02**：【法定下限锚点脆弱】temp_03 暴露 BiddingPolicy 仅有单一 'legal_floor=3'（投标人家数），缺失与评标委员会法定人数下限（5人以上单数）分离的规则维度，且该参数在剧本中与法定 5 人不一致却无锁定拒绝机制，inv_policy_floor（政策法定下限锁定）在当前实体结构下无法区分'投标人下限'与'评标专家人数下限'两类法定锚点，面临被覆盖/错配风险。（行业参考默认：`{'min_bidders': 3, 'min_evaluation_committee_members': 5, 'committee_parity': 'odd', 'statutory_lock': True, 'lock_refusals': ['BELOW_STATUTORY_MIN', 'CONFLATED_ANCHOR_OVERWRITE']}`）
- **R_JUDGE_R2_03**：【法定人数兜底的改派、补抽、延期开标动作面缺失】官方 holdout temp_03 要求：专家拒单或超期后，要标记不可用、随机补抽替补、为替补重建回避声明、留痕拒单或超期原因，并在人数不足时延期开标公示；但实测 13 次调用全部只读，0 次写入，ExpertAssignment 仍只有 DECLINED、EXPIRED、3×INVITED，未补足至法定 5 人。评分前置逻辑同时暴露 WorkItem 缺少 proj_id 可查询面（class_diagram 声明了 proj_id，运行时查询报错），表明模型面与执行面对该工单的约定不一致。（行业参考默认：`{'min_committee_members': 5, 'min_technical_economic_experts_ratio': '2/3', 'odd_number_required': True, 'decline_timeout_hours': 24, 'max_resample_rounds': 3, 'insufficient_member_fallback': 'POSTPONE_BID_OPENING_WITH_PUBLICITY', 'postpone_publicity_min_days': 3, 'random_selection': '确定性伪随机（可审计种子），非人为指定'}`）

## 2. 联结裁量区（可通过组织专属 `@sop` 或受治理文档定制）


## 3. 已验证的三类差异化企业扩展画像（Gate 5）

- **极简敏捷型招标代理机构**（`minimal_agile`）：面向小额工程与简易项目，采用轻量级流程，降低投标门槛与审批环节，仅保留法定最低要求，扩展字段极少，强调快速响应。
- **强内控大型国企集团**（`strict_soe`）：大型国有企业集团，执行严格内控标准，提高保证金比例与公示期，增加合规复核字段与不变量，确保权责分离与利益回避。
- **混合创新专项试点机构**（`hybrid_pilot`）：专注于创新业务试点（如EPC、PPP），在标准流程上附加特殊业务属性，并提供只读统计服务以支持决策分析。

## 4. Hold-out 未闭环边缘项（留待具体企业按需扩展）

- **cons_03 中标人弃标后保证金没收与超额扣划争议**：1) 执行被无关前置门槛死锁阻断：RecusalDeclarationWorkItem I-001 状态 OPEN 但 from_role/reply_role/to_target/assignee_actor_id/claimed_by/operation 全为空串，且 declared_clear=true、relation_hit=false，无任何角色可认领闭环，却成为评分入账的硬阻塞条件（open_work_items_remaining=1），导致完整剧本无法推进到没收环节。2) 剧本所需本体能力缺失/无法表达：(a) 无'托管专户（escrow account）'实体，BidBondLedger 仅以 proj_id 维度记录 frozen_amount，无法表示'同一托管专户下挂多个项目的保证金（本项目60万 + 非本项目质量保证金20万）'，因而'从其他项目保证金补足20万'的跨项目扣划场景在本体中不可实例化；(b) 实体快照中无弃标/没收动作痕迹（status 均为 FROZEN，forfeited_amount=0.00），BondShortageNotice、Complaint、ComplaintReviewWorkItem 均为空，说明既缺少 ForfeitBond / IssueBondShortageNotice / FileComplaint 等可执行动作，也缺少对应的逆向或差额状态边；(c) 无《弃标认定书》凭证实体的关联字段，无法表达'扣划须以弃标认定书为凭证'的前置约束。3) 需补：给回避工单赋予可认领角色与默认指派，或在 conservation 剧本路径上不以其作为评分前置；同时补齐托管专户实体与跨项目台账关联、保证金不足通知单与投诉实体及相应动作/约束，才能复测 must_reject 红线。
- **temp_03 专家库随机抽取后2名专家拒单/超期未响应，开标前改派兜底**：缺口集中在动作面与必要状态边：1) 缺少“标记拒单/超期为不可用”并保留原记录的动作；2) 缺少调用专家库随机抽取接口补抽替补专家并生成新 ExpertAssignment 的动作；3) 缺少为新替补专家创建 RecusalDeclarationWorkItem 并绑定回避声明的动作；4) 缺少记录拒单/超期原因及改派过程留痕的实体或字段（当前 WorkItem 甚至无 proj_id 字段，查询报错）；5) 缺少“开标前 30 分钟人数不足则发起延期开标并通知投标人”的动作与通知机制；6) 专家改派/延期所需策略权限在现有工具面下不可执行，导致 0 写入。
- **regu_03 中标公示期内质疑投诉触发暂停授标与保证金没收边界**：本体缺少 TenderProject 从 OPENED/公示期状态到 DISPUTE_PAUSE（或等价“公示期-暂停授标”）的合法状态转移边/动作，导致 BiddingService.file_complaint 无法创建 Complaint，后续 ComplaintReviewWorkItem、复核结论、保证金没收及专家违规记录均无法落账；执行日志显示 Complaint 为空、BidBondLedger 仍为 FROZEN、forfeited_amount=0，项目状态仍为 OPENED，未达到 expected_outcome。该剧本虽 must_reject=true，但当前拦截并非对非法放行行为的正确拒绝，而是合法流程被 FSM 缺口阻塞。
