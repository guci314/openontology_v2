"""Tests for LINQ-style OSDK ObjectSet queries (predicates, multi-hop traverse, aggregates, security)."""

from __future__ import annotations

import pytest

from examples._archive.o2c.domain.o2c_domain import (
    CustomerProfile,
    Delivery,
    ExportOrder,
    SalesOrder,
    create_delivery,
    create_order,
    o2c,
    sync_customer_from_crm,
)
from openontology import Actor, NotFoundError, SideChannelViolationError
from openontology.runtime import OSDK, OntologyRuntime


def _build_rich_world() -> tuple[OntologyRuntime, OSDK, OSDK]:
    runtime = OntologyRuntime(o2c)
    admin_sdk = runtime.osdk(Actor(actor_id="admin", role="admin", unmasked=True))
    hq_sdk = runtime.osdk(Actor(actor_id="agent:hq", role="SalesManager", rls_tags={"org": "HQ"}))
    sh_sdk = runtime.osdk(Actor(actor_id="agent:sh", role="SalesManager", rls_tags={"org": "SH"}))

    admin_sdk.actions.invoke(
        sync_customer_from_crm,
        customer_id="CUST-VIP",
        name="Alpha VIP Corp",
        org="HQ",
        tax_id="91310000111111111A",
        credit_limit=20000.0,
    )
    admin_sdk.actions.invoke(
        sync_customer_from_crm,
        customer_id="CUST-STD",
        name="Beta Standard Co",
        org="HQ",
        tax_id="91310000222222222B",
        credit_limit=3000.0,
    )
    admin_sdk.actions.invoke(
        sync_customer_from_crm,
        customer_id="CUST-SH",
        name="Gamma Shanghai",
        org="SH",
        tax_id="91310000333333333C",
        credit_limit=50000.0,
    )

    hq_sdk.actions.invoke(create_order, order_id="SO-1", customer_id="CUST-VIP", amount_total=1500.0)
    hq_sdk.actions.invoke(create_order, order_id="SO-2", customer_id="CUST-VIP", amount_total=8000.0, customs_code="HS-01")
    hq_sdk.actions.invoke(create_order, order_id="SO-3", customer_id="CUST-STD", amount_total=900.0)
    hq_sdk.objects(SalesOrder).get("SO-1").confirm()
    hq_sdk.objects(SalesOrder).get("SO-2").confirm()

    sh_sdk.actions.invoke(create_order, order_id="SO-SH-1", customer_id="CUST-SH", amount_total=30000.0, org="SH")
    sh_sdk.objects(SalesOrder).get("SO-SH-1").confirm()

    admin_sdk.actions.invoke(create_delivery, delivery_id="DLV-1", order_id="SO-1", org="HQ")
    admin_sdk.actions.invoke(create_delivery, delivery_id="DLV-2", order_id="SO-2", org="HQ")
    admin_sdk.actions.invoke(create_delivery, delivery_id="DLV-SH", order_id="SO-SH-1", org="SH")

    return runtime, hq_sdk, sh_sdk


def test_fluent_predicates_immutability_ordering_and_paging() -> None:
    _, hq_sdk, _ = _build_rich_world()

    confirmed = hq_sdk.objects(SalesOrder).where(status="confirmed")
    assert confirmed.count() == 2
    assert confirmed.exists() is True

    high = confirmed.where(amount_total__gte=5000.0)
    low = confirmed.where(amount_total__lt=5000.0)
    assert [o.order_id for o in high.all()] == ["SO-2"]
    assert [o.order_id for o in low.all()] == ["SO-1"]
    assert confirmed.count() == 2

    ranked = hq_sdk.objects(SalesOrder).order_by("-amount_total")
    assert [o.order_id for o in ranked.all()] == ["SO-2", "SO-1", "SO-3"]
    assert ranked.first().order_id == "SO-2"
    assert [o.order_id for o in ranked.offset(1).limit(1).all()] == ["SO-1"]
    assert high.one().order_id == "SO-2"

    with pytest.raises(NotFoundError):
        confirmed.where(amount_total__gt=999999.0).one()

    vips = hq_sdk.objects(CustomerProfile).where(name__contains="VIP", customer_id__startswith="CUST-")
    assert [c.customer_id for c in vips.all()] == ["CUST-VIP"]
    in_set = hq_sdk.objects(SalesOrder).where(order_id__in=("SO-1", "SO-3"), status__ne="cancelled")
    assert {o.order_id for o in in_set.all()} == {"SO-1", "SO-3"}


def test_bidirectional_and_multihop_ref_traversal_without_sql_or_joins() -> None:
    _, hq_sdk, _ = _build_rich_world()

    vip_confirmed_orders = (
        hq_sdk.objects(CustomerProfile)
        .where(credit_limit__gte=10000.0)
        .traverse(SalesOrder)
        .where(status="confirmed")
        .order_by("-amount_total")
        .all()
    )
    assert [o.order_id for o in vip_confirmed_orders] == ["SO-2", "SO-1"]
    assert vip_confirmed_orders[0].entity_type == "ExportOrder"

    vip_exports = (
        hq_sdk.objects(CustomerProfile)
        .where(credit_limit__gte=10000.0)
        .traverse(ExportOrder)
        .all()
    )
    assert [o.order_id for o in vip_exports] == ["SO-2"]

    customers_with_confirmed = (
        hq_sdk.objects(SalesOrder)
        .where(status="confirmed")
        .traverse(CustomerProfile)
        .all()
    )
    assert [c.customer_id for c in customers_with_confirmed] == ["CUST-VIP"]
    assert customers_with_confirmed[0].tax_id == "***"

    vip_pending_deliveries = (
        hq_sdk.objects(CustomerProfile)
        .where(name__startswith="Alpha")
        .traverse(SalesOrder)
        .where(amount_total__gt=2000.0)
        .traverse(Delivery)
        .where(status="pending")
        .all()
    )
    assert [d.delivery_id for d in vip_pending_deliveries] == ["DLV-2"]


def test_governed_aggregates_and_anti_side_channel_enforcement() -> None:
    _, hq_sdk, _ = _build_rich_world()

    stats = (
        hq_sdk.objects(CustomerProfile)
        .where(credit_limit__gte=10000.0)
        .traverse(SalesOrder)
        .where(status="confirmed")
        .aggregate(
            total=("amount_total", "sum"),
            avg_amount=("amount_total", "avg"),
            max_amount=("amount_total", "max"),
            n=("*", "count"),
        )
    )
    assert stats == {"total": 9500.0, "avg_amount": 4750.0, "max_amount": 8000.0, "n": 2}

    with pytest.raises(SideChannelViolationError) as exc_where:
        hq_sdk.objects(CustomerProfile).where(tax_id__startswith="913")
    assert exc_where.value.code == "MASKED_PREDICATE_FORBIDDEN"

    with pytest.raises(SideChannelViolationError) as exc_order:
        hq_sdk.objects(CustomerProfile).order_by("-tax_id")
    assert exc_order.value.code == "MASKED_ORDER_FORBIDDEN"

    with pytest.raises(SideChannelViolationError) as exc_agg:
        hq_sdk.objects(CustomerProfile).aggregate(leaked=("tax_id", "min"))
    assert exc_agg.value.code == "MASKED_AGGREGATE_FORBIDDEN"

    all_orders = hq_sdk.objects(CustomerProfile).traverse(SalesOrder).all()
    assert "SO-SH-1" not in {o.order_id for o in all_orders}
