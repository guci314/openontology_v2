"""OpenOntology Standard Library (``openontology_stdlib``) — Pure PIM Domain & Regulatory Packs.

Follows a Civil-Law / STL architecture cleanly separated from the M2 kernel (``openontology``),
scoped as a **Minimum Viable Value-Closing Society (MVCS)** capable of self-sustaining
multi-period circular economic operation:
* ``openontology_stdlib.l1`` -- 15 jurisdiction-agnostic L1 domain packs
  (``party_catalog``, ``inventory_ledger``, ``order_to_cash``, ``procure_to_pay``,
  ``clearing_bank``, ``production_bom``, ``workforce_payroll``, ``household_economy``,
  ``public_treasury``, ``capital_equity``, ``regulatory_audit``, ``service_dispatch``,
  ``general_ledger``, ``org_authority``, ``crm_pipeline``)
* ``openontology_stdlib.l2`` -- Orthogonal L2 jurisdiction/regulatory 1:1 companion overlays
  (``cn_vat_invoicing``, ``cn_e_archive``)
* ``openontology_stdlib.registry`` -- Versioned catalog, diamond-safe ``compose_ontology``,
  certification promotion gate, and ``oo-distill`` prompt catalog export.
"""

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
from .l2 import (
    cn_e_archive,
    cn_vat_invoicing,
)
from .registry import (
    PackLayer,
    PackStability,
    StdlibPackEntry,
    StdlibRegistry,
    compose_ontology,
    default_stdlib_registry,
    stdlib_prompt_catalog,
)

__all__ = [
    # L1 Packs (Minimum Viable Value-Closing Society)
    "party_catalog",
    "inventory_ledger",
    "order_to_cash",
    "procure_to_pay",
    "clearing_bank",
    "credit_banking",
    "equity_exchange",
    "capital_formation",
    "production_bom",
    "workforce_payroll",
    "household_economy",
    "natural_person",
    "public_treasury",
    "public_goods_fiscal",
    "capital_equity",
    "regulatory_audit",
    "service_dispatch",
    "general_ledger",
    "org_authority",
    "crm_pipeline",
    # L2 Overlays
    "cn_vat_invoicing",
    "cn_e_archive",
    # Registry & Composition
    "PackLayer",
    "PackStability",
    "StdlibPackEntry",
    "StdlibRegistry",
    "default_stdlib_registry",
    "compose_ontology",
    "stdlib_prompt_catalog",
]
