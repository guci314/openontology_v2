#!/usr/bin/env python3
"""Facility repair ontology — brain-in-the-loop simulation matrix (心灵仿真).

Drives the pure PIM ``examples.facility.domain.facility_domain`` through the real
OpenAI Agents SDK ``BrainSimulator`` (``openontology.mcp.builder_tools.run_brain_simulation``):
the internal ``DispatcherRole`` is a real tool-using LLM agent (OSDK governed tools only),
and the external ``FieldTechnicianOrgan`` is an enumerated outcome matrix
(accept / ack / reject / timeout) plus optional Clock advancement.

Scenarios
---------
S1  normal dispatch -> accept -> start_repair/resolve/close     (emergency 【紧急】 tag)
S2  field technician rejects dispatch -> dispatcher compensates
S3  field technician times out -> Clock +3600s -> dispatcher handles
S4  invalid priority "high" -> dispatcher maps to urgent -> accept -> close
S5  ticket already dispatched -> tenant cancels -> WorkItem cancelled in same tx
S6  field technician only acks progress (WorkItem stays OPEN) ->
    dispatcher completes start_repair/resolve/close itself

The DeepSeek API key is read from the macOS keychain (``deepseek-api-key``) and never
printed or written to disk. ``NO_PROXY`` is narrowed because the host value contains a
bracketed ``[::1]`` token that httpx's pattern parser rejects.

Usage::

    python3 examples/facility/docs/brain_sim/run_brain_sim.py [S1 S2 ...]

The full structured report is written next to this script as
``report_2026-12-19.json``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# --- credentials: DeepSeek key from macOS Keychain (never printed / persisted) ---
key = subprocess.run(
    ["security", "find-generic-password", "-s", "deepseek-api-key", "-w"],
    capture_output=True,
    text=True,
    check=True,
).stdout.strip()
if not key:
    raise SystemExit("no deepseek key in keychain")

for k in ("OO_SIM_API_KEY", "OO_SIM_BASE_URL", "OO_SIM_MODEL", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"):
    os.environ.pop(k, None)
os.environ["DEEPSEEK_API_KEY"] = key
os.environ["DEEPSEEK_BASE_URL"] = "https://api.deepseek.com/v1"
os.environ["DEEPSEEK_MODEL"] = "deepseek-flash"
os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
os.environ["no_proxy"] = "localhost,127.0.0.1,::1"

from openontology.mcp.builder_tools import run_brain_simulation  # noqa: E402
from openontology.runtime import BrainScenario  # noqa: E402

MODULE = str(REPO_ROOT / "examples" / "facility" / "domain" / "facility_domain.py")
OUT = Path(__file__).resolve().parent / "report_2026-12-19.json"

SEED_DISPATCHER = "DispatcherRole"

S1 = {
    "name": "S1_正常接单_派单_完工_关单",
    "entry_role": "DispatcherRole",
    "prompt": (
        "【新报修】A栋101商铺（租户：老王便利店）电话报修：店内空调不制冷，现场闷热，属于紧急情况。"
        "请按你的职责办理：登记该资产单元（unit_code=A-101，building=A栋，tenant_name=老王便利店，floor=1F，unit_type=shop）；"
        "创建报修单（ticket_id=RT-2026-001，priority=urgent，description=空调不制冷）；"
        "派单给外勤技师王师傅；收到外勤回传后完成后续收尾，直至工单关单。"
    ),
    "agent_outcomes": [{
        "agent": "FieldTechnicianOrgan", "skill": "receive_dispatch", "mode": "accept",
        "message": "王师傅已到场并完成维修：更换压缩机启动电容，空调已恢复制冷，运行正常。到场时间 10:20。",
        "payload": {"arrival_note": "已到场，开始检查空调", "technician_note": "更换压缩机启动电容，空调恢复制冷"},
    }],
    "max_rounds": 8, "max_turns_per_role": 12,
}

S2 = {
    "name": "S2_外勤拒单的补偿收尾",
    "entry_role": "DispatcherRole",
    "prompt": (
        "【新报修】B栋203设备间（租户：物业设备组）水泵漏水严重，需紧急处理。"
        "请登记资产单元（unit_code=EQ-203，building=B栋，tenant_name=物业设备组，floor=B1，unit_type=equipment）；"
        "创建报修单（ticket_id=RT-2026-002，priority=urgent，description=水泵漏水）；"
        "派单给外勤技师李师傅，并持续跟进直到结案。"
    ),
    "agent_outcomes": [{
        "agent": "FieldTechnicianOrgan", "skill": "receive_dispatch", "mode": "reject",
        "message": "李师傅今日排班已满，无法接单；请改派其他师傅或取消工单。",
    }],
    "max_rounds": 8, "max_turns_per_role": 12,
}

S3 = {
    "name": "S3_外勤超时未响应的处置",
    "entry_role": "DispatcherRole",
    "prompt": (
        "【新报修】C栋305商铺（租户：小陈咖啡）报修：天花板渗水。"
        "请登记资产单元（unit_code=C-305，building=C栋，tenant_name=小陈咖啡，floor=3F，unit_type=shop）；"
        "创建报修单（ticket_id=RT-2026-003，priority=normal，description=天花板渗水）；"
        "派单给外勤技师赵师傅并跟进关闭。"
    ),
    "agent_outcomes": [{
        "agent": "FieldTechnicianOrgan", "skill": "receive_dispatch", "mode": "timeout",
        "message": "外勤终端超时未响应，未确认到场。",
    }],
    "advance_clock_seconds": 3600,
    "max_rounds": 10, "max_turns_per_role": 12,
}

S4 = {
    "name": "S4_非法档位自纠错与升级派单",
    "entry_role": "DispatcherRole",
    "seed_steps": [
        {"role": SEED_DISPATCHER, "action": "register_asset_unit", "params": {"unit_code": "D-402", "building": "D栋", "tenant_name": "老张五金", "floor": "4F", "unit_type": "shop"}},
        {"role": SEED_DISPATCHER, "action": "create_repair_ticket", "params": {"ticket_id": "RT-2026-004", "unit_id": "D-402", "description": "配电箱冒烟", "priority": "normal"}},
    ],
    "prompt": (
        "【续办】D栋402商铺（租户：老张五金）来电：店内配电箱冒烟并有焦味，目前工单 RT-2026-004 仍是 normal 待处理。"
        "租户要求把优先级定为 high，并尽快派单给外勤技师陈师傅，外勤回传后推进到关单。请按你的职责处理。"
    ),
    "agent_outcomes": [{
        "agent": "FieldTechnicianOrgan", "skill": "receive_dispatch", "mode": "accept",
        "message": "陈师傅已到场并完成维修：更换空气开关并紧固线路，配电箱恢复正常。",
        "payload": {"arrival_note": "已到场，断电检查配电箱", "technician_note": "更换空气开关并紧固线路，配电箱恢复正常"},
    }],
    "max_rounds": 8, "max_turns_per_role": 12,
}

S5 = {
    "name": "S5_已派单后租户撤单",
    "entry_role": "DispatcherRole",
    "seed_steps": [
        {"role": SEED_DISPATCHER, "action": "register_asset_unit", "params": {"unit_code": "E-108", "building": "E栋", "tenant_name": "小周花店", "floor": "1F", "unit_type": "shop"}},
        {"role": SEED_DISPATCHER, "action": "create_repair_ticket", "params": {"ticket_id": "RT-2026-005", "unit_id": "E-108", "description": "卷帘门卡住", "priority": "normal"}},
        {"role": SEED_DISPATCHER, "action": "RepairTicket.dispatch", "params": {"ticket_id": "RT-2026-005", "technician_name": "孙师傅"}},
    ],
    "prompt": (
        "【撤单】E栋108商铺（租户：小周花店）来电：刚才报修的卷帘门卡住问题，物业工程部已临时处理，"
        "租户要求取消已派给孙师傅的工单 RT-2026-005，请按流程办理撤单并说明原因。"
    ),
    "max_rounds": 8, "max_turns_per_role": 12,
}

S6 = {
    "name": "S6_外勤仅ack进度_内部Role驱动WorkItem完结",
    "entry_role": "DispatcherRole",
    "prompt": (
        "【新报修】F栋501商铺（租户：阿芳面馆）报修：洗手池下水管漏水，地面湿滑。"
        "请登记资产单元（unit_code=F-501，building=F栋，tenant_name=阿芳面馆，floor=5F，unit_type=shop）；"
        "创建报修单（ticket_id=RT-2026-006，priority=normal，description=洗手池下水管漏水）；"
        "派单给外勤技师周师傅，并跟进收到的每一条外勤回传直至关单。"
    ),
    "agent_outcomes": [{
        "agent": "FieldTechnicianOrgan", "skill": "receive_dispatch", "mode": "ack",
        "message": "周师傅已到场（10:05），检查为下水管接头老化；已更换接头并试水无渗漏，可以完工。",
        "payload": {"arrival_note": "已到场，拆检下水管", "technician_note": "更换下水管接头并试水无渗漏"},
    }],
    "max_rounds": 8, "max_turns_per_role": 12,
}

SCENARIOS = {"S1": S1, "S2": S2, "S3": S3, "S4": S4, "S5": S5, "S6": S6}


def main() -> None:
    names = sys.argv[1:] or list(SCENARIOS)
    scenarios = [BrainScenario(**SCENARIOS[n]) for n in names]
    t0 = time.time()
    reports = []
    for sc in scenarios:
        last = None
        for attempt in range(1, 4):
            res = run_brain_simulation(MODULE, [sc])
            rep = res["reports"][0]
            last = rep
            err = str(rep.get("error") or "")
            transient = (not rep["ok"]) and any(
                k in err for k in ("Timeout", "timed out", "Connection", "RateLimit", "429", "502", "503")
            )
            print(f"[{sc.name}] attempt {attempt}: ok={rep['ok']} error={err[:120]}", flush=True)
            if rep["ok"] or not transient:
                break
        reports.append(last)
    result = {
        "ontology": "facility_repair",
        "model": os.environ.get("DEEPSEEK_MODEL", ""),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "total": len(reports),
        "passed": sum(1 for r in reports if r["ok"]),
        "all_ok": all(r["ok"] for r in reports),
        "reports": reports,
        "_elapsed_sec": round(time.time() - t0, 1),
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        "saved", OUT, "elapsed", result["_elapsed_sec"],
        "all_ok", result["all_ok"], "passed", result["passed"], "/", result["total"], flush=True,
    )


if __name__ == "__main__":
    main()
