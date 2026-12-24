"""Tests for Two-Layer Orthogonal Stereotypes (RFC-0004 §5.1.1 & Integration Principles §4.0).

Verifies:
1. Top-level ``kind`` stays strictly 3-way (``master | document | ledger``) while ``archetype``
   orthogonally classifies master data into ``party | spec | asset | policy`` with exact
   alignment strategy projections (``authoritative_identity``, ``family_resemblance``,
   ``physical_identity``, ``versioned_rule``).
2. Explicit ``satisfies`` conformance relations from physical ``asset`` entities and fungible
   ``ledger`` carriers to one or more ``spec`` ideals, including diamond-safe ``extends`` inheritance.
3. Fail-fast validation (invalid archetype, archetype on non-master, WorkItem with archetype/satisfies,
   self-satisfies, and ``check_pim_gates`` ``Gate_Stereotype_Satisfies_Target`` catching unknown or
   non-spec satisfies targets).
4. ``openontology_stdlib`` L1 packages carry accurate ``archetype`` and ``satisfies`` annotations and
   compose cleanly without breaking any existing invariants.
5. ``LocalMasterRecord.archetype`` & ``alignment_strategy`` integrate seamlessly with bilateral alignment.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from openontology import (
    Entity,
    Ontology,
    Ref,
    WorkItem,
    field,
    master_alignment_strategy,
)
from openontology.federation.entity_alignment import LocalMasterRecord
from openontology.mcp.builder_tools import check_pim_gates
from openontology_stdlib import compose_ontology


def test_two_layer_stereotype_registration_projection_and_diamond_inheritance() -> None:
    root = Ontology("stereo_root", description="上位主数据根包")
    mod_m = root.module("master", label="基础主数据")

    @mod_m.entity(archetype="party")  # omits kind -> implicitly kind="master"
    class LegalCompany(Entity):
        """法人主体"""
        company_id: str = field(primary_key=True)
        name: str = field()

    @mod_m.entity(kind="master", archetype="spec")
    class ProductSpec(Entity):
        """商品理念规格"""
        sku: str = field(primary_key=True)
        name: str = field()

    @mod_m.entity(kind="master", archetype="spec")
    class LeaseableSpec(Entity):
        """可租赁资质规格"""
        spec_id: str = field(primary_key=True)

    @mod_m.entity(kind="master", archetype="asset", satisfies=(ProductSpec, LeaseableSpec))
    class SerializedMachine(Entity):
        """序列化物理设备"""
        serial_no: str = field(primary_key=True)
        sku: Ref[ProductSpec] = field()

    @mod_m.entity(kind="master", archetype="policy")
    class PricingTariff(Entity):
        """阶梯费率政策"""
        tariff_id: str = field(primary_key=True)

    @mod_m.entity(kind="ledger", satisfies=ProductSpec)
    class WarehouseLotStock(Entity):
        """同质批次库存台账"""
        lot_key: str = field(primary_key=True)
        sku: Ref[ProductSpec] = field()
        on_hand_qty: Decimal = field(default=Decimal("0"))

    assert root.resolve_entity_kind("LegalCompany") == "master"
    assert root.resolve_entity_archetype("LegalCompany") == "party"
    assert root.resolve_entity_archetype("ProductSpec") == "spec"
    assert root.resolve_entity_archetype("SerializedMachine") == "asset"
    assert root.resolve_entity_archetype("PricingTariff") == "policy"
    assert root.resolve_entity_satisfies("SerializedMachine") == ("ProductSpec", "LeaseableSpec")
    assert root.resolve_entity_satisfies("WarehouseLotStock") == ("ProductSpec",)

    desc = root.describe()["entities"]
    assert desc["LegalCompany"]["kind"] == "master"
    assert desc["LegalCompany"]["archetype"] == "party"
    assert desc["LegalCompany"]["alignment_strategy"] == "authoritative_identity"
    assert desc["ProductSpec"]["alignment_strategy"] == "family_resemblance"
    assert desc["SerializedMachine"]["alignment_strategy"] == "physical_identity"
    assert desc["SerializedMachine"]["satisfies"] == ["ProductSpec", "LeaseableSpec"]
    assert desc["PricingTariff"]["alignment_strategy"] == "versioned_rule"
    assert desc["WarehouseLotStock"]["kind"] == "ledger"
    assert desc["WarehouseLotStock"]["archetype"] is None
    assert desc["WarehouseLotStock"]["satisfies"] == ["ProductSpec"]

    # Diamond inheritance preserves archetypes & satisfies without conflict
    branch_a = Ontology("branch_a", extends=(root,))
    branch_b = Ontology("branch_b", extends=(root,))
    child = Ontology("child_app", extends=(branch_a, branch_b))
    assert child.resolve_entity_archetype("LegalCompany") == "party"
    assert child.resolve_entity_archetype("ProductSpec") == "spec"
    assert child.resolve_entity_satisfies("SerializedMachine") == ("ProductSpec", "LeaseableSpec")
    assert child.resolve_entity_satisfies("WarehouseLotStock") == ("ProductSpec",)


def test_two_layer_stereotype_fail_fast_validation_and_pim_gate(tmp_path: Path) -> None:
    onto = Ontology("bad_stereo", description="构造型校验测试")

    with pytest.raises(ValueError, match="archetype"):
        @onto.entity(kind="master", archetype="platonic")  # type: ignore[arg-type]
        class BadArch(Entity):
            bad_id: str = field(primary_key=True)

    with pytest.raises(ValueError, match="only valid for master-data"):
        @onto.entity(kind="document", archetype="spec")
        class BadDocArch(Entity):
            doc_id: str = field(primary_key=True)

    with pytest.raises(ValueError, match="WorkItem subclass"):
        @onto.entity(archetype="party")
        class BadWorkItem(WorkItem):
            extra: str = field(default="")

    with pytest.raises(ValueError, match="cannot declare satisfies"):
        @onto.entity(kind="master", archetype="spec", satisfies="SelfSat")
        class SelfSat(Entity):
            sid: str = field(primary_key=True)

    # PIM Gate catches inverted satisfies (e.g. spec satisfying asset) or unknown target
    bad_mod = tmp_path / "bad_satisfies_domain.py"
    bad_mod.write_text(
        '''
from openontology import Entity, Ontology, field

onto = Ontology("bad_sat_gate", description="满足关系逆向校验")

@onto.entity(kind="master", archetype="asset")
class PhysicalTruck(Entity):
    """具体货车"""
    truck_id: str = field(primary_key=True, description="车号")

@onto.entity(kind="master", archetype="spec", satisfies=PhysicalTruck)
class TruckModelSpec(Entity):
    """车型规格"""
    model_id: str = field(primary_key=True, description="型号")

@onto.entity(kind="master", archetype="asset", satisfies="NonExistentSpec")
class OrphanDevice(Entity):
    """孤儿设备"""
    dev_id: str = field(primary_key=True, description="设备号")
''',
        encoding="utf-8",
    )
    gate_res = check_pim_gates(str(bad_mod), check_subprocess_isolation=True)
    assert gate_res["passed"] is False
    sat_viols = [v["detail"] for v in gate_res["violations"] if v["gate"] == "Gate_Stereotype_Satisfies_Target"]
    assert len(sat_viols) == 2
    assert any("archetype='asset'" in d and "而非 'spec'" in d for d in sat_viols)
    assert any("NonExistentSpec" in d and "未在本体中注册" in d for d in sat_viols)


def test_stdlib_l1_master_archetypes_satisfies_and_entity_alignment_hook() -> None:
    composed = compose_ontology(
        "std_stereotype_check",
        ["inventory_ledger", "production_bom", "general_ledger", "org_authority", "service_dispatch", "crm_pipeline"],
        description="标准库构造型全景验真",
    )
    # Party archetypes (social/legal individuals -> authoritative_identity)
    for ename in ("AccountingEntity", "BusinessParty", "OrgDepartment", "EmployeeRecord", "CrmAccount"):
        assert composed.resolve_entity_archetype(ename) == "party", f"{ename} should be party"
        assert master_alignment_strategy(composed.resolve_entity_archetype(ename)) == "authoritative_identity"
    # Spec archetypes (Platonic universals / REA ResourceType -> family_resemblance)
    for ename in ("CatalogItem", "ProductionRecipe", "JobPosition"):
        assert composed.resolve_entity_archetype(ename) == "spec", f"{ename} should be spec"
        assert master_alignment_strategy(composed.resolve_entity_archetype(ename)) == "family_resemblance"
    # Asset archetypes (concrete physical carriers -> physical_identity)
    for ename in ("StorageSite", "ServiceAssetUnit"):
        assert composed.resolve_entity_archetype(ename) == "asset", f"{ename} should be asset"
        assert master_alignment_strategy(composed.resolve_entity_archetype(ename)) == "physical_identity"
    # Policy archetype (versioned institutional rules -> versioned_rule)
    assert composed.resolve_entity_archetype("FiscalPeriod") == "policy"
    assert master_alignment_strategy(composed.resolve_entity_archetype("FiscalPeriod")) == "versioned_rule"
    # Fungible stock ledger satisfies CatalogItem spec
    assert composed.resolve_entity_kind("SiteStockBalance") == "ledger"
    assert composed.resolve_entity_satisfies("SiteStockBalance") == ("CatalogItem",)

    # EntityAlignment LocalMasterRecord projects archetype & alignment_strategy cleanly
    rec_party = LocalMasterRecord(local_pk="P-1", entity_kind="party", display_name="星链生物", archetype="party")
    rec_spec = LocalMasterRecord(local_pk="SKU-1", entity_kind="item", display_name="防静电手套", archetype="spec")
    assert rec_party.alignment_strategy == "authoritative_identity"
    assert rec_party.public_summary()["archetype"] == "party"
    assert rec_spec.alignment_strategy == "family_resemblance"
    assert rec_spec.public_summary()["archetype"] == "spec"
