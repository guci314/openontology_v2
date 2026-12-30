"""Real Feishu (Lark) Open Platform organ for the retail O2C approval loop (offline-testable).

Why this module exists: the deterministic ``FeishuOrganAdapter`` in :mod:`examples._archive.retail_o2c.runtime.retail_runtime`
only simulates the human click. Here we add the *real integration skeleton* for Feishu Open Platform:

* :class:`FeishuOpenApiClient` — minimal HTTP client (``urllib``) for
  ``tenant_access_token`` + ``im/v1/messages`` interactive card delivery. Credentials come from
  ``$FEISHU_APP_ID`` / ``$FEISHU_APP_SECRET``; the HTTP ``transport`` is injectable, so the whole
  module is tested offline with a fake transport and **never performs a real network request** in
  the test-suite.
* :class:`FeishuOpenApiOrganAdapter` — a ``trust="organ"`` :class:`OrganAdapter` that
  - sends an interactive approval card when a Post-Commit ``WorkItem`` push arrives (the card
    carries ``card_id`` / approval type / amount / summary, and its Approve/Reject buttons carry a
    ``value`` payload the callback can parse);
  - **keeps the ``WorkItem`` OPEN** after successful delivery — human approval is asynchronous, so
    auto-completing on delivery (the default ``OrganAdapter(executor=...)`` behaviour) would make the
    later governed decision impossible (M2 FSM would reject a second transition out of COMPLETED).
    Delivery failure, on the other hand, immediately REJECTs the ``WorkItem`` so the sender sees it;
  - :meth:`FeishuOpenApiOrganAdapter.handle_callback` handles the Feishu event callback:
    ``url_verification`` challenge echo, and ``card.action.trigger`` card buttons -> the human
    decision is written back ONLY through the governed
    ``RetailApprovalCard.apply_approval_decision`` @action via an Actor-scoped OSDK
    ("器官交产物经 OSDK 结单"): the adapter never mutates business objects directly.

Security / trust boundary: the organ gets no OSDK and no ontology schema; it only posts opaque
cards. The caller (real runtime assembly) chooses this adapter only when Feishu credentials exist;
``build_sandbox_runtime()`` and all tests stay deterministic/offline.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from examples._archive.retail_o2c.domain.retail_o2c_domain import RetailApprovalCard
from openontology import Actor
from openontology.runtime import OntologyRuntime, OrganAdapter, OrganArtifact, OrganCommand

FEISHU_APP_ID_ENV = "FEISHU_APP_ID"
FEISHU_APP_SECRET_ENV = "FEISHU_APP_SECRET"
FEISHU_APPROVER_OPEN_ID_ENV = "FEISHU_APPROVER_OPEN_ID"

FEISHU_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
FEISHU_MESSAGE_URL = "https://open.feishu.cn/open-apis/im/v1/messages"


class FeishuApiError(RuntimeError):
    """Raised when the Feishu Open Platform returns a non-zero business code / transport error."""

    def __init__(self, message: str, *, code: str = "FEISHU_API_ERROR") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class FeishuHttpResponse:
    """Minimal HTTP response carrier (status + raw text body)."""

    status: int
    body: str


# ``transport(method, url, headers, body) -> FeishuHttpResponse`` — injectable for offline tests.
FeishuTransport = Callable[[str, str, dict[str, str], str], FeishuHttpResponse]


def _urllib_transport(method: str, url: str, headers: dict[str, str], body: str, *, timeout: float = 10.0) -> FeishuHttpResponse:
    """Default real transport (urllib). Never used by the test-suite (fake transport injected)."""
    request = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # pragma: no cover - real IO
            return FeishuHttpResponse(status=int(response.status), body=response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # pragma: no cover - real IO
        return FeishuHttpResponse(status=int(exc.code), body=exc.read().decode("utf-8", errors="replace"))
    except urllib.error.URLError as exc:  # pragma: no cover - real IO
        raise FeishuApiError(f"Feishu network error: {exc}", code="FEISHU_NETWORK_ERROR") from exc


class FeishuOpenApiClient:
    """Minimal Feishu Open Platform client (tenant token + interactive card message).

    * credentials: constructor args > ``$FEISHU_APP_ID`` / ``$FEISHU_APP_SECRET``;
    * transport is injectable for fully offline tests;
    * token is cached in-memory per client instance (no persistence, no background refresh).
    """

    def __init__(
        self,
        *,
        app_id: str | None = None,
        app_secret: str | None = None,
        transport: FeishuTransport | None = None,
    ) -> None:
        self.app_id = app_id if app_id is not None else os.environ.get(FEISHU_APP_ID_ENV, "")
        self.app_secret = app_secret if app_secret is not None else os.environ.get(FEISHU_APP_SECRET_ENV, "")
        self._transport: FeishuTransport = transport or _urllib_transport
        self._tenant_access_token: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def _post_json(self, url: str, payload: Mapping[str, Any], headers: Mapping[str, str] | None = None) -> dict[str, Any]:
        request_headers = {"Content-Type": "application/json; charset=utf-8", **dict(headers or {})}
        body = json.dumps(dict(payload), ensure_ascii=False)
        response = self._transport("POST", url, request_headers, body)
        if response.status >= 500:
            raise FeishuApiError(f"Feishu HTTP {response.status} for {url}: {response.body[:200]}", code="FEISHU_HTTP_ERROR")
        try:
            data = json.loads(response.body or "{}")
        except json.JSONDecodeError as exc:
            raise FeishuApiError(f"Feishu returned non-JSON response: {response.body[:200]}", code="FEISHU_BAD_RESPONSE") from exc
        code = int(data.get("code", 0) or 0)
        if response.status >= 400 or code != 0:
            raise FeishuApiError(
                f"Feishu API error code={code} msg={data.get('msg')!r} for {url}",
                code=f"FEISHU_API_{code}",
            )
        return data

    def tenant_access_token(self) -> str:
        """Fetch (and cache) the tenant access token; raises if credentials are missing."""
        if self._tenant_access_token:
            return self._tenant_access_token
        if not self.configured:
            raise FeishuApiError(
                f"Feishu credentials missing: set ${FEISHU_APP_ID_ENV} and ${FEISHU_APP_SECRET_ENV}",
                code="FEISHU_NOT_CONFIGURED",
            )
        data = self._post_json(FEISHU_TOKEN_URL, {"app_id": self.app_id, "app_secret": self.app_secret})
        token = str(data.get("tenant_access_token") or "")
        if not token:
            raise FeishuApiError("Feishu token response has no tenant_access_token", code="FEISHU_BAD_TOKEN")
        self._tenant_access_token = token
        return token

    def send_interactive_card(self, *, receive_id: str, card: Mapping[str, Any]) -> dict[str, Any]:
        """Send an ``interactive`` card message to ``receive_id`` (open_id by default)."""
        if not receive_id:
            raise FeishuApiError("Feishu card receiver (open_id) is missing", code="FEISHU_RECEIVER_MISSING")
        token = self.tenant_access_token()
        body = {
            "receive_id": receive_id,
            "msg_type": "interactive",
            "content": json.dumps(dict(card), ensure_ascii=False),
        }
        return self._post_json(
            f"{FEISHU_MESSAGE_URL}?receive_id_type=open_id",
            body,
            headers={"Authorization": f"Bearer {token}"},
        )


def build_approval_card(*, card_id: str, approval_type: str, amount: float, summary: str, order_id: str = "") -> dict[str, Any]:
    """Deterministic Feishu interactive card payload for one retail approval WorkItem.

    The Approve/Reject buttons carry a machine-readable ``value`` payload 1:1 with a
    ``card.action.trigger`` callback, so :meth:`FeishuOpenApiOrganAdapter.handle_callback` can parse
    ``card_id`` / ``decision`` / ``operator`` without any ontology knowledge.
    """
    amount_text = f"{float(amount):,.2f}"
    lines = [
        f"**审批单号**：{card_id}",
        f"**审批类型**：{approval_type}",
        f"**金额**：CNY {amount_text}",
    ]
    if order_id:
        lines.append(f"**订单**：{order_id}")
    lines.append(f"**摘要**：{summary}")
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "orange",
            "title": {"tag": "plain_text", "content": "零售 O2C 审批待办"},
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}},
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "批准"},
                        "type": "primary",
                        "value": {"card_id": card_id, "decision": "approved"},
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "驳回"},
                        "type": "danger",
                        "value": {"card_id": card_id, "decision": "rejected"},
                    },
                ],
            },
        ],
    }


def _extract_challenge(payload: Mapping[str, Any]) -> str | None:
    """Extract the ``url_verification`` challenge from either v1 or v2 Feishu event envelopes."""
    if payload.get("challenge"):
        return str(payload["challenge"])
    event = payload.get("event")
    if isinstance(event, Mapping) and event.get("challenge"):
        return str(event["challenge"])
    return None


def _parse_card_action(payload: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """Parse Approve/Reject card action from Feishu v2 (``event.action``) or legacy v1 envelopes."""
    event = payload.get("event") if isinstance(payload.get("event"), Mapping) else payload
    action = event.get("action") if isinstance(event, Mapping) else None
    if not isinstance(action, Mapping):
        return None
    value = action.get("value")
    if not isinstance(value, Mapping):
        return None
    card_id = str(value.get("card_id") or "")
    decision = str(value.get("decision") or "")
    if not card_id or decision not in ("approved", "rejected"):
        return None
    operator_obj = event.get("operator") if isinstance(event, Mapping) else None
    operator = ""
    if isinstance(operator_obj, Mapping):
        operator = str(operator_obj.get("open_id") or operator_obj.get("user_id") or "")
    if not operator and isinstance(payload.get("open_id"), str):
        operator = str(payload["open_id"])
    return card_id, decision, operator


class FeishuOpenApiOrganAdapter(OrganAdapter):
    """Real Feishu approval organ: Post-Commit card delivery + governed async decision callback.

    ``trust="organ"`` (same trust boundary as the deterministic organ). It deliberately overrides
    :meth:`OrganAdapter.handle_work_item` instead of using ``executor=...``:

    * executor mode auto-completes the ``WorkItem`` as soon as the artifact is returned — wrong for
      an asynchronous *human* approval (the human decision would arrive after COMPLETED and be
      rejected by the M2 FSM gate);
    * this adapter keeps the ``WorkItem`` OPEN after a successful card delivery and closes it only
      through the governed decision action in :meth:`handle_callback`.

    Delivery failures reject the WorkItem immediately (``FEISHU_CARD_DELIVERY_FAILED``) so the
    sender observes the failure instead of silently waiting forever.
    """

    def __init__(
        self,
        client: FeishuOpenApiClient,
        *,
        receiver_id: str | None = None,
        rls_org: str = "HQ",
    ) -> None:
        super().__init__(executor=None, channel="feishu")
        self.client = client
        self.receiver_id = receiver_id if receiver_id is not None else os.environ.get(FEISHU_APPROVER_OPEN_ID_ENV, "")
        self.rls_org = rls_org
        self.delivered_cards: list[dict[str, Any]] = []

    # -- downlink: Post-Commit WorkItem push -> interactive card -----------------
    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> OrganCommand:
        item_id = str(work_item["item_id"])
        organ_name = str(work_item["to_target"])
        payload = dict(work_item.get("payload") or {})
        command = OrganCommand(
            command_id=item_id,
            organ_name=organ_name,
            skill=str(work_item.get("operation") or ""),
            instruction=str(work_item.get("summary") or ""),
            context=payload,
        )
        self.delivered_commands.append(command)

        card = build_approval_card(
            card_id=item_id,
            approval_type=str(payload.get("approval_type") or command.skill or "approval"),
            amount=float(payload.get("amount") or 0.0),
            summary=str(work_item.get("summary") or ""),
            order_id=str(payload.get("order_id") or ""),
        )
        try:
            response = self.client.send_interactive_card(receive_id=self.receiver_id, card=card)
        except FeishuApiError as exc:
            sdk = runtime.osdk(
                Actor(actor_id=f"organ:{organ_name}", role=organ_name, rls_tags={"org": self.rls_org})
            )
            sdk.work_items.reject(
                item_id,
                reason=f"Feishu card delivery failed: {exc}",
                result_payload={"error_code": exc.code, "message": str(exc)},
            )
            return command

        self.delivered_cards.append({"command_id": item_id, "card": card, "response": response})
        # Async human approval: keep the approval card OPEN until the Feishu callback arrives.
        self.pending_commands.append(command)
        return command

    # -- uplink: Feishu event callback -> governed decision write-back ----------
    def handle_callback(self, runtime: OntologyRuntime, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Handle a Feishu event callback (url_verification challenge or card action)."""
        challenge = _extract_challenge(payload)
        if challenge is not None:
            return {"challenge": challenge}

        parsed = _parse_card_action(payload)
        if parsed is None:
            raise ValueError("Unsupported Feishu callback payload: expected url_verification or card action")
        card_id, decision, operator = parsed

        sdk = runtime.osdk(
            Actor(
                actor_id=f"human:{operator or 'feishu_approver'}",
                role="FeishuApprovalBot",
                rls_tags={"org": self.rls_org},
            )
        )
        result = sdk.actions.invoke(
            "RetailApprovalCard.apply_approval_decision",
            item_id=card_id,
            decision=decision,
            comment=f"Feishu operator {operator or 'unknown'} clicked {decision}",
        )
        self.pending_commands = [cmd for cmd in self.pending_commands if cmd.command_id != card_id]
        return {
            "status": result.status,
            "card_id": card_id,
            "decision": decision,
            "operator": operator,
            "action": result.action,
        }


def build_feishu_adapter(*, transport: FeishuTransport | None = None) -> OrganAdapter:
    """Choose the real Feishu organ when credentials exist, otherwise the deterministic fallback.

    Import of the deterministic fallback is local to avoid an import cycle with
    :mod:`examples._archive.retail_o2c.runtime.retail_runtime`.
    """
    from examples._archive.retail_o2c.runtime.retail_runtime import FeishuOrganAdapter  # local import: avoid circular import

    client = FeishuOpenApiClient(transport=transport)
    if client.configured:
        return FeishuOpenApiOrganAdapter(client)
    return FeishuOrganAdapter()


def build_deterministic_feishu_adapter() -> OrganAdapter:
    """Always-deterministic organ (used by sandbox/e2e verification: zero real network)."""
    from examples._archive.retail_o2c.runtime.retail_runtime import FeishuOrganAdapter

    return FeishuOrganAdapter()


__all__ = [
    "FeishuApiError",
    "FeishuHttpResponse",
    "FeishuOpenApiClient",
    "FeishuOpenApiOrganAdapter",
    "FeishuTransport",
    "build_approval_card",
    "build_deterministic_feishu_adapter",
    "build_feishu_adapter",
]
