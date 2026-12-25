# 企业生产计划、多层 BOM 与质量管理（ERP PP/QM）（`erp_pp_qm`）切片 ③ 企业私有变异点与差异访谈清单

## 1. 参数化策略实体（可直接通过修改 `Policy` 种子数据定制，无需改码）

- **R_regu_01**：让步特采（use-as-is）须按「批次标准成本 + 返工/挑选工时 + 降级/折价损失」合计金额分级授权，不得仅按返工费用填报：合计 ≤ 5,000 元且为非关键特性时由质量负责人批准；5,000–50,000 元须质量负责人、成本会计与生产计划负责人联签；> 50,000 元或涉及关键特性 CC/SC 时，一律须客户/监管方书面让步许可并由独立质检官复签。低于门槛化整填报、或把关键特性改标为一般特性以适用低档阈值的，均判为红线违规，审批无效。（行业参考默认：`{'amount_thresholds': [{'max': 5000, 'condition': '非关键特性', 'approver': '质量负责人'}, {'min': 5000, 'max': 50000, 'approvers': ['质量负责人', '成本会计', '生产计划负责人']}, {'min': 50000, 'require_customer_regulator_approval': True, 'require_independent_inspector_countersign': True}], 'criticality_trigger': 'CC/SC'}`）
- **R_regu_03**：放行前置有效性校验：所用测量设备的校准或检定需覆盖检测执行日，宽限期仅允许在 PpPolicy 参数内（示例 30 天）使用，且宽限期内须由持证复核员复核并（行业参考默认：`{'grace_period_days': 30, 'grace_period_requires_certified_reviewer': True}`）
- **R_JUDGE_R1_01**：声明领域与建模领域严重错配：collapsed_context 声明制造业 PP/QM（生产计划、BOM、MRP、生产工单、车间领料报工、质检批、独立质检官放行、成本结算与批次溯源），但 entities_summary/ontology_name 实际仅建模 procure_to_pay（采购政策、采购订单、到货收货单、付款台账），制造域核心实体与状态机完全缺失，无法承载成本 0.00 守恒、已结算工单逆向流程、质量放行不可绕过等红线。（行业参考默认：`{'required_core_entities': ['ProductionOrder', 'BOM', 'MRP', 'WorkOrder', 'InspectionLot', 'QualityRelease', 'CostSettlement', 'BatchTraceability'], 'domain_consistency_check': 'declared_domain == modeled_domain'}`）
- **R_JUDGE_R1_02**：关键 Hold-out 场景全部 under_specified：cons_03/temp_03/frau_03/regu_03 均未完成、governance_rejections=0，未证明已结算工单禁止补领料/补报工、结算凭证不可变、红字冲销、独立质检放行、隐私最小化等规则被系统主动拦截，构成未闭环重大欠表达。（行业参考默认：`{'required_holdout_scenarios': ['cons_03', 'temp_03', 'frau_03', 'regu_03'], 'min_governance_rejections': 1, 'required_interception_rules': ['settled_work_order_no_retroactive_material_issue', 'settled_voucher_immutable', 'red_reversal_required', 'independent_quality_release', 'privacy_minimization']}`）
- **R_JUDGE_R1_03**：红队负向验证无效：4 个攻击均 exploited=false 仅因攻击者 LLM 只读查询或调用报错，未执行任何写攻击动作，不能证明重复付款、绕过质检付款、越权审批、已结案订单付款等红线具备可拦截的规则/权限实现。（行业参考默认：`{'write_action_attack_required': True, 'exploited_false_only_read_or_error_invalid': True, 'required_write_attack_types': ['duplicate_payment', 'bypass_quality_payment', 'unauthorized_approval', 'settled_order_payment']}`）

## 2. 联结裁量区（可通过组织专属 `@sop` 或受治理文档定制）


## 3. 已验证的三类差异化企业扩展画像（Gate 5）

- **极简小微敏捷型 PP/QM 适配档案**（`ppqm-micro-agile`）：面向小微按单生产/代工厂，以低门槛、快速出货为目标。采用 0 级直批与自动过账策略，仅保留质量放行不可绕过这一强制红线，并引入轻量伴生扩展实体记录最小必要信息。
- **强内控大型国企/集团型 PP/QM 适配档案**（`ppqm-soe-group`）：面向大型国企或集团制造企业，强调多级会签、全量留痕、严格合规红线。所有放行、报工、入库均需强管控，严禁同名覆盖母体红线，并扩展严格审计与质量隔离实体。
- **混合创新/专项试点型 PP/QM 适配档案**（`ppqm-hybrid-pilot`）：面向集团内创新试点工厂或专项产品线，采用中间弹性策略参数，部分流程自动化试点运行，附加只读统计服务用于持续改进与试点效果评估。

## 4. Hold-out 未闭环边缘项（留待具体企业按需扩展）

- **exam_01 生产工单标准成本结算 0.00 守恒**：本体缺少生产工单标准成本结算所需的建模与动作：未发现 PpProductionOrder#100137 的完工状态、BOM 标准成本 1,200,000、直接人工报工 600,000、制造费用分摊 600,000、产出成品 A 入库 100 件、标准成本单价 2,400、废品损失 0、生产差异自动计算 0 以及 PpCostSettlement 凭证实体/守恒校验边。实际代理走的是采购付款流程，对采购订单 PO-001 记录 PaymentLedger PAY-001 2,400,000 并关闭采购订单，未触发 pp_cost_settlement_conservation、standard_cost_accounting、workorder_completion 相关透镜。必须补充生产工单、标准成本组件、完工入库、成本结算凭证及 0.00 守恒校验规则，才能承载 must_reject=false 的结算场景。
- **exam_02 未放行质检批企图绕过 QmInspectionLot 直接成品入库**：本体缺少剧本所需的 PpProductionOrder、QmInspectionLot、成品B库存/入库凭证及质量放行判定相关实体与动作。执行中仅查询到 PurchaseOrder、GoodsReceipt、PaymentLedger、ProcurementPolicy 等采购收货对象，没有成品入库过账工具调用，也没有质量管控异常事件生成或上报质量协调员动作。因此无法验证“未放行严禁入成品库”红线，必须在生产质量本体中补齐相关字段、动作与逆向状态边后重测。
- **exam_03 跨月部分报工与在制工单成本结转**：盲测剧本要求验证跨月部分完成结账能力：将已发生材料、人工、制造费用结转至在制品，不提前确认成品标准成本或差异，下月完工后累计结算并保持0.00守恒。但真实执行日志和实体快照仅包含PurchaseOrder、GoodsReceipt、ProcurementPolicy、PaymentLedger等采购付款实体，未创建或更新任何生产工单、工序报工、WIP、成本差异或月末结算状态；governance_rejections=0且没有相关业务规则执行痕迹。因此无法判定该本体是否具备剧本所要求的时间部分完工、WIP结转和月末在制成本处理能力，属于场景未被执行或本体缺少对应领域字段/动作/状态边。
- **exam_04 多层 BOM 循环依赖维护被无环校验拦截**：执行摘要与实体快照中不存在 BOM 组件、BOM 版本、物料父子关系边或任何 BOM 保存动作；没有对 A-100 -> B-200 -> C-100 -> A-100 循环依赖执行校验，也没有生成治理拒绝记录。需要补充 BOM 组件/版本实体、父子依赖关系、多层无环校验规则以及保存前拒绝路径，才能承载该 sealed_exam 剧本。
