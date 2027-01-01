"""本地 A2A → Antigravity 自动唤醒桥接器端到端与安全隔离测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import threading
import urllib.error
import urllib.request
from typing import Any

from examples.multi_perspective_qa.domain.multi_perspective_qa_domain import AcceptanceCampaign, DefectTicket
from examples.multi_perspective_qa.runtime.antigravity_a2a_bridge import (
    LocalLeaseVault,
    create_antigravity_a2a_bridge_server,
)
from examples.multi_perspective_qa.runtime.multi_perspective_qa_runtime import build_runtime
from openontology import Actor, WorkItemGroup
from openontology.runtime import LLMResponse, ToolCall
from openontology.serve import create_http_gateway_server


def _http_json(url: str, *, method: str = "GET", body: dict[str, Any] | None = None, token: str = "") -> tuple[int, dict[str, Any]]:
    headers: dict[str, str] = {}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        return err.code, json.loads(raw) if raw.strip().startswith("{") else {"raw": raw}


def test_a2a_antigravity_bridge_full_http_roundtrip_and_zero_token_leak(tmp_path: Path) -> None:
    """验证：工作台派单 -> 真实 HTTP A2A -> 桥接器唤醒 Antigravity -> /osdk Bearer 回调 -> 栅栏封口唤醒质询官。"""
    spawned_convs: list[dict[str, Any]] = []
    auditor_wakeups: list[str] = []

    def _fake_create_conv(*, title: str, prompt_text: str, tags: list[str], model: str = "flash") -> dict[str, Any]:
        cid = f"ag-conv-{len(spawned_convs) + 1}"
        spawned_convs.append({"id": cid, "title": title, "prompt": prompt_text, "tags": tags, "model": model})
        return {"conversation": {"id": cid}}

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
                                    arguments={"campaign_id": cid, "summary": "Antigravity 评委全视角核验通过"},
                                ),
                            ),
                        )
            return LLMResponse(text="已签发 SIGN_OFF")

    vault = LocalLeaseVault(tmp_path / "vault" / "leases.json")
    bridge_srv, _ = create_antigravity_a2a_bridge_server(
        host="127.0.0.1",
        port=0,
        vault=vault,
        create_conversation_fn=_fake_create_conv,
    )
    bridge_port = bridge_srv.server_address[1]
    bridge_url = f"http://127.0.0.1:{bridge_port}/a2a"
    bridge_thread = threading.Thread(target=bridge_srv.serve_forever, daemon=True)
    bridge_thread.start()

    rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'qa.sqlite3'}",
        adapter_state_dir=tmp_path / "state",
        auditor_llm=_SignOffLLM(),
    )
    osdk_srv, _ = create_http_gateway_server(rt, host="127.0.0.1", port=0)
    osdk_port = osdk_srv.server_address[1]
    osdk_base = f"http://127.0.0.1:{osdk_port}"
    osdk_thread = threading.Thread(target=osdk_srv.serve_forever, daemon=True)
    osdk_thread.start()

    try:
        # 1. 绑定 2 个 Antigravity 外部视角评委（允许本机回环桥接地址）并签发短期 RoleLease
        tokens_by_slot: dict[str, str] = {}
        env_files_by_slot: dict[str, Path] = {}
        for slot, label in (("biz", "Antigravity 业务评委"), ("ux", "Antigravity 体验评委")):
            b = rt.world_bindings.bind(
                slot_kind="role",
                slot_name="PerspectiveEvaluator",
                bound_world_uri=f"world://agent/antigravity-{slot}",
                bound_display_name=label,
                bound_kind="agent",
                rls_tags={"perspective": slot},
            )
            issued = rt.role_leases.issue(
                b.binding_id,
                ttl_seconds=1800,
                a2a_endpoint=bridge_url,
                allow_loopback_a2a=True,
            )
            tokens_by_slot[slot] = issued.access_token
            reg = vault.register(
                binding_id=b.binding_id,
                lease_id=issued.lease_id,
                access_token=issued.access_token,
                osdk_base_url=osdk_base,
                role_name="PerspectiveEvaluator",
                display_name=label,
                rls_tags={"perspective": slot},
            )
            env_files_by_slot[slot] = Path(reg["env_file"])
            # 验证 0600 文件权限与安全列表零明文令牌泄露
            assert stat.S_IMODE(os.stat(vault.vault_path).st_mode) == 0o600
            assert stat.S_IMODE(os.stat(env_files_by_slot[slot]).st_mode) == 0o600
            assert "access_token" not in reg

        # 2. 总控官登记版本并发起 2 路并发验收 -> 自动 HTTP A2A 推单 -> 桥接器瞬间唤醒 2 个 Antigravity 会话
        coord = rt.osdk(Actor(actor_id="coord:qa_lead", role="ReleaseCoordinator"))
        rel_id = coord.actions.invoke(
            "register_release_target",
            project_name="虚拟社会总控台",
            commit_sha="v4.2-a2a",
            entry_url="http://127.0.0.1:18770/",
        ).return_value
        cid = coord.actions.invoke(
            "launch_acceptance_round",
            target_id=rel_id,
            perspectives_csv="biz,ux",
        ).return_value

        assert len(spawned_convs) == 2
        # 严格零令牌入提示词与 /events 审计日志（不变量 R5）
        for conv in spawned_convs:
            for tok in tokens_by_slot.values():
                assert tok not in conv["prompt"]
                assert "oo_rl_" not in conv["prompt"]
            assert "source " in conv["prompt"]
            assert osdk_base in conv["prompt"]

        st_ev, ev_body = _http_json(f"http://127.0.0.1:{bridge_port}/events")
        assert st_ev == 200 and len(ev_body["events"]) == 2
        for tok in tokens_by_slot.values():
            assert tok not in json.dumps(ev_body)

        # 3. 模拟被唤醒的 Antigravity 体验评委（ux）持 Bearer 令牌回调 /osdk/*：
        ux_tok = tokens_by_slot["ux"]
        st_hb, hb_body = _http_json(f"{osdk_base}/osdk/handbook", token=ux_tok)
        assert st_hb == 200 and hb_body.get("ok") is True

        # 越权跨视角红线：ux 评委严禁认领 biz 待办或以 biz 名义记缺陷！
        st_cross, _ = _http_json(
            f"{osdk_base}/osdk/work_items",
            method="POST",
            body={"op": "start", "item_id": f"WI-{cid}-biz"},
            token=ux_tok,
        )
        assert st_cross in (403, 404)

        # 合规办理：ux 认领自己的待办 -> 登记 1 条 P2 次要体验建议 -> 提交通过回执
        st_s1, _ = _http_json(
            f"{osdk_base}/osdk/work_items",
            method="POST",
            body={"op": "start", "item_id": f"WI-{cid}-ux"},
            token=ux_tok,
        )
        assert st_s1 == 200

        st_def, def_body = _http_json(
            f"{osdk_base}/osdk/invoke_action",
            method="POST",
            body={
                "action": "log_defect_ticket",
                "params": {
                    "campaign_id": cid,
                    "perspective": "ux",
                    "severity": "P2",
                    "title": "小屏返回按钮略微折行",
                    "repro_evidence": "1200x860 实测观察",
                },
            },
            token=ux_tok,
        )
        assert st_def == 200 and def_body.get("ok") is True

        st_c1, _ = _http_json(
            f"{osdk_base}/osdk/work_items",
            method="POST",
            body={
                "op": "complete",
                "item_id": f"WI-{cid}-ux",
                "resolution": "体验视角核验通过",
                "result_payload": {
                    "verdict": "PASS",
                    "p0_count": 0,
                    "p1_count": 0,
                    "evidence_summary": "主流程与交互无阻断缺陷，附 1 条 P2 建议",
                },
            },
            token=ux_tok,
        )
        assert st_c1 == 200
        # 此时只完成 1/2，栅栏尚未封口、质询官未唤醒
        assert len(auditor_wakeups) == 0

        # 4. Antigravity 业务评委（biz）完成待办 -> 栅栏原子封口 -> 盲区质询官单次唤醒并签发 SIGN_OFF！
        biz_tok = tokens_by_slot["biz"]
        assert _http_json(
            f"{osdk_base}/osdk/work_items",
            method="POST",
            body={"op": "start", "item_id": f"WI-{cid}-biz"},
            token=biz_tok,
        )[0] == 200
        assert _http_json(
            f"{osdk_base}/osdk/work_items",
            method="POST",
            body={
                "op": "complete",
                "item_id": f"WI-{cid}-biz",
                "resolution": "业务闭环核验通过",
                "result_payload": {
                    "verdict": "PASS",
                    "p0_count": 0,
                    "p1_count": 0,
                    "evidence_summary": "账实守恒与核心闭环全通过",
                },
            },
            token=biz_tok,
        )[0] == 200

        assert len(auditor_wakeups) == 1
        aud = rt.osdk(Actor(actor_id="auditor:meta", role="BlindSpotAuditor"))
        assert aud.objects(WorkItemGroup).get(f"GRP-{cid}").status == "SATISFIED"
        assert aud.objects(AcceptanceCampaign).get(cid).status == "SIGNED_OFF"
        assert len(aud.objects(DefectTicket).where(campaign_id=cid).all()) == 1
    finally:
        osdk_srv.shutdown()
        osdk_srv.server_close()
        bridge_srv.shutdown()
        bridge_srv.server_close()
        rt.close()


def test_seven_seat_antigravity_evaluators_meta_auditor_and_m2_fixer_roundtrip(tmp_path: Path) -> None:
    """验证七席全员（5 视角评委 + 元审计员 + M2 修复工程师）全自动 A2A 唤醒与双轮闭环。"""
    spawned: list[dict[str, Any]] = []

    def _fake_create_conv(*, title: str, prompt_text: str, tags: list[str], model: str = "flash") -> dict[str, Any]:
        cid = f"ag-7seat-{len(spawned) + 1}"
        spawned.append({"id": cid, "title": title, "prompt": prompt_text, "tags": tags, "model": model})
        return {"conversation": {"id": cid}}

    vault = LocalLeaseVault(tmp_path / "vault7" / "leases.json")
    bridge_srv, _ = create_antigravity_a2a_bridge_server(
        host="127.0.0.1",
        port=0,
        vault=vault,
        create_conversation_fn=_fake_create_conv,
    )
    bridge_url = f"http://127.0.0.1:{bridge_srv.server_address[1]}/a2a"
    threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()

    rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'qa7.sqlite3'}",
        adapter_state_dir=tmp_path / "state7",
    )
    osdk_srv, _ = create_http_gateway_server(rt, host="127.0.0.1", port=0)
    osdk_base = f"http://127.0.0.1:{osdk_srv.server_address[1]}"
    threading.Thread(target=osdk_srv.serve_forever, daemon=True).start()

    try:
        seat_specs = [
            ("biz", "PerspectiveEvaluator", "Antigravity 业务评委", {"perspective": "biz"}, "flash"),
            ("ux", "PerspectiveEvaluator", "Antigravity 体验评委", {"perspective": "ux"}, "flash"),
            ("authz", "PerspectiveEvaluator", "Antigravity 权限合规评委", {"perspective": "authz"}, "flash"),
            ("chaos", "PerspectiveEvaluator", "Antigravity 并发混沌评委", {"perspective": "chaos"}, "flash"),
            ("arch", "PerspectiveEvaluator", "Antigravity 架构契约评委", {"perspective": "arch"}, "flash"),
            ("meta", "BlindSpotAuditor", "Antigravity 元审计员", {}, "pro"),
            ("m2fix", "PlatformFixEngineer", "Antigravity M2 修复工程师", {}, "pro"),
        ]
        tokens: dict[str, str] = {}
        for key, role_name, disp, rls, mdl in seat_specs:
            b = rt.world_bindings.bind(
                slot_kind="role",
                slot_name=role_name,
                bound_world_uri=f"world://agent/antigravity-{key}",
                bound_display_name=disp,
                bound_kind="agent",
                rls_tags=rls,
            )
            iss = rt.role_leases.issue(
                b.binding_id,
                ttl_seconds=3600,
                a2a_endpoint=bridge_url,
                allow_loopback_a2a=True,
            )
            tokens[key] = iss.access_token
            vault.register(
                binding_id=b.binding_id,
                lease_id=iss.lease_id,
                access_token=iss.access_token,
                osdk_base_url=osdk_base,
                role_name=role_name,
                display_name=disp,
                rls_tags=rls,
                model=mdl,
            )

        # 1. 发起五路全开验收 -> 自动唤醒 5 位独立 Antigravity 评委（flash）
        coord = rt.osdk(Actor(actor_id="coord:qa_lead", role="ReleaseCoordinator"))
        rel_id = coord.actions.invoke(
            "register_release_target",
            project_name="全链路七席自举演示",
            commit_sha="ae87727",
            entry_url="http://127.0.0.1:18770/",
        ).return_value
        cmp1 = coord.actions.invoke("launch_acceptance_round", target_id=rel_id).return_value
        assert len(spawned) == 5
        assert all(s["model"] == "flash" for s in spawned)

        # 2. ux 登记一条 P1 阻断缺陷，五路全部回传 -> 汇合栅栏封口 -> 第 6 席「元审计员」自动唤醒（pro）！
        st_d, d_res = _http_json(
            f"{osdk_base}/osdk/invoke_action",
            method="POST",
            body={
                "action": "log_defect_ticket",
                "params": {
                    "campaign_id": cmp1,
                    "perspective": "ux",
                    "severity": "P1",
                    "title": "实例化页签筛选后退化为内部ID",
                    "repro_evidence": "过滤后显示 workspace:erp_s4_unified",
                },
            },
            token=tokens["ux"],
        )
        assert st_d == 200 and d_res["ok"] is True
        def_id = d_res["return_value"]

        for slot in ("biz", "ux", "authz", "chaos", "arch"):
            assert _http_json(
                f"{osdk_base}/osdk/work_items",
                method="POST",
                body={"op": "start", "item_id": f"WI-{cmp1}-{slot}"},
                token=tokens[slot],
            )[0] == 200
            assert _http_json(
                f"{osdk_base}/osdk/work_items",
                method="POST",
                body={
                    "op": "complete",
                    "item_id": f"WI-{cmp1}-{slot}",
                    "resolution": f"{slot} 完成",
                    "result_payload": {
                        "verdict": "FAIL" if slot == "ux" else "PASS",
                        "p0_count": 0,
                        "p1_count": 1 if slot == "ux" else 0,
                        "evidence_summary": f"{slot} 实测记录",
                    },
                },
                token=tokens[slot],
            )[0] == 200

        # 汇合栅栏自动 A2A 唤醒了第 6 席：Antigravity 元审计员！
        assert len(spawned) == 6
        assert "元审计员终审" in spawned[5]["title"]
        assert spawned[5]["model"] == "pro"
        assert "AcceptanceCampaign.veto_backfill" in spawned[5]["prompt"]
        assert "RemediationWorkItem" in spawned[5]["prompt"]
        assert "approve_remediation_architecture" in spawned[5]["prompt"]

        # 3. 元审计员持短期租约查询缺陷并否决退回补洞
        st_q, q_res = _http_json(
            f"{osdk_base}/osdk/query_objects",
            method="POST",
            body={"entity": "DefectTicket", "where": {"campaign_id": cmp1}},
            token=tokens["meta"],
        )
        assert st_q == 200 and len(q_res.get("rows") or []) == 1

        st_v, v_res = _http_json(
            f"{osdk_base}/osdk/invoke_action",
            method="POST",
            body={
                "action": "AcceptanceCampaign.veto_backfill",
                "params": {"campaign_id": cmp1, "summary": "存在未关闭 P1 缺陷 DEF-001，退回 M2 修复"},
            },
            token=tokens["meta"],
        )
        assert st_v == 200 and v_res["ok"] is True

        # 4. 总控官派发底座修复工单 -> 第 7 席「Antigravity M2 修复工程师」自动唤醒（pro）！
        fix_id = coord.actions.invoke("dispatch_remediation_order", campaign_id=cmp1).return_value
        assert fix_id.startswith("FIX-")
        assert len(spawned) == 7
        assert "M2 修复工单" in spawned[6]["title"]
        assert spawned[6]["model"] == "pro"
        assert "oo-m2/SKILL.md" in spawned[6]["prompt"]
        assert "docs/architecture.md" in spawned[6]["prompt"]
        assert "MOD-RELAY" in spawned[6]["prompt"]
        assert "INV-L0-PRIVACY-SANITATION" in spawned[6]["prompt"]
        assert "modified_existing_assertions" in spawned[6]["prompt"]
        assert def_id in spawned[6]["prompt"]

        # 5. M2 修复工程师先通过零磁盘 OSDK 双态记忆接口核阅架构宪法与反面判例，且物理禁止越权发布规范
        st_mhb, mhb = _http_json(f"{osdk_base}/osdk/handbook", token=tokens["m2fix"])
        assert st_mhb == 200 and len(mhb["institutional_memory"]["mandatory_docs"]) >= 2
        assert len(mhb["institutional_memory"]["caution_cases"]) >= 1
        st_doc, doc_body = _http_json(
            f"{osdk_base}/osdk/memory/read_doc",
            method="POST",
            body={"doc_id_or_slug": "arch-constitution"},
            token=tokens["m2fix"],
        )
        assert st_doc == 200 and "七条架构宪法" in doc_body["doc"]["content_md"] and "Gate 1" in doc_body["doc"]["content_md"]
        st_forbid_pub, _ = _http_json(
            f"{osdk_base}/osdk/invoke_action",
            method="POST",
            body={"action": "KnowledgeDoc.create_draft", "params": {"slug": "rogue", "title": "越权规范", "content_md": "x"}},
            token=tokens["m2fix"],
        )
        assert st_forbid_pub in (401, 403)

        # 认领工单并回传含架构声明的结构化修复回执
        assert _http_json(
            f"{osdk_base}/osdk/work_items",
            method="POST",
            body={"op": "start", "item_id": fix_id},
            token=tokens["m2fix"],
        )[0] == 200
        assert _http_json(
            f"{osdk_base}/osdk/work_items",
            method="POST",
            body={
                "op": "complete",
                "item_id": fix_id,
                "resolution": "已完成 M2 通用修复与双端重打包",
                "result_payload": {
                    "commit_sha": "fix9999",
                    "files_changed": "society_panel.js,openontology/runtime/relay.py",
                    "test_summary": "52/52 AGY + 7/7 DSH + Gate 1-6 PASS",
                    "repack_verified": True,
                    "touched_modules": "MOD-RELAY,MOD-UI",
                    "architecture_docs_reviewed": True,
                    "modified_existing_assertions": True,
                    "assertion_change_rationale": "新增非敏感字段 interface_name 与 flow_kind 至白名单",
                },
            },
            token=tokens["m2fix"],
        )[0] == 200

        # 6. 第 2 轮五路全绿后，元审计员未核准架构复核前 SIGN_OFF 被硬拦；核准后立即放行！
        coord.actions.invoke("DefectTicket.mark_verified", defect_id=def_id, note="已修复")
        cmp2 = coord.actions.invoke("launch_acceptance_round", target_id=rel_id, perspectives_csv="biz,ux").return_value
        for slot in ("biz", "ux"):
            assert _http_json(
                f"{osdk_base}/osdk/work_items",
                method="POST",
                body={"op": "start", "item_id": f"WI-{cmp2}-{slot}"},
                token=tokens[slot],
            )[0] == 200
            assert _http_json(
                f"{osdk_base}/osdk/work_items",
                method="POST",
                body={
                    "op": "complete",
                    "item_id": f"WI-{cmp2}-{slot}",
                    "resolution": f"{slot} 复测通过",
                    "result_payload": {"verdict": "PASS", "p0_count": 0, "p1_count": 0, "evidence_summary": "复测全绿"},
                },
                token=tokens[slot],
            )[0] == 200

        st_blocked, blocked_body = _http_json(
            f"{osdk_base}/osdk/invoke_action",
            method="POST",
            body={"action": "AcceptanceCampaign.sign_off", "params": {"campaign_id": cmp2, "summary": "试图直接放行"}},
            token=tokens["meta"],
        )
        assert st_blocked >= 400 and "PENDING_ARCH_REVIEW" in json.dumps(blocked_body, ensure_ascii=False)

        st_appr, appr_body = _http_json(
            f"{osdk_base}/osdk/invoke_action",
            method="POST",
            body={
                "action": "approve_remediation_architecture",
                "params": {"item_id": fix_id, "note": "经复核 relay.py 白名单扩展无隐私载荷泄露"},
            },
            token=tokens["meta"],
        )
        assert st_appr == 200 and appr_body.get("ok") is True

        st_ok, ok_body = _http_json(
            f"{osdk_base}/osdk/invoke_action",
            method="POST",
            body={"action": "AcceptanceCampaign.sign_off", "params": {"campaign_id": cmp2, "summary": "架构复核与双轮验证全绿放行"}},
            token=tokens["meta"],
        )
        assert st_ok == 200 and ok_body.get("ok") is True

        # 全程 7 个唤醒提示词零明文令牌泄露
        for sp in spawned:
            for tok in tokens.values():
                assert tok not in sp["prompt"]
                assert "oo_rl_" not in sp["prompt"]
    finally:
        osdk_srv.shutdown()
        osdk_srv.server_close()
        bridge_srv.shutdown()
        bridge_srv.server_close()
        rt.close()
