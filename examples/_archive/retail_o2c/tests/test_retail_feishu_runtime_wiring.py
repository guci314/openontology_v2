"""Deterministic offline contract for the *real-Feishu* retail Runtime assembly.

Live delivery is proven out-of-band (``mcp__oo-fde__verify_push_flow`` on
``examples._archive.retail_o2c.runtime.retail_feishu_runtime`` plus a real ``om_*`` message fetch); this test pins the offline
contract so CI never needs network access or real credentials:

* zero-gap wiring on the inherited pure-PIM retail brain;
* trust boundary: the ``trust="organ"`` ``FeishuApprovalBot`` target only ever binds an
  ``OrganAdapter`` (never a counterparty adapter);
* the explicit ``real_send=True`` path binds ``FeishuOpenApiOrganAdapter`` while staying 100%
  offline (construction performs no HTTP call — delivery only happens on a Post-Commit WorkItem).
"""

from __future__ import annotations

from examples._archive.retail_o2c.runtime.feishu_organ import FeishuOpenApiOrganAdapter
from examples._archive.retail_o2c.runtime.retail_feishu_runtime import build_runtime
from examples._archive.retail_o2c.runtime.retail_runtime import FeishuOrganAdapter
from openontology.runtime.adapters import OrganAdapter


def test_offline_assembly_is_zero_gap_with_deterministic_organ() -> None:
    runtime = build_runtime(real_send=False)

    assert runtime.unbound_targets() == {
        "roles": [],
        "service_interfaces": [],
        "agent_interfaces": [],
    }
    assert runtime.verify_wiring()["ok"] is True

    organ = runtime.get_binding("FeishuApprovalBot")
    assert isinstance(organ, FeishuOrganAdapter)
    assert isinstance(organ, OrganAdapter)  # organ target -> OrganAdapter (Trust Gate 4)


def test_explicit_real_send_binds_real_organ_offline(monkeypatch) -> None:
    # Dummy credentials are enough: constructing the adapter must not perform any network IO.
    monkeypatch.setenv("FEISHU_APP_ID", "cli_offline_contract")
    monkeypatch.setenv("FEISHU_APP_SECRET", "x" * 32)

    runtime = build_runtime(real_send=True)

    organ = runtime.get_binding("FeishuApprovalBot")
    assert isinstance(organ, FeishuOpenApiOrganAdapter)
    assert isinstance(organ, OrganAdapter)
    assert runtime.verify_wiring()["ok"] is True
    assert runtime.unbound_targets()["agent_interfaces"] == []
