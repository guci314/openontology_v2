"""Kernel inheritance, multi-overlay composition, and hard-invariant protection tests (RFC-0005 Review P0-1)."""

from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

import pytest

from openontology import Actor, Entity, InvariantError, Ontology, ReadContext, Ref, TxContext, action, field
from openontology.runtime.engine import OntologyRuntime


def test_multiple_unrelated_concrete_parents_rejected_instead_of_silent_data_loss() -> None:
    base = Ontology("base_inv")

    @base.entity
    class Invoice(Entity):
        invoice_id: str = field(primary_key=True)
        amount: Decimal = Decimal("0.00")

    class VatInvoice(Invoice):
        tax_no: str = ""

    class ArchivedInvoice(Invoice):
        archive_no: str = ""

    with pytest.raises(TypeError, match="multiple unrelated concrete Entity parents"):

        class AcmeInvoice(VatInvoice, ArchivedInvoice):
            pass


def test_subclass_cannot_silently_drop_parent_fsm_states_or_edges() -> None:
    base = Ontology("base_fsm")

    @base.entity
    class Doc(Entity):
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "draft": ("issued", "cancelled"),
            "issued": ("voided",),
            "voided": (),
            "cancelled": (),
        }
        doc_id: str = field(primary_key=True)
        status: str = "draft"

    # Additive extension (preserves all parent states & edges, adds 'red_flushing') MUST succeed
    class CnDoc(Doc):
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "draft": ("issued", "cancelled"),
            "issued": ("voided", "red_flushing"),
            "red_flushing": ("voided",),
            "voided": (),
            "cancelled": (),
        }

    assert "red_flushing" in CnDoc.__oo_transitions__

    # Dropping a parent compensation edge ('issued' -> 'voided') MUST raise
    with pytest.raises(ValueError, match="cannot silently drop parent"):

        class BrokenDoc(Doc):
            __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
                "draft": ("issued", "cancelled"),
                "issued": (),
                "voided": (),
                "cancelled": (),
            }


def test_child_ontology_cannot_overwrite_inherited_parent_invariant() -> None:
    base = Ontology("base_rules")

    @base.entity
    class Ledger(Entity):
        ledger_id: str = field(primary_key=True)
        balance: Decimal = Decimal("0.00")

    @base.invariant
    def inv_non_negative(ctx: ReadContext) -> None:
        for row in ctx.query(Ledger):
            if row.balance < Decimal("0"):
                raise InvariantError("negative", code="NEG")

    child = Ontology("child_rules", extends=(base,))
    with pytest.raises(ValueError, match="cannot overwrite inherited parent invariant"):

        @child.invariant
        def inv_non_negative(ctx: ReadContext) -> None:
            return None  # Attempted neutralization of parent hard invariant!


def test_extend_multi_parent_name_conflict_raises_and_diamond_succeeds() -> None:
    root = Ontology("root_onto")

    @root.entity
    class SharedDoc(Entity):
        doc_id: str = field(primary_key=True)
        status: str = "open"

    # Diamond inheritance (both overlays extend same root) MUST succeed without false conflict
    ov1 = Ontology("ov1", extends=(root,))
    ov2 = Ontology("ov2", extends=(root,))

    @ov1.entity
    class VatProfile(Entity):
        profile_id: str = field(primary_key=True)
        doc_id: Ref[SharedDoc]
        tax_no: str = ""

    @ov2.entity
    class ArchiveProfile(Entity):
        archive_id: str = field(primary_key=True)
        doc_id: Ref[SharedDoc]
        archive_no: str = ""

    combined = Ontology("combined", extends=(ov1, ov2))
    assert {"SharedDoc", "VatProfile", "ArchiveProfile"} <= set(combined.entities.keys())

    # Conflicting distinct entities with the same name across two parents MUST raise
    bad1 = Ontology("bad1")
    bad2 = Ontology("bad2")

    @bad1.entity
    class Clash(Entity):
        cid: str = field(primary_key=True)
        a: str = ""

    @bad2.entity
    class Clash(Entity):  # noqa: F811
        cid: str = field(primary_key=True)
        b: str = ""

    with pytest.raises(ValueError, match="name conflict on entities 'Clash'"):
        Ontology("clash_child", extends=(bad1, bad2))


def test_orthogonal_companion_overlays_compose_cleanly_without_data_loss() -> None:
    """Demonstrates the RFC-0005 companion 1:1 Ref[T] overlay pattern across two independent L2 overlays."""
    base = Ontology("base_o2c")

    @base.entity(kind="document")
    class Invoice(Entity):
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "draft": ("issued",),
            "issued": (),
        }
        invoice_id: str = field(primary_key=True)
        amount: Decimal = Decimal("100.00")
        status: str = "draft"

        @action(roles=("admin",))
        def issue(self, tx: TxContext) -> None:
            self.status = "issued"

    @base.action(roles=("admin",))
    def create_invoice(tx: TxContext, invoice_id: str, amount: Decimal) -> None:
        tx.add(Invoice(invoice_id=invoice_id, amount=amount, status="draft"))

    vat_overlay = Ontology("cn_vat", extends=(base,))

    @vat_overlay.entity(kind="document")
    class CnVatProfile(Entity):
        profile_id: str = field(primary_key=True)
        invoice_id: Ref[Invoice]
        tax_no: str = ""

    @vat_overlay.action(roles=("admin",))
    def attach_vat(tx: TxContext, profile_id: str, invoice_id: str, tax_no: str) -> None:
        tx.add(CnVatProfile(profile_id=profile_id, invoice_id=invoice_id, tax_no=tax_no))

    @vat_overlay.invariant
    def inv_issued_requires_vat(ctx: ReadContext) -> None:
        for inv in ctx.query(Invoice, status="issued"):
            profs = ctx.query(CnVatProfile, invoice_id=inv.invoice_id)
            if not profs or not profs[0].tax_no.strip():
                raise InvariantError("中国专票开票前必须登记纳税人识别号", code="VAT_TAX_NO_REQUIRED")

    archive_overlay = Ontology("e_archive", extends=(base,))

    @archive_overlay.entity(kind="document")
    class ArchiveProfile(Entity):
        archive_id: str = field(primary_key=True)
        invoice_id: Ref[Invoice]
        archive_no: str = ""

    @archive_overlay.action(roles=("admin",))
    def attach_archive(tx: TxContext, archive_id: str, invoice_id: str, archive_no: str) -> None:
        tx.add(ArchiveProfile(archive_id=archive_id, invoice_id=invoice_id, archive_no=archive_no))

    @archive_overlay.invariant
    def inv_issued_requires_archive(ctx: ReadContext) -> None:
        for inv in ctx.query(Invoice, status="issued"):
            arcs = ctx.query(ArchiveProfile, invoice_id=inv.invoice_id)
            if not arcs or not arcs[0].archive_no.strip():
                raise InvariantError("开票必须登记电子归档号", code="ARCHIVE_NO_REQUIRED")

    acme = Ontology("acme_combined", extends=(vat_overlay, archive_overlay))
    rt = OntologyRuntime(acme, db_url="sqlite:///:memory:", auto_dispatch=False)
    sdk = rt.osdk(Actor(actor_id="admin:1", role="admin", unmasked=True))

    # Even when calling base create_invoice, overlay invariants still block issuing without tax_no & archive_no!
    sdk.actions.invoke("create_invoice", invoice_id="INV-1", amount=Decimal("500.00"))
    with pytest.raises(InvariantError) as ei1:
        sdk.actions.invoke("Invoice.issue", invoice_id="INV-1")
    assert ei1.value.code in ("VAT_TAX_NO_REQUIRED", "ARCHIVE_NO_REQUIRED")

    sdk.actions.invoke("attach_vat", profile_id="VP-1", invoice_id="INV-1", tax_no="91310000MA1K")
    with pytest.raises(InvariantError) as ei2:
        sdk.actions.invoke("Invoice.issue", invoice_id="INV-1")
    assert ei2.value.code == "ARCHIVE_NO_REQUIRED"

    sdk.actions.invoke("attach_archive", archive_id="AP-1", invoice_id="INV-1", archive_no="ARC-2026-01")
    sdk.actions.invoke("Invoice.issue", invoice_id="INV-1")

    # Both overlay profiles persist cleanly with zero silent data loss!
    assert sdk.objects(CnVatProfile).where(invoice_id="INV-1").all()[0].to_dict()["tax_no"] == "91310000MA1K"
    assert sdk.objects(ArchiveProfile).where(invoice_id="INV-1").all()[0].to_dict()["archive_no"] == "ARC-2026-01"
