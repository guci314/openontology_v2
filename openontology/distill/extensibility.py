"""Gate 5: Three-Style Virtual Enterprise Extensibility Stress Test (RFC-0005 Section 4).

Verifies that a distilled industry archetype is a TRUE reusable base ontology — NOT a
hardcoded single-company special case — by synthesizing 3 contrasting enterprise styles,
generating child ``Ontology(..., extends=(base_onto,))`` modules WITHOUT modifying a
single byte of the base archetype (enforced by SHA-256), and checking both ``check_pim_gates``
and live in-memory ``OntologyRuntime`` instantiation & smoke actions.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from openontology.dsl import Actor, Ontology
from openontology.mcp.builder_tools import check_pim_gates
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.loader import _detect_package_chain, load_fresh_runtime_module

from .compiler import find_ontology_in_module
from .llm import DistillLLMRouter, extract_python_code
from .models import EnterpriseStyleProfile, ExtensibilityCheckResult, IndustrySpec, StratificationPlan


class _ProfileBatch(BaseModel):
    profiles: list[EnterpriseStyleProfile] = Field(default_factory=list)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ExtensibilityStressTester:
    """Synthesizes 3 contrasting enterprises extending base archetype without editing base source."""

    def __init__(self, router: DistillLLMRouter, *, max_workers: int = 3) -> None:
        self.router = router
        self.max_workers = max(1, int(max_workers))

    def synthesize_profiles(
        self,
        spec: IndustrySpec,
        plan: StratificationPlan,
        onto_desc: dict[str, Any],
    ) -> list[EnterpriseStyleProfile]:
        system = (
            "你是企业架构变异设计师。请为给定的行业母体设计 3 家经营风格截然不同的虚拟机构画像，"
            "专门用来检验该母体是否只需通过 `Ontology(..., extends=(base,))` + 差异化 Policy 参数种子即可无痛适配：\n"
            "1. 极简/小微敏捷型（更低门槛或 0 级直批策略，外加轻量伴生扩展实体）；\n"
            "2. 强内控/大型国企或集团型（更高阈值/多级会签策略，外加严格合规伴生扩展实体与新增红线，严禁同名覆盖母体红线）；\n"
            "3. 混合创新/专项试点型（中间弹性策略参数 + 附加只读统计服务）。\n"
            "输出严格 JSON。"
        )
        user = (
            f"行业：{spec.industry_name}（{plan.collapsed_context}）\n"
            f"母体实体清单：{sorted(k for k in (onto_desc.get('entities') or {}) if k != 'WorkItem')}\n"
            f"母体岗位清单：{sorted((onto_desc.get('roles') or {}).keys())}\n"
            f"请输出恰好 3 条 EnterpriseStyleProfile，符合 Schema：\n"
            f"{json.dumps(_ProfileBatch.model_json_schema(), ensure_ascii=False)}"
        )
        # Author enterprise profiles from blind_judge slot (independent from generator!)
        batch = self.router.complete_model(
            "blind_judge",
            _ProfileBatch,
            system=system,
            user=user,
            temperature=0.35,
        )
        return batch.profiles[:3]

    def run(
        self,
        *,
        base_domain_file: Path,
        spec: IndustrySpec,
        plan: StratificationPlan,
        max_workers: int | None = None,
    ) -> tuple[list[EnterpriseStyleProfile], list[ExtensibilityCheckResult]]:
        before_hash = _sha256_file(base_domain_file)
        base_mod = load_fresh_runtime_module(str(base_domain_file))
        base_onto: Ontology = find_ontology_in_module(base_mod)
        base_var_name = next(
            (k for k, v in vars(base_mod).items() if v is base_onto),
            spec.slug,
        )
        base_desc = base_onto.describe()
        profiles = self.synthesize_profiles(spec, plan, base_desc)
        results: list[ExtensibilityCheckResult] = []

        base_code_excerpt = base_domain_file.read_text(encoding="utf-8")[:6000]
        abs_base = base_domain_file.resolve()
        pkg_parts, import_root = _detect_package_chain(abs_base)
        base_import_module = ".".join((*pkg_parts, abs_base.stem)) if pkg_parts else abs_base.stem

        with tempfile.TemporaryDirectory(prefix="oo_ext_test_") as td:
            td_path = Path(td)
            added_paths: list[str] = []
            if pkg_parts:
                if str(import_root) not in sys.path:
                    sys.path.insert(0, str(import_root))
                    added_paths.append(str(import_root))
            else:
                # Copy standalone base module alongside temp child modules for local import
                (td_path / base_domain_file.name).write_text(
                    base_domain_file.read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
            if str(td_path) not in sys.path:
                sys.path.insert(0, str(td_path))
                added_paths.append(str(td_path))
            try:
                eff_workers = self.max_workers if max_workers is None else int(max_workers)
                workers = max(1, min(eff_workers, len(profiles))) if profiles else 1

                def _run_one(prof: EnterpriseStyleProfile) -> ExtensibilityCheckResult:
                    child_slug = f"{spec.slug}_{prof.style_id}".replace("-", "_")
                    child_file = td_path / f"{child_slug}_domain.py"
                    return self._test_single_child(
                        child_file=child_file,
                        child_slug=child_slug,
                        base_import_module=base_import_module,
                        base_var_name=base_var_name,
                        base_code_excerpt=base_code_excerpt,
                        profile=prof,
                        base_domain_file=base_domain_file,
                        before_hash=before_hash,
                    )

                if workers <= 1:
                    results = [_run_one(p) for p in profiles]
                else:
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        futs = [pool.submit(_run_one, p) for p in profiles]
                        results = [f.result() for f in futs]
            finally:
                for p in added_paths:
                    if p in sys.path:
                        sys.path.remove(p)

        # Final sanity guarantee that base source was untouched
        after_hash = _sha256_file(base_domain_file)
        if after_hash != before_hash:
            for r in results:
                r.base_source_untouched = False
                r.passed = False
                r.error = "Base archetype file hash mutated during extensibility test!"

        return profiles, results

    def _test_single_child(
        self,
        *,
        child_file: Path,
        child_slug: str,
        base_import_module: str,
        base_var_name: str,
        base_code_excerpt: str,
        profile: EnterpriseStyleProfile,
        base_domain_file: Path,
        before_hash: str,
    ) -> ExtensibilityCheckResult:
        system = (
            "你是 OpenOntology v4 子本体继承扩展工程师（RFC-0005 v2 Gate 5 真种子+差异剧本验证）。\n"
            "请编写一个简洁、100% 纯 PIM 的子本体模块，演示该企业如何在**不改动母体一行代码**的前提下定制业务，并提供可执行的差异化种子与业务验收步骤清单：\n"
            "严格遵守 OpenOntology v4 精确语法：\n"
            f"1. 导入方式：`from openontology import Entity, InvariantError, Ontology, ReadContext, Ref, Service, TxContext, action, field, op`（**不存在 lowercase `service`！**），以及导入母体：`from {base_import_module} import {base_var_name}`。\n"
            f"2. 定义子本体：`child_onto = Ontology({child_slug!r}, extends=({base_var_name},), description=...)`。\n"
            "3. **覆层与扩展硬规范**：\n"
            "   - 若要给母体实体扩展属性，推荐 1:1 伴生实体（带 `Ref[Parent]`），`@child_onto.entity(kind=...)` 的 `kind` 仅允许 `'master'` / `'document'` / `'ledger'` 三者之一（严禁臆造 `'tag'` 等值），严禁多具体父类继承，严禁覆盖母体同名 `@invariant`；\n"
            "   - `@child_onto.service`（严禁传 `description=` 参数！）装饰 `class XxxService(Service):`，方法用 `@op(readonly=True|False, roles=('admin', ...))`，**返回值必须是 `str` / `int` / `dict` / `bool` 或 `Value`（严禁直接返回 `Entity` 对象，否则无法 JSON 序列化！）**；\n"
            "   - `@child_onto.invariant` 装饰的新红线函数签名**必须是且仅是 `def inv_xxx(ctx: ReadContext) -> None:`**（名称必须与母体红线不同）。\n"
            "4. **必须导出两个运行态测试夹具常量（供 Gate 5 真正灌入运行态执行，绝不放水！）**：\n"
            "   - `POLICY_SEED_OVERRIDES: dict = {...}`：该企业的差异化策略参数字典；\n"
            "   - `ACCEPTANCE_STEPS: list[dict] = [{'action': 'Service.op', 'role': 'admin', 'params': {...}, 'expect_error': False}, ...]`：\n"
            "     至少包含 2 条按依赖顺序执行的真实动作（第 1 条用母体建档动作创建该企业的差异化 Policy 种子或主数据；第 2 条调用业务动作或企业新增只读服务，支持在参数中用 `$step[0].id` 引用第 0 步生成的主键！也可包含 `expect_error: True` 验证差异化红线拦截）。\n"
            "5. 严禁导入 sqlalchemy/os/openontology.runtime，严禁复制母体代码，只写简洁的 35~70 行增量定制。\n"
            "6. 请精简内部推理，直接输出完整 Python 代码（放在 ```python ... ``` 中）。"
        )
        user = (
            f"目标企业画像：\n{profile.model_dump_json(indent=2)}\n\n"
            f"母体模块（`from {base_import_module} import {base_var_name}`）核心片段：\n```python\n{base_code_excerpt}\n```\n\n"
            "请输出干净的子本体定制代码（含 `POLICY_SEED_OVERRIDES` 与可执行的 `ACCEPTANCE_STEPS`）。"
        )
        from .adversarial import resolve_and_execute_seed_steps
        from openontology.runtime.brain_sim import SeedStep

        last_err = ""
        for attempt in range(3):
            raw = self.router.complete_text(
                "generator",
                system=system,
                user=user if attempt == 0 else f"{user}\n\n上次验证失败原因（请精准修复）：{last_err}",
                temperature=0.15,
                max_tokens=16384,
            )
            extracted = extract_python_code(raw)
            if not extracted.strip():
                last_err = "Model returned empty content (reasoning budget exhausted); keep output concise and complete."
                continue
            child_file.write_text(extracted, encoding="utf-8")
            try:
                gate = check_pim_gates(str(child_file), check_subprocess_isolation=True)
                viols = list(gate.get("violations") or [])
                if viols:
                    last_err = f"check_pim_gates violations: {viols}"
                    continue
                cmod = load_fresh_runtime_module(str(child_file))
                conto = find_ontology_in_module(cmod)
                if not conto.parents:
                    last_err = "Child ontology did not inherit from base ontology via extends=(...,)"
                    continue

                raw_overrides = getattr(cmod, "POLICY_SEED_OVERRIDES", None)
                raw_steps = getattr(cmod, "ACCEPTANCE_STEPS", None)
                if not isinstance(raw_overrides, dict) or not raw_overrides:
                    last_err = "Child module must define a non-empty POLICY_SEED_OVERRIDES dict"
                    continue
                if not isinstance(raw_steps, list) or len(raw_steps) < 2:
                    last_err = "Child module must define ACCEPTANCE_STEPS with at least 2 executable OSDK steps"
                    continue

                rt = OntologyRuntime(conto, db_url="sqlite:///:memory:", auto_dispatch=False)
                _ = conto.to_mermaid()

                # Execute real seed + differentiated enterprise acceptance steps with $step[i].id chaining!
                positive_steps: list[SeedStep] = []
                expect_errors: list[bool] = []
                for item in raw_steps:
                    if not isinstance(item, dict) or not item.get("action"):
                        raise ValueError(f"Invalid acceptance step entry: {item!r}")
                    positive_steps.append(
                        SeedStep(
                            actor_id=str(item.get("actor_id") or f"ext:{profile.style_id}"),
                            role=str(item.get("role") or "admin"),
                            rls_tags=dict(item.get("rls_tags") or {}),
                            unmasked=bool(item.get("unmasked", True)),
                            action=str(item["action"]),
                            params=dict(item.get("params") or {}),
                        )
                    )
                    expect_errors.append(bool(item.get("expect_error", False)))

                _, step_log, created_map, _ = resolve_and_execute_seed_steps(rt, positive_steps)
                mismatches: list[str] = []
                for idx, (entry, exp_err) in enumerate(zip(step_log, expect_errors)):
                    if exp_err and entry.get("ok"):
                        mismatches.append(f"step[{idx}] {entry['action']} expected rejection but succeeded")
                    elif not exp_err and not entry.get("ok"):
                        mismatches.append(f"step[{idx}] {entry['action']} failed: {entry.get('error')}")
                if mismatches:
                    last_err = f"Acceptance steps failed: {mismatches}; created={created_map}"
                    continue

                untouched = _sha256_file(base_domain_file) == before_hash
                return ExtensibilityCheckResult(
                    style_id=profile.style_id,
                    name=profile.name,
                    passed=untouched and len(step_log) >= 2,
                    child_pim_gates_ok=True,
                    child_tests_ok=True,
                    seed_steps_executed=len(step_log),
                    scenario_verified=True,
                    policy_overrides_applied=dict(raw_overrides),
                    base_source_untouched=untouched,
                    details=(
                        f"Child {conto.name!r} extends {[p.name for p in conto.parents]} cleanly; "
                        f"executed {len(step_log)} live OSDK seed/acceptance steps (created={created_map}) with 0 gate violations."
                    ),
                )
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"

        return ExtensibilityCheckResult(
            style_id=profile.style_id,
            name=profile.name,
            passed=False,
            child_pim_gates_ok=False,
            child_tests_ok=False,
            seed_steps_executed=0,
            scenario_verified=False,
            base_source_untouched=_sha256_file(base_domain_file) == before_hash,
            error=last_err,
        )
