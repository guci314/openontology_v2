"""Offline tests for the real Feishu Open Platform organ skeleton (task-6 part B).

Hard rule: **zero real network**. Every HTTP call is captured by an injected fake transport, and the
tests assert the exact request URL / headers / JSON body. No credentials are needed and the default
urllib transport is never exercised here.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from examples._archive.retail_o2c.runtime.feishu_organ import (
    FEISHU_MESSAGE_URL,
    FEISHU_TOKEN_URL,
    FeishuApiError,
    FeishuHttpResponse,
    FeishuOpenApiClient,
    FeishuOpenApiOrganAdapter,
    build_approval_card,
    build_deterministic_feishu_adapter,
    build_feishu_adapter,
)
from examples._archive.retail_o2c.domain.retail_o2c_domain import FeishuApprovalBot, RetailApprovalCard, retail
from examples._archive.retail_o2c.runtime.retail_runtime import FeishuOrganAdapter
from openontology import Actor
from openontology.runtime import OntologyRuntime

class FakeTransport:
    """Deterministic fake HTTP transport capturing every request (no sockets involved)."""

    def __init__(self, responses: dict[str, dict[str, Any]] | None = None, *, message_failure: dict[str, Any] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._token_response = (responses or {}).get(FEISHU_TOKEN_URL, {"code": 0, "tenant_access_token": "t-fake-123"})
        self._message_response = (responses or {}).get(FEISHU_MESSAGE_URL, {"code": 0, "data": {"message_id": "om_fake_1"}})
        self._message_failure = message_failure

    def __call__(self, method: str, url: str, headers: dict[str, str], body: str) -> FeishuHttpResponse:
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        if url == FEISHU_TOKEN_URL:
            return FeishuHttpResponse(status=200, body=json.dumps(self._token_response))
        if url.startswith(FEISHU_MESSAGE_URL):
            if self._message_failure is not None:
                return FeishuHttpResponse(status=200, body=json.dumps(self._message_failure))
            return FeishuHttpResponse(status=200, body=json.dumps(self._message_response))
        return FeishuHttpResponse(status=404, body=json.dumps({"code": 404, "msg": "not found"}))


def _client(transport: FakeTransport) -> FeishuOpenApiClient:
    return FeishuOpenApiClient(app_id="cli_test_app", app_secret="cli_test_secret", transport=transport)


def _organ_runtime(adapter: FeishuOpenApiOrganAdapter) -> OntologyRuntime:
    runtime = OntologyRuntime(retail)
    runtime.bind(FeishuApprovalBot, adapter)
    return runtime


def _admin(runtime: OntologyRuntime) -> Any:
    return runtime.osdk(Actor(actor_id="admin", role="admin", unmasked=True))


def _request_card(runtime: OntologyRuntime, *, card_id: str = "CARD-1", order_id: str = "SO-1", amount: float = 700.0) -> None:
    """Seed a draft order and emit one Feishu approval card WorkItem (Post-Commit push)."""
    admin = _admin(runtime)
    admin.actions.invoke("sync_customer_from_crm", customer_id="C1", name="Acme Retail", org="HQ", credit_limit=5000.0)
    manager = runtime.osdk(Actor(actor_id="u:mgr", role="RetailStoreManager", rls_tags={"org": "HQ"}))
    manager.actions.invoke("create_order", order_id=order_id, customer_id="C1", amount_total=2000.0)
    manager.actions.invoke(
        "request_discount_approval",
        card_id=card_id,
        order_id=order_id,
        amount=amount,
        summary="大额折扣审批",
    )


def _approve_payload(card_id: str, decision: str = "approved", operator: str = "ou_cfo") -> dict[str, Any]:
    """Feishu v2 ``card.action.trigger`` callback envelope."""
    return {
        "schema": "2.0",
        "header": {"event_type": "card.action.trigger", "token": "callback-token"},
        "event": {
            "operator": {"open_id": operator},
            "action": {"tag": "button", "value": {"card_id": card_id, "decision": decision}},
        },
    }


# ---------------------------------------------------------------------------
# 1. HTTP client: token + interactive card message (URL / headers / body asserted)
# ---------------------------------------------------------------------------
def test_client_token_and_interactive_card_request_shape() -> None:
    transport = FakeTransport()
    client = _client(transport)

    token = client.tenant_access_token()
    assert token == "t-fake-123"
    token_call = transport.calls[0]
    assert token_call["method"] == "POST" and token_call["url"] == FEISHU_TOKEN_URL
    assert token_call["headers"]["Content-Type"].startswith("application/json")
    assert json.loads(token_call["body"]) == {"app_id": "cli_test_app", "app_secret": "cli_test_secret"}

    card = build_approval_card(card_id="CARD-1", approval_type="discount", amount=700.0, summary="大额折扣审批", order_id="SO-1")
    client.send_interactive_card(receive_id="ou_approver", card=card)
    message_call = transport.calls[1]
    assert message_call["url"] == f"{FEISHU_MESSAGE_URL}?receive_id_type=open_id"
    assert message_call["headers"]["Authorization"] == "Bearer t-fake-123"
    body = json.loads(message_call["body"])
    assert body["receive_id"] == "ou_approver"
    assert body["msg_type"] == "interactive"
    sent_card = json.loads(body["content"])
    assert sent_card["header"]["title"]["content"] == "零售 O2C 审批待办"
    button_values = [
        action["value"]
        for element in sent_card["elements"]
        if element["tag"] == "action"
        for action in element["actions"]
    ]
    assert {"card_id": "CARD-1", "decision": "approved"} in button_values
    assert {"card_id": "CARD-1", "decision": "rejected"} in button_values
    # Token is cached: only ONE token request for two client calls.
    assert [call["url"] for call in transport.calls].count(FEISHU_TOKEN_URL) == 1
    assert "700.00" in sent_card["elements"][0]["text"]["content"]


def test_client_requires_credentials_and_receiver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    client = FeishuOpenApiClient(transport=FakeTransport())
    assert client.configured is False
    with pytest.raises(FeishuApiError) as exc_info:
        client.tenant_access_token()
    assert exc_info.value.code == "FEISHU_NOT_CONFIGURED"

    configured = _client(FakeTransport())
    with pytest.raises(FeishuApiError) as exc_info2:
        configured.send_interactive_card(receive_id="", card={"header": {}})
    assert exc_info2.value.code == "FEISHU_RECEIVER_MISSING"


# ---------------------------------------------------------------------------
# 2. Organ adapter downlink: Post-Commit push -> card sent, WorkItem kept OPEN
# ---------------------------------------------------------------------------
def test_post_commit_push_sends_card_and_keeps_work_item_open() -> None:
    transport = FakeTransport()
    adapter = FeishuOpenApiOrganAdapter(_client(transport), receiver_id="ou_approver")
    runtime = _organ_runtime(adapter)
    admin = _admin(runtime)

    _request_card(runtime)

    assert [cmd.command_id for cmd in adapter.pending_commands] == ["CARD-1"]
    assert [entry["command_id"] for entry in adapter.delivered_cards] == ["CARD-1"]
    assert runtime.dispatch_log[-1]["to_target"] == "FeishuApprovalBot"
    # Async human approval: the card must stay OPEN until the Feishu callback arrives.
    assert admin.work_items.get("CARD-1").status == "OPEN"
    # Card request really went out (URL/header/body), and no ontology internals leaked into it.
    message_call = [call for call in transport.calls if call["url"].startswith(FEISHU_MESSAGE_URL)][-1]
    sent = json.loads(json.loads(message_call["body"])["content"])
    serialized = json.dumps(sent, ensure_ascii=False)
    assert "CARD-1" in serialized and "_entity_type" not in serialized
    assert json.loads(message_call["body"])["msg_type"] == "interactive"


def test_card_delivery_failure_rejects_work_item() -> None:
    transport = FakeTransport(message_failure={"code": 230001, "msg": "invalid receive_id"})
    adapter = FeishuOpenApiOrganAdapter(_client(transport), receiver_id="ou_missing")
    runtime = _organ_runtime(adapter)
    admin = _admin(runtime)

    _request_card(runtime)

    card = admin.work_items.get("CARD-1")
    assert card is not None and card.status == "REJECTED"
    assert card.result_payload["error_code"] == "FEISHU_API_230001"
    assert adapter.pending_commands == []  # nothing pending: the push visibly failed


# ---------------------------------------------------------------------------
# 3. Organ adapter uplink: url_verification + card action callbacks
# ---------------------------------------------------------------------------
def test_url_verification_challenge_echo() -> None:
    adapter = FeishuOpenApiOrganAdapter(_client(FakeTransport()), receiver_id="ou_approver")
    runtime = _organ_runtime(adapter)
    assert adapter.handle_callback(runtime, {"type": "url_verification", "challenge": "ch_123"}) == {
        "challenge": "ch_123"
    }
    v2_payload = {"schema": "2.0", "header": {"event_type": "url_verification"}, "event": {"challenge": "ch_v2"}}
    assert adapter.handle_callback(runtime, v2_payload) == {"challenge": "ch_v2"}


def test_card_action_approved_callback_writes_back_through_governed_action() -> None:
    adapter = FeishuOpenApiOrganAdapter(_client(FakeTransport()), receiver_id="ou_approver")
    runtime = _organ_runtime(adapter)
    admin = _admin(runtime)
    _request_card(runtime)
    assert admin.objects(RetailApprovalCard).get("CARD-1").status == "OPEN"

    result = adapter.handle_callback(runtime, _approve_payload("CARD-1", "approved"))
    assert result["status"] == "COMMITTED" and result["decision"] == "approved"
    card = admin.objects(RetailApprovalCard).get("CARD-1")
    assert card.status == "COMPLETED" and card.decision == "approved"
    assert admin.objects(type(card)) is not None  # proxy sanity
    from examples._archive.o2c.domain.o2c_domain import SalesOrder

    assert admin.objects(SalesOrder).get("SO-1").amount_total == 1300.0  # discount applied by governed action
    assert adapter.pending_commands == []
    assert runtime.ledger(limit=1)[0]["action_name"] == "RetailApprovalCard.apply_approval_decision"
    assert runtime.ledger(limit=1)[0]["status"] == "COMMITTED"


def test_card_action_rejected_callback_keeps_business_object_untouched() -> None:
    adapter = FeishuOpenApiOrganAdapter(_client(FakeTransport()), receiver_id="ou_approver")
    runtime = _organ_runtime(adapter)
    admin = _admin(runtime)
    _request_card(runtime, card_id="CARD-2", order_id="SO-2", amount=700.0)

    result = adapter.handle_callback(runtime, _approve_payload("CARD-2", "rejected", operator="ou_cfo"))
    assert result["decision"] == "rejected"
    from examples._archive.o2c.domain.o2c_domain import SalesOrder

    assert admin.objects(RetailApprovalCard).get("CARD-2").status == "REJECTED"
    assert admin.objects(SalesOrder).get("SO-2").amount_total == 2000.0  # rejected: no discount applied
    assert runtime.ledger(limit=1)[0]["status"] == "COMMITTED"


def test_unknown_callback_payload_is_rejected() -> None:
    adapter = FeishuOpenApiOrganAdapter(_client(FakeTransport()), receiver_id="ou_approver")
    runtime = _organ_runtime(adapter)
    with pytest.raises(ValueError):
        adapter.handle_callback(runtime, {"schema": "2.0", "header": {"event_type": "unknown"}})


# ---------------------------------------------------------------------------
# 4. Adapter selection: real when configured (env), deterministic otherwise / sandbox
# ---------------------------------------------------------------------------
def test_adapter_selection_uses_credentials_when_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    fallback = build_feishu_adapter()
    assert isinstance(fallback, FeishuOrganAdapter) and not isinstance(fallback, FeishuOpenApiOrganAdapter)

    monkeypatch.setenv("FEISHU_APP_ID", "cli_env_app")
    monkeypatch.setenv("FEISHU_APP_SECRET", "cli_env_secret")
    real = build_feishu_adapter(transport=FakeTransport())
    assert isinstance(real, FeishuOpenApiOrganAdapter)
    assert real.client.configured is True

    assert isinstance(build_deterministic_feishu_adapter(), FeishuOrganAdapter)
    assert not isinstance(build_deterministic_feishu_adapter(), FeishuOpenApiOrganAdapter)

