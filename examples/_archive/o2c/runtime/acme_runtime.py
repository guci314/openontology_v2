"""Reference AI-FDE Runtime Assembly for Acme Corp (used by Layer 1 FDE MCP).

Demonstrates wiring the pure PIM ``examples._archive.o2c.domain.o2c_domain.o2c`` Brain to Acme's
concrete body: RoleRunner, BidirectionalSyncAdapter (legacy CRM), LawRagService,
FinanceHuman (Feishu OrganAdapter), SupplierCorp (CounterpartyAdapter), and Clock.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence

from examples._archive.o2c.domain.o2c_domain import (
    FinanceHuman,
    LawRagService,
    LegacyCrmService,
    SalesManager,
    SalesRep,
    SupplierCorp,
    o2c,
)
from openontology import Actor
from openontology.runtime import (
    BidirectionalSyncAdapter,
    CounterpartyAdapter,
    CounterpartyEnvelope,
    CounterpartyResponse,
    LLMResponse,
    OntologyRuntime,
    OrganAdapter,
    ServiceAdapter,
    ToolCall,
)


class _DeterministicManagerLLM:
    def __init__(self) -> None:
        self._turn = 0

    def complete(
        self,
        *,
        system_prompt: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        self._turn += 1
        if self._turn == 1:
            return LLMResponse(
                text="Confirming order SO-1 per SOP.",
                tool_calls=(
                    ToolCall("SalesOrder.confirm", {"order_id": "SO-1"}),
                    ToolCall("WorkItem.complete", {"item_id": "WI-AUTO-1", "resolution": "Confirmed SO-1"}),
                ),
            )
        return LLMResponse(text="Completed.")


def build_runtime() -> OntologyRuntime:
    """Factory assembling Acme's complete Runtime (verified by AI-FDE MCP)."""
    runtime = OntologyRuntime(
        o2c,
        db_url="sqlite:///:memory:",
        start_time=datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc),
    )

    # 1. Bind internal CNS Roles
    runtime.bind_role(SalesRep, _DeterministicManagerLLM(), rls_tags={"org": "HQ"})
    runtime.bind_role(SalesManager, _DeterministicManagerLLM(), rls_tags={"org": "HQ"})

    # 2. Bind legacy CRM bidirectional sync adapter (zero overlay)
    crm_store: dict[str, dict[str, Any]] = {}
    tier_to_level = {1: "GOLD", 2: "SILVER", 3: "BRONZE"}
    level_to_tier = {v: k for k, v in tier_to_level.items()}

    def _ext_to_onto(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": row["company_name"],
            "phone": str(row["phone_num"]).replace("-", ""),
            "level": tier_to_level.get(int(row["tier_code"]), "SILVER"),
            "org": "HQ",
            "credit_limit": float(row.get("initial_credit", 10000.0)),
        }

    def _onto_to_ext(changes: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if "name" in changes:
            out["company_name"] = changes["name"]
        if "phone" in changes:
            out["phone_num"] = changes["phone"]
        if "level" in changes:
            out["tier_code"] = level_to_tier.get(changes["level"], 2)
        return out

    crm_actor = Actor(actor_id="adapter:acme_crm", role="CrmSyncBot", rls_tags={"org": "HQ"}, unmasked=True)
    crm_adapter = BidirectionalSyncAdapter(
        service_name="LegacyCrmService",
        id_prefix="CUST-",
        ext_to_onto_transform=_ext_to_onto,
        onto_to_ext_transform=_onto_to_ext,
        read_external=lambda ext_id: crm_store.get(ext_id),
        write_external=lambda ext_id, patch: crm_store.setdefault(ext_id, {}).update(patch),
        uplink_action="sync_customer_from_crm",
        pk_param_name="customer_id",
        actor=crm_actor,
    )
    runtime.bind(LegacyCrmService, crm_adapter)

    # 3. Bind read-only LawRagService
    runtime.bind(
        LawRagService,
        ServiceAdapter(
            {
                "search_policy": lambda query: [
                    {"clause_id": "POL-01", "excerpt": f"Acme policy match: {query}"}
                ]
            }
        ),
    )

    # 4. Bind peripheral AgentInterfaces (explicit organ vs counterparty)
    runtime.bind(FinanceHuman, OrganAdapter(channel="feishu"))
    runtime.bind(
        SupplierCorp,
        CounterpartyAdapter(
            negotiator=lambda env: CounterpartyResponse(
                accepted=True,
                message=f"Accepted {env.envelope_id}",
                counter_terms={},
            )
        ),
    )
    return runtime
