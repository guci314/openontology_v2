"""OpenOntology v4 `oo-distill` Hardened Workflow Engine (RFC-0005 + Black-Box UAT + Meta-Auditor).

Run via Antigravity `run_workflow(ScriptPath=..., Args={...})`.

Architectural invariants enforced in code (never left to LLM willpower):
1. Physical epistemic isolation: Black-Box Business Customer receives ONLY the live local URL,
   plain-Chinese business goals, and screenshot output directory — zero source paths, zero Python
   identifiers, zero diffs. Blind-Spot Meta-Auditor runs in read-only `research` agent mode and
   receives ONLY persisted-DB X-Ray telemetry + customer report + screenshot paths.
2. Hard deterministic gates: Stage A must pass strict PIM + M0 operational readiness gates;
   Stage B must pass `verify_wiring` + `verify_differential_falsification(require_probe=True)`
   with `CORROBORATED`; Stage C only accepts `SIGN_OFF` when Meta-Auditor says `SIGN_OFF`,
   Customer says `PASS` with 0 P0/P1, AND persisted-DB X-Ray confirms `CORROBORATED` with
   0 outbox failures and 0 dual-world homomorphism mismatches.
3. Platform blast-radius fuse: Fixer agents inside Stage C are restricted strictly to
   `<output_dir>/{domain,runtime,tests}/`. If a root cause lies in shared framework code
   (`openontology/` or `plugins/`), the workflow halts cleanly with `PLATFORM_DEFECT_ESCALATION`.
4. Parallel multi-industry fan-out: each industry allocates an isolated TCP port and temp DB dir.
"""

from __future__ import annotations

import asyncio
import collections
import hashlib
import json
import os
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

# =====================================================================
# 0. Structured JSON Schemas for Workflow Agents
# =====================================================================
FDE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "runtime_file": {"type": "string"},
        "domain_polished": {"type": "boolean"},
        "external_adapters": {"type": "array", "items": {"type": "string"}},
        "registered_actors": {"type": "array", "items": {"type": "string"}},
        "escalated_platform_defect": {"type": "boolean"},
        "platform_defect_detail": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": [
        "ok",
        "runtime_file",
        "escalated_platform_defect",
        "platform_defect_detail",
        "summary",
    ],
}

CUSTOMER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
        "willing_to_launch_summary": {"type": "string"},
        "p0_defects": {"type": "array", "items": {"type": "string"}},
        "p1_defects": {"type": "array", "items": {"type": "string"}},
        "p2_defects": {"type": "array", "items": {"type": "string"}},
        "goal_results": {"type": "array", "items": {"type": "string"}},
        "screenshot_paths": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "verdict",
        "willing_to_launch_summary",
        "p0_defects",
        "p1_defects",
        "p2_defects",
        "goal_results",
        "screenshot_paths",
    ],
}

AUDITOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["SIGN_OFF", "VETO_BACKFILL"]},
        "coverage_audit": {"type": "string"},
        "sensory_audit": {"type": "string"},
        "evidence_audit": {"type": "string"},
        "backfill_clues": {"type": "array", "items": {"type": "string"}},
        "ratchet_suggestions": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "verdict",
        "coverage_audit",
        "sensory_audit",
        "evidence_audit",
        "backfill_clues",
        "ratchet_suggestions",
    ],
}

FIXER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fixed": {"type": "boolean"},
        "escalated_platform_defect": {"type": "boolean"},
        "platform_defect_detail": {"type": "string"},
        "files_modified": {"type": "array", "items": {"type": "string"}},
        "regressions_added": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": [
        "fixed",
        "escalated_platform_defect",
        "platform_defect_detail",
        "files_modified",
        "regressions_added",
        "summary",
    ],
}


# =====================================================================
# 1. Pure-Python Deterministic Helpers (Async Subprocess + Isolation)
# =====================================================================
def _resolve_repo_root(cfg: dict[str, Any]) -> Path:
    explicit = str(cfg.get("repo_root") or "").strip()
    if explicit:
        return Path(explicit).resolve()
    if WORKSPACES:
        cand = Path(WORKSPACES[0]).resolve()
        if (cand / "openontology").is_dir():
            return cand
    return Path("/Users/guci/work/openontology_v2").resolve()


def _resolve_python_bin(cfg: dict[str, Any]) -> str:
    explicit = str(cfg.get("python_bin") or "").strip()
    if explicit and Path(explicit).exists():
        return explicit
    preferred = Path("/Users/guci/miniforge3/bin/python3.13")
    if preferred.exists():
        return str(preferred)
    return sys.executable


def _alloc_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _subproc_env(repo_root: Path) -> dict[str, str]:
    env = dict(os.environ)
    old_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{old_pp}" if old_pp else str(repo_root)
    return env


async def _run_py(
    python_bin: str,
    repo_root: Path,
    argv: list[str],
    *,
    timeout: float = 900.0,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        python_bin,
        *argv,
        cwd=str(repo_root),
        env=_subproc_env(repo_root),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", f"Subprocess timed out after {timeout}s: {argv}"
    return int(proc.returncode or 0), out_b.decode("utf-8", errors="replace"), err_b.decode("utf-8", errors="replace")


async def _run_deterministic_gate_check(
    python_bin: str,
    repo_root: Path,
    domain_file: Path,
    runtime_file: Path,
    tests_dir: Path,
) -> dict[str, Any]:
    """Run check_pim_gates + verify_wiring + verify_differential_falsification(require_probe=True) + pytest."""
    py_code = f"""
import json, sys
from pathlib import Path
from openontology.distill.compiler import evaluate_pim_gates
from openontology.mcp.fde_tools import verify_wiring, verify_differential_falsification

dom_p = Path({str(domain_file)!r})
rt_p = Path({str(runtime_file)!r})
pim = evaluate_pim_gates(dom_p, strict_warnings=True, run_falsifier=True)
wiring = verify_wiring(str(rt_p), require_all_roles=True, require_all_services=True, require_all_agents=True)
df = verify_differential_falsification(
    str(rt_p),
    require_probe=True,
    run_bfs_exploration=True,
    run_adversarial=True,
    max_bfs_waves=2,
    max_bfs_steps=30,
)
print(json.dumps({{
    "pim_passed": pim.passed,
    "pim_violations": pim.pim_violations,
    "eav_violations": pim.eav_violations,
    "wiring_ok": bool(wiring.get("ok")),
    "wiring_checks": wiring.get("checks", []),
    "df_verdict": df.get("verdict"),
    "df_passed": bool(df.get("passed")),
    "df_counterexamples": df.get("counterexamples", []),
    "df_outbox_failures": (df.get("coverage") or {{}}).get("outbox_failure_count", 0),
    "df_homomorphism_mismatches": (df.get("coverage") or {{}}).get("homomorphism_mismatch_count", 0),
    "df_action_coverage_ratio": (df.get("coverage") or {{}}).get("action_coverage_ratio", 0),
    "df_covered_actions": (df.get("coverage") or {{}}).get("covered_action_count", 0),
    "df_declared_actions": (df.get("coverage") or {{}}).get("declared_action_count", 0),
    "df_adversarial_escapes": df.get("adversarial_escapes", 0),
}}, ensure_ascii=False))
"""
    rc, out, err = await _run_py(python_bin, repo_root, ["-c", py_code], timeout=180.0)
    if rc != 0:
        return {"ok": False, "error": f"Gate script failed (rc={rc}): {err or out}"}
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    try:
        rep = json.loads(lines[-1])
    except Exception as exc:
        return {"ok": False, "error": f"Failed to parse gate JSON: {exc}; stdout={out[-400:]}"}

    pytest_rc, pytest_out, pytest_err = await _run_py(
        python_bin,
        repo_root,
        ["-m", "pytest", "-q", str(tests_dir), str(repo_root / "tests" / "test_architecture_boundaries.py")],
        timeout=180.0,
    )
    rep["pytest_ok"] = pytest_rc == 0
    rep["pytest_tail"] = (pytest_out + "\n" + pytest_err).strip()[-1200:]
    rep["ok"] = bool(
        rep.get("pim_passed")
        and rep.get("wiring_ok")
        and rep.get("df_passed")
        and rep.get("df_verdict") == "CORROBORATED"
        and rep.get("df_adversarial_escapes", 0) == 0
        and rep.get("df_outbox_failures", 0) == 0
        and rep.get("df_homomorphism_mismatches", 0) == 0
        and rep["pytest_ok"]
    )
    return rep


async def _run_persisted_xray(
    python_bin: str,
    repo_root: Path,
    runtime_file: Path,
    db_path: Path,
) -> dict[str, Any]:
    """Run read-only persisted-DB ledger X-ray + dual-world homomorphism audit."""
    py_code = f"""
import json
from openontology.mcp.fde_tools import verify_differential_falsification

rep = verify_differential_falsification(
    {str(runtime_file)!r},
    db_path={str(db_path)!r},
    require_probe=True,
    run_bfs_exploration=False,
    run_adversarial=False,
)
print(json.dumps(rep, ensure_ascii=False))
"""
    rc, out, err = await _run_py(python_bin, repo_root, ["-c", py_code], timeout=120.0)
    if rc != 0:
        return {
            "verdict": "FALSIFIED",
            "passed": False,
            "error": f"X-Ray failed (rc={rc}): {(err or out)[-800:]}",
            "coverage": {"outbox_failure_count": 1, "homomorphism_mismatch_count": 1},
        }
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return json.loads(lines[-1])


async def _drain_stream(stream: asyncio.StreamReader, buf: collections.deque[str]) -> None:
    try:
        while True:
            raw = await stream.readline()
            if not raw:
                break
            buf.append(raw.decode("utf-8", errors="replace").rstrip())
    except asyncio.CancelledError:
        pass
    except Exception:
        pass


async def _start_workbench(
    python_bin: str,
    repo_root: Path,
    runtime_file: Path,
    port: int,
    db_path: Path,
) -> tuple[asyncio.subprocess.Process, asyncio.Task[None], collections.deque[str], str]:
    proc = await asyncio.create_subprocess_exec(
        python_bin,
        "-m",
        "openontology.mcp.workbench_harness",
        "--runtime",
        str(runtime_file),
        "--port",
        str(port),
        "--db",
        str(db_path),
        cwd=str(repo_root),
        env=_subproc_env(repo_root),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    ready_line = ""
    log_buf: collections.deque[str] = collections.deque(maxlen=200)
    assert proc.stdout is not None
    try:
        while True:
            raw = await asyncio.wait_for(proc.stdout.readline(), timeout=30.0)
            if not raw:
                raise RuntimeError(
                    f"workbench_harness exited prematurely (rc={proc.returncode}): "
                    + "\n".join(log_buf)
                )
            line = raw.decode("utf-8", errors="replace").strip()
            log_buf.append(line)
            if "OO_M0_WORKBENCH_READY" in line:
                ready_line = line
                break
            ready_line = line
    except Exception:
        proc.kill()
        await proc.wait()
        raise
    # Continuously drain stdout/stderr so the OS pipe buffer never fills and deadlocks HTTP handling.
    drain_task = asyncio.create_task(_drain_stream(proc.stdout, log_buf))
    return proc, drain_task, log_buf, ready_line


async def _stop_workbench(
    proc: asyncio.subprocess.Process | None,
    drain_task: asyncio.Task[None] | None = None,
) -> None:
    if proc is not None and proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
    if drain_task is not None and not drain_task.done():
        drain_task.cancel()
        try:
            await drain_task
        except asyncio.CancelledError:
            pass


def _latest_activity_mtime(paths: list[Path]) -> float:
    """Return latest mtime across files/dirs so watchdogs detect real progress vs proxy hang."""
    newest = 0.0
    for p in paths:
        try:
            if p.is_file():
                newest = max(newest, p.stat().st_mtime)
            elif p.is_dir():
                newest = max(newest, p.stat().st_mtime)
                for child in p.iterdir():
                    try:
                        newest = max(newest, child.stat().st_mtime)
                    except OSError:
                        pass
        except OSError:
            pass
    return newest


async def _run_agent_with_retry(
    *,
    slug: str,
    label: str,
    build_agent_coro: Callable[[int], Any],
    timeout_seconds: int,
    max_attempts: int = 3,
    backoff_seconds: int = 15,
    heartbeat_seconds: int = 90,
    idle_watch_paths: list[Path] | None = None,
    idle_timeout_seconds: int = 0,
    idle_grace_seconds: int = 180,
    progress_probe: Callable[[], str] | None = None,
) -> Any:
    """Run a workflow agent under hard timeout + optional activity idle-stall watchdog + backoff retry.

    Protects long-running distillation/browser agents against unstable proxies or dropped LLM streams.
    Each attempt uses a fresh `with_budget(..., max_seconds=timeout_seconds)` scope so hung calls are
    cancelled cleanly and retried automatically.
    """
    attempts = max(1, int(max_attempts))
    last_err: Exception | None = None

    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        last_activity_ts = time.monotonic()
        last_mtime = _latest_activity_mtime(idle_watch_paths or [])
        stall_reason: list[str] = []

        async def _heartbeat_and_watchdog() -> None:
            nonlocal last_activity_ts, last_mtime
            next_hb = started + max(15, int(heartbeat_seconds))
            poll_interval = 10.0
            while True:
                await asyncio.sleep(poll_interval)
                now = time.monotonic()
                if idle_watch_paths:
                    cur_mtime = _latest_activity_mtime(idle_watch_paths)
                    if cur_mtime > last_mtime:
                        last_mtime = cur_mtime
                        last_activity_ts = now
                    elapsed = now - started
                    idle_for = now - last_activity_ts
                    if (
                        idle_timeout_seconds > 0
                        and elapsed >= idle_grace_seconds
                        and idle_for >= idle_timeout_seconds
                    ):
                        stall_reason.append(
                            f"连续 {int(idle_for)}s 无数据库写入且无新截图（疑似代理卡死）"
                        )
                        return
                if now >= next_hb:
                    elapsed_m = (now - started) / 60.0
                    rem_m = max(0.0, (timeout_seconds - (now - started)) / 60.0)
                    extra = f" | {progress_probe()}" if progress_probe else ""
                    log(
                        f"[{slug}] [心跳] {label} 运行中（第 {attempt}/{attempts} 次尝试，"
                        f"已耗时 {elapsed_m:.1f}m / 上限 {timeout_seconds / 60.0:.0f}m，剩余 {rem_m:.1f}m{extra}）"
                    )
                    next_hb = now + max(15, int(heartbeat_seconds))

        def _run_attempt() -> Any:
            return build_agent_coro(attempt)

        agent_task = asyncio.create_task(
            with_budget(
                _run_attempt,
                max_seconds=max(30, int(timeout_seconds)),
            )
        )
        watch_task = asyncio.create_task(_heartbeat_and_watchdog())

        try:
            done, _pending = await asyncio.wait(
                {agent_task, watch_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if watch_task in done and agent_task not in done:
                reason = stall_reason[0] if stall_reason else "触发空闲卡死看门狗"
                log(f"[{slug}] ⚠️ {label} 第 {attempt}/{attempts} 次尝试{reason}，正在中止并准备重试...")
                agent_task.cancel()
                await asyncio.gather(agent_task, return_exceptions=True)
                last_err = TimeoutError(f"{label} idle stall: {reason}")
            else:
                watch_task.cancel()
                await asyncio.gather(watch_task, return_exceptions=True)
                return await agent_task
        except BudgetExceeded as exc:
            watch_task.cancel()
            await asyncio.gather(watch_task, return_exceptions=True)
            log(f"[{slug}] ⚠️ {label} 第 {attempt}/{attempts} 次尝试超时（>{timeout_seconds}s）：{exc}")
            last_err = exc
        except Exception as exc:
            watch_task.cancel()
            await asyncio.gather(watch_task, return_exceptions=True)
            log(f"[{slug}] ⚠️ {label} 第 {attempt}/{attempts} 次尝试异常（可能代理断流/模型错误）：{exc}")
            last_err = exc

        if attempt < attempts:
            wait_s = min(90, int(backoff_seconds) * attempt)
            log(f"[{slug}] 等待 {wait_s}s 后对「{label}」发起第 {attempt + 1}/{attempts} 次重试...")
            await asyncio.sleep(wait_s)

    raise RuntimeError(f"{label} 在重试 {attempts} 次后仍失败：{last_err}")


async def _run_stage_a_with_retry(
    *,
    slug: str,
    python_bin: str,
    repo_root: Path,
    distill_argv: list[str],
    domain_file: Path,
    artifacts_dir: Path,
    timeout_seconds: int = 1200,
    max_attempts: int = 3,
    backoff_seconds: int = 20,
    heartbeat_seconds: int = 90,
) -> tuple[int, str, str]:
    """Run offline Stage A distillation with heartbeat and automatic `--resume` retry on transient failures."""
    attempts = max(1, int(max_attempts))
    rc, out, err = 1, "", ""
    for attempt in range(1, attempts + 1):
        argv = list(distill_argv)
        if attempt > 1 and "--resume" not in argv:
            argv.append("--resume")
        started = time.monotonic()

        async def _hb() -> None:
            while True:
                await asyncio.sleep(max(15, int(heartbeat_seconds)))
                elapsed_m = (time.monotonic() - started) / 60.0
                n_files = len(list(artifacts_dir.glob("*"))) if artifacts_dir.is_dir() else 0
                log(
                    f"[{slug}] [心跳] Stage A 离线蒸馏运行中（第 {attempt}/{attempts} 次尝试，"
                    f"已耗时 {elapsed_m:.1f}m，已落盘中间产物={n_files} 个）"
                )

        hb_task = asyncio.create_task(_hb())
        try:
            rc, out, err = await _run_py(python_bin, repo_root, argv, timeout=float(timeout_seconds))
        finally:
            hb_task.cancel()
            await asyncio.gather(hb_task, return_exceptions=True)

        if rc == 0 and domain_file.is_file():
            return rc, out, err
        log(f"[{slug}] ⚠️ Stage A 第 {attempt}/{attempts} 次尝试失败 (rc={rc})：{(err or out)[-400:]}")
        if attempt < attempts:
            wait_s = min(90, int(backoff_seconds) * attempt)
            log(f"[{slug}] 等待 {wait_s}s 后启用 --resume 断点续跑 Stage A（第 {attempt + 1}/{attempts} 次）...")
            await asyncio.sleep(wait_s)
    return rc, out, err


def _save_workflow_state(state_file: Path, payload: dict[str, Any]) -> None:
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _default_business_goals(item: dict[str, Any]) -> list[str]:
    custom = item.get("business_goals")
    if isinstance(custom, list) and custom:
        return [str(g).strip() for g in custom if str(g).strip()]
    name = str(item.get("industry_name") or item.get("slug") or "该行业")
    return [
        f"从零空库起步，在「{name}」主负责岗位配置 1 套核心政策/基础档案，并故意试探 1 次突破法定红线，确认系统以通俗中文坚决拦截。",
        "走通 1 条完整的黄金主业务正路径（立项/建档 → 关键审批/资金/台账登记 → 推进至业务终态），全部仅通过界面可见按钮完成。",
        "亲自压测 1 条高敏逆向/异常分支（如前置未满足强行推进、超额/重复拦截或撤销退回），确认界面反馈直观、数据无脏态。",
        "若工作台包含外部终端收件箱或对外公开服务台，亲手在收件箱办结 1 正 1 负回执、核验同终端另一实名人员跨人隔离（0 待办），并在公开台核对对外可见性与敏感信息零泄露（含脱敏字段需展开「原始数据」留证）。",
        "切换至沙盘演练页签并打开深色主题，执行 1 次沙盘操作，核对深色可读性、沙盘醒目标识及切回正式库零污染。",
    ]


def _agent_model_kw(model_tier: str) -> dict[str, Any]:
    """Return optional `model` kwarg for `run_workflow`'s `agent(...)` primitive."""
    m = str(model_tier or "").strip()
    if m and m != "inherit":
        return {"model": m}
    return {}


def _resolve_uat_profile(cfg: dict[str, Any]) -> dict[str, Any]:
    """Resolve Stage C UAT profile ('release' default vs 'fast' smoke preset) with explicit overrides."""
    profile = str(cfg.get("uat_profile") or "release").strip().lower()
    if profile not in ("release", "fast"):
        raise ValueError(f"Unsupported uat_profile={profile!r}; expected 'release' or 'fast'.")
    presets: dict[str, dict[str, Any]] = {
        "release": {
            "customer_model": "inherit",
            "customer_timeout_seconds": 1800,
            "customer_idle_timeout_seconds": 420,
            "screenshot_target": "8～10",
        },
        "fast": {
            "customer_model": "flash",
            "customer_timeout_seconds": 1200,
            "customer_idle_timeout_seconds": 300,
            "screenshot_target": "5～6",
        },
    }
    base = presets[profile]
    customer_model = str(cfg.get("customer_model") or base["customer_model"]).strip()
    customer_timeout_seconds = max(
        300,
        int(cfg.get("customer_timeout_seconds") or base["customer_timeout_seconds"]),
    )
    if "customer_idle_timeout_seconds" in cfg and cfg.get("customer_idle_timeout_seconds") is not None:
        customer_idle_timeout_seconds = max(0, int(cfg["customer_idle_timeout_seconds"]))
    else:
        customer_idle_timeout_seconds = int(base["customer_idle_timeout_seconds"])
    return {
        "uat_profile": profile,
        "customer_model": customer_model,
        "customer_timeout_seconds": customer_timeout_seconds,
        "customer_idle_timeout_seconds": customer_idle_timeout_seconds,
        "screenshot_target": str(base["screenshot_target"]),
    }


def _resolve_stage_a_workers(cfg: dict[str, Any], industry_count: int) -> int:
    """Bound aggregate Stage A LLM concurrency across multi-industry fan-out to avoid 429 throttling."""
    explicit = cfg.get("stage_a_workers")
    if explicit is not None and str(explicit).strip() != "":
        return max(1, min(int(explicit), 8))
    total_budget = max(1, min(int(cfg.get("max_total_stage_a_workers") or 4), 16))
    return max(1, min(total_budget // max(1, int(industry_count)), 4))


def _resolve_browser_execution(cfg: dict[str, Any], industry_count: int) -> tuple[str, int]:
    """Resolve safe browser backend & concurrency so single-window ego-browser is never raced concurrently.

    Returns ``(browser_backend, max_browser_concurrency)`` where ``browser_backend`` is
    ``'ego-browser'`` (strictly serialized, concurrency=1) or ``'playwright'`` (per-industry
    isolated headless Chromium context, safe for concurrency > 1).
    """
    n_ind = max(1, int(industry_count))
    requested_backend = str(cfg.get("browser_backend") or "auto").strip().lower()
    if requested_backend not in ("auto", "ego-browser", "playwright"):
        raise ValueError(
            f"Unsupported browser_backend={requested_backend!r}; expected 'auto', 'ego-browser', or 'playwright'."
        )
    raw_conc = cfg.get("max_browser_concurrency")
    default_conc = 1 if n_ind <= 1 else min(n_ind, 4)
    requested_conc = max(1, min(int(raw_conc if raw_conc is not None else default_conc), 8))

    if requested_backend == "ego-browser":
        # Shared desktop Chromium instance MUST run strictly serialized!
        return "ego-browser", 1
    if requested_backend == "playwright":
        return "playwright", min(requested_conc, n_ind)
    # 'auto': single-industry / serialized uses ego-browser; parallel multi-industry uses isolated Playwright
    if n_ind > 1 and requested_conc > 1:
        return "playwright", min(requested_conc, n_ind)
    return "ego-browser", 1


def _snapshot_tree_hashes(output_dir: Path) -> dict[str, str]:
    """Deterministically SHA-256 hash all tracked source/test files under domain/, runtime/, tests/."""
    hashes: dict[str, str] = {}
    ignored_dirs = {"__pycache__", ".pytest_cache"}
    for sub in ("domain", "runtime", "tests"):
        root = output_dir / sub
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(output_dir)
            if any(part in ignored_dirs for part in rel.parts) or p.suffix in (".pyc", ".pyo"):
                continue
            hashes[rel.as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


def _diff_tree_hashes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Return sorted relative paths added, deleted, or modified between two tree hash snapshots."""
    all_keys = set(before.keys()) | set(after.keys())
    return sorted(k for k in all_keys if before.get(k) != after.get(k))


def _browser_instruction_block(browser_backend: str, url: str) -> str:
    if browser_backend == "playwright":
        return (
            f"3. 【并发物理隔离硬要求】本次为多行业并行浏览器验收，**严禁调用共享桌面 `ego-browser`**（避免抢焦点/串标签页）！\n"
            f"   必须通过独立无头 Playwright Chromium（独立 `browser.new_context(viewport={{'width': 1440, 'height': 900}})`）"
            f"打开 `{url}`，仅通过真实浏览器 DOM 点击、填表与整页截屏完成全部业务操作。"
        )
    return (
        f"3. 请先阅读 `/Users/guci/.gemini/config/skills/ego-browser/SKILL.md` 并使用真实浏览器"
        f"（优先 `ego-browser`，不可用则改用独立无头 Playwright Chromium）打开 `{url}`。"
    )


# =====================================================================
# 2. Single-Industry Staged Pipeline (Stage A -> Stage B -> Stage C)
# =====================================================================
async def run_single_industry(
    item: dict[str, Any],
    cfg: dict[str, Any],
    *,
    browser_sem: asyncio.Semaphore | None = None,
    industry_count: int = 1,
    browser_backend: str = "ego-browser",
) -> dict[str, Any]:
    repo_root = _resolve_repo_root(cfg)
    python_bin = _resolve_python_bin(cfg)
    slug = str(item["slug"]).strip()
    industry_name = str(item.get("industry_name") or slug).strip()
    jurisdiction = str(item.get("jurisdiction") or "中国法律法规与政企合规规范").strip()
    description = str(item.get("description") or industry_name).strip()

    output_root = Path(str(cfg.get("output_root") or (repo_root / "examples"))).resolve()
    output_dir = output_root / slug
    domain_file = output_dir / "domain" / f"{slug}_domain.py"
    runtime_file = output_dir / "runtime" / f"{slug}_runtime.py"
    tests_dir = output_dir / "tests"

    mode = str(cfg.get("mode") or "full_uat").strip().lower()
    distill_rounds = int(cfg.get("distill_rounds") or 2)
    exam_profile = str(cfg.get("exam_profile") or "quick").strip()
    max_uat_rounds = max(1, min(int(cfg.get("max_uat_rounds") or 3), 3))
    skip_stage_a = bool(cfg.get("skip_stage_a", False))
    resume_workflow = bool(cfg.get("resume", False))

    # Performance, UAT rigor profile ('release' default vs 'fast'), & concurrency knobs
    stage_a_workers = _resolve_stage_a_workers(cfg, industry_count)
    incremental_backfill = bool(cfg.get("incremental_backfill", True))
    uat_cfg = _resolve_uat_profile(cfg)
    uat_profile = uat_cfg["uat_profile"]
    customer_model = uat_cfg["customer_model"]
    screenshot_target = uat_cfg["screenshot_target"]
    auditor_model = str(cfg.get("auditor_model") or "inherit").strip()
    fde_model = str(cfg.get("fde_model") or "inherit").strip()
    fixer_model = str(cfg.get("fixer_model") or "inherit").strip()

    # Resilience knobs for unstable networks / proxies
    agent_retries = max(1, int(cfg.get("agent_retries") or 3))
    stage_a_retries = max(1, int(cfg.get("stage_a_retries") or 3))
    heartbeat_seconds = max(15, int(cfg.get("heartbeat_seconds") or 90))
    stage_a_timeout_seconds = max(120, int(cfg.get("stage_a_timeout_seconds") or 1200))
    fde_timeout_seconds = max(180, int(cfg.get("fde_timeout_seconds") or 1200))
    customer_timeout_seconds = uat_cfg["customer_timeout_seconds"]
    customer_idle_timeout_seconds = uat_cfg["customer_idle_timeout_seconds"]
    auditor_timeout_seconds = max(120, int(cfg.get("auditor_timeout_seconds") or 600))
    fixer_timeout_seconds = max(180, int(cfg.get("fixer_timeout_seconds") or 1200))
    retry_backoff_seconds = max(5, int(cfg.get("retry_backoff_seconds") or 15))

    state_file = output_dir / "distill_artifacts" / "workflow_state.json"
    cert_file = output_dir / "certificate.json"

    screenshot_root_raw = str(cfg.get("screenshot_root") or "").strip()
    screenshot_dir = (
        Path(screenshot_root_raw).resolve()
        if screenshot_root_raw
        else Path(tempfile.mkdtemp(prefix=f"oo_distill_shots_{slug}_"))
    )
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    # -----------------------------------------------------------------
    # Stage A: Offline Adversarial Distillation (Pure Python Engine + Auto-Resume Retry)
    # -----------------------------------------------------------------
    phase(f"Stage A · 离线对抗蒸馏 [{slug}]")
    if (skip_stage_a or (resume_workflow and cert_file.is_file())) and domain_file.is_file():
        log(f"[{slug}] 断点续跑/跳过 Stage A，复用已有纯 PIM：{domain_file}")
    else:
        log(
            f"[{slug}] 启动 openontology.distill（rounds={distill_rounds}, exam_profile={exam_profile}, "
            f"retries={stage_a_retries}）..."
        )
        distill_argv = [
            "-m",
            "openontology.distill",
            "--slug",
            slug,
            "--name",
            industry_name,
            "--jurisdiction",
            jurisdiction,
            "--description",
            description,
            "--out",
            str(output_dir),
            "--max-rounds",
            str(distill_rounds),
            "--exam-profile",
            exam_profile,
            "--workers",
            str(stage_a_workers),
        ]
        if cfg.get("resume_distill") or resume_workflow:
            distill_argv.append("--resume")
        for anchor in item.get("anchors") or cfg.get("anchors") or []:
            if str(anchor).strip():
                distill_argv.extend(["--anchor", str(anchor).strip()])
        rc, out, err = await _run_stage_a_with_retry(
            slug=slug,
            python_bin=python_bin,
            repo_root=repo_root,
            distill_argv=distill_argv,
            domain_file=domain_file,
            artifacts_dir=output_dir / "distill_artifacts",
            timeout_seconds=stage_a_timeout_seconds,
            max_attempts=stage_a_retries,
            backoff_seconds=retry_backoff_seconds,
            heartbeat_seconds=heartbeat_seconds,
        )
        if rc != 0 or not domain_file.is_file():
            log(f"[{slug}] Stage A 失败 (rc={rc}): {(err or out)[-800:]}")
            return {
                "slug": slug,
                "status": "STAGE_A_FAILED",
                "error": (err or out)[-1200:],
            }
        log(f"[{slug}] Stage A 蒸馏完成，产物：{domain_file}")
    _save_workflow_state(state_file, {"slug": slug, "stage": "STAGE_A_DONE", "domain_file": str(domain_file)})
    cert_summary = {}
    if cert_file.is_file():
        try:
            cert_summary = json.loads(cert_file.read_text(encoding="utf-8"))
        except Exception:
            cert_summary = {}

    if mode == "pim_only":
        return {
            "slug": slug,
            "industry_name": industry_name,
            "status": "PIM_ONLY_READY",
            "domain_file": str(domain_file),
            "certificate_passed": bool(cert_summary.get("overall_passed", False)),
            "certificate_file": str(cert_file) if cert_file.is_file() else "",
        }

    # -----------------------------------------------------------------
    # Stage B: AI-FDE Runtime Wiring + Popperian Probe + Hard Gate
    # -----------------------------------------------------------------
    phase(f"Stage B · AI-FDE 运行态装配与确定性验真 [{slug}]")
    gate_rep: dict[str, Any] = {"ok": False}
    if runtime_file.is_file() and tests_dir.is_dir():
        gate_rep = await _run_deterministic_gate_check(python_bin, repo_root, domain_file, runtime_file, tests_dir)

    if not gate_rep.get("ok"):
        fde_prompt = f"""你是 OpenOntology v4 领域打磨与 AI-FDE 工程师。请为刚蒸馏完成的行业本体「{industry_name}」（slug={slug}）完成 M0 可运行性体检与企业运行态装配。

【工作范围硬边界（不可逾越）】
- 只允许读取与修改 `{output_dir}` 下的文件（`domain/`、`runtime/`、`tests/`）；
- **严禁修改** `{repo_root / "openontology"}` 或 `{repo_root / "plugins"}` 任何平台底座文件！若发现平台底座级缺陷，立即停止并将 `escalated_platform_defect=true` 如实回报。

【必须交付的产物】
1. 审阅 `{domain_file}`（参考同仓标杆 `{repo_root / "examples/public_bidding/domain/public_bidding_domain.py"}`）：
   - 保持 100% 纯 PIM（零 DB/IO/runtime 导入、零同步技术字段）；
   - 确保 M0 卡片友好：所有实体引用参数使用 `Annotated[Ref[...], field(description="中文")]` 或 `Ref.where(...)`、所有 `WorkItem` 子类有 `__result_model__` 与完整 `from_role/to_target/reply_role/operation/summary/中文payload`、所有 Role 有 `@sop(trigger="中文操作指引")`、无 `datetime.now` 的 `default_factory`、动作 docstring 冒号前无未闭合括号；
   - 确保政策实体上声明的法定红线在下游决策动作中真实强校验，且二道防线合规岗与一线经办职责分离。
2. 编写 `{output_dir / "runtime/__init__.py"}` 与 `{runtime_file}`（参考 `{repo_root / "examples/public_bidding/runtime/public_bidding_runtime.py"}`）：
   - 导出兼容零参调用的 `build_runtime(brain_db_url="sqlite:///:memory:", *, db_url=None, adapter_state_dir=None, autonomous_roles=False)`；
   - 若 `domain/` 声明了外部 `ServiceInterface`，在独立 `adapters.sqlite3`（位于 `adapter_state_dir` 或 `db_url` 同目录）中实现持久化幂等外部账本，并导出 `build_reconciliation_probe(rt) -> CallableSnapshotProbe`（含 `snapshot_m0_fn`、`brain_aggregates_fn`、`physical_snapshot_fn`、`expected_tables`）；
   - 绑定全部内部 Role（默认 `rt.bind_human_role`）、全部 `AgentInterface`（`trust="organ"` 用 `AgentAdapter(handler=None)`，`trust="counterparty"` 用零信任 handler）及必要 Post-Commit 回执中继；
   - 在 `register_default_actors(rt)` 中为每个内部 Role 与每个 `trust="organ"` 终端预置真实中文姓名（含对应 RLS 标签，若需个人实名隔离则同终端注册至少 2 名人员）。
3. 编写完善回归测试 `{tests_dir / "test_domain_contracts.py"}` 与 `{tests_dir / "test_runtime_wiring.py"}`（覆盖全生命周期、法定红线负向用例、越权/隔离边界与持久化 `db_path` 双世界对账 `CORROBORATED`），并用 `{python_bin} -m pytest -v {tests_dir} {repo_root / "tests/test_architecture_boundaries.py"}` 跑至 100% 全绿。
"""
        fde_res = await _run_agent_with_retry(
            slug=slug,
            label="AI-FDE 装配",
            build_agent_coro=lambda att: agent(
                fde_prompt,
                schema=FDE_SCHEMA,
                role=f"AI-FDE 装配 · {slug}" + (f" (重试#{att})" if att > 1 else ""),
                type_name="self",
                **_agent_model_kw(fde_model),
            ),
            timeout_seconds=fde_timeout_seconds,
            max_attempts=agent_retries,
            backoff_seconds=retry_backoff_seconds,
            heartbeat_seconds=heartbeat_seconds,
        )
        log(f"[{slug}] FDE Agent 完成：{fde_res.get('summary', '')}")
        if fde_res.get("escalated_platform_defect"):
            return {
                "slug": slug,
                "status": "PLATFORM_DEFECT_ESCALATION",
                "stage": "Stage B",
                "platform_defect_detail": fde_res.get("platform_defect_detail", ""),
            }
        gate_rep = await _run_deterministic_gate_check(python_bin, repo_root, domain_file, runtime_file, tests_dir)
        if not gate_rep.get("ok"):
            # 1 focused deterministic heal turn (also protected by anti-stall timeout + retry)
            heal_prompt = (
                f"Stage B 硬门禁未通过，请仅在 `{output_dir}` 内修复以下全部问题并重跑 pytest 全绿：\n"
                f"{json.dumps(gate_rep, ensure_ascii=False, indent=2)}"
            )
            fde_heal = await _run_agent_with_retry(
                slug=slug,
                label="AI-FDE 门禁补修",
                build_agent_coro=lambda att: agent(
                    heal_prompt,
                    schema=FDE_SCHEMA,
                    role=f"AI-FDE 补修 · {slug}" + (f" (重试#{att})" if att > 1 else ""),
                    type_name="self",
                    **_agent_model_kw(fde_model),
                ),
                timeout_seconds=fde_timeout_seconds,
                max_attempts=agent_retries,
                backoff_seconds=retry_backoff_seconds,
                heartbeat_seconds=heartbeat_seconds,
            )
            if fde_heal.get("escalated_platform_defect"):
                return {
                    "slug": slug,
                    "status": "PLATFORM_DEFECT_ESCALATION",
                    "stage": "Stage B (heal)",
                    "platform_defect_detail": fde_heal.get("platform_defect_detail", ""),
                }
            gate_rep = await _run_deterministic_gate_check(python_bin, repo_root, domain_file, runtime_file, tests_dir)
            if not gate_rep.get("ok"):
                return {
                    "slug": slug,
                    "status": "STAGE_B_GATE_FAILED",
                    "gate_report": gate_rep,
                }

    log(f"[{slug}] Stage B 全部确定性门禁通过（PIM + Wiring + Dual-World Probe CORROBORATED + Pytest 全绿）！")
    _save_workflow_state(
        state_file,
        {"slug": slug, "stage": "STAGE_B_DONE", "domain_file": str(domain_file), "runtime_file": str(runtime_file)},
    )

    # -----------------------------------------------------------------
    # Stage C: Real-Browser Black-Box Customer + Persisted X-Ray + Read-Only Meta-Auditor
    # (Bounded by optional browser_sem; uses fast customer_model + Stage B/C responsibility split
    #  + incremental DB carryover on zero-code-change VETO_BACKFILL!)
    # -----------------------------------------------------------------
    phase(f"Stage C · 黑盒客户浏览器验收与 Meta-Auditor 签字闭环 [{slug}]")
    base_goals = _default_business_goals(item)
    raw_initial_clues = item.get("initial_backfill_clues") or cfg.get("initial_backfill_clues") or []
    backfill_clues: list[str] = [str(c).strip() for c in raw_initial_clues if str(c).strip()]
    if not backfill_clues and resume_workflow and state_file.is_file():
        try:
            prev_state = json.loads(state_file.read_text(encoding="utf-8"))
            backfill_clues = [str(c).strip() for c in (prev_state.get("backfill_clues") or []) if str(c).strip()]
        except Exception:
            backfill_clues = []
    round_history: list[dict[str, Any]] = []
    stage_b_digest = {
        "pim_passed": bool(gate_rep.get("pim_passed")),
        "wiring_ok": bool(gate_rep.get("wiring_ok")),
        "df_verdict": gate_rep.get("df_verdict"),
        "df_action_coverage_ratio": gate_rep.get("df_action_coverage_ratio"),
        "df_covered_actions": gate_rep.get("df_covered_actions"),
        "df_declared_actions": gate_rep.get("df_declared_actions"),
        "df_adversarial_escapes": gate_rep.get("df_adversarial_escapes", 0),
        "pytest_ok": bool(gate_rep.get("pytest_ok")),
    }

    carryover_dir: Path | None = None
    verified_prev_shots: list[str] = []

    try:
        for uat_round in range(1, max_uat_rounds + 1):
            is_incremental_round = bool(
                incremental_backfill and carryover_dir is not None and carryover_dir.is_dir() and backfill_clues
            )

            # --- C1 + C2: Workbench + Black-Box Customer + Persisted X-Ray ---
            customer_rep: dict[str, Any] | None = None
            xray: dict[str, Any] | None = None
            round_snapshot_dir: Path | None = None
            last_c1_err: Exception | None = None

            async def _run_browser_slot() -> tuple[dict[str, Any] | None, dict[str, Any] | None, Path | None, Exception | None]:
                nonlocal last_c1_err
                c_rep: dict[str, Any] | None = None
                xr: dict[str, Any] | None = None
                snap_dir: Path | None = None
                err_out: Exception | None = None

                for c1_attempt in range(1, agent_retries + 1):
                    port = _alloc_free_port()
                    tmp_uat_dir = Path(tempfile.mkdtemp(prefix=f"oo_distill_uat_{slug}_r{uat_round}_a{c1_attempt}_"))
                    if is_incremental_round and carryover_dir is not None:
                        # Seed fresh isolated temp dir from prior round's verified DB + adapter DB snapshot
                        for f in carryover_dir.iterdir():
                            if f.is_file():
                                shutil.copy2(f, tmp_uat_dir / f.name)
                    db_path = tmp_uat_dir / "brain.sqlite3"
                    wb_proc: asyncio.subprocess.Process | None = None
                    wb_drain: asyncio.Task[None] | None = None
                    keep_for_snapshot = False

                    try:
                        wb_proc, wb_drain, _wb_logs, _ready_line = await _start_workbench(
                            python_bin, repo_root, runtime_file, port, db_path
                        )
                        url = f"http://127.0.0.1:{port}/"
                        mode_tag = "增量补测模式（已加载上轮实单库）" if is_incremental_round else "洁净空库模式"
                        browser_rule = _browser_instruction_block(browser_backend, url)
                        log(
                            f"[{slug}] Round {uat_round} 工作台就绪（{mode_tag}，profile={uat_profile}，model={customer_model}，"
                            f"browser={browser_backend}，第 {c1_attempt}/{agent_retries} 次尝试）：{url}"
                        )

                        if is_incremental_round:
                            clues_md = "\n".join(f"{i + 1}. {c}" for i, c in enumerate(backfill_clues))
                            customer_prompt = f"""你是「{industry_name}」一线业务负责人与经办专员（所属法域：{jurisdiction}），正在执行第 {uat_round} 轮**增量补测**。

【重要提速说明】
- 工作台 `{url}` **已完整保留上一轮验收通过的基础档案、政策与主链业务数据**，无需从零重建！
- 请集中火力，直接针对下方 1～3 条补充核验场景在浏览器中快速实操验证并补拍 1～3 张高清截图（目标 2～4 分钟内收工）。

【不可逾越的纪律】
1. 严禁查看、搜索或读取任何代码文件、设计文档、测试脚本或数据库文件。
2. 严禁通过命令行调用后端接口或改库；必须 100% 通过真实浏览器操作 `{url}` 页面上可见的按钮与表单。
{browser_rule}
4. 将本轮补测截图保存到 `{screenshot_dir}`（命名如 `uat_{slug}_r{uat_round}_bf_01.png` ...），并用 `read_file` 亲自目视核查每张新截图。

【本轮必须亲手完成的增量补测线索】
{clues_md}

【返回要求】
- `verdict`：仅在完全没有 P0 阻断与 P1 明显反常识/业务事故风险时给 `PASS`，否则给 `FAIL`。
- 所有缺陷描述使用自然中文业务语言，写明所在页签、截图文件名和按常识为何不对劲。
"""
                        else:
                            goals_md = "\n".join(f"{i + 1}. {g}" for i, g in enumerate(base_goals))
                            clues_block = ""
                            if backfill_clues:
                                clues_md = "\n".join(f"- {c}" for c in backfill_clues)
                                clues_block = f"\n【本轮重点补充核验场景（务必全部亲手实操并留图）】\n{clues_md}\n"

                            if uat_profile == "fast":
                                pace_guidance = (
                                    "【快筛分工与效率指引（uat_profile=fast，请控制在 5～8 分钟、15～30 步精干操作内完成）】\n"
                                    "- 后台细粒度边界/异常组合已由自动化测试覆盖；本轮作为快筛验收，重点验证界面可用性、中文化清晰度、黄金主链畅通性、至少 1 条核心红线拒单反馈、收件箱/公开台脱敏与深色沙盘视觉品质。\n"
                                    f"- 专注高质量完成下方 5 项业务目标并保存 {screenshot_target} 张全窗口高清留证截图即可。"
                                )
                            else:
                                pace_guidance = (
                                    "【正式签收级深度黑盒验收指引（uat_profile=release）】\n"
                                    "- 后台自动化单测已覆盖接口契约，但**无法替代人类在真实浏览器中的跨岗位串联、跨页签切换、时间/口径一致性与业务常识审查**。\n"
                                    "- 请像挑剔的真实业务负责人一样充分实操：完整跑通黄金主链、故意多角度试探法定红线与逆向/退回/重复/越权分支、交叉核对详情页时间戳/口径与对外公开查验结果、逐一核验外部终端收件箱多角色隔离与敏感字段脱敏（含展开「原始数据」面板）以及深色沙盘零污染。\n"
                                    f"- 请在关键业务节点保存 {screenshot_target} 张全窗口高清留证截图并逐张亲自目视审查，绝不放过反常识细节。"
                                )

                            customer_prompt = f"""你是「{industry_name}」一线业务负责人与经办专员（所属法域：{jurisdiction}），第一周试用刚上线的业务工作台，负责站在真实业务客户视角执行黑盒实操验收。

{pace_guidance}

【不可逾越的纪律】
1. 严禁查看、搜索或读取任何代码文件、设计文档、测试脚本或数据库文件；你只是一名懂本行业务的普通客户。
2. 严禁通过命令行调用后端接口或改库；必须 100% 通过真实浏览器操作 `{url}` 页面上肉眼可见的页签、按钮、下拉框与表单完成业务。
{browser_rule}
4. 在关键业务节点保存 {screenshot_target} 张全窗口高清截图到 `{screenshot_dir}`（命名如 `uat_{slug}_r{uat_round}_01.png` ...），并务必用 `read_file` 亲自逐张目视核查排版、时间准确性、中文化、无英文黑话、敏感信息脱敏（若含脱敏数据请点击展开「原始数据」面板留证）与深色主题可读性。
5. 若存在外部终端收件箱（如评审/审批/监管）或对外公开服务台，务必分别留存实景截屏（含跨人隔离 0 待办截屏与公开服务台截屏）。

【从零空库开始必须亲手跑通的业务目标】
{goals_md}
{clues_block}
【返回要求】
- `verdict`：仅在完全没有 P0 阻断与 P1 明显反常识/业务事故风险时给 `PASS`，否则必须给 `FAIL`。
- 所有缺陷描述使用自然中文业务语言，写明所在页签、截图文件名和按常识为何不对劲。
"""

                        def _shot_probe(sd: Path = screenshot_dir, dbp: Path = db_path) -> str:
                            shots_n = len(list(sd.glob("*.png")))
                            db_kb = (dbp.stat().st_size // 1024) if dbp.is_file() else 0
                            return f"目录截图={shots_n} 张, DB={db_kb}KB"

                        c_rep = await _run_agent_with_retry(
                            slug=slug,
                            label=f"黑盒客户 R{uat_round}" + (" (增量补测)" if is_incremental_round else ""),
                            build_agent_coro=lambda _inner_att, p=customer_prompt, att=c1_attempt: agent(
                                p,
                                schema=CUSTOMER_SCHEMA,
                                role=f"黑盒客户 R{uat_round} · {slug}" + (f" (重试#{att})" if att > 1 else ""),
                                type_name="self",
                                **_agent_model_kw(customer_model),
                            ),
                            timeout_seconds=customer_timeout_seconds,
                            max_attempts=1,  # Outer loop restarts clean workbench per retry!
                            backoff_seconds=retry_backoff_seconds,
                            heartbeat_seconds=heartbeat_seconds,
                            idle_watch_paths=[tmp_uat_dir, screenshot_dir],
                            idle_timeout_seconds=customer_idle_timeout_seconds,
                            idle_grace_seconds=180,
                            progress_probe=_shot_probe,
                        )
                        log(
                            f"[{slug}] Round {uat_round} 黑盒客户裁决：{c_rep['verdict']} "
                            f"(P0={len(c_rep['p0_defects'])}, P1={len(c_rep['p1_defects'])}, P2={len(c_rep['p2_defects'])})"
                        )

                        # Stop workbench FIRST so SQLite WAL flushes & closes cleanly before X-Ray and DB snapshot copy!
                        await _stop_workbench(wb_proc, wb_drain)
                        wb_proc = None
                        wb_drain = None

                        xr = await _run_persisted_xray(python_bin, repo_root, runtime_file, db_path)
                        cov_i = xr.get("coverage") or {}
                        log(
                            f"[{slug}] Round {uat_round} X-Ray：{xr.get('verdict')} "
                            f"(动作覆盖={cov_i.get('covered_action_count', 0)}/{cov_i.get('declared_action_count', 0)}, "
                            f"死信={cov_i.get('outbox_failure_count', 0)}, 对账差额={cov_i.get('homomorphism_mismatch_count', 0)})"
                        )
                        if incremental_backfill and c_rep["verdict"] == "PASS" and xr.get("verdict") == "CORROBORATED":
                            snap_dir = Path(tempfile.mkdtemp(prefix=f"oo_distill_carry_{slug}_r{uat_round}_"))
                            for f in tmp_uat_dir.iterdir():
                                if f.is_file():
                                    shutil.copy2(f, snap_dir / f.name)
                            keep_for_snapshot = True
                        break
                    except Exception as exc:
                        err_out = exc
                        last_c1_err = exc
                        log(
                            f"[{slug}] ⚠️ Round {uat_round} 黑盒客户第 {c1_attempt}/{agent_retries} 次尝试中断（已销毁脏沙箱，准备重启重试）：{exc}"
                        )
                        if c1_attempt < agent_retries:
                            await asyncio.sleep(min(60, retry_backoff_seconds * c1_attempt))
                    finally:
                        if wb_proc is not None or wb_drain is not None:
                            await _stop_workbench(wb_proc, wb_drain)
                        shutil.rmtree(tmp_uat_dir, ignore_errors=True)
                        if not keep_for_snapshot and snap_dir is not None:
                            shutil.rmtree(snap_dir, ignore_errors=True)
                            snap_dir = None

                return c_rep, xr, snap_dir, err_out

            if browser_sem is not None:
                async with browser_sem:
                    customer_rep, xray, round_snapshot_dir, last_c1_err = await _run_browser_slot()
            else:
                customer_rep, xray, round_snapshot_dir, last_c1_err = await _run_browser_slot()

            if customer_rep is None or xray is None:
                if round_snapshot_dir is not None:
                    shutil.rmtree(round_snapshot_dir, ignore_errors=True)
                return {
                    "slug": slug,
                    "industry_name": industry_name,
                    "status": "STAGE_C_CUSTOMER_RETRY_EXHAUSTED",
                    "round": uat_round,
                    "error": str(last_c1_err),
                    "round_history": round_history,
                }
            cov = xray.get("coverage") or {}

            # --- C3. Independent Read-Only Blind-Spot Meta-Auditor ---
            round_shots = [str(p) for p in (customer_rep.get("screenshot_paths") or []) if str(p).strip()]
            if is_incremental_round and verified_prev_shots:
                shots = list(dict.fromkeys([*verified_prev_shots, *round_shots]))
            else:
                shots = round_shots
            shots_md = "\n".join(f"{i + 1}. `{p}`" for i, p in enumerate(shots)) or "（客户未提供任何截图路径 — 视为感官证据缺失！）"
            xray_digest = {
                "verdict": xray.get("verdict"),
                "passed": xray.get("passed"),
                "incremental_backfill_round": is_incremental_round,
                "action_coverage_ratio": cov.get("action_coverage_ratio"),
                "covered_action_count": cov.get("covered_action_count"),
                "declared_action_count": cov.get("declared_action_count"),
                "transition_coverage_ratio": cov.get("transition_coverage_ratio"),
                "outbox_failure_count": cov.get("outbox_failure_count"),
                "homomorphism_mismatch_count": cov.get("homomorphism_mismatch_count"),
                "work_item_branches": cov.get("work_item_branches"),
                "dead_end_states": cov.get("dead_end_states"),
                "business_gap_hints": (cov.get("business_gap_hints") or [])[:12],
            }
            _save_workflow_state(
                state_file,
                {
                    "slug": slug,
                    "stage": f"STAGE_C_R{uat_round}_CUSTOMER_AND_XRAY_DONE",
                    "customer_report": customer_rep,
                    "xray_digest": xray_digest,
                    "screenshots": shots,
                    "round_history": round_history,
                },
            )
            auditor_prompt = f"""你是独立只读的「盲区质询官（Blind-Spot Meta-Auditor）」，负责对「{industry_name}」第 {uat_round}/{max_uat_rounds} 轮真实浏览器黑盒验收执行客观终审。

【不可逾越的纪律】
1. 严格只读：严禁查看或搜索任何业务源码文件，你只能审阅下方 Stage B 机器验真摘要、Stage C 持久化账本 X 光底片、黑盒客户报告与全部实景截图。
2. 必须亲自使用 `read_file` 逐张目视核验全部截图，严禁只看文字放水。
3. **动静分工审理原则（防止无意义刷点击返工）**：
   - 全量细粒度动作/状态/越权分支覆盖已由下方「Stage B 确定性 OSDK 单测 + 差分证伪 + BFS」完成机器证明；
   - **严禁**仅仅因为浏览器实操未逐一点击全部 30~50 个细枝末节动作而 `VETO_BACKFILL`！
   - 只要满足：① 黄金业务主链端到端通畅落账；② 法定红线与至少 1 条逆向/异常分支亲手实测有效拦截；③ 若存在外部收件箱/公开台，跨人隔离与脱敏零泄露均有实景图印证；④ 深色沙盘实景可读且正式库零污染；⑤ 持久化账本 X 光 `CORROBORATED`（外发 0 死信、双世界对账 0 差额）；⑥ 全部截图零 P0/P1 感官硬伤（无严重排版错乱、无关键英文黑话泄露、无敏感明文泄露）——请果断签发 **`SIGN_OFF`**！
   - 反之，若发现任何真实 P0/P1 业务/安全/感官硬伤或上述 6 项核心实景证据缺失，必须坚决给 `VETO_BACKFILL`，并输出 1～3 条纯中文业务补测线索（严禁含源码标识符）。

【〇、Stage B 确定性 OSDK 与全量自动化测试门禁证明】
```json
{json.dumps(stage_b_digest, ensure_ascii=False, indent=2)}
```

【一、Stage C 真实浏览器持久化账本 X 光与双世界外部对账摘要】
```json
{json.dumps(xray_digest, ensure_ascii=False, indent=2)}
```

【二、黑盒客户验收报告】
```json
{json.dumps(customer_rep, ensure_ascii=False, indent=2)}
```

【三、全部实景全窗口截图路径（必须逐张 read_file 查看）】
{shots_md}
"""
            auditor_rep = await _run_agent_with_retry(
                slug=slug,
                label=f"盲区质询官 R{uat_round}",
                build_agent_coro=lambda att, p=auditor_prompt: agent(
                    p,
                    schema=AUDITOR_SCHEMA,
                    role=f"盲区质询官 R{uat_round} · {slug}" + (f" (重试#{att})" if att > 1 else ""),
                    type_name="research",
                    **_agent_model_kw(auditor_model),
                ),
                timeout_seconds=auditor_timeout_seconds,
                max_attempts=agent_retries,
                backoff_seconds=retry_backoff_seconds,
                heartbeat_seconds=heartbeat_seconds,
            )
            log(f"[{slug}] Round {uat_round} Meta-Auditor 裁决：{auditor_rep['verdict']}")

            round_rec = {
                "round": uat_round,
                "incremental_backfill": is_incremental_round,
                "customer_verdict": customer_rep["verdict"],
                "p0_count": len(customer_rep["p0_defects"]),
                "p1_count": len(customer_rep["p1_defects"]),
                "p2_count": len(customer_rep["p2_defects"]),
                "xray_verdict": xray.get("verdict"),
                "action_coverage": cov.get("action_coverage_ratio"),
                "outbox_failures": cov.get("outbox_failure_count"),
                "homomorphism_mismatches": cov.get("homomorphism_mismatch_count"),
                "auditor_verdict": auditor_rep["verdict"],
                "screenshots": shots,
            }
            round_history.append(round_rec)
            _save_workflow_state(
                state_file,
                {
                    "slug": slug,
                    "stage": f"STAGE_C_R{uat_round}_AUDITED",
                    "round_history": round_history,
                    "last_auditor_verdict": auditor_rep["verdict"],
                    "backfill_clues": list(auditor_rep.get("backfill_clues") or []),
                },
            )

            # Hard coded exit gate — zero self-approval possible!
            all_green = (
                auditor_rep["verdict"] == "SIGN_OFF"
                and customer_rep["verdict"] == "PASS"
                and len(customer_rep["p0_defects"]) == 0
                and len(customer_rep["p1_defects"]) == 0
                and xray.get("verdict") == "CORROBORATED"
                and int(cov.get("outbox_failure_count") or 0) == 0
                and int(cov.get("homomorphism_mismatch_count") or 0) == 0
            )
            if all_green:
                if round_snapshot_dir is not None:
                    shutil.rmtree(round_snapshot_dir, ignore_errors=True)
                return {
                    "slug": slug,
                    "industry_name": industry_name,
                    "status": "SIGN_OFF",
                    "rounds_used": uat_round,
                    "domain_file": str(domain_file),
                    "runtime_file": str(runtime_file),
                    "final_xray": xray_digest,
                    "final_customer_summary": customer_rep["willing_to_launch_summary"],
                    "remaining_p2": customer_rep["p2_defects"],
                    "ratchet_suggestions": auditor_rep["ratchet_suggestions"],
                    "screenshots": shots,
                    "round_history": round_history,
                }

            if uat_round >= max_uat_rounds:
                if round_snapshot_dir is not None:
                    shutil.rmtree(round_snapshot_dir, ignore_errors=True)
                return {
                    "slug": slug,
                    "industry_name": industry_name,
                    "status": "MAX_ROUNDS_EXCEEDED",
                    "rounds_used": uat_round,
                    "domain_file": str(domain_file),
                    "runtime_file": str(runtime_file),
                    "last_customer_report": customer_rep,
                    "last_auditor_report": auditor_rep,
                    "last_xray": xray_digest,
                    "round_history": round_history,
                }

            # --- C4. Scoped Repair & Double Meta-Ratchet Agent (Platform Fuse Active) ---
            fixer_prompt = f"""你是 OpenOntology v4 缺陷修复与棘轮回归工程师，负责修复「{industry_name}」（slug={slug}）第 {uat_round} 轮真实浏览器黑盒验收与 Meta-Auditor 暴露的全部 P0/P1 问题与盲区。

【不可逾越的防爆炸护栏】
- 只允许修改 `{output_dir}` 下的 `domain/`、`runtime/` 与 `tests/` 文件；
- **绝对禁止修改 `{repo_root / "openontology"}` 或 `{repo_root / "plugins"}` 任何平台底座文件**！如果你定位到根因位于平台底座（内核/MCP/前端卡片框架），请不要改动底座文件，直接返回 `escalated_platform_defect=true` 并详述根因位置与复现步骤。
- 每修复 1 个真实缺陷，必须在 `{tests_dir}` 下补充至少 1 条永久确定性回归单测（Double Meta-Ratchet），并执行 `{python_bin} -m pytest -v {tests_dir} {repo_root / "tests/test_architecture_boundaries.py"}` 验证 100% 全绿。
- 若本轮客户零 P0/P1 且核查确认业务模型/运行态并无代码缺陷、Meta-Auditor 否决仅源于浏览器验收覆盖面补测（未点到某分支或漏截图），请勿做无意义代码改动，直接返回 `fixed=true, files_modified=[]`——工作流将自动保留本轮业务数据库开启 2~3 分钟增量补测，无需重头点表单！

【第 {uat_round} 轮黑盒客户报告】
```json
{json.dumps(customer_rep, ensure_ascii=False, indent=2)}
```

【第 {uat_round} 轮 Meta-Auditor 审查与否决意见】
```json
{json.dumps(auditor_rep, ensure_ascii=False, indent=2)}
```

【第 {uat_round} 轮 X 光对账摘要】
```json
{json.dumps(xray_digest, ensure_ascii=False, indent=2)}
```
"""
            before_tree_hashes = _snapshot_tree_hashes(output_dir)
            fixer_rep = await _run_agent_with_retry(
                slug=slug,
                label=f"根因修复与棘轮 R{uat_round}",
                build_agent_coro=lambda att, p=fixer_prompt: agent(
                    p,
                    schema=FIXER_SCHEMA,
                    role=f"根因修复与棘轮 R{uat_round} · {slug}" + (f" (重试#{att})" if att > 1 else ""),
                    type_name="self",
                    **_agent_model_kw(fixer_model),
                ),
                timeout_seconds=fixer_timeout_seconds,
                max_attempts=agent_retries,
                backoff_seconds=retry_backoff_seconds,
                heartbeat_seconds=heartbeat_seconds,
            )
            after_tree_hashes = _snapshot_tree_hashes(output_dir)
            actual_changed_files = _diff_tree_hashes(before_tree_hashes, after_tree_hashes)
            log(f"[{slug}] Round {uat_round} 修复完成：{fixer_rep.get('summary', '')}")
            if fixer_rep.get("escalated_platform_defect"):
                if round_snapshot_dir is not None:
                    shutil.rmtree(round_snapshot_dir, ignore_errors=True)
                return {
                    "slug": slug,
                    "industry_name": industry_name,
                    "status": "PLATFORM_DEFECT_ESCALATION",
                    "round": uat_round,
                    "platform_defect_detail": fixer_rep.get("platform_defect_detail", ""),
                    "round_history": round_history,
                }

            reported_modified = [str(f).strip() for f in (fixer_rep.get("files_modified") or []) if str(f).strip()]
            if actual_changed_files and not reported_modified:
                log(
                    f"[{slug}] ⚠️ Round {uat_round} 检测到真实文件变更 {actual_changed_files}"
                    "（Fixer 未在 files_modified 申报），强制禁用增量快照并重跑确定性门禁！"
                )
            modified_files = sorted(set(reported_modified) | set(actual_changed_files))
            pure_backfill_no_code_change = (
                incremental_backfill
                and not actual_changed_files
                and not modified_files
                and customer_rep["verdict"] == "PASS"
                and len(customer_rep["p0_defects"]) == 0
                and len(customer_rep["p1_defects"]) == 0
                and xray.get("verdict") == "CORROBORATED"
                and round_snapshot_dir is not None
            )

            if pure_backfill_no_code_change:
                # Zero code modifications: retain verified DB + screenshots for rapid incremental backfill next round!
                if carryover_dir is not None:
                    shutil.rmtree(carryover_dir, ignore_errors=True)
                carryover_dir = round_snapshot_dir
                verified_prev_shots = list(shots)
                log(f"[{slug}] Round {uat_round} 零代码改动，已启用增量补测快照（下轮跳过重建直接补测盲区）！")
            else:
                # Any code fix or P0/P1 failure ALWAYS resets to 100% clean empty DB!
                if round_snapshot_dir is not None:
                    shutil.rmtree(round_snapshot_dir, ignore_errors=True)
                if carryover_dir is not None:
                    shutil.rmtree(carryover_dir, ignore_errors=True)
                    carryover_dir = None
                verified_prev_shots = []

                post_fix_gate = await _run_deterministic_gate_check(python_bin, repo_root, domain_file, runtime_file, tests_dir)
                if not post_fix_gate.get("ok"):
                    fixer_heal_prompt = (
                        f"修复后确定性门禁未通过，请仅在 `{output_dir}` 内修通以下门禁项并重跑 pytest 全绿：\n"
                        f"{json.dumps(post_fix_gate, ensure_ascii=False, indent=2)}"
                    )
                    fixer_heal = await _run_agent_with_retry(
                        slug=slug,
                        label=f"修复门禁补修 R{uat_round}",
                        build_agent_coro=lambda att, p=fixer_heal_prompt: agent(
                            p,
                            schema=FIXER_SCHEMA,
                            role=f"修复补修 R{uat_round} · {slug}" + (f" (重试#{att})" if att > 1 else ""),
                            type_name="self",
                            **_agent_model_kw(fixer_model),
                        ),
                        timeout_seconds=fixer_timeout_seconds,
                        max_attempts=agent_retries,
                        backoff_seconds=retry_backoff_seconds,
                        heartbeat_seconds=heartbeat_seconds,
                    )
                    if fixer_heal.get("escalated_platform_defect"):
                        return {
                            "slug": slug,
                            "industry_name": industry_name,
                            "status": "PLATFORM_DEFECT_ESCALATION",
                            "round": uat_round,
                            "platform_defect_detail": fixer_heal.get("platform_defect_detail", ""),
                            "round_history": round_history,
                        }
                    post_fix_gate = await _run_deterministic_gate_check(
                        python_bin, repo_root, domain_file, runtime_file, tests_dir
                    )
                    if not post_fix_gate.get("ok"):
                        return {
                            "slug": slug,
                            "industry_name": industry_name,
                            "status": "POST_FIX_GATE_FAILED",
                            "round": uat_round,
                            "gate_report": post_fix_gate,
                            "round_history": round_history,
                        }
            backfill_clues = list(auditor_rep.get("backfill_clues") or [])

        return {"slug": slug, "status": "UNEXPECTED_EXIT", "round_history": round_history}
    finally:
        if carryover_dir is not None:
            shutil.rmtree(carryover_dir, ignore_errors=True)


# =====================================================================
# 3. Entry Point (Single Industry or Parallel Multi-Industry Fan-Out)
# =====================================================================
async def main() -> dict[str, Any]:
    cfg = dict(args or {})
    raw_items = cfg.get("industries")
    if isinstance(raw_items, list) and raw_items:
        items = [dict(it) for it in raw_items]
    elif cfg.get("slug"):
        items = [
            {
                "slug": cfg["slug"],
                "industry_name": cfg.get("industry_name") or cfg["slug"],
                "jurisdiction": cfg.get("jurisdiction") or "中国法律法规与政企合规规范",
                "description": cfg.get("description") or cfg.get("industry_name") or cfg["slug"],
                "business_goals": cfg.get("business_goals") or [],
            }
        ]
    else:
        raise ValueError("Args must provide either 'slug' (single industry) or non-empty 'industries' list.")

    browser_backend, max_browser_conc = _resolve_browser_execution(cfg, len(items))
    effective_stage_a_workers = _resolve_stage_a_workers(cfg, len(items))
    uat_cfg = _resolve_uat_profile(cfg)
    browser_sem = asyncio.Semaphore(max_browser_conc)
    log(
        f"oo-distill workflow 启动：共 {len(items)} 个行业，mode={cfg.get('mode', 'full_uat')}，"
        f"uat_profile={uat_cfg['uat_profile']}，stage_a_workers={effective_stage_a_workers}，"
        f"customer_model={uat_cfg['customer_model']}，browser={browser_backend} (concurrency={max_browser_conc})，"
        f"incremental_backfill={cfg.get('incremental_backfill', True)}"
    )
    if len(items) == 1:
        results = [
            await run_single_industry(
                items[0],
                cfg,
                browser_sem=browser_sem,
                industry_count=1,
                browser_backend=browser_backend,
            )
        ]
    else:
        results = await parallel(
            items,
            lambda it: run_single_industry(
                it,
                cfg,
                browser_sem=browser_sem,
                industry_count=len(items),
                browser_backend=browser_backend,
            ),
        )

    summary = {
        "total_industries": len(results),
        "signed_off": sum(1 for r in results if r.get("status") == "SIGN_OFF"),
        "results": results,
        "tokens": tokens_used(),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


await main()
