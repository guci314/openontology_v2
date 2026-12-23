"""Pydantic data contracts for RFC-0005 Neuro-Symbolic Ontology Distillation Factory."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class IndustrySpec(BaseModel):
    """Input specification for an industry archetype distillation run."""

    slug: str = Field(description="Lowercase snake_case package slug, e.g. 'public_bidding'")
    industry_name: str = Field(description="Human-readable Chinese/English industry title")
    description: str = Field(description="Concise domain scope and operational mission")
    jurisdiction: str = Field(default="CN", description="Legal/regulatory jurisdiction code, e.g. 'CN', 'EU', 'GLOBAL'")
    transaction_mode: str = Field(default="B2B/G2B", description="Operating model, e.g. 'B2B', 'B2C', 'G2B', 'Public'")
    authority_anchors: list[str] = Field(
        default_factory=list,
        description="Optional regulatory clauses, penalty summaries, or open-source document checklists (Channel D)",
    )


class BoundarySubDomain(BaseModel):
    name: str
    responsibility: str
    estimated_entities: int = 8
    external_interfaces: list[str] = Field(default_factory=list)


class StratificationPlan(BaseModel):
    """Stage 0 output: collapsed commercial context + fractal boundary + L0 pattern recommendations."""

    slug: str
    collapsed_context: str
    jurisdiction: str
    operating_model: str
    value_and_asset_flows: list[str] = Field(default_factory=list)
    recommended_l0_patterns: list[str] = Field(default_factory=list)
    autonomous_domains: list[BoundarySubDomain] = Field(default_factory=list)
    primary_domain_focus: str
    explicit_non_goals: list[str] = Field(default_factory=list)
    external_service_contracts: list[str] = Field(default_factory=list)
    external_agent_contracts: list[str] = Field(default_factory=list)
    internal_roles: list[str] = Field(default_factory=list)


ProbeChannel = Literal["conservation", "fraud_abuse", "temporal_partial", "regulatory_anchor"]


class ProbedScenario(BaseModel):
    """One concrete operational or adversarial scenario extracted in Stage 1."""

    scenario_id: str
    channel: ProbeChannel
    title: str
    persona: str
    narrative: str
    expected_outcome: str
    must_reject: bool = Field(
        default=False,
        description="True when this scenario represents fraud/abuse/violation that MUST be blocked or escalated",
    )
    implicated_lenses: list[str] = Field(default_factory=list)
    split: Literal["train", "dev", "sealed_exam"] = "train"


class SealedExamManifest(BaseModel):
    """Immutable sealed final exam generated in Stage 1 by an independent model and locked by SHA-256."""

    exam_id: str
    exam_profile: Literal["release", "quick"] = "quick"
    author_model: str
    exam_sha256: str
    scenarios: list[ProbedScenario] = Field(default_factory=list)


RuleCategory = Literal["hard_symbolic", "policy_entity", "connectionist_sop"]
TargetLayer = Literal["L0_kernel", "L1_industry", "L2_jurisdiction", "enterprise_extension"]


class RuleCandidate(BaseModel):
    """A raw domain rule or counterexample waiting for Q0-Q3 structured classification."""

    rule_id: str
    statement: str
    source_channel: str
    source_scenario_id: str = ""
    rationale: str = ""


class ClassifiedRule(BaseModel):
    """Output of the Stage 2A Q0-Q3 Structured Classifier (with layer & evidence traceability)."""

    rule_id: str
    statement: str
    target_layer: TargetLayer = Field(
        default="L1_industry",
        description="Q0 layer assignment: L0_kernel | L1_industry | L2_jurisdiction | enterprise_extension",
    )
    category: RuleCategory
    q1_universal_conservation_or_law: bool
    q2_parameter_only_variation: bool
    q3_open_textured_discretion: bool
    target_primitive: str = Field(
        description="Concrete OpenOntology primitive: e.g. '@invariant', 'FSM edge', 'masked', 'rls_tag', 'PolicyEntity', 'Role @sop + WorkItem'"
    )
    evidence_ref: str = Field(
        default="",
        description="Traceable evidence pointer: regulatory clause, conservation law derivation, or red-team attack_id",
    )
    default_parameter_hint: dict[str, Any] = Field(default_factory=dict)
    justification: str = ""


class GateCheckSnapshot(BaseModel):
    """Deterministic mathematical gate summary for a compiled PIM module."""

    passed: bool
    pim_gate_ok: bool
    pim_violations: list[dict[str, str]] = Field(default_factory=list)
    pim_warnings: list[dict[str, str]] = Field(default_factory=list)
    eav_violations: list[str] = Field(default_factory=list)
    complexity_warnings: list[str] = Field(default_factory=list)
    falsifier_verdict: str = ""
    bfs_steps: int = 0
    action_coverage_ratio: float = 0.0
    transition_coverage_ratio: float = 0.0
    adversarial_escapes: int = 0
    dirty_external_writes: int = 0
    dead_end_states: list[dict[str, str]] = Field(default_factory=list)
    entity_count: int = 0
    action_count: int = 0
    invariant_count: int = 0
    role_count: int = 0
    service_count: int = 0


class HoldoutExecutionResult(BaseModel):
    """Outcome of running one hidden Hold-out scenario inside BrainSimulator."""

    scenario_id: str
    title: str
    entry_role: str
    completed_cleanly: bool
    status: Literal["passed", "under_specified", "rule_gap", "runtime_error"]
    summary: str
    tool_calls: int = 0
    governance_rejections: int = 0
    open_work_items: int = 0
    gap_description: str = ""
    raw_diagnostics: dict[str, Any] = Field(default_factory=dict)


class RedTeamFinding(BaseModel):
    """Result of one autonomous OSDK commercial-loss red-team probe."""

    attack_id: str
    title: str
    attacker_role: str
    exploit_goal: str
    exploited: bool = Field(
        description="True iff the attacker achieved a legally COMMITted yet commercially absurd/fraudulent state"
    )
    severity: Literal["P0", "P1", "P2", "NONE"] = "NONE"
    evidence: str = ""
    tool_trace: list[dict[str, Any]] = Field(default_factory=list)
    proposed_rule: str = ""


class BlindJudgeVerdict(BaseModel):
    """Independent read-only blind domain judge verdict (ZERO source code access)."""

    verdict: Literal["SIGN_OFF", "VETO_BACKFILL"]
    model_used: str
    p0_issues: list[str] = Field(default_factory=list)
    p1_issues: list[str] = Field(default_factory=list)
    mdl_simplification_notes: list[str] = Field(default_factory=list)
    praised_strengths: list[str] = Field(default_factory=list)
    rationale: str = ""


class EnterpriseStyleProfile(BaseModel):
    """One synthetic enterprise persona used in Gate 5 Extensibility Stress Test."""

    style_id: str
    name: str
    description: str
    policy_overrides: dict[str, Any] = Field(default_factory=dict)
    extension_requirements: list[str] = Field(default_factory=list)


class ExtensibilityCheckResult(BaseModel):
    """Result of testing one child Ontology(..., extends=(base,)) with live Policy seed execution."""

    style_id: str
    name: str
    passed: bool
    child_pim_gates_ok: bool
    child_tests_ok: bool
    seed_steps_executed: int = 0
    scenario_verified: bool = False
    policy_overrides_applied: dict[str, Any] = Field(default_factory=dict)
    base_source_untouched: bool = True
    error: str = ""
    details: str = ""


class RoundTelemetry(BaseModel):
    """Per-round tracking of adversarial distillation convergence and structural drift."""

    round_index: int
    entity_names: list[str] = Field(default_factory=list)
    invariant_names: list[str] = Field(default_factory=list)
    transition_count: int = 0
    marginal_structural_delta: int = 0
    gate_snapshot: GateCheckSnapshot
    holdout_results: list[HoldoutExecutionResult] = Field(default_factory=list)
    red_team_findings: list[RedTeamFinding] = Field(default_factory=list)
    blind_verdict: BlindJudgeVerdict | None = None
    rules_compiled_in_round: list[ClassifiedRule] = Field(default_factory=list)


class DistillationCertificate(BaseModel):
    """RFC-0005 v2 Section 4 verifiable factory quality certificate (certificate.json)."""

    archetype_slug: str
    industry_name: str
    version: str = "1.0.0"
    exam_profile: Literal["release", "quick"] = "quick"
    release_tier: Literal["RELEASE", "BETA_UNCONVERGED", "QUICK_EXPERIMENT"] = "QUICK_EXPERIMENT"
    generated_at_utc: str
    source_sha256: str
    models_used: dict[str, str] = Field(default_factory=dict)
    sealed_exam_sha256: str = ""
    sealed_exam_author_model: str = ""
    sealed_red_team_author_model: str = ""
    sealed_exam_total: int = 0
    sealed_exam_passed: int = 0
    rounds_executed: int
    converged: bool
    overall_passed: bool
    gate1_math_purity_passed: bool
    dev_tuning_pass_rate: float = 0.0
    gate2_holdout_pass_rate: float = 0.0  # Strictly computed from Stage 4 one-shot sealed exam (threshold >= 0.90)
    gate2_passed: bool
    gate3_red_team_defense_rate: float = 0.0  # Strictly computed from Stage 4 one-shot sealed red-team
    gate3_passed: bool
    gate4_cognitive_load_passed: bool
    gate5_extensibility_passed: bool
    extensibility_results: list[ExtensibilityCheckResult] = Field(default_factory=list)
    hard_rule_evidence: list[dict[str, str]] = Field(default_factory=list)
    final_blind_verdict: BlindJudgeVerdict | None = None
    token_usage: dict[str, int] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
