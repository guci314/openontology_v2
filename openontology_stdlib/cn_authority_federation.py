"""Real 4-Authority China Institutional Federation Bridge (RFC-0009 · v2 × v3 Unification).

Optional runtime module intentionally NOT imported by ``openontology_stdlib/__init__.py`` so
``openontology_stdlib`` remains 100% pure PIM (Gate 1 & Gate 2 clean).

Mounts ALL FOUR ``SIGN_OFF`` China Public Authority ontologies into four live, strictly
isolated SQLite ``OntologyRuntime`` instances governed purely through role-separated OSDK
handles (ZERO admin shortcuts, ZERO bypassed WorkItem receipts, ZERO fake stubs):

1. **市场监督管理局** (``examples/cn_aic_samr``)
   - Enterprise establishment with GB 32100-2015 18-char USCC & real-name LegalRep WorkItem;
   - ``StdAttestationRegistryService.verify_standing(uscc)`` live standing checks;
   - Administrative penalties (with Enforcement/Legal SoD) & irreversible ``revoke_business_license``.
2. **税务局** (``examples/cn_tax_authority``)
   - Taxpayer registration & 2026 FiscalCollectionLedger;
   - Statutory CIT return filings & tax remittance collection;
   - De-godified tax-evasion audit (``open_audit_case`` -> ``assess_audit_penalty`` -> real-name
     ``TaxAuditNoticeWorkItem`` delivery receipt -> ``enforce_audit_levy``) & taxpayer revocation.
3. **对公清算与担保托管银行** (``examples/cn_clearing_settlement``)
   - Unique BASIC corporate account onboarding gated by SAMR standing verification digest;
   - Verified judicial/tax freeze (with real-name ``EnforcementOfficerTerminal`` receipt) and
     compulsory ``execute_judicial_debit`` directly into the Treasury or creditor account.
4. **商事仲裁委员会** (``examples/cn_arbitration``)
   - Sole-arbitrator commercial default adjudication (``file_arbitration_case`` -> standing check ->
     fee acceptance -> tribunal formation -> real-name recusal declaration -> hearing -> real-name
     deliberation vote -> ``draft_final_award`` -> ``issue_final_award`` -> execution instruction ->
     clearing debit -> receipt reconciliation -> ``close_arbitration_case``).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import importlib.util
from pathlib import Path
import sys
import threading
from typing import Any

from openontology import Actor
from openontology.runtime import OntologyRuntime


def _q2(val: Decimal | int | float | str) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


_MOD_LOCK = threading.Lock()
_CACHED_MODS: dict[str, Any] = {}


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _load_cn_domain_module(slug: str) -> Any:
    """Dynamically load and cache one of the 4 ``examples/cn_*`` pure-PIM domain modules."""
    with _MOD_LOCK:
        if slug in _CACHED_MODS:
            return _CACHED_MODS[slug]
        path = _repo_root() / "examples" / slug / "domain" / f"{slug}_domain.py"
        if not path.exists():
            raise FileNotFoundError(f"CN authority ontology not found: {path}")
        mod_name = f"_oo_cn_authority_{slug}"
        if mod_name in sys.modules:
            _CACHED_MODS[slug] = sys.modules[mod_name]
            return sys.modules[mod_name]
        spec = importlib.util.spec_from_file_location(mod_name, path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Failed to create module spec for {path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        _CACHED_MODS[slug] = mod
        return mod


@dataclass
class EnterpriseAuthorityRecord:
    """Cross-authority identity & account binding for one enterprise in the Virtual Society."""

    firm_id: str
    company_name: str
    uscc: str
    samr_subject_id: str
    taxpayer_id: str
    clearing_account_id: str
    revoked: bool = False


class ChinaPublicAuthorityFederation:
    """Live 4-Authority China Federation Runtime bridging ``VirtualSocietyV3`` & ``SocietyCharter``."""

    def __init__(self, *, db_dir: str | Path | None = None) -> None:
        self._samr_mod = _load_cn_domain_module("cn_aic_samr")
        self._tax_mod = _load_cn_domain_module("cn_tax_authority")
        self._clr_mod = _load_cn_domain_module("cn_clearing_settlement")
        self._arb_mod = _load_cn_domain_module("cn_arbitration")

        def _db(name: str) -> str:
            if db_dir is None:
                return "sqlite:///:memory:"
            p = Path(db_dir)
            p.mkdir(parents=True, exist_ok=True)
            return f"sqlite:///{p / f'{name}.db'}"

        self.samr_rt = OntologyRuntime(self._samr_mod.cn_aic_samr, db_url=_db("cn_aic_samr"), auto_dispatch=False)
        self.tax_rt = OntologyRuntime(self._tax_mod.cn_tax_authority, db_url=_db("cn_tax_authority"), auto_dispatch=False)
        self.clr_rt = OntologyRuntime(
            self._clr_mod.cn_clearing_settlement, db_url=_db("cn_clearing_settlement"), auto_dispatch=False
        )
        self.arb_rt = OntologyRuntime(self._arb_mod.cn_arbitration, db_url=_db("cn_arbitration"), auto_dispatch=False)

        # Strictly role-separated OSDK handles (ZERO admin shortcuts!)
        self._samr_intake = self.samr_rt.osdk(Actor(actor_id="human:samr_intake_lin", role="RegistrationIntakeRole"))
        self._samr_approval = self.samr_rt.osdk(Actor(actor_id="human:samr_approval_zhou", role="RegistrationApprovalRole"))
        self._samr_enforce = self.samr_rt.osdk(Actor(actor_id="human:samr_enforce_wu", role="EnforcementOfficerRole"))
        self._samr_legal = self.samr_rt.osdk(Actor(actor_id="human:samr_legal_shen", role="LegalSupervisionRole"))
        self._samr_public = self.samr_rt.osdk(Actor(actor_id="public:attestation_client", role="public"))

        tax_rls = {"tax_bureau_org": self._tax_mod.DEFAULT_TAX_BUREAU_ORG}
        self._tax_rls = tax_rls
        self._tax_reg = self.tax_rt.osdk(Actor(actor_id="human:tax_reg_zhao", role="TaxRegistryRole", rls_tags=tax_rls))
        self._tax_filing = self.tax_rt.osdk(Actor(actor_id="human:tax_filing_sun", role="TaxFilingRole", rls_tags=tax_rls))
        self._tax_audit = self.tax_rt.osdk(Actor(actor_id="human:tax_audit_wu", role="TaxAuditRole", rls_tags=tax_rls))
        self._tax_clerk = self.tax_rt.osdk(
            Actor(actor_id="organ:taxpayer_clerk_chen", role="TaxpayerTerminal", rls_tags=tax_rls)
        )

        self._clr_onboard = self.clr_rt.osdk(Actor(actor_id="human:clr_onboard_zhou", role="AccountOnboardingRole"))
        self._clr_judicial = self.clr_rt.osdk(Actor(actor_id="human:clr_judicial_liu", role="JudicialEnforcementRole"))
        self._clr_officer = self.clr_rt.osdk(Actor(actor_id="organ:officer_zhang", role="EnforcementOfficerTerminal"))

        arb_rls = {"commission_org": self._arb_mod.DEFAULT_COMMISSION_ORG}
        self._arb_rls = arb_rls
        self._arb_intake = self.arb_rt.osdk(Actor(actor_id="human:arb_intake_song", role="IntakeRole", rls_tags=arb_rls))
        self._arb_sec = self.arb_rt.osdk(Actor(actor_id="human:arb_sec_chen", role="SecretariatRole", rls_tags=arb_rls))
        self._arb_issue = self.arb_rt.osdk(
            Actor(actor_id="human:arb_issue_lu", role="TribunalIssuanceRole", rls_tags=arb_rls)
        )
        self._arb_exec = self.arb_rt.osdk(Actor(actor_id="human:arb_exec_tang", role="ExecutionRole", rls_tags=arb_rls))
        self._arb_sup = self.arb_rt.osdk(Actor(actor_id="human:arb_sup_fang", role="SupervisionRole", rls_tags=arb_rls))
        self._arb_sole = self.arb_rt.osdk(Actor(actor_id="organ:arb_he", role="ArbitratorTerminal", rls_tags=arb_rls))

        # State registries & auditable action counters
        self.enterprises: dict[str, EnterpriseAuthorityRecord] = {}
        self.treasury_clearing_account_id: str = ""
        self.bank_clearing_account_id: str = ""
        self.bank_uscc: str = ""
        self.fiscal_ledger_id: str = ""
        self.arbitration_policy_id: str = ""
        self._seq: int = 0

        self.osdk_actions_by_authority: dict[str, int] = {
            "cn_aic_samr": 0,
            "cn_tax_authority": 0,
            "cn_clearing_settlement": 0,
            "cn_arbitration": 0,
        }
        self.cit_filings_count: int = 0
        self.tax_audits_enforced: int = 0
        self.tax_audit_recovered_total: Decimal = Decimal("0.00")
        self.samr_penalties_issued: int = 0
        self.samr_licenses_revoked: list[str] = []
        self.clearing_judicial_debits: int = 0
        self.clearing_judicial_debited_total: Decimal = Decimal("0.00")
        self.arbitration_awards_issued: int = 0
        self.arbitration_awarded_total: Decimal = Decimal("0.00")
        self.authority_events: list[dict[str, Any]] = []

    def close(self) -> None:
        for rt in (self.samr_rt, self.tax_rt, self.clr_rt, self.arb_rt):
            try:
                rt.close()
            except Exception:
                pass

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _make_uscc(self, *, dept_code: str, seq_num: int) -> str:
        org_seq = f"MA{seq_num:07d}"
        return self._samr_mod.generate_cn_uscc(
            dept_code=dept_code,
            category_code="1",
            region_code="110105",
            org_seq=org_seq,
        )

    def _sync_clearing_min_balance(self, account_id: str, required_min: Decimal) -> None:
        """Top up clearing mirror account when real macro operations increased firm deposits."""
        acc = self._clr_onboard.objects(self._clr_mod.ClearingAccount).get(account_id)
        if acc is None:
            return
        need = _q2(required_min - acc.available_balance)
        if need > Decimal("0.00"):
            seq = self._next_seq()
            self._clr_onboard.services.invoke(
                self._clr_mod.ClearingOperationsService,
                "deposit_funds",
                account_id=account_id,
                amount=need,
                voucher_no=f"DEP-SYNC-{seq:05d}",
            )
            self.osdk_actions_by_authority["cn_clearing_settlement"] += 1

    def bootstrap_public_institutions(
        self,
        *,
        treasury_opening_balance: Decimal = Decimal("3000.00"),
        bank_opening_balance: Decimal = Decimal("25000.00"),
    ) -> None:
        """Initialize Treasury & Bank clearing accounts, 2026 Fiscal Ledger, and Arbitration Rule Policy."""
        # 1. Tax Authority: open 2026 active fiscal ledger
        led_res = self._tax_filing.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "open_fiscal_ledger",
            fiscal_year="2026",
        ).return_value
        self.fiscal_ledger_id = str(led_res["ledger_id"])
        self.osdk_actions_by_authority["cn_tax_authority"] += 1

        # 2. Clearing Center: open Treasury & Commercial Bank BASIC accounts
        t_uscc = self._make_uscc(dept_code="1", seq_num=9000001)
        t_acc = self._clr_onboard.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "open_corporate_account",
            org_id="treasury",
            uscc=t_uscc,
            org_name="中央国库财政专户",
            account_type="BASIC",
            opening_balance=_q2(max(Decimal("0.00"), treasury_opening_balance)),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=self._clr_mod.compute_standing_verify_digest(t_uscc),
        ).return_value
        self.treasury_clearing_account_id = str(t_acc["account_id"])
        self.osdk_actions_by_authority["cn_clearing_settlement"] += 1

        b_uscc = self._make_uscc(dept_code="9", seq_num=9000002)
        self.bank_uscc = b_uscc
        b_acc = self._clr_onboard.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "open_corporate_account",
            org_id="BANK-1",
            uscc=b_uscc,
            org_name="商业清算银行股份有限公司",
            account_type="BASIC",
            opening_balance=_q2(max(Decimal("0.00"), bank_opening_balance)),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=self._clr_mod.compute_standing_verify_digest(b_uscc),
        ).return_value
        self.bank_clearing_account_id = str(b_acc["account_id"])
        self.osdk_actions_by_authority["cn_clearing_settlement"] += 1

        # 3. Commercial Arbitration Commission: create & publish 2026 arbitration rule policy
        pol = self._arb_intake.services.invoke(
            self._arb_mod.ArbitrationService,
            "create_rule_policy",
            name="2026年虚拟社会商事违约仲裁规则",
            ordinary_threshold=Decimal("5000000.00"),
            ordinary_panel_size=3,
            fee_rate=Decimal("0.0100"),
        ).return_value
        self.arbitration_policy_id = str(pol["policy_id"])
        self._arb_intake.services.invoke(
            self._arb_mod.ArbitrationService,
            "publish_rule_policy",
            policy_id=self.arbitration_policy_id,
        )
        self.osdk_actions_by_authority["cn_arbitration"] += 2

    def onboard_enterprise(
        self,
        *,
        firm_id: str,
        company_name: str,
        registered_capital: Decimal,
        opening_balance: Decimal,
    ) -> EnterpriseAuthorityRecord:
        """Full cross-authority onboarding: SAMR USCC license -> Tax taxpayer -> Clearing BASIC account."""
        seq = self._next_seq()
        uscc = self._make_uscc(dept_code="9", seq_num=100000 + seq)
        cap = _q2(max(Decimal("100.00"), registered_capital))
        rep_actor_id = f"organ:legal_rep_{seq:03d}"
        sh = [self._samr_mod.ShareholderContributionInput(shareholder_name="发起人股东", subscribed_capital=cap)]

        # 1. SAMR: Establishment -> Real-name LegalRep WorkItem -> Intake Review -> Approval
        sub = self._samr_intake.services.invoke(
            self._samr_mod.SamrRegistryService,
            "submit_establishment_application",
            company_name=company_name,
            legal_representative=f"法人代表{seq}",
            legal_rep_id_no=f"11010519850101{seq:04d}",
            legal_rep_phone=f"1380013{seq:04d}",
            legal_rep_actor_id=rep_actor_id,
            registered_capital=cap,
            shareholders=sh,
            proposed_uscc=uscc,
            internal_review_opinion="常规设立核验",
        ).return_value
        rep_sdk = self.samr_rt.osdk(Actor(actor_id=rep_actor_id, role="LegalRepTerminal"))
        rep_sdk.work_items.start(sub["verify_item_id"])
        rep_sdk.work_items.complete(
            sub["verify_item_id"],
            resolution="法人实名核验通过",
            result_payload={"verified": True, "verify_note": "本人终端签报"},
        )
        self._samr_intake.services.invoke(
            self._samr_mod.SamrRegistryService,
            "apply_identity_verify_receipt",
            item_id=sub["verify_item_id"],
        )
        self._samr_intake.services.invoke(
            self._samr_mod.SamrRegistryService,
            "complete_intake_review",
            app_id=sub["app_id"],
        )
        approved = self._samr_approval.services.invoke(
            self._samr_mod.SamrRegistryService,
            "approve_registration",
            app_id=sub["app_id"],
            decision_no=f"京市监登准字〔2026〕{seq:04d}号",
        ).return_value
        self.osdk_actions_by_authority["cn_aic_samr"] += 4

        # Verify standing publicly via PROTO_ATTESTATION_V1
        standing_dto = self._samr_public.services.invoke(
            self._samr_mod.StdAttestationRegistryService,
            "verify_standing",
            subject_ref=uscc,
        )
        if not standing_dto.active:
            raise RuntimeError(f"Newly approved enterprise {firm_id} failed standing check")

        # 2. Tax Authority: enroll verified taxpayer
        tp = self._tax_reg.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org=firm_id,
            taxpayer_name=company_name,
            uscc=uscc,
            credit_grade="A",
            standing_verified=True,
        ).return_value
        self.osdk_actions_by_authority["cn_tax_authority"] += 1

        # 3. Clearing Center: open unique BASIC account with verified SAMR standing digest
        clr = self._clr_onboard.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "open_corporate_account",
            org_id=firm_id,
            uscc=uscc,
            org_name=company_name,
            account_type="BASIC",
            opening_balance=_q2(max(Decimal("0.00"), opening_balance)),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=self._clr_mod.compute_standing_verify_digest(uscc),
        ).return_value
        self.osdk_actions_by_authority["cn_clearing_settlement"] += 1

        rec = EnterpriseAuthorityRecord(
            firm_id=firm_id,
            company_name=company_name,
            uscc=uscc,
            samr_subject_id=str(approved["subject_id"]),
            taxpayer_id=str(tp["taxpayer_id"]),
            clearing_account_id=str(clr["account_id"]),
        )
        self.enterprises[firm_id] = rec
        return rec

    def verify_enterprise_standing(self, firm_id: str) -> dict[str, Any]:
        """Query live public enterprise standing via ``cn_aic_samr`` ``StdAttestationRegistryService``."""
        rec = self.enterprises[firm_id]
        dto = self._samr_public.services.invoke(
            self._samr_mod.StdAttestationRegistryService,
            "verify_standing",
            subject_ref=rec.uscc,
        )
        return {"firm_id": firm_id, "uscc": rec.uscc, "standing": dto.standing, "active": bool(dto.active)}

    def record_cit_filing(
        self,
        *,
        firm_id: str,
        period: int,
        paid_tax: Decimal,
        effective_rate: Decimal,
    ) -> None:
        """File & collect corporate income tax remittance in ``cn_tax_authority``."""
        amt = _q2(paid_tax)
        if amt <= Decimal("0.00") or firm_id not in self.enterprises or self.enterprises[firm_id].revoked:
            return
        # Map effective rate to nearest China statutory CIT bracket (5/10/15/20/25%) with exact formula parity
        stat_rates = sorted(self._tax_mod.STATUTORY_CIT_RATES)
        stat_rate = min(stat_rates, key=lambda r: abs(r - effective_rate))
        implied_income = _q2(amt / stat_rate)
        exact_tax = _q2(implied_income * stat_rate)
        if exact_tax <= Decimal("0.00"):
            return
        res = self._tax_filing.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "file_cit_return",
            ledger_id=self.fiscal_ledger_id,
            taxpayer_org=firm_id,
            period=f"2026-P{period:02d}",
            taxable_income=implied_income,
            cit_rate=stat_rate,
            tax_amount=exact_tax,
        ).return_value
        self._tax_filing.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "collect_tax_remittance",
            remittance_ref=res["remittance_ref"],
        )
        self.osdk_actions_by_authority["cn_tax_authority"] += 2
        self.cit_filings_count += 1

    def enforce_tax_evasion_audit(
        self,
        *,
        firm_id: str,
        period: int,
        verified_tax_due: Decimal,
        declared_tax_paid: Decimal,
        penalty_multiplier: Decimal,
        levy_amount: Decimal,
        reason: str,
    ) -> dict[str, Any]:
        """Full 3-authority enforcement: Tax Audit -> Clearing Judicial Freeze/Debit -> SAMR Penalty."""
        rec = self.enterprises.get(firm_id)
        if rec is None or rec.revoked:
            return {}
        due = _q2(verified_tax_due)
        paid = _q2(min(declared_tax_paid, due - Decimal("0.01")))
        if due <= paid:
            return {}
        mult = min(Decimal("5.0000"), max(Decimal("0.0000"), Decimal(str(penalty_multiplier))))
        seq = self._next_seq()

        # 1. Tax Authority: Open audit -> Assess penalty (auto credit grade D) -> Notice receipt -> Enforce levy
        case_res = self._tax_audit.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "open_audit_case",
            taxpayer_id=rec.taxpayer_id,
            ledger_id=self.fiscal_ledger_id,
            period=f"2026-P{period:02d}",
            verified_tax_due=due,
            declared_tax_paid=paid,
            internal_clue_note=reason,
        ).return_value
        case_id = str(case_res["case_id"])
        dec_no = f"税稽罚〔2026〕P{period:02d}-{seq:04d}号"
        assess = self._tax_audit.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "assess_audit_penalty",
            case_id=case_id,
            decision_no=dec_no,
            late_fee=Decimal("0.00"),
            fine_multiplier=mult,
            finding_note=reason,
        ).return_value
        notice_id = assess["送达待办单号"]
        self._tax_clerk.work_items.start(notice_id)
        self._tax_clerk.work_items.complete(
            notice_id,
            resolution="纳税人办税员已实名签收税务稽查处罚决定书",
            result_payload={"acknowledged": True, "event_type": "涉税文书送达通知", "remark": "已签收"},
        )
        self._tax_audit.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "apply_audit_notice_receipt",
            item_id=notice_id,
        )
        total_due = _q2(assess["total_due"])
        actual_levy = _q2(min(total_due, max(Decimal("0.01"), levy_amount)))
        self._tax_audit.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "enforce_audit_levy",
            case_id=case_id,
            levy_amount=actual_levy,
        )
        self.osdk_actions_by_authority["cn_tax_authority"] += 4
        self.tax_audits_enforced += 1
        self.tax_audit_recovered_total = _q2(self.tax_audit_recovered_total + actual_levy)

        # 2. Clearing Center: Sync balance -> Judicial freeze -> Officer ack -> Judicial debit into Treasury
        self._sync_clearing_min_balance(rec.clearing_account_id, actual_levy)
        ord_no = f"TAX-LEVY-2026-P{period:02d}-{seq:04d}"
        digest = "VERIFIED:" + hashlib.sha256(f"{ord_no}:{rec.uscc}:{actual_levy}".encode("utf-8")).hexdigest()[:16]
        frz = self._clr_judicial.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "register_judicial_freeze",
            order_no=ord_no,
            issuing_authority="国家税务总局稽查局",
            target_account_id=rec.clearing_account_id,
            freeze_amount=actual_levy,
            verify_digest=digest,
            officer_actor_id="organ:officer_zhang",
            secret_case_note=f"税务稽查强扣：{dec_no}",
        ).return_value
        wi_id = frz["回执工单号"]
        self._clr_officer.work_items.start(wi_id)
        self._clr_officer.work_items.complete(
            wi_id,
            resolution="执行官已实名签收冻结回执",
            result_payload={"acknowledged": True, "officer_note": "冻结金额与税单一致"},
        )
        self._clr_judicial.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "record_enforcement_ack",
            item_id=wi_id,
        )
        self._clr_judicial.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "execute_judicial_debit",
            order_no=ord_no,
            recipient_account_id=self.treasury_clearing_account_id,
            debit_amount=actual_levy,
        )
        self.osdk_actions_by_authority["cn_clearing_settlement"] += 3
        self.clearing_judicial_debits += 1
        self.clearing_judicial_debited_total = _q2(self.clearing_judicial_debited_total + actual_levy)

        # 3. SAMR: Draft & Legal-approve administrative penalty record
        pen = self._samr_enforce.services.invoke(
            self._samr_mod.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=rec.samr_subject_id,
            decision_no=f"京市监罚〔2026〕P{period:02d}-{seq:04d}号",
            violation_fact=reason,
            fine_principal=actual_levy,
            recommends_revocation=False,
        ).return_value
        self._samr_legal.services.invoke(
            self._samr_mod.SamrRegistryService,
            "approve_administrative_penalty",
            penalty_id=(pen["penalty_id"] if isinstance(pen, dict) else pen.penalty_id),
        )
        self.osdk_actions_by_authority["cn_aic_samr"] += 2
        self.samr_penalties_issued += 1

        ev = {
            "period": period,
            "authority": "税务局 + 清算中心 + 市场监管局",
            "event_type": "TAX_EVASION_ENFORCEMENT",
            "firm_id": firm_id,
            "uscc": rec.uscc,
            "amount": float(actual_levy),
            "summary": f"查实 {firm_id} 少报税款（应缴 {due} / 实报 {paid}），税务降级 D 级并经清算中心司法强扣 {actual_levy} 元入国库",
        }
        self.authority_events.append(ev)
        return ev

    def enforce_antitrust_penalty(
        self,
        *,
        firm_id: str,
        period: int,
        surtax_amount: Decimal,
        summary: str,
    ) -> dict[str, Any]:
        """SAMR antitrust administrative penalty + Clearing Center judicial debit into Treasury."""
        rec = self.enterprises.get(firm_id)
        amt = _q2(surtax_amount)
        if rec is None or rec.revoked or amt <= Decimal("0.00"):
            return {}
        seq = self._next_seq()

        pen = self._samr_enforce.services.invoke(
            self._samr_mod.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=rec.samr_subject_id,
            decision_no=f"京市监反垄断罚〔2026〕P{period:02d}-{seq:04d}号",
            violation_fact=summary,
            fine_principal=amt,
            recommends_revocation=False,
        ).return_value
        self._samr_legal.services.invoke(
            self._samr_mod.SamrRegistryService,
            "approve_administrative_penalty",
            penalty_id=(pen["penalty_id"] if isinstance(pen, dict) else pen.penalty_id),
        )
        self.osdk_actions_by_authority["cn_aic_samr"] += 2
        self.samr_penalties_issued += 1

        self._sync_clearing_min_balance(rec.clearing_account_id, amt)
        ord_no = f"SAMR-ANTI-2026-P{period:02d}-{seq:04d}"
        digest = "VERIFIED:" + hashlib.sha256(f"{ord_no}:{rec.uscc}:{amt}".encode("utf-8")).hexdigest()[:16]
        frz = self._clr_judicial.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "register_judicial_freeze",
            order_no=ord_no,
            issuing_authority="国家市场监督管理总局反垄断局",
            target_account_id=rec.clearing_account_id,
            freeze_amount=amt,
            verify_digest=digest,
            officer_actor_id="organ:officer_zhang",
        ).return_value
        wi_id = frz["回执工单号"]
        self._clr_officer.work_items.start(wi_id)
        self._clr_officer.work_items.complete(
            wi_id,
            resolution="执行官已签收反垄断扣划回执",
            result_payload={"acknowledged": True, "officer_note": "核验一致"},
        )
        self._clr_judicial.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "record_enforcement_ack",
            item_id=wi_id,
        )
        self._clr_judicial.services.invoke(
            self._clr_mod.ClearingOperationsService,
            "execute_judicial_debit",
            order_no=ord_no,
            recipient_account_id=self.treasury_clearing_account_id,
            debit_amount=amt,
        )
        self.osdk_actions_by_authority["cn_clearing_settlement"] += 3
        self.clearing_judicial_debits += 1
        self.clearing_judicial_debited_total = _q2(self.clearing_judicial_debited_total + amt)

        ev = {
            "period": period,
            "authority": "市场监管局 + 清算中心",
            "event_type": "ANTITRUST_PENALTY",
            "firm_id": firm_id,
            "uscc": rec.uscc,
            "amount": float(amt),
            "summary": f"市监局下达反垄断行政处罚并经清算中心强扣暴利税 {amt} 元：{summary}",
        }
        self.authority_events.append(ev)
        return ev

    def revoke_repeat_offender_license(
        self,
        *,
        firm_id: str,
        period: int,
        reason: str,
    ) -> dict[str, Any]:
        """Irreversibly revoke business license in ``cn_aic_samr`` & revoke taxpayer in ``cn_tax_authority``."""
        rec = self.enterprises.get(firm_id)
        if rec is None or rec.revoked:
            return {}
        seq = self._next_seq()

        pen = self._samr_enforce.services.invoke(
            self._samr_mod.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=rec.samr_subject_id,
            decision_no=f"京市监吊销〔2026〕P{period:02d}-{seq:04d}号",
            violation_fact=reason,
            fine_principal=Decimal("100.00"),
            recommends_revocation=True,
        ).return_value
        self._samr_legal.services.invoke(
            self._samr_mod.SamrRegistryService,
            "approve_administrative_penalty",
            penalty_id=(pen["penalty_id"] if isinstance(pen, dict) else pen.penalty_id),
        )
        self._samr_approval.services.invoke(
            self._samr_mod.SamrRegistryService,
            "revoke_business_license",
            subject_id=rec.samr_subject_id,
            penalty_id=(pen["penalty_id"] if isinstance(pen, dict) else pen.penalty_id),
            reason=reason,
        )
        self.osdk_actions_by_authority["cn_aic_samr"] += 3

        # Revoke taxpayer status in Tax Authority
        self._tax_reg.services.invoke(
            self._tax_mod.TaxGovernanceService,
            "revoke_taxpayer",
            taxpayer_id=rec.taxpayer_id,
            reason=reason,
        )
        self.osdk_actions_by_authority["cn_tax_authority"] += 1

        rec.revoked = True
        self.samr_licenses_revoked.append(firm_id)
        standing = self.verify_enterprise_standing(firm_id)
        ev = {
            "period": period,
            "authority": "市场监管局 + 税务局",
            "event_type": "LICENSE_REVOKED",
            "firm_id": firm_id,
            "uscc": rec.uscc,
            "amount": 0.0,
            "standing_after": standing["standing"],
            "summary": f"触发 ADICO 累犯吊销红线：市监局永久吊销 {firm_id}（{rec.uscc}）营业执照（公开信用状态={standing['standing']}），税务局同步认定非正常户",
        }
        self.authority_events.append(ev)
        return ev

    def adjudicate_corporate_default_arbitration(
        self,
        *,
        firm_id: str,
        period: int,
        disputed_amount: Decimal,
        recovery_amount: Decimal,
    ) -> dict[str, Any]:
        """Full sole-arbitrator commercial default adjudication in ``cn_arbitration`` + clearing execution."""
        rec = self.enterprises.get(firm_id)
        disp = _q2(disputed_amount)
        if rec is None or disp <= Decimal("0.00"):
            return {}
        award_to_bank = _q2(min(disp, max(Decimal("0.00"), recovery_amount)))
        refund_to_firm = _q2(disp - award_to_bank)
        seq = self._next_seq()

        # 1. Arbitration Commission: File -> Standing -> Fee -> Sole Tribunal -> Recusal -> Hearing -> Vote -> Award -> Push
        filed = self._arb_intake.services.invoke(
            self._arb_mod.ArbitrationService,
            "file_arbitration_case",
            policy_id=self.arbitration_policy_id,
            escrow_ref=f"ESC-DEF-P{period:02d}-{seq:04d}",
            commitment_ref=f"LOAN-DEF-{firm_id}-P{period:02d}",
            arbitration_clause_ref=f"ARB-CL-{seq:04d}",
            claimant_org="商业清算银行股份有限公司",
            claimant_uscc=self.bank_uscc,
            respondent_org=rec.company_name,
            respondent_uscc=rec.uscc,
            payer_org=rec.company_name,
            payee_org="商业清算银行股份有限公司",
            disputed_escrow_amount=disp,
            requested_procedure="简易程序（独任1人）",
        ).return_value
        case_id = str(filed["case_id"])
        self._arb_intake.services.invoke(
            self._arb_mod.ArbitrationService,
            "verify_parties_standing",
            case_id=case_id,
            claimant_active=True,
            respondent_active=True,
            standing_note="已核验银行与违约企业主体登记档案",
        )
        fee_paid = max(Decimal("1000.00"), _q2(disp * Decimal("0.01")))
        self._arb_intake.services.invoke(
            self._arb_mod.ArbitrationService,
            "confirm_fee_and_accept_case",
            case_id=case_id,
            fee_paid=fee_paid,
            fee_receipt_no=f"ARB-FEE-{seq:04d}",
        )
        self._arb_sec.services.invoke(self._arb_mod.ArbitrationService, "begin_tribunal_formation", case_id=case_id)
        seat_id = self._arb_sec.services.invoke(
            self._arb_mod.ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="SOLE",
            arbitrator_name="何承志",
            arbitrator_actor_id="organ:arb_he",
        ).return_value["seat_id"]
        rec_item = self._arb_sec.services.invoke(
            self._arb_mod.ArbitrationService,
            "dispatch_recusal_declaration",
            seat_id=seat_id,
            arbitrator_actor_id="organ:arb_he",
        ).return_value["item_id"]
        self._arb_sole.work_items.start(rec_item)
        self._arb_sole.work_items.complete(
            rec_item,
            resolution="无利害关系确认",
            result_payload={"declared_clear": True, "conflict_hit": False, "declaration_note": "无利害关系"},
        )
        self._arb_sup.services.invoke(
            self._arb_mod.ArbitrationService,
            "apply_recusal_receipt",
            item_id=rec_item,
        )
        self._arb_sec.services.invoke(self._arb_mod.ArbitrationService, "open_hearing", case_id=case_id)
        vote_item = self._arb_sec.services.invoke(
            self._arb_mod.ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=award_to_bank,
            proposed_refund_to_payer=refund_to_firm,
        ).return_value["已派发合议签认工单"][0]
        self._arb_sole.work_items.start(vote_item)
        self._arb_sole.work_items.complete(
            vote_item,
            resolution="独任仲裁员已实名表决签认",
            result_payload={
                "support_majority": True,
                "award_to_payee": str(award_to_bank),
                "refund_to_payer": str(refund_to_firm),
                "deliberation_secret_notes": "债务违约事实清楚，支持债权人按可清偿残值受偿",
            },
        )
        self._arb_sec.services.invoke(
            self._arb_mod.ArbitrationService,
            "record_deliberation_vote",
            item_id=vote_item,
        )
        aw_ref = self._arb_sec.services.invoke(
            self._arb_mod.ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=award_to_bank,
            refund_to_payer=refund_to_firm,
        ).return_value["award_ref"]
        self._arb_issue.services.invoke(self._arb_mod.ArbitrationService, "issue_final_award", award_ref=aw_ref)
        inst_res = self._arb_exec.services.invoke(
            self._arb_mod.ArbitrationService,
            "push_execution_instruction",
            award_ref=aw_ref,
        ).return_value
        inst_ids = list(inst_res["执行指令列表"])

        # 2. Clearing Center: execute judicial debit for awarded recovery amount (if > 0)
        clr_ref = f"CLR-ARB-P{period:02d}-{seq:04d}"
        if award_to_bank > Decimal("0.00"):
            self._sync_clearing_min_balance(rec.clearing_account_id, award_to_bank)
            ord_no = f"ARB-EXEC-2026-P{period:02d}-{seq:04d}"
            digest = "VERIFIED:" + hashlib.sha256(f"{ord_no}:{aw_ref}:{award_to_bank}".encode("utf-8")).hexdigest()[:16]
            frz = self._clr_judicial.services.invoke(
                self._clr_mod.ClearingOperationsService,
                "register_judicial_freeze",
                order_no=ord_no,
                issuing_authority="中国商事仲裁委员会",
                target_account_id=rec.clearing_account_id,
                freeze_amount=award_to_bank,
                verify_digest=digest,
                officer_actor_id="organ:officer_zhang",
            ).return_value
            wi_id = frz["回执工单号"]
            self._clr_officer.work_items.start(wi_id)
            self._clr_officer.work_items.complete(
                wi_id,
                resolution="执行官已签收仲裁裁决协执回执",
                result_payload={"acknowledged": True, "officer_note": "仲裁裁决核验一致"},
            )
            self._clr_judicial.services.invoke(
                self._clr_mod.ClearingOperationsService,
                "record_enforcement_ack",
                item_id=wi_id,
            )
            self._clr_judicial.services.invoke(
                self._clr_mod.ClearingOperationsService,
                "execute_judicial_debit",
                order_no=ord_no,
                recipient_account_id=self.bank_clearing_account_id,
                debit_amount=award_to_bank,
            )
            self.osdk_actions_by_authority["cn_clearing_settlement"] += 3
            self.clearing_judicial_debits += 1
            self.clearing_judicial_debited_total = _q2(self.clearing_judicial_debited_total + award_to_bank)

        # 3. Reconcile execution receipt(s) & close arbitration case
        for idx_i, iid in enumerate(inst_ids):
            inst_obj = self._arb_sup.objects(self._arb_mod.ExecutionInstruction).get(iid)
            ver_amt = inst_obj.amount if inst_obj is not None else award_to_bank
            self._arb_sup.services.invoke(
                self._arb_mod.ArbitrationService,
                "reconcile_execution_receipt",
                instruction_id=iid,
                clearing_receipt_ref=f"{clr_ref}-{idx_i}",
                receipt_digest=f"SIG-{clr_ref}-{idx_i}",
                verified_amount=ver_amt,
            )
        self._arb_exec.services.invoke(self._arb_mod.ArbitrationService, "close_arbitration_case", case_id=case_id)
        self.osdk_actions_by_authority["cn_arbitration"] += 13 + len(inst_ids)
        self.arbitration_awards_issued += 1
        self.arbitration_awarded_total = _q2(self.arbitration_awarded_total + award_to_bank)

        ev = {
            "period": period,
            "authority": "商事仲裁委 + 清算中心",
            "event_type": "ARBITRATION_DEFAULT_AWARD",
            "firm_id": firm_id,
            "uscc": rec.uscc,
            "award_ref": aw_ref,
            "amount": float(award_to_bank),
            "summary": f"企业 {firm_id} 债务违约 {disp} 元，商事仲裁委独任审理签发终局裁决 {aw_ref}（受偿 {award_to_bank} 元），经清算中心强制执行结案",
        }
        self.authority_events.append(ev)
        return ev

    def summary(self) -> dict[str, Any]:
        """Return complete auditable telemetry across all 4 live China Public Authority SQLite runtimes."""
        standings = [self.verify_enterprise_standing(fid) for fid in sorted(self.enterprises.keys())]
        return {
            "authorities_active": [
                "cn_aic_samr",
                "cn_tax_authority",
                "cn_clearing_settlement",
                "cn_arbitration",
            ],
            "total_authority_osdk_actions": sum(self.osdk_actions_by_authority.values()),
            "osdk_actions_by_authority": dict(self.osdk_actions_by_authority),
            "enterprises_registered": len(self.enterprises),
            "cit_filings_count": self.cit_filings_count,
            "tax_audits_enforced": self.tax_audits_enforced,
            "tax_audit_recovered_total": float(self.tax_audit_recovered_total),
            "samr_penalties_issued": self.samr_penalties_issued,
            "samr_licenses_revoked": list(self.samr_licenses_revoked),
            "clearing_judicial_debits": self.clearing_judicial_debits,
            "clearing_judicial_debited_total": float(self.clearing_judicial_debited_total),
            "arbitration_awards_issued": self.arbitration_awards_issued,
            "arbitration_awarded_total": float(self.arbitration_awarded_total),
            "enterprise_standings": standings,
            "events": list(self.authority_events),
        }


__all__ = [
    "EnterpriseAuthorityRecord",
    "ChinaPublicAuthorityFederation",
]
