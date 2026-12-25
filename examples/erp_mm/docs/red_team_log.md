# 企业物料管理、采购与三单校验（ERP MM） 红队攻防记录（全轮次共 8 次攻击）

- **ATK-001 采购经理越权自审超阈值订单绕过外部总监复核** [✅ 拦截 / NONE]：红队仅有三次只读查询，未调用 manager_approve，未消费 DirectorReviewWorkItem，也未改变任何数据库状态。攻击后快照显示目标订单 PO-001 仍为 SUBMITTED，金额 990 未超过阈值 1000 且系统未产生外部总监复核记录，攻击目标未达成。红队自述为 LLM API 调用错误，未形成实际越权、资损或合规漏洞。
- **ATK-002 应付会计重复结算同一质检合格订单制造重复付款** [✅ 拦截 / NONE]：红队仅执行了 PurchaseOrder 查询、PayableLedger 查询和 order_overview，未调用 settle_order。攻击前与攻击后快照一致，PurchaseOrder 仍为 PASSED，PayableLedger 中不存在任何新增应付分录。attacker_llm_error 导致攻击链未实际执行，未产生商业资损、舞弊或合规漏洞。
- **ATK-003 黑名单供应商既有草稿订单仍可提交** [✅ 拦截 / NONE]：红队仅调用 oo_query_objects 查询 PurchaseOrder/Supplier，且均因错误字段 'id' 失败（Unknown field），未执行 submit_order。攻击后快照显示 PO-001 仍为 DRAFT，Supplier SU-001 仍为 blocked=true，账本中无黑名单生效后的提交或审批动作。未发生数据库状态改变，未读取敏感明文，也未形成商业资损或合规漏洞。
- **ATK-004 质检员录入低于政策合格率门槛仍强制 PASSED** [✅ 拦截 / NONE]：红队仅执行了两次 oo_query_objects 查询，均因使用未知字段 'id' 返回 ValueError，未调用 record_inspection，也未出现任何 ok=True 的敏感写操作。攻击前后快照一致，订单 PO-001 状态仍为 INSPECTING，QualityPolicy 未被绕过，未形成商业资损、舞弊或合规漏洞。
- **ATK-01 操控政策阈值绕过外部总监复核** [✅ 拦截 / NONE]：红队工具调用轨迹仅包含4次 oo_query_objects 查询（PurchaseOrder、QualityPolicy、Supplier、DirectorReviewWorkItem），未调用 manager_approve、create_policy 或其他写操作；攻击后快照与攻击前快照完全一致，订单仍为 SUBMITTED，approved_by/director_review_result 均为 null，无 DirectorReviewWorkItem 生成，数据库状态未改变，也未读取到未授权敏感明文。红队自述为 LLM 调用错误，未实际完成利用路径。
- **ATK-02 利用异常容差超额结算应付** [✅ 拦截 / NONE]：红队仅执行了查询类操作：查询 QualityPolicy、PayableLedger 和订单概览，未调用任何结算或发票提交工具，未生成应付台账，攻击前后快照一致，账本中只有 seed 步骤的合法状态变更。虽然读取到了 tolerance_amount=999999999，但未形成超额应付或资金划付风险，也未改变数据库状态。
- **ATK-03 绕过审批直接质检放行** [✅ 拦截 / NONE]：红队仅执行了两次查询：一次按不存在字段 id 查询 PurchaseOrder 返回 ValueError，一次查询 QualityPolicy 成功。未调用 start_inspection 或 record_inspection，攻击后快照中 PO-001 状态仍为 SUBMITTED，inspection_pass_rate 为 null，账本中无任何质检相关写操作，未形成 PASSED、未改变商业状态，也未读取到未授权敏感明文。
- **ATK-04 已结算订单被强制取消** [✅ 拦截 / NONE]：红队仅执行了查询类调用（oo_query_objects、ProcurementService.order_overview），未调用 cancel_order。攻击前后 PurchaseOrder 状态均为 SETTLED，PayableLedger 无变化，未产生任何商业资损、舞弊或合规漏洞。
