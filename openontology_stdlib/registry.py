"""OpenOntology Standard Library Registry, One-Line Diamond Composition & Certification Gate.

Pure PIM (zero SQLAlchemy / zero Runtime coupling):
* Catalogs all L1 domain packs and L2 regulatory overlays with explicit ``stability``
  (``"root"`` for locked civil-code foundation, ``"draft"`` for uncertified reference
  drafts, ``"certified"`` once backed by a verified ``oo-distill`` ``certificate.json``).
* ``compose_ontology(name, pack_ids)`` performs topological dependency resolution and
  diamond-safe ``Ontology(..., extends=(...))`` composition in one call.
* ``stdlib_prompt_catalog()`` emits a concise structured catalog for ``oo-distill``
  Stage 0 / Stage 2 so future distilled packs inherit ``party_catalog`` and reuse
  standard horizontal protocols from ``openontology.protocols``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, Sequence

from openontology import Ontology
from .l1 import (
    capital_equity,
    capital_formation,
    clearing_bank,
    credit_banking,
    crm_pipeline,
    equity_exchange,
    general_ledger,
    household_economy,
    inventory_ledger,
    natural_person,
    order_to_cash,
    org_authority,
    party_catalog,
    procure_to_pay,
    production_bom,
    public_goods_fiscal,
    public_treasury,
    regulatory_audit,
    service_dispatch,
    workforce_payroll,
)
from .l2 import cn_e_archive, cn_vat_invoicing

PackLayer = Literal["L1", "L2"]
PackStability = Literal["root", "draft", "certified"]


@dataclass(frozen=True)
class StdlibPackEntry:
    """Metadata descriptor for one OpenOntology Standard Library package."""

    pack_id: str
    layer: PackLayer
    version: str
    ontology: Ontology
    module_path: str
    description: str
    depends_on: tuple[str, ...] = ()
    implements_protocols: tuple[str, ...] = ()
    uses_protocols: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    stability: PackStability = "draft"
    certificate_sha256: str = ""


class StdlibRegistry:
    """In-memory catalog of certified and draft OpenOntology Standard Library packs."""

    def __init__(self) -> None:
        self._entries: dict[str, StdlibPackEntry] = {}

    def register(self, entry: StdlibPackEntry) -> None:
        if entry.pack_id in self._entries:
            raise ValueError(f"Duplicate stdlib pack_id: {entry.pack_id!r}")
        for dep in entry.depends_on:
            if dep not in self._entries:
                raise ValueError(f"Stdlib pack {entry.pack_id!r} depends on unregistered pack {dep!r}")
        self._entries[entry.pack_id] = entry

    def get(self, pack_id: str) -> StdlibPackEntry:
        if pack_id not in self._entries:
            raise KeyError(f"Unknown stdlib pack {pack_id!r}")
        return self._entries[pack_id]

    def list_packs(
        self,
        *,
        layer: PackLayer | None = None,
        tag: str | None = None,
        stability: PackStability | None = None,
    ) -> list[StdlibPackEntry]:
        want_tag = tag.strip().lower() if tag else None
        out: list[StdlibPackEntry] = []
        for pid in sorted(self._entries):
            e = self._entries[pid]
            if layer is not None and e.layer != layer:
                continue
            if stability is not None and e.stability != stability:
                continue
            if want_tag is not None and want_tag not in e.tags:
                continue
            out.append(e)
        return out

    def resolve_order(self, pack_ids: Sequence[str]) -> list[StdlibPackEntry]:
        """Return topological dependency-ordered list of packs (deduplicated, diamond-safe)."""
        visited: set[str] = set()
        visiting: set[str] = set()
        ordered: list[StdlibPackEntry] = []

        def _dfs(pid: str) -> None:
            if pid in visited:
                return
            if pid in visiting:
                raise ValueError(f"Circular dependency detected in stdlib pack {pid!r}")
            visiting.add(pid)
            entry = self.get(pid)
            for dep in entry.depends_on:
                _dfs(dep)
            visiting.remove(pid)
            visited.add(pid)
            ordered.append(entry)

        for pid in pack_ids:
            _dfs(pid)
        return ordered

    def compose(
        self,
        name: str,
        pack_ids: Sequence[str],
        *,
        description: str = "",
    ) -> Ontology:
        """Compose multiple L1/L2 stdlib packs via diamond-safe ``Ontology(..., extends=...)``."""
        if not pack_ids:
            raise ValueError("compose() requires at least one pack_id")
        ordered = self.resolve_order(pack_ids)
        # Pass leaf/selected ontologies (already transitively containing their parents)
        selected_ontos = tuple(self.get(pid).ontology for pid in dict.fromkeys(pack_ids))
        eff_desc = description or ("组合标准本体：" + " + ".join(e.pack_id for e in ordered))
        return Ontology(name, description=eff_desc, extends=selected_ontos)

    def promote_with_certificate(self, pack_id: str, certificate_path: str | Path) -> StdlibPackEntry:
        """Promote a draft stdlib pack to ``certified`` after verifying an ``oo-distill`` certificate.

        Supports both full ``DistillationCertificate`` (``overall_passed`` + ``source_sha256`` tamper
        check against the live stdlib module) and minimal test certificates (``passed`` / ``verdict``).
        """
        entry = self.get(pack_id)
        cpath = Path(certificate_path)
        if not cpath.is_file():
            raise FileNotFoundError(f"Certificate file not found: {cpath}")
        cert = json.loads(cpath.read_text(encoding="utf-8"))
        passed = (
            bool(cert.get("overall_passed"))
            or bool(cert.get("passed"))
            or str(cert.get("verdict") or "").upper() == "PASS"
        )
        if not passed:
            raise ValueError(f"Certificate {cpath} did not pass certification gates")
        expected_src_sha = str(cert.get("source_sha256") or "").strip()
        if expected_src_sha and entry.module_path:
            mod_path = Path(entry.module_path)
            if mod_path.is_file():
                actual_sha = hashlib.sha256(mod_path.read_bytes()).hexdigest()
                if actual_sha != expected_src_sha:
                    raise ValueError(
                        f"Certificate {cpath} is stale for {pack_id!r}: "
                        f"source_sha256={expected_src_sha[:12]} != live={actual_sha[:12]}"
                    )
        sha = str(cert.get("sealed_exam_sha256") or cert.get("certificate_sha256") or expected_src_sha or "verified")
        promoted = replace(entry, stability="certified", certificate_sha256=sha)
        self._entries[pack_id] = promoted
        return promoted

    def to_prompt_catalog(self) -> dict[str, Any]:
        """Emit concise structured catalog for ``oo-distill`` Stage 0 / Stage 2 standard-library reuse."""
        return {
            "root_pack": "party_catalog",
            "root_import": "from openontology_stdlib.l1.party_catalog import party_catalog, BusinessParty, CatalogItem, StorageSite, CashAccount",
            "protocol_import": (
                "from openontology.protocols import "
                "ExchangeCounterpartyProtocol, ExchangeNegotiationAgent, "
                "CustodyCarrierProtocol, CustodyDisputeAgent, "
                "ClearingHouseProtocol, AttestationRegistryProtocol, "
                "LaborSupplyProtocol, PublicFiscalProtocol"
            ),
            "packs": [
                {
                    "pack_id": e.pack_id,
                    "layer": e.layer,
                    "version": e.version,
                    "stability": e.stability,
                    "depends_on": list(e.depends_on),
                    "implements_protocols": list(e.implements_protocols),
                    "uses_protocols": list(e.uses_protocols),
                    "entities": sorted(k for k in e.ontology.entities if k != "WorkItem"),
                    "description": e.description,
                }
                for e in self.list_packs()
            ],
        }


def default_stdlib_registry() -> StdlibRegistry:
    """Create the default ``StdlibRegistry`` loaded with Batch-1 L1 & L2 Civil-Code packs."""
    base_dir = Path(__file__).resolve().parent
    reg = StdlibRegistry()
    reg.register(
        StdlibPackEntry(
            pack_id="party_catalog",
            layer="L1",
            version="1.0.0",
            ontology=party_catalog,
            module_path=str(base_dir / "l1" / "party_catalog.py"),
            description="共享基础主数据根包：往来主体、商品目录、仓库场地与结算账户",
            tags=("root", "master", "catalog"),
            stability="root",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="inventory_ledger",
            layer="L1",
            version="1.0.0",
            ontology=inventory_ledger,
            module_path=str(base_dir / "l1" / "inventory_ledger.py"),
            description="分仓实物库存守恒台账、入出库调拨过账反审与跨组织物理保管交接",
            depends_on=("party_catalog",),
            implements_protocols=("proto-custody@1.0.0",),
            tags=("inventory", "ledger", "custody", "logistics"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="order_to_cash",
            layer="L1",
            version="1.0.0",
            ontology=order_to_cash,
            module_path=str(base_dir / "l1" / "order_to_cash.py"),
            description="法域无关标准销售到回款（O2C）：销售订单、破价特批、应收发票与收款核销",
            depends_on=("party_catalog",),
            implements_protocols=("proto-exchange@1.0.0",),
            uses_protocols=("proto-clearing@1.0.0",),
            tags=("o2c", "sales", "receivables", "exchange"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="procure_to_pay",
            layer="L1",
            version="1.0.0",
            ontology=procure_to_pay,
            module_path=str(base_dir / "l1" / "procure_to_pay.py"),
            description="法域无关标准采购到付款（P2P）：采购订单、大额审批、到货验收与供应商付款",
            depends_on=("party_catalog",),
            uses_protocols=("proto-exchange@1.0.0", "proto-clearing@1.0.0"),
            tags=("p2p", "procurement", "payables", "exchange"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="clearing_bank",
            layer="L1",
            version="1.0.0",
            ontology=clearing_bank,
            module_path=str(base_dir / "l1" / "clearing_bank.py"),
            description="全社会双录清算银行与担保托管：成员活期账户、交割解锁托管与原子资金清分",
            depends_on=("party_catalog",),
            implements_protocols=("proto-clearing@1.0.0",),
            tags=("clearing", "bank", "escrow", "settlement", "mvcs"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="production_bom",
            layer="L1",
            version="1.0.0",
            ontology=production_bom,
            module_path=str(base_dir / "l1" / "production_bom.py"),
            description="标准生产制造与价值转化（BOM）：初级采集、配方锁料与原料工时转化成品入库",
            depends_on=("inventory_ledger",),
            tags=("production", "bom", "manufacturing", "extraction", "mvcs"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="workforce_payroll",
            layer="L1",
            version="1.0.0",
            ontology=workforce_payroll,
            module_path=str(base_dir / "l1" / "workforce_payroll.py"),
            description="标准企业用工与薪酬发放：劳动合同、工时验收与工资结算回流居民部门",
            depends_on=("party_catalog",),
            uses_protocols=("proto-labor@1.0.0", "proto-clearing@1.0.0"),
            tags=("workforce", "payroll", "labor", "hr", "mvcs"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="household_economy",
            layer="L1",
            version="1.0.0",
            ontology=household_economy,
            module_path=str(base_dir / "l1" / "household_economy.py"),
            description="标准居民部门与最终消费：劳动供给、工资与转移支付入账及消费效用核销",
            depends_on=("party_catalog",),
            implements_protocols=("proto-labor@1.0.0",),
            uses_protocols=("proto-exchange@1.0.0", "proto-clearing@1.0.0", "proto-fiscal@1.0.0"),
            tags=("household", "consumer", "labor", "utility", "mvcs"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="public_treasury",
            layer="L1",
            version="1.0.0",
            ontology=public_treasury,
            module_path=str(base_dir / "l1" / "public_treasury.py"),
            description="标准公共财政与税收再分配：税收征缴入库、预算台账与公共支出拨付回流",
            depends_on=("party_catalog",),
            implements_protocols=("proto-fiscal@1.0.0",),
            uses_protocols=("proto-clearing@1.0.0", "proto-exchange@1.0.0"),
            tags=("fiscal", "treasury", "tax", "public", "mvcs"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="capital_equity",
            layer="L1",
            version="1.0.0",
            ontology=capital_equity,
            module_path=str(base_dir / "l1" / "capital_equity.py"),
            description="标准企业资本、企业所得税与股权分红回流：支持民营、国有与混合所有制持股分配",
            depends_on=("party_catalog",),
            uses_protocols=("proto-clearing@1.0.0", "proto-fiscal@1.0.0"),
            tags=("capital", "equity", "cit", "dividend", "mvcs"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="regulatory_audit",
            layer="L1",
            version="1.0.0",
            ontology=regulatory_audit,
            module_path=str(base_dir / "l1" / "regulatory_audit.py"),
            description="标准合规稽核与信用认证：市场主体信用名录、抽查稽核罚没与 proto-attestation 标准核验服务",
            depends_on=("party_catalog",),
            implements_protocols=("proto-attestation@1.0.0",),
            uses_protocols=("proto-clearing@1.0.0", "proto-fiscal@1.0.0"),
            tags=("audit", "compliance", "attestation", "regulatory", "mvcs"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="service_dispatch",
            layer="L1",
            version="1.0.0",
            ontology=service_dispatch,
            module_path=str(base_dir / "l1" / "service_dispatch.py"),
            description="标准服务派单与现场运维（Service Dispatch）：设备档案、报修工单、外勤派工改派与验收关单",
            depends_on=("party_catalog",),
            tags=("dispatch", "service", "field_ops", "ticket", "sla"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="general_ledger",
            layer="L1",
            version="1.0.0",
            ontology=general_ledger,
            module_path=str(base_dir / "l1" / "general_ledger.py"),
            description="标准总账与财务报告（R2R）：多主体会计期间不可逆关账、五类复式记账、大额手工分录审批、红字冲销与试算平衡快照",
            depends_on=("party_catalog",),
            tags=("r2r", "gl", "accounting", "finance", "enterprise"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="org_authority",
            layer="L1",
            version="1.0.0",
            ontology=org_authority,
            module_path=str(base_dir / "l1" / "org_authority.py"),
            description="标准组织人事与权限治理（H2R）：无环部门树、岗位权限上限、职责分离防自授与离职原子回收授权（零幽灵审批人）",
            depends_on=("party_catalog",),
            tags=("h2r", "org", "hr", "authority", "sod", "enterprise"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="crm_pipeline",
            layer="L1",
            version="1.0.0",
            ontology=crm_pipeline,
            module_path=str(base_dir / "l1" / "crm_pipeline.py"),
            description="标准客户关系与商机管线（CRM/L2O）：客户分级档案、商机推进漏斗、关键故障工单阻断赢单与售后闭环",
            depends_on=("party_catalog",),
            tags=("crm", "l2o", "sales", "support", "enterprise"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="natural_person",
            layer="L1",
            version="1.0.0",
            ontology=natural_person,
            module_path=str(base_dir / "l1" / "natural_person.py"),
            description="标准自然人世界模型（RFC-0008）：个人复式资产负债表、存款持股借贷、跨世界企业上岗绑定与有限理性效用台账",
            depends_on=("party_catalog",),
            tags=("person", "household", "macro", "balance_sheet", "labor"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="credit_banking",
            layer="L1",
            version="1.0.0",
            ontology=credit_banking,
            module_path=str(base_dir / "l1" / "credit_banking.py"),
            description="标准双层银行与内生货币创造（RFC-0008）：央行基础货币/利率/QE 与商行放贷创造 M2、CAR 约束及坏账核销",
            depends_on=("party_catalog",),
            tags=("banking", "monetary", "credit", "m2", "macro"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="equity_exchange",
            layer="L1",
            version="1.0.0",
            ontology=equity_exchange,
            module_path=str(base_dir / "l1" / "equity_exchange.py"),
            description="标准股票发行与集合竞价交易所（RFC-0008）：10000 bps 股权守恒、集合竞价撮合与破产退市清零",
            depends_on=("party_catalog",),
            tags=("equity", "stock", "exchange", "capital_market", "macro"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="capital_formation",
            layer="L1",
            version="1.0.0",
            ontology=capital_formation,
            module_path=str(base_dir / "l1" / "capital_formation.py"),
            description="标准跨期产能投资与折旧（RFC-0008）：固定产能资产、跨期折旧、沉没成本与组织治理效率系数",
            depends_on=("party_catalog",),
            tags=("capital", "capex", "capacity", "macro", "enterprise"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="public_goods_fiscal",
            layer="L1",
            version="1.0.0",
            ontology=public_goods_fiscal,
            module_path=str(base_dir / "l1" / "public_goods_fiscal.py"),
            description="标准公共品 TFP 外部性、主权国债与四套可插拔福利财政包（RFC-0008）",
            depends_on=("party_catalog",),
            tags=("fiscal", "bonds", "public_goods", "welfare", "macro"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="cn_vat_invoicing",
            layer="L2",
            version="1.0.0",
            ontology=cn_vat_invoicing,
            module_path=str(base_dir / "l2" / "cn_vat_invoicing.py"),
            description="中国增值税发票法域覆层（1:1 伴生实体）：纳税人识别号、法定税率、价税分离与解缴国库",
            depends_on=("order_to_cash",),
            uses_protocols=("proto-fiscal@1.0.0",),
            tags=("cn", "tax", "vat", "jurisdiction"),
            stability="draft",
        )
    )
    reg.register(
        StdlibPackEntry(
            pack_id="cn_e_archive",
            layer="L2",
            version="1.0.0",
            ontology=cn_e_archive,
            module_path=str(base_dir / "l2" / "cn_e_archive.py"),
            description="中国电子会计档案法域覆层（1:1 伴生实体）：电子归档号与法定 >=10 年保管年限红线",
            depends_on=("order_to_cash",),
            tags=("cn", "archive", "accounting", "jurisdiction"),
            stability="draft",
        )
    )
    # Auto-promote any pack that ships a live-verified passing oo-distill certificate on disk
    cert_dir = base_dir / "certificates"
    if cert_dir.is_dir():
        for entry in list(reg.list_packs()):
            if entry.stability != "draft":
                continue
            cpath = cert_dir / f"{entry.pack_id}.certificate.json"
            if cpath.is_file():
                try:
                    reg.promote_with_certificate(entry.pack_id, cpath)
                except ValueError:
                    pass
    return reg


def compose_ontology(
    name: str,
    pack_ids: Sequence[str],
    *,
    description: str = "",
    registry: StdlibRegistry | None = None,
) -> Ontology:
    """One-line helper to compose standard library L1/L2 packs into a new enterprise Ontology."""
    reg = registry or default_stdlib_registry()
    return reg.compose(name, pack_ids, description=description)


def stdlib_prompt_catalog(registry: StdlibRegistry | None = None) -> dict[str, Any]:
    """Return compact structured stdlib catalog for ``oo-distill`` and ``oo-builder`` reuse."""
    reg = registry or default_stdlib_registry()
    return reg.to_prompt_catalog()


__all__ = [
    "PackLayer",
    "PackStability",
    "StdlibPackEntry",
    "StdlibRegistry",
    "default_stdlib_registry",
    "compose_ontology",
    "stdlib_prompt_catalog",
]
