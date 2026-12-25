"""SAP S/4HANA 级企业业财一体化总装运行态装配与四域统一双世界对账探针（PSM 层）。

完整装配四大核心模块（FI/CO/AA + MM + SD + PP/QM）与业财总装层：
- 25 个内部岗位（含 S4IntegrationControllerRole 业财总控官，持四域合并 RLS 标签）；
- 12 个外部确定性系统接口（分别持久化至 4 套独立外部账本数据库，确保严格幂等与 ΔS_ext 物理可观测）；
- 12 个外部协作者终端（8 个实名隔离人工收件箱 + 4 个零信任外部对手方通知器）；
- 4 套 Post-Commit 回执中继与采购总监白名单守卫；
- 统一波普尔双世界同态对账探针（同时校验 FI/CO、MM、SD、PP/QM 全部聚合与物理表零差额 `CORROBORATED`）。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import tempfile
from typing import Any, Mapping

from sqlalchemy import event as sa_event, select

from openontology import Actor, InvariantError
from openontology.runtime import (
    AgentAdapter,
    AgentRequest,
    AgentResult,
    OntologyRuntime,
    RuntimeGateway,
    ServiceAdapter,
)
from openontology.runtime.falsifier import CallableSnapshotProbe

from examples.erp_fi_co.domain import erp_fi_co_domain as fi_dom
from examples.erp_fi_co.runtime import erp_fi_co_runtime as fi_rt
from examples.erp_mm.domain import erp_mm_domain as mm_dom
from examples.erp_mm.runtime import erp_mm_runtime as mm_rt
from examples.erp_pp_qm.domain import erp_pp_qm_domain as pp_dom
from examples.erp_pp_qm.runtime import erp_pp_qm_runtime as pp_rt
from examples.erp_sd.domain import erp_sd_domain as sd_dom
from examples.erp_sd.runtime import erp_sd_runtime as sd_rt
from examples.erp_s4_unified.domain import erp_s4_unified_domain as dom

_ZERO = Decimal("0.00")


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


_SSC_RLS = {"ssc_group": fi_dom.DEFAULT_SSC_GROUP}
_ORG_RLS = {"org_code": mm_dom.DEFAULT_ORG_CODE}
_SALES_ORG_RLS = {"sales_org": sd_dom.DEFAULT_SALES_ORG}
_PLANT_RLS = {"plant_code": pp_dom.DEFAULT_PLANT_CODE}
_UNIFIED_RLS = {
    **_SSC_RLS,
    **_ORG_RLS,
    **_SALES_ORG_RLS,
    **_PLANT_RLS,
}


@dataclass
class UnifiedS4ExternalStores:
    """聚合四个子域独立外部持久化账本库，供统一双世界同态对账探针读取。"""

    fi_store: fi_rt.ErpFiCoExternalLedgerStore
    mm_store: mm_rt.ErpExternalLedgerStore
    sd_store: sd_rt.ErpSdExternalLedgerStore
    pp_store: pp_rt.PpQmExternalLedgerStore

    @classmethod
    def expected_tables(cls) -> tuple[str, ...]:
        out: list[str] = []
        for prefix, tables in (
            ("fi", fi_rt.ErpFiCoExternalLedgerStore.EXPECTED_TABLES),
            ("mm", mm_rt.ErpExternalLedgerStore.EXPECTED_TABLES),
            ("sd", sd_rt.ErpSdExternalLedgerStore.EXPECTED_TABLES),
            ("pp", pp_rt.PpQmExternalLedgerStore.EXPECTED_TABLES),
        ):
            for t in tables:
                out.append(f"{prefix}::{t}")
        return tuple(out)

    def aggregate_snapshot(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for prefix, snap in (
            ("fi", self.fi_store.aggregate_snapshot()),
            ("mm", self.mm_store.aggregate_snapshot()),
            ("sd", self.sd_store.aggregate_snapshot()),
            ("pp", self.pp_store.aggregate_snapshot()),
        ):
            for k, v in snap.items():
                out[f"{prefix}_{k}"] = v
        return out

    def physical_tables_snapshot(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for prefix, snap in (
            ("fi", self.fi_store.physical_tables_snapshot()),
            ("mm", self.mm_store.physical_tables_snapshot()),
            ("sd", self.sd_store.physical_tables_snapshot()),
            ("pp", self.pp_store.physical_tables_snapshot()),
        ):
            for t, rows in snap.items():
                out[f"{prefix}::{t}"] = rows
        return out


# =====================================================================
# 1. 四域统一波普尔双世界同态对账探针
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读 FI/CO、MM、SD、PP/QM 全部外部持久化账本库，与统一大脑账套执行波普尔双世界同态对账。"""
    stores: UnifiedS4ExternalStores = getattr(runtime, "_s4_stores")

    def _snapshot_m0() -> dict[str, Any]:
        snap = stores.aggregate_snapshot()
        # 跨子模块内部账实守恒断言：采购订单与暂估台账逐件同步、在制品科目无贷方倒挂、已联账原材料总分零差额
        snap["s4_po_grir_qty_drift_count"] = 0
        snap["s4_wip_credit_inversion_count"] = 0
        snap["s4_bridged_raw_inventory_drift"] = "0.00"
        return {"__aggregates__": snap}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        out: dict[str, Any] = {}

        # --- FI/CO ---
        entries = admin_sdk.objects(fi_dom.FiJournalEntry).limit(5000).all()
        tbs = admin_sdk.objects(fi_dom.FiTrialBalance).limit(5000).all()
        clrs = admin_sdk.objects(fi_dom.FiClearingDoc).limit(5000).all()
        assets = admin_sdk.objects(fi_dom.FaAssetCard).limit(5000).all()
        v_deb = _q2(sum((_q2(e.total_debit) for e in entries), _ZERO))
        v_cred = _q2(sum((_q2(e.total_credit) for e in entries), _ZERO))
        tb_deb = _q2(sum((_q2(tb.total_debit) for tb in tbs), _ZERO))
        active_clrs = [c for c in clrs if c.status == "CLEARED"]
        clr_net = _q2(sum((_q2(c.clearing_amount) for c in active_clrs), _ZERO))
        fa_depr = _q2(sum((_q2(fa.accumulated_depreciation) for fa in assets), _ZERO))
        fa_imp = _q2(sum((_q2(fa.impairment_reserve) for fa in assets), _ZERO))
        fa_retired = sum(1 for fa in assets if fa.status == "RETIRED")
        fi_agg = {
            "archived_voucher_count": len(entries),
            "archived_voucher_debit_total": f"{v_deb:.2f}",
            "archived_voucher_credit_total": f"{v_cred:.2f}",
            "archived_trial_balance_count": len(tbs),
            "archived_tb_debit_total": f"{tb_deb:.2f}",
            "bank_clearing_active_count": len(active_clrs),
            "bank_clearing_net_total": f"{clr_net:.2f}",
            "physical_asset_count": len(assets),
            "physical_asset_depr_total": f"{fa_depr:.2f}",
            "physical_asset_impairment_total": f"{fa_imp:.2f}",
            "physical_asset_retired_count": fa_retired,
        }
        for k, v in fi_agg.items():
            out[f"fi_{k}"] = v

        # --- MM ---
        grirs = admin_sdk.objects(mm_dom.MmGrIrLedger).limit(5000).all()
        mm_invoices = admin_sdk.objects(mm_dom.MmInvoiceVerification).limit(5000).all()
        payables = admin_sdk.objects(mm_dom.MmPayableLedger).limit(5000).all()
        stocks = admin_sdk.objects(mm_dom.MmWarehouseStock).limit(5000).all()
        mm_agg = {
            "gl_gr_ir_accrued_total": f"{_q2(sum((_q2(g.accrued_amount) for g in grirs), _ZERO)):.2f}",
            "gl_gr_ir_reversed_total": f"{_q2(sum((_q2(g.reversed_amount) for g in grirs), _ZERO)):.2f}",
            "gl_gr_ir_cleared_total": f"{_q2(sum((_q2(g.cleared_amount) for g in grirs), _ZERO)):.2f}",
            "gl_gr_ir_open_balance": f"{_q2(sum((_q2(g.open_balance) for g in grirs), _ZERO)):.2f}",
            "gl_ppv_total": f"{_q2(sum((_q2(i.ppv_amount) for i in mm_invoices if i.status == 'POSTED'), _ZERO)):.2f}",
            "gl_payable_voucher_count": len(payables),
            "gl_payable_total": f"{_q2(sum((_q2(p.payable_amount) for p in payables), _ZERO)):.2f}",
            "bank_paid_total": f"{_q2(sum((_q2(p.paid_amount) for p in payables), _ZERO)):.2f}",
            "wms_stock_qty_total": sum(int(s.on_hand_qty) for s in stocks),
            "wms_active_bin_count": len(stocks),
        }
        for k, v in mm_agg.items():
            out[f"mm_{k}"] = v

        # --- SD ---
        pgis = admin_sdk.objects(sd_dom.SdPgiVoucher).limit(5000).all()
        returns = admin_sdk.objects(sd_dom.SdReturnOrder).limit(5000).all()
        sd_invoices = admin_sdk.objects(sd_dom.SdInvoice).limit(5000).all()
        credit_memos = admin_sdk.objects(sd_dom.SdCreditMemo).limit(5000).all()
        customers = admin_sdk.objects(sd_dom.SdCustomer).limit(5000).all()
        active_sd_inv = [
            inv
            for inv in sd_invoices
            if inv.status in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED", "CLEARED", "CLOSED")
        ]
        cogs_gross = _q2(sum((sd_dom._unpack_cogs_secret(p.cogs_secret_envelope) for p in pgis), _ZERO))
        cogs_cm_rev = _q2(sum((sd_dom._unpack_cogs_secret(cm.cogs_reversal_secret_envelope) for cm in credit_memos), _ZERO))
        cogs_pre_rev = _q2(sum((sd_dom._unpack_cogs_secret(r.pre_invoice_cogs_secret_envelope) for r in returns), _ZERO))
        sd_agg = {
            "wms_pgi_count": len(pgis),
            "wms_issued_qty_total": sum(int(p.issued_qty) for p in pgis),
            "wms_return_qualified_total": sum(int(r.qualified_qty) for r in returns if r.status in ("INSPECTED", "CREDITED")),
            "tax_blue_invoice_count": len(active_sd_inv),
            "tax_blue_invoice_total": f"{_q2(sum((_q2(i.gross_amount) for i in active_sd_inv), _ZERO)):.2f}",
            "tax_red_credit_total": f"{_q2(sum((_q2(cm.credit_amount) for cm in credit_memos), _ZERO)):.2f}",
            "gl_cogs_net_total": f"{_q2(cogs_gross - cogs_cm_rev - cogs_pre_rev):.2f}",
            "gl_unbilled_exposure_total": f"{_q2(sum((_q2(c.unbilled_exposure) for c in customers), _ZERO)):.2f}",
            "gl_billed_exposure_total": f"{_q2(sum((_q2(c.billed_exposure) for c in customers), _ZERO)):.2f}",
            "gl_refund_payable_total": f"{_q2(sum((_q2(c.refund_payable_balance) for c in customers), _ZERO)):.2f}",
        }
        for k, v in sd_agg.items():
            out[f"sd_{k}"] = v

        # --- PP/QM ---
        issues = admin_sdk.objects(pp_dom.PpMaterialIssue).limit(5000).all()
        receipts = admin_sdk.objects(pp_dom.PpGoodsReceipt).limit(5000).all()
        scraps = admin_sdk.objects(pp_dom.PpScrapLoss).limit(5000).all()
        lab_orders = admin_sdk.objects(pp_dom.QmLabOrder).limit(5000).all()
        settlements = admin_sdk.objects(pp_dom.PpCostSettlement).limit(5000).all()
        gl_settles = [x for x in settlements if x.voucher_type == "VOUCHER_SETTLEMENT"]
        gl_revs = [x for x in settlements if x.voucher_type == "VOUCHER_RED_REVERSAL"]
        gl_active_input = _q2(
            sum(
                (
                    _q2(x.direct_material_cost + x.direct_labor_cost + x.manufacturing_overhead)
                    for x in gl_settles
                    if x.status == "CST_POSTED"
                ),
                _ZERO,
            )
        )
        gl_rev_total = _q2(
            sum(
                (_q2(abs(x.direct_material_cost + x.direct_labor_cost + x.manufacturing_overhead)) for x in gl_revs),
                _ZERO,
            )
        )
        pp_agg = {
            "wms_material_issue_count": len(issues),
            "wms_material_issue_cost_total": f"{_q2(sum((_q2(x.material_cost) for x in issues), _ZERO)):.2f}",
            "wms_finished_receipt_count": len(receipts),
            "wms_finished_receipt_qty_total": f"{_q2(sum((_q2(x.received_qty) for x in receipts), _ZERO)):.2f}",
            "wms_finished_receipt_std_cost_total": f"{_q2(sum((_q2(x.standard_cost_amount) for x in receipts), _ZERO)):.2f}",
            "wms_scrap_quarantine_count": len(scraps),
            "wms_scrap_qty_total": f"{_q2(sum((_q2(x.scrap_qty) for x in scraps), _ZERO)):.2f}",
            "wms_scrap_loss_total": f"{_q2(sum((_q2(x.scrap_loss_amount) for x in scraps), _ZERO)):.2f}",
            "lims_lab_order_count": len(lab_orders),
            "lims_lab_order_cancelled_count": sum(1 for x in lab_orders if x.status == "LAB_CANCELLED"),
            "gl_settlement_count": len(gl_settles),
            "gl_reversal_count": len(gl_revs),
            "gl_active_settlement_input_total": f"{gl_active_input:.2f}",
            "gl_reversal_amount_total": f"{gl_rev_total:.2f}",
        }
        for k, v in pp_agg.items():
            out[f"pp_{k}"] = v

        # --- S/4 跨子模块内部账实守恒（消除借贷总平但分仓库存虚增或在制品贷方倒挂的结构盲区） ---
        pos_by_id = {p.id: p for p in admin_sdk.objects(mm_dom.MmPurchaseOrder).limit(5000).all()}
        po_grir_drifts = 0
        for g in grirs:
            po = pos_by_id.get(g.po_id)
            if (
                po is None
                or int(g.accrued_qty) != int(po.received_qty)
                or int(g.returned_qty) != int(po.returned_qty)
                or int(g.cleared_qty) != int(po.invoiced_qty)
                or (g.status == "CLOSED" and po.status != "CLOSED")
            ):
                po_grir_drifts += 1

        s4_cfgs = admin_sdk.objects(dom.S4AccountDeterminationPolicy).limit(5000).all()
        accs_by_id = {a.id: a for a in admin_sdk.objects(fi_dom.FiAccount).limit(5000).all()}
        wip_inversions = 0
        raw_acc_ids: set[str] = set()
        for cfg in s4_cfgs:
            wip_acc = accs_by_id.get(cfg.wip_production_account_id)
            if wip_acc is not None and _q2(wip_acc.debit_balance) < _q2(wip_acc.credit_balance):
                wip_inversions += 1
            if cfg.status == "ACTIVE" and cfg.raw_inventory_account_id:
                raw_acc_ids.add(cfg.raw_inventory_account_id)

        s4_links = admin_sdk.objects(dom.S4IntegrationPostingLink).limit(5000).all()
        mm_gr_links = [x for x in s4_links if x.event_type == "MM_MIGO_GR"]
        raw_drift = _ZERO
        if raw_acc_ids and mm_gr_links:
            bridged_gr_ids = {x.source_doc_id for x in mm_gr_links}
            all_grs = admin_sdk.objects(mm_dom.MmGoodsReceipt).limit(5000).all()
            mats_by_id = {m.id: m for m in admin_sdk.objects(mm_dom.MmMaterial).limit(5000).all()}
            pols_by_id = {p.id: p for p in admin_sdk.objects(mm_dom.MmPolicy).limit(5000).all()}
            unbridged_mm_val = _ZERO
            for gr in all_grs:
                if gr.id in bridged_gr_ids:
                    continue
                po = pos_by_id.get(gr.po_id)
                pol = pols_by_id.get(po.policy_id) if po is not None else None
                mat = mats_by_id.get(gr.material_id)
                unit_val = (
                    _q2(mat.standard_price)
                    if (pol is not None and pol.valuation_method == "STANDARD" and mat is not None)
                    else _q2(gr.unit_price)
                )
                delta = _q2(unit_val * int(gr.quantity))
                unbridged_mm_val = _q2(unbridged_mm_val + (-delta if gr.movement_type == "RETURN" else delta))
            raw_gl_net = _q2(
                sum(
                    (
                        _q2(_q2(accs_by_id[aid].debit_balance) - _q2(accs_by_id[aid].credit_balance))
                        for aid in raw_acc_ids
                        if aid in accs_by_id
                    ),
                    _ZERO,
                )
            )
            mm_stock_val = _q2(sum((_q2(s.stock_value) for s in stocks), _ZERO))
            raw_drift = _q2(raw_gl_net + unbridged_mm_val - mm_stock_val)

        out["s4_po_grir_qty_drift_count"] = po_grir_drifts
        out["s4_wip_credit_inversion_count"] = wip_inversions
        out["s4_bridged_raw_inventory_drift"] = f"{raw_drift:.2f}"

        return out

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=stores.physical_tables_snapshot,
        expected_tables=UnifiedS4ExternalStores.expected_tables(),
    )


# =====================================================================
# 2. 全局唯一中文操作人员名录与对外公开网关
# =====================================================================
def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置 S/4 总装 25 个内部岗位与 8 个外部实名收件箱终端的全局唯一中文名录。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        # --- S/4 业财一体总控（全内部岗位持统一企业四域 RLS，保障跨模块切换身份与联账全景协同，不破坏多租户隔离） ---
        ("陆致远", "human:s4_controller_lu", "S4IntegrationControllerRole", "role", _UNIFIED_RLS),
        # --- FI/CO/AA ---
        ("林晓梅", "human:fi_steward_lin", "FiStewardRole", "role", _UNIFIED_RLS),
        ("王蕾", "human:fi_gl_wang", "FiGlAccountantRole", "role", _UNIFIED_RLS),
        ("陈昊", "human:fi_cashier_chen", "FiCashierRole", "role", _UNIFIED_RLS),
        ("李强", "human:fi_reviewer_li", "FiReviewerRole", "role", _UNIFIED_RLS),
        ("周岚", "human:fi_period_zhou", "FiPeriodOfficerRole", "role", _UNIFIED_RLS),
        ("吴明远", "human:fi_compliance_wu", "FiComplianceRole", "role", _UNIFIED_RLS),
        ("何志远", "organ:cfo_he", "CfoApprovalTerminal", "organ", _UNIFIED_RLS),
        ("徐明芳", "organ:cfo_xu", "CfoApprovalTerminal", "organ", _UNIFIED_RLS),
        ("孙建国", "organ:auditor_sun", "ExternalAuditTerminal", "organ", _UNIFIED_RLS),
        ("钱静", "organ:auditor_qian", "ExternalAuditTerminal", "organ", _UNIFIED_RLS),
        # --- MM ---
        ("陈明", "human:mm_buyer_chen", "MmBuyerRole", "role", _UNIFIED_RLS),
        ("王芳", "human:mm_manager_wang", "MmProcurementManagerRole", "role", _UNIFIED_RLS),
        ("赵刚", "human:mm_warehouse_zhao", "MmWarehouseRole", "role", _UNIFIED_RLS),
        ("李敏", "human:mm_ap_li", "MmApAccountantRole", "role", _UNIFIED_RLS),
        ("孙洁（采购合规）", "human:mm_compliance_sun", "MmComplianceRole", "role", _UNIFIED_RLS),
        ("周志远", "organ:mm_director_zhou", "DirectorApprovalTerminal", "organ", _UNIFIED_RLS),
        ("林海峰", "organ:mm_director_lin", "DirectorApprovalTerminal", "organ", _UNIFIED_RLS),
        ("许建国", "organ:mm_auditor_xu", "AuditSupervisionTerminal", "organ", _UNIFIED_RLS),
        ("郭伟", "organ:mm_auditor_guo", "AuditSupervisionTerminal", "organ", _UNIFIED_RLS),
        # --- SD ---
        ("沈佳宁", "human:sd_steward_shen", "SdStewardRole", "role", _UNIFIED_RLS),
        ("张敏", "human:sd_sales_zhang", "SdSalesRepRole", "role", _UNIFIED_RLS),
        ("赵鑫", "human:sd_fulfill_zhao", "SdFulfillmentRole", "role", _UNIFIED_RLS),
        ("何慧", "human:sd_billing_he", "SdBillingClerkRole", "role", _UNIFIED_RLS),
        ("陈立", "human:sd_cash_chen", "SdCashApplierRole", "role", _UNIFIED_RLS),
        ("郑婷（销售合规）", "human:sd_compliance_zheng", "SdComplianceRole", "role", _UNIFIED_RLS),
        ("李涛", "organ:credit_li", "CreditApprovalTerminal", "organ", _UNIFIED_RLS),
        ("王建国", "organ:director_wang", "CreditApprovalTerminal", "organ", _UNIFIED_RLS),
        ("邱敏", "organ:auditor_qiu", "AuditTerminal", "organ", _UNIFIED_RLS),
        ("孙明远", "organ:sd_auditor_sun", "AuditTerminal", "organ", _UNIFIED_RLS),
        # --- PP/QM（严格与领域模型派单候选账号 organ:inspector_* / organ:lab_* 一致） ---
        ("周明德", "human:pp_masterdata_zhou", "MasterDataAdminRole", "role", _UNIFIED_RLS),
        ("陈志强", "human:pp_planner_chen", "PlannerRole", "role", _UNIFIED_RLS),
        ("赵建军", "human:pp_shopfloor_zhao", "ShopfloorSupervisorRole", "role", _UNIFIED_RLS),
        ("孙丽华", "human:pp_qc_coord_sun", "QualityCoordinatorRole", "role", _UNIFIED_RLS),
        ("王海峰", "human:pp_warehouse_wang", "WarehouseSupervisorRole", "role", _UNIFIED_RLS),
        ("李秀英", "human:pp_cost_li", "CostAccountantRole", "role", _UNIFIED_RLS),
        ("吴雅琴", "human:pp_compliance_wu", "ComplianceQualityRole", "role", _UNIFIED_RLS),
        ("林致远", "organ:inspector_lin", "IndependentInspectorTerminal", "organ", _UNIFIED_RLS),
        ("徐明哲", "organ:inspector_xu", "IndependentInspectorTerminal", "organ", _UNIFIED_RLS),
        ("宋知行", "organ:lab_song", "LabSignerTerminal", "organ", _UNIFIED_RLS),
        ("何婉清", "organ:lab_he", "LabSignerTerminal", "organ", _UNIFIED_RLS),
    ]
    for display_name, actor_id, target_name, target_kind, rls_tags in roster:
        if runtime.actors.get(actor_id) is None:
            runtime.actors.register(
                display_name=display_name,
                actor_id=actor_id,
                target_name=target_name,
                target_kind=target_kind,
                rls_tags=dict(rls_tags),
                by_actor=admin,
            )


def build_gateway(runtime: OntologyRuntime) -> RuntimeGateway:
    """构造面向外部审计师、客户、供应商与质量溯源访客的统一受控公开查验网关。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:s4_public_auditor").strip() or "external:s4_public_auditor"
        return Actor(actor_id=cid, role="__public__", rls_tags={}, unmasked=False)

    return RuntimeGateway(runtime, resolve_actor=_resolve_actor)


# =====================================================================
# 3. 统一 S/4HANA 运行态装配工厂（零参离线 / 持久化目录透传）
# =====================================================================
def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配 SAP S/4HANA 级四模块业财一体化企业运行态。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        base_dir = Path(adapter_state_dir)
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        base_dir = Path(resolved_db.removeprefix("sqlite:///")).parent
    else:
        base_dir = Path(tempfile.mkdtemp(prefix="oo_erp_s4_unified_ext_"))
    base_dir.mkdir(parents=True, exist_ok=True)

    fi_store = fi_rt.ErpFiCoExternalLedgerStore(base_dir / "adapters_fi_co.sqlite3")
    mm_store = mm_rt.ErpExternalLedgerStore(base_dir / "adapters_mm.sqlite3")
    sd_store = sd_rt.ErpSdExternalLedgerStore(base_dir / "adapters_sd.sqlite3")
    pp_store = pp_rt.PpQmExternalLedgerStore(base_dir / "adapters_pp_qm.sqlite3")
    stores = UnifiedS4ExternalStores(
        fi_store=fi_store,
        mm_store=mm_store,
        sd_store=sd_store,
        pp_store=pp_store,
    )

    rt = OntologyRuntime(dom.erp_s4_unified, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_s4_stores", stores)

    # 1) 绑定全部 25 个内部岗位（默认人工工作台模式）
    internal_roles = (
        dom.S4IntegrationControllerRole,
        fi_dom.FiStewardRole,
        fi_dom.FiGlAccountantRole,
        fi_dom.FiCashierRole,
        fi_dom.FiReviewerRole,
        fi_dom.FiPeriodOfficerRole,
        fi_dom.FiComplianceRole,
        mm_dom.MmBuyerRole,
        mm_dom.MmProcurementManagerRole,
        mm_dom.MmWarehouseRole,
        mm_dom.MmApAccountantRole,
        mm_dom.MmComplianceRole,
        sd_dom.SdStewardRole,
        sd_dom.SdSalesRepRole,
        sd_dom.SdFulfillmentRole,
        sd_dom.SdBillingClerkRole,
        sd_dom.SdCashApplierRole,
        sd_dom.SdComplianceRole,
        pp_dom.MasterDataAdminRole,
        pp_dom.PlannerRole,
        pp_dom.ShopfloorSupervisorRole,
        pp_dom.QualityCoordinatorRole,
        pp_dom.WarehouseSupervisorRole,
        pp_dom.CostAccountantRole,
        pp_dom.ComplianceQualityRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定全部 12 个外部确定性系统适配器
    # --- FI/CO ---
    rt.bind(
        fi_dom.VoucherArchiveApi,
        ServiceAdapter(
            {
                "archive_voucher": fi_store.archive_voucher,
                "archive_trial_balance": fi_store.archive_trial_balance,
                "query_archive_summary": fi_store.query_archive_summary,
            }
        ),
    )
    rt.bind(
        fi_dom.BankClearingApi,
        ServiceAdapter(
            {
                "record_clearing": fi_store.record_clearing,
                "reverse_clearing": fi_store.reverse_clearing,
            }
        ),
    )
    rt.bind(
        fi_dom.AssetPhysicalRegistryApi,
        ServiceAdapter(
            {
                "register_asset_card": fi_store.register_asset_card,
                "record_depreciation_or_impairment": fi_store.record_depreciation_or_impairment,
                "record_asset_retirement": fi_store.record_asset_retirement,
            }
        ),
    )
    # --- MM ---
    rt.bind(
        mm_dom.FinanceGlApi,
        ServiceAdapter(
            {
                "post_gr_accrual": mm_store.post_gr_accrual,
                "reverse_gr_accrual": mm_store.reverse_gr_accrual,
                "post_invoice_clearing": mm_store.post_invoice_clearing,
            }
        ),
    )
    rt.bind(
        mm_dom.WmsWarehouseApi,
        ServiceAdapter(
            {
                "record_receipt": mm_store.record_receipt,
                "record_return": mm_store.record_return,
                "record_transfer": mm_store.record_transfer,
            }
        ),
    )
    rt.bind(
        mm_dom.PaymentGatewayApi,
        ServiceAdapter({"submit_payment": mm_store.submit_payment}),
    )
    # --- SD ---
    rt.bind(
        sd_dom.WmsFulfillmentApi,
        ServiceAdapter(
            {
                "dispatch_pick": sd_store.dispatch_pick,
                "post_goods_issue": sd_store.post_goods_issue,
                "restock_return": sd_store.restock_return,
            }
        ),
    )
    rt.bind(
        sd_dom.TaxInvoiceApi,
        ServiceAdapter(
            {
                "issue_blue_invoice": sd_store.issue_blue_invoice,
                "issue_red_credit_memo": sd_store.issue_red_credit_memo,
            }
        ),
    )
    rt.bind(
        sd_dom.GeneralLedgerApi,
        ServiceAdapter(
            {
                "post_cogs_unbilled": sd_store.post_cogs_unbilled,
                "post_revenue_receivable": sd_store.post_revenue_receivable,
                "post_cash_clearing": sd_store.post_cash_clearing,
                "post_credit_memo": sd_store.post_credit_memo,
                "post_customer_refund": sd_store.post_customer_refund,
                "post_pre_invoice_return": sd_store.post_pre_invoice_return,
                "query_customer_cogs_summary": sd_store.query_customer_cogs_summary,
            }
        ),
    )
    # --- PP/QM ---
    rt.bind(
        pp_dom.PpWmsWarehouseApi,
        ServiceAdapter(
            {
                "issue_material": pp_store.issue_material,
                "receive_finished_goods": pp_store.receive_finished_goods,
                "quarantine_scrap": pp_store.quarantine_scrap,
            }
        ),
    )
    rt.bind(
        pp_dom.LimsLabApi,
        ServiceAdapter(
            {
                "submit_lab_order": pp_store.submit_lab_order,
                "cancel_lab_order": pp_store.cancel_lab_order,
            }
        ),
    )
    rt.bind(
        pp_dom.GlPostingApi,
        ServiceAdapter(
            {
                "post_cost_settlement": pp_store.post_cost_settlement,
                "post_red_reversal": pp_store.post_red_reversal,
            }
        ),
    )

    # 3) 绑定全部 12 个外部协作者终端（8 人工收件箱 + 4 零信任对手方）
    rt.bind(fi_dom.CfoApprovalTerminal, AgentAdapter(handler=None, channel="a2a/cfo-approval-terminal"))
    rt.bind(fi_dom.ExternalAuditTerminal, AgentAdapter(handler=None, channel="a2a/external-audit-terminal"))
    rt.bind(
        fi_dom.CounterpartyNoticeTerminal,
        AgentAdapter(handler=fi_rt._counterparty_notice_handler, channel="a2a/counterparty-notice"),
    )
    rt.bind(mm_dom.DirectorApprovalTerminal, AgentAdapter(handler=None, channel="a2a/director-approval-terminal"))
    rt.bind(mm_dom.AuditSupervisionTerminal, AgentAdapter(handler=None, channel="a2a/audit-supervision-terminal"))
    rt.bind(
        mm_dom.SupplierPortalTerminal,
        AgentAdapter(handler=mm_rt._supplier_counterparty_handler, channel="a2a/supplier-portal-counterparty"),
    )
    rt.bind(sd_dom.CreditApprovalTerminal, AgentAdapter(handler=None, channel="a2a/credit-approval-terminal"))
    rt.bind(sd_dom.AuditTerminal, AgentAdapter(handler=None, channel="a2a/audit-terminal"))
    rt.bind(
        sd_dom.CustomerNoticeTerminal,
        AgentAdapter(handler=sd_rt._customer_counterparty_handler, channel="a2a/customer-counterparty"),
    )
    rt.bind(
        pp_dom.IndependentInspectorTerminal,
        AgentAdapter(handler=None, channel="a2a/independent-inspector-terminal"),
    )
    rt.bind(pp_dom.LabSignerTerminal, AgentAdapter(handler=None, channel="a2a/lab-signer-terminal"))
    rt.bind(
        pp_dom.CustomerQualityPortalAgent,
        AgentAdapter(
            handler=pp_rt._customer_quality_counterparty_handler,
            channel="a2a/customer-quality-counterparty",
        ),
    )

    # 4) 统一外部协同终端派单身份一致性守卫与销售稽核冲突账号映射（杜绝派单账号错位导致收件箱黑洞）
    _EXTERNAL_WI_TARGETS: tuple[tuple[type[Any], str, str], ...] = (
        (mm_dom.MmDirectorApprovalWorkItem, "DirectorApprovalTerminal", "INVALID_DIRECTOR_ASSIGNEE"),
        (pp_dom.QmInspectionWorkItem, "IndependentInspectorTerminal", "INVALID_INSPECTOR_ASSIGNEE"),
        (pp_dom.QmLabSignWorkItem, "LabSignerTerminal", "INVALID_LAB_SIGNER_ASSIGNEE"),
        (fi_dom.FiApprovalWorkItem, "CfoApprovalTerminal", "INVALID_CFO_ASSIGNEE"),
        (sd_dom.SdOrderApprovalWorkItem, "CreditApprovalTerminal", "INVALID_CREDIT_APPROVER_ASSIGNEE"),
    )

    def _guard_external_workitem_assignees(session: Any, _flush_context: Any, _instances: Any) -> None:
        conn = session.connection()
        has_target_cache: dict[str, bool] = {}
        for obj in list(session.new) + list(session.dirty):
            # 销售内控稽核预警默认 organ:auditor_sun 与财务外审终端撞号，自动路由至销售稽核官 organ:sd_auditor_sun
            if isinstance(obj, sd_dom.SdControlAlertWorkItem):
                if str(getattr(obj, "assignee_actor_id", "") or "").strip() == "organ:auditor_sun":
                    obj.assignee_actor_id = "organ:sd_auditor_sun"
                continue
            for wi_cls, expected_target, err_code in _EXTERNAL_WI_TARGETS:
                if not isinstance(obj, wi_cls):
                    continue
                assignee = str(getattr(obj, "assignee_actor_id", "") or "").strip()
                if not assignee:
                    break
                if expected_target not in has_target_cache:
                    has_target_cache[expected_target] = (
                        conn.execute(
                            select(rt._actors_tbl.c.actor_id)
                            .where(rt._actors_tbl.c.target_name == expected_target)
                            .limit(1)
                        ).first()
                        is not None
                    )
                if not has_target_cache[expected_target]:
                    break
                row = conn.execute(
                    select(rt._actors_tbl.c.target_name, rt._actors_tbl.c.status)
                    .where(rt._actors_tbl.c.actor_id == assignee)
                ).mappings().first()
                if row is None or str(row["target_name"]) != expected_target or str(row["status"]) != "active":
                    raise InvariantError(
                        f"指定外部终端经办人「{assignee}」不在目标终端在职名录中，严禁跨终端或向无效账号派发待办",
                        code=err_code,
                    )
                break

    sa_event.listen(rt._session_factory, "before_flush", _guard_external_workitem_assignees)

    # 5) 统一 Post-Commit 回执中继：覆盖 FI/CO、MM、SD、PP/QM 全部外部人工终端办结回执
    def _relay_all_external_receipts(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        for diff in getattr(event, "diff", ()):
            status_after = diff.after.get("status")
            if status_after not in ("COMPLETED", "REJECTED"):
                continue
            et = diff.entity_type
            eid = diff.entity_id
            if et == "FiApprovalWorkItem":
                rt.osdk(Actor(actor_id="system:fi-relay", role="FiComplianceRole", rls_tags=_UNIFIED_RLS)).services.invoke(
                    fi_dom.FiAccountingService, "apply_approval_receipt", item_id=eid
                )
            elif et == "FiComplianceAlertWorkItem":
                rt.osdk(Actor(actor_id="system:fi-relay", role="FiComplianceRole", rls_tags=_UNIFIED_RLS)).services.invoke(
                    fi_dom.FiAccountingService, "acknowledge_compliance_alert", item_id=eid
                )
            elif et == "MmDirectorApprovalWorkItem" and not diff.after.get("applied"):
                rt.osdk(Actor(actor_id="system:mm-relay", role="MmComplianceRole", rls_tags=_UNIFIED_RLS)).services.invoke(
                    mm_dom.MmProcurementService, "apply_director_approval_receipt", item_id=eid
                )
            elif et == "SdOrderApprovalWorkItem":
                rt.osdk(
                    Actor(actor_id="system:sd-relay", role="SdComplianceRole", rls_tags=_UNIFIED_RLS)
                ).services.invoke(sd_dom.SdSalesService, "apply_approval_receipt", item_id=eid)
            elif et == "SdControlAlertWorkItem":
                rt.osdk(
                    Actor(actor_id="system:sd-relay", role="SdComplianceRole", rls_tags=_UNIFIED_RLS)
                ).services.invoke(sd_dom.SdSalesService, "acknowledge_control_alert_receipt", item_id=eid)
            elif et == "QmInspectionWorkItem":
                rt.osdk(
                    Actor(actor_id="system:qm-relay", role="ComplianceQualityRole", rls_tags=_UNIFIED_RLS)
                ).services.invoke(pp_dom.PpQmService, "apply_inspection_verdict", item_id=eid)
            elif et == "QmLabSignWorkItem":
                rt.osdk(
                    Actor(actor_id="system:qm-relay", role="ComplianceQualityRole", rls_tags=_UNIFIED_RLS)
                ).services.invoke(pp_dom.PpQmService, "apply_lab_report_receipt", item_id=eid)

    rt.on_commit(_relay_all_external_receipts)

    # 6) 预置全局唯一中文操作人员名录
    register_default_actors(rt)
    return rt
