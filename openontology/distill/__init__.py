"""RFC-0005 Neuro-Symbolic Ontology Distillation Factory (``openontology.distill``)."""

from __future__ import annotations

from .adversarial import BlindDomainJudge, HoldoutScenarioRunner, RedTeamAttackerRunner
from .compiler import PimCompiler, evaluate_pim_gates, scan_anti_eav_and_complexity
from .extensibility import ExtensibilityStressTester
from .llm import DistillLLMRouter, ModelEndpointConfig, resolve_role_endpoint
from .models import (
    BlindJudgeVerdict,
    ClassifiedRule,
    DistillationCertificate,
    EnterpriseStyleProfile,
    ExtensibilityCheckResult,
    GateCheckSnapshot,
    HoldoutExecutionResult,
    IndustrySpec,
    ProbedScenario,
    RedTeamFinding,
    RoundTelemetry,
    RuleCandidate,
    SealedExamManifest,
    StratificationPlan,
)
from .pipeline import OntologyDistillationPipeline, certify_existing_ontology
from .probes import ContextStratifier, FourChannelProber, TriPartitionClassifier

__all__ = [
    "BlindDomainJudge",
    "BlindJudgeVerdict",
    "ClassifiedRule",
    "ContextStratifier",
    "DistillLLMRouter",
    "DistillationCertificate",
    "EnterpriseStyleProfile",
    "ExtensibilityCheckResult",
    "ExtensibilityStressTester",
    "FourChannelProber",
    "GateCheckSnapshot",
    "HoldoutExecutionResult",
    "HoldoutScenarioRunner",
    "IndustrySpec",
    "ModelEndpointConfig",
    "OntologyDistillationPipeline",
    "certify_existing_ontology",
    "PimCompiler",
    "ProbedScenario",
    "RedTeamAttackerRunner",
    "RedTeamFinding",
    "RoundTelemetry",
    "RuleCandidate",
    "SealedExamManifest",
    "StratificationPlan",
    "TriPartitionClassifier",
    "evaluate_pim_gates",
    "resolve_role_endpoint",
    "scan_anti_eav_and_complexity",
]
