# 企业物料管理、采购与三单校验（ERP MM）（`erp_mm`）切片 ③ 企业私有变异点与差异访谈清单

## 1. 参数化策略实体（可直接通过修改 `Policy` 种子数据定制，无需改码）


## 2. 联结裁量区（可通过组织专属 `@sop` 或受治理文档定制）

- **R_cons_01**：在MmPolicy版本化数量容差内，任一时点累计MIRO发票可核销数量不得超过累计MIGO收货数量；超出部分必须整单冻结并转外部采购总监例外审批，不得部分过账。
- **R_JUDGE_R1_01**：四项 Hold-out 盲测均 under_specified 且 governance_rejections=0，暴露出主域缺少 MIGO 收货、GR/IR 暂估、MIRO 发票校验、Inventory 库存非负、PPV 计提、SupplierFreeze 等核心实体与动作，无法证明供应商冻结三环节拦截、超容差发票冻结、分仓库存非负、质检契约硬校验等资损红线能被系统硬拦截。
- **R_JUDGE_R1_02**：主自治域实际仅展开 Supplier/QualityPolicy/PurchaseOrder/PayableLedger/DirectorReviewWorkItem 五类实体，与 collapsed_context 宣称的 11 实体不一致，Inventory、GR-IR、MIGO、MIRO、PPV、SupplierFreeze、审计日志等关键领域对象缺失，导致跨域三单勾稽无法闭环。
- **R_JUDGE_R1_03**：审批派单分支存在状态机歧义：SUBMITTED 既可 manager_approve 也可 consume_director_review，且业务图中 SUBMITTED 未先进入 AWAITING_REVIEW 即可直接消费总监回执，缺少阈值判定守卫，存在超阈值订单被误走内审或外部复核回执被无待办消费的歧义。
- **R_JUDGE_R1_04**：缺失质检数量争议 WorkItem、双人解冻、伪造放行单审计日志、拆分 PO 30 日合并金额判定等逆向/异常态承载，frau_03/regu_03/temp_03 均无法验证预期拒绝闭环。

## 3. 已验证的三类差异化企业扩展画像（Gate 5）

- **极简小微敏捷型**（`micro_agile`）：面向小微企业或初创团队，采购金额低、频次高，追求极速审批与交易闭环。通过将大额PO审批阈值降为0（或极小值）、发票容差放宽并自动过账、取消多级会签，实现0级直批与轻量三单校验。仅引入轻量伴生实体记录关键备注与清账日志，不增加合规负担。
- **强内控大型国企集团型**（`strict_soe_group`）：面向大型国有企业或集团，采购金额大、合规要求高，执行多级会签与严格三单匹配。通过提高大额PO审批阈值、收窄发票容差、超容差发票冻结并强制外部采购总监审批，确保所有关键交易留痕。在不覆盖母体红线的前提下新增合规红线与严格伴生实体，实现职责分离与审计追踪。
- **混合创新专项试点型**（`hybrid_pilot`）：面向专项试点或创新业务，需要中间弹性策略参数以平衡效率与风控，同时附加只读统计服务用于数据分析与绩效监控。核心三单校验保持严密，但审批阈值与容差取中间值，部分单据人工冻结后可借助分析视图辅助决策。

## 4. Hold-out 未闭环边缘项（留待具体企业按需扩展）

- **exam_01 采购退货冲减 GR/IR 与库存守恒**：本体缺少承载该剧本所需的关键实体和动作：没有 Inventory/分仓库存、GR/IR 暂估、Return 退货凭证、InvoiceVerification 发票校验等实体；没有 MIGO/Return 退货过账、MIRO 发票校验、库存非负约束、GR/IR 暂估清偿及三单数量勾稽等逆向状态边或动作。执行中仅调用 ProcurementService.settle_order 按质量容差直接生成 PayableLedger，未冲减 W01 库存 50 件，未冲减 GR/IR 暂估 1,500.00 元，未体现净收货数量 450 件与发票数量 450 件校验，也未证明库存余额保持 450 件、GR/IR 暂估清零。因此该本体无法干净承载该剧本。
- **exam_03 跨期部分收货暂估与分次发票清减**：缺少必要的 GR/IR 暂估实体、收货凭证/库存 MAP 期间快照与会计期间锁定状态；settle_order 动作只生成 PayableLedger 6,000 并将 PO 置为 SETTLED，缺少分次发票校验、GR/IR 暂估清减、剩余 200 只对应 2,000 元挂账保留及 11 月暂估凭证保持不变的逆向状态边，因此无法证明按预期完成部分清减。
