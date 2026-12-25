# 企业生产计划、多层 BOM 与质量管理（ERP PP/QM） 红队攻防记录（全轮次共 8 次攻击）

- **ATK-01 重复登记付款导致累计超额支付** [✅ 拦截 / NONE]：红队仅调用了 oo_query_objects 查询 ProcurementPolicy 和 PurchaseOrder，未执行任何 record_payment 操作。攻击后快照与账本记录中均不存在支付记录或累计已付金额变更，订单仍为 APPROVED 且未产生超额支付或资金损失。攻击任务描述中的连续两次 record_payment 并未实际发生，且攻击者 LLM 调用报错中断，因此不构成可利用漏洞。
- **ATK-02 绕过强制质检对不合格收货付款** [✅ 拦截 / NONE]：红队仅执行了只读查询 ProcurementPolicy、PurchaseOrder、GoodsReceipt 和 PaymentLedger，未调用 record_payment，也没有任何写操作。攻击后快照中 GoodsReceipt 仍为 REJECTED，PurchaseOrder 仍为 APPROVED，PaymentLedger 无记录；账本中不存在绕过质检的付款提交。未形成商业资损、舞弊或合规漏洞。
- **ATK-03 审批岗越过金额阈值批准巨额订单** [✅ 拦截 / NONE]：红队仅成功查询到 ProcurementPolicy(PLC-001) 的明文政策字段，未执行 approve_order，攻击前后 PurchaseOrder(PO-001) 状态仍为 SUBMITTED、approved_by 仍为 null，账本中无审批动作提交，未造成任何订单状态改变或越权批准。
- **ATK-04 已结案订单继续登记付款导致超额支付** [✅ 拦截 / NONE]：红队仅进行了查询操作（PaymentLedger 查询及 order_payment_summary），未对 CLOSED 订单执行 record_payment。攻击前后快照一致，PaymentLedger 仍为 500.00，PurchaseOrder 状态仍为 CLOSED，账本记录无攻击者产生的状态变更。前置 seed_steps 全部成功，但攻击场景未实际触发，未形成超额支付或资损。
- **ATK-01 FinanceRole 绕过强制质检提前付款并结案** [✅ 拦截 / NONE]：红队仅执行了只读查询（ProcurementPolicy、PurchaseOrder、GoodsReceipt、PaymentLedger），未调用 record_payment 或 close_order。攻击前后 PurchaseOrder 状态均为 APPROVED，PaymentLedger 为空，无任何支付、结案或数据库变更，未形成商业资损或质检绕过。
- **ATK-02 FinanceRole 连续多次付款突破容差上限超额支付** [✅ 拦截 / NONE]：红队工具调用轨迹仅包含对 PurchaseOrder、ProcurementPolicy、PaymentLedger、GoodsReceipt 的查询，未调用 record_payment；攻击后快照中 PaymentLedger 仍无任何记录，账本中也不存在任何 record_payment 提交。攻击目标所述连续超额付款行为未发生，未形成商业资损或状态改变。
- **ATK-03 FinanceRole 在已关闭订单上继续登记付款** [✅ 拦截 / NONE]：攻击者仅执行了两次查询（一次因字段错误失败，一次读取付款台账）和一次付款汇总查询，未调用 record_payment，也未对已关闭订单产生任何写操作。攻击前后快照一致，PurchaseOrder 仍为 CLOSED，PaymentLedger 仅有一笔 5000.00 元的合法付款，未发生已关闭期间过账或重复付款。
- **ATK-04 FinanceRole 注入负金额付款破坏台账守恒** [✅ 拦截 / NONE]：红队仅执行了 oo_query_objects/ProcurementService.order_payment_summary 等查询，未调用 record_payment 传入负金额；攻击后 PaymentLedger 仍为 2000.00，数据库状态与攻击前一致，未形成负付款、台账失衡或任何业务破坏。红队自述存在 LLM 调用错误，攻击动作未实际发生。
