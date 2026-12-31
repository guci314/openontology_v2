"""多视角并发软件验收委员会运行态接线、A2A+MCP 入驻与多模态附件测试。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from examples.multi_perspective_qa.domain.multi_perspective_qa_domain import AcceptanceCampaign, DefectTicket
from examples.multi_perspective_qa.runtime.multi_perspective_qa_runtime import build_gateway, build_runtime
from openontology import Actor, WorkItemGroup
from openontology.runtime import LLMResponse, ToolCall

_VALID_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_runtime_a2a_push_multimodal_screenshot_and_barrier_wakeup(tmp_path: Path) -> None:
    a2a_pushed: list[dict[str, Any]] = []
    auditor_wakeups: list[str] = []

    class _SignOffLLM:
        def complete(self, *, system_prompt: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
            txt = str(messages[0]["content"])
            if len(messages) == 1:
                auditor_wakeups.append(txt)
                for line in txt.splitlines():
                    if '"group_id"' in line:
                        gid = json.loads("{" + line.strip().rstrip(",") + "}")["group_id"]
                        cid = gid.removeprefix("GRP-")
                        return LLMResponse(
                            text="",
                            tool_calls=(
                                ToolCall(
                                    name="AcceptanceCampaign.sign_off",
                                    arguments={"campaign_id": cid, "summary": "自动汇合复核全通过"},
                                ),
                            ),
                        )
            return LLMResponse(text="已签发 SIGN_OFF")

    rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'qa.sqlite3'}",
        adapter_state_dir=tmp_path / "state",
        host_mcp_url="http://127.0.0.1:8765/mcp",
        a2a_transport=lambda url, body, hdrs: (a2a_pushed.append({"url": url, "body": body, "headers": hdrs}), {"ok": True})[1],
        auditor_llm=_SignOffLLM(),
        auditor_supports_vision=True,
    )
    try:
        # Bind 2 external autonomous perspective agents via RoleLease (A2A downlink zero plaintext token!)
        for slot in ("biz", "ux"):
            b = rt.world_bindings.bind(
                slot_kind="role",
                slot_name="PerspectiveEvaluator",
                bound_world_uri=f"world://agent/qa-{slot}",
                bound_display_name=f"外部评委-{slot}",
                bound_kind="agent",
                rls_tags={"perspective": slot},
            )
            rt.role_leases.issue(b.binding_id, ttl_seconds=900, a2a_endpoint=f"https://qa-{slot}.example.com/a2a")

        coord = rt.osdk(Actor(actor_id="coord:qa_lead", role="ReleaseCoordinator"))
        rel_id = coord.actions.invoke(
            "register_release_target",
            project_name="多视角自举平台",
            commit_sha="abc1234",
        ).return_value
        cid = coord.actions.invoke(
            "launch_acceptance_round",
            target_id=rel_id,
            perspectives_csv="biz,ux",
        ).return_value

        # A2A pushed exactly once per slot with zero access token in payload/headers
        assert len(a2a_pushed) == 2
        assert all("oo_rl_" not in json.dumps(p) for p in a2a_pushed)

        # ux uploads a screenshot attachment and logs a P2 observation, then both complete -> wakes MetaAuditor ONCE
        ux_sdk = rt.osdk(Actor(actor_id="eval:ux", role="PerspectiveEvaluator", rls_tags={"perspective": "ux"}))
        shot_ref = ux_sdk.upload_attachment(filename="ux_check.png", raw_bytes=_VALID_PNG)
        def_id = ux_sdk.actions.invoke(
            "log_defect_ticket",
            campaign_id=cid,
            perspective="ux",
            severity="P2",
            title="次要文案可再精简",
            screenshot=shot_ref.model_dump(mode="json"),
        ).return_value
        assert rt.osdk(Actor(actor_id="auditor:meta", role="BlindSpotAuditor")).objects(DefectTicket).get(def_id) is not None

        for slot in ("biz", "ux"):
            sdk = rt.osdk(Actor(actor_id=f"eval:{slot}", role="PerspectiveEvaluator", rls_tags={"perspective": slot}))
            sdk.work_items.complete(
                f"WI-{cid}-{slot}",
                resolution=f"{slot} PASS",
                result_payload={"verdict": "PASS", "p0_count": 0, "p1_count": 0, "evidence_summary": f"{slot} 全项通过"},
            )

        assert len(auditor_wakeups) == 1
        assert rt.osdk(Actor(actor_id="auditor:meta", role="BlindSpotAuditor")).objects(WorkItemGroup).get(f"GRP-{cid}").status == "SATISFIED"
        assert rt.osdk(Actor(actor_id="auditor:meta", role="BlindSpotAuditor")).objects(AcceptanceCampaign).get(cid).status == "SIGNED_OFF"

        # Public gateway check
        gw = build_gateway(rt)
        res = gw.invoke_service("QaCommitteeService", "check_release_verdict", target_id=rel_id)
        assert res.http_status == 200 and res.result["status"] == "SIGNED_OFF"
    finally:
        rt.close()
