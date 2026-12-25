"""Stage 0 (Context Stratifier), Stage 1 (4-Channel Probing), and Stage 2A (Tri-Partition Classifier)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from typing import Literal, Sequence

from pydantic import BaseModel, Field

from .llm import DistillLLMRouter
from .models import (
    ClassifiedRule,
    IndustrySpec,
    ProbeChannel,
    ProbedScenario,
    RuleCandidate,
    SealedExamManifest,
    StratificationPlan,
)

L0_PATTERN_CATALOG = [
    "double-entry-ledger (REA资源与复式守恒台账：余额变动必挂不可变凭证且非负)",
    "commitment-exchange (REA+DEMO承诺-分批履约-验收-核销与跨期冲正)",
    "ticket-dispatch-sla (工单受理-派单/抢单-退单改派-验收与超时升级)",
    "collective-decision (程序正义与多方裁决：利益回避 + 双实体暗标密投 + 法定人数计票 + 复议)",
    "credential-lifecycle (资质/许可/主数据准入-公示-年审-暂停-吊销周期)",
    "policy-governance (软法参数与生效版本化文档：DRAFT->EFFECTIVE->RETIRED 防溯及既往)",
]

FIVE_LENSES_GUIDE = """
【五维分析透镜（指导抽取思维，绝不做成空壳哲学父类）】
1. REA 透镜：追踪哪些资源/资金/库存/额度/产能不能凭空增减，每笔增减对应何种不可变商业凭证（kind='ledger' + kind='document'）。
2. DEMO/PSI 透镜：识别跨岗位、跨组织的“请求-承诺-交付-验收”交接边界（WorkItem 与 ServiceInterface/AgentInterface）。
3. 霍菲尔德法权透镜：厘清谁有权改变关键状态、制单与复核互斥（SoD）、利益回避（Recusal）与不可越权边界。
4. 奥斯特罗姆 ADICO 透镜：拆解主体(A)-道义必须/禁止/允许(D)-动作(I)-条件(C)-违约/违规后果(O)。
5. 塞尔制度事实透镜：严格区分“真实商业凭证（如会计凭证、收发货单、发票、质检放行单、银行回单 -> 进 PIM）”与“遗留 IT 影子单号/同步状态（严禁进 PIM）”。
"""


class ContextStratifier:
    """Stage 0: Collapse industry superposition into a single clear archetype boundary."""

    def __init__(self, router: DistillLLMRouter, *, max_workers: int = 4) -> None:
        self.router = router
        self.max_workers = max(1, int(max_workers))

    def stratify(self, spec: IndustrySpec) -> StratificationPlan:
        system = (
            "你是 OpenOntology v4 首席领域架构师。你的任务是执行 RFC-0005 Stage 0「语境坍缩与分形拆解」：\n"
            "消除大语言模型权重中同一行业不同国家/规模/模式的叠加态，锚定唯一清晰的自治商业原型边界。\n"
            "严格遵守：\n"
            "1. 单自治本体规模控制在 6~15 个核心实体内，若全行业超过 35 实体则拆出多个弱耦合自治域，并明确当前聚焦的主自治域。\n"
            "2. 严格剔除遗留 ERP/微信影子字段（PSM 透明原则）。\n"
            "3. 明确区分外部机器系统（ServiceInterface）与外部人类/组织终端（AgentInterface）。\n"
            "4. 输出严格 JSON，符合 StratificationPlan 结构。"
        )
        schema_hint = json.dumps(StratificationPlan.model_json_schema(), ensure_ascii=False)
        user = (
            f"目标行业规格：\n{spec.model_dump_json(indent=2)}\n\n"
            f"可选 L0 跨行业动力学模式库：\n- " + "\n- ".join(L0_PATTERN_CATALOG) + "\n\n"
            f"{FIVE_LENSES_GUIDE}\n"
            f"请输出严格符合以下 JSON Schema 的 StratificationPlan（中文字段描述清晰）：\n{schema_hint}"
        )
        plan = self.router.complete_model("generator", StratificationPlan, system=system, user=user, temperature=0.2)
        plan.slug = spec.slug
        return plan


class _ScenarioBatch(BaseModel):
    scenarios: list[ProbedScenario] = Field(default_factory=list)
    rule_candidates: list[RuleCandidate] = Field(default_factory=list)


class FourChannelProber:
    """Stage 1: Orthogonal 4-channel scenario & rule probing with deterministic 70/30 train/holdout split."""

    def __init__(self, router: DistillLLMRouter, *, max_workers: int = 4) -> None:
        self.router = router
        self.max_workers = max(1, int(max_workers))

    def _probe_single_channel(
        self,
        spec: IndustrySpec,
        plan: StratificationPlan,
        *,
        channel: ProbeChannel,
        count: int,
        instructions: str,
        slot: str = "generator",
    ) -> _ScenarioBatch:
        system = (
            "你是 OpenOntology v4 行业动力学探针专家（RFC-0005 Stage 1）。\n"
            "严禁产出泛泛的 CRUD 正常流程流水账！必须产出具体、尖锐、带真实金额/数量/角色/时间线与状态边界的微观业务案例与隐性规则候选。\n"
            "输出严格 JSON，包含 `scenarios` 和 `rule_candidates` 两个数组。"
        )
        schema_hint = json.dumps(_ScenarioBatch.model_json_schema(), ensure_ascii=False)
        user = (
            f"行业：{spec.industry_name}（{spec.slug}，法域：{plan.jurisdiction}，模式：{plan.operating_model}）\n"
            f"聚焦自治域：{plan.primary_domain_focus}\n"
            f"已坍缩语境：{plan.collapsed_context}\n"
            f"内部岗位：{plan.internal_roles}\n"
            f"外部系统接口：{plan.external_service_contracts}\n"
            f"外部协作者终端：{plan.external_agent_contracts}\n"
            f"权威锚点（若有）：{spec.authority_anchors}\n\n"
            f"{FIVE_LENSES_GUIDE}\n"
            f"当前采样通道：{channel}\n"
            f"通道专项指令（产出恰好 {count} 条高质量剧本及 4~6 条提炼出的候选规则）：\n{instructions}\n\n"
            f"注意：\n"
            f"- 每个 scenario 的 channel 字段必须严格填 {channel!r}，scenario_id 用 '{channel[:4]}_01' 格式。\n"
            f"- 每个 rule_candidate 的 rule_id 用 'R_{channel[:4]}_01' 格式，source_channel 填 {channel!r}。\n"
            f"- 严禁包含遗留 ERP 同步状态或技术字段。\n"
            f"JSON Schema：\n{schema_hint}"
        )
        batch = self.router.complete_model(
            slot,  # type: ignore[arg-type]
            _ScenarioBatch,
            system=system,
            user=user,
            temperature=0.45,
        )
        for idx, sc in enumerate(batch.scenarios, start=1):
            sc.channel = channel
            if not sc.scenario_id:
                sc.scenario_id = f"{channel[:4]}_{idx:02d}"
        for idx, rc in enumerate(batch.rule_candidates, start=1):
            rc.source_channel = channel
            if not rc.rule_id:
                rc.rule_id = f"R_{channel[:4]}_{idx:02d}"
        return batch

    def probe_all(
        self,
        spec: IndustrySpec,
        plan: StratificationPlan,
        *,
        per_channel_count: int = 3,
        max_workers: int | None = None,
    ) -> tuple[list[ProbedScenario], list[ProbedScenario], list[RuleCandidate]]:
        """Run all 4 orthogonal channels concurrently and perform stratified 70/30 Train vs Dev split.

        NOTE: ``dev_scenarios`` are used for Stage 3 iterative tuning and are NOT the final exam.
        The final Gate 2 evaluation uses ``generate_sealed_exam()`` (physically isolated from all compilation).
        """
        channel_specs: list[tuple[ProbeChannel, str, str]] = [
            (
                "conservation",
                "紧扣当前目标行业追踪资金/余额/库存/额度/工单成本等核心守恒流：每笔增减必须挂钩不可变商业凭证，测试借贷/数量/价值严格守恒、足额预占、部分核销释放、禁止超额扣划/退还与多单对账一致。",
                "generator",
            ),
            (
                "fraud_abuse",
                "紧扣当前目标行业扮演最狡猾的内鬼与恶意外部对手（如自制自审绕过 SoD、向已关闭期间或冻结主体过账、超容差/重复核销、无权限越界偷看脱敏敏感字段或触发侧信道、跳过强制审批/质检强行入库放行、终态单据篡改金额或重复退款），"
                "所有剧本必须设 must_reject=true，明确指出系统必须如何硬拦截或强制升级留痕！",
                "red_team",
            ),
            (
                "temporal_partial",
                "紧扣当前目标行业覆盖现实中最易爆雷的 60% 复杂度：前置条件不足拦截、部分履约/部分核销与红字退回冲销、审批或复核拒单退回、外部机器接口异步超时或失败的发件箱补偿、外部审批人/质检员拒单或超期未响应后的改派兜底。",
                "generator",
            ),
            (
                "regulatory_anchor",
                "结合当前目标行业强制法规、会计/行业准则与标准商业惯例，覆盖：参数化政策阈值（如审批阈值、容差率、信用上限、法定年限/开关）、敏感字段防脱敏侧信道以及不同规模组织的合规差异点。",
                "generator",
            ),
        ]

        eff_workers = self.max_workers if max_workers is None else int(max_workers)
        workers = max(1, min(eff_workers, len(channel_specs)))
        if workers <= 1:
            batches = [
                self._probe_single_channel(
                    spec, plan, channel=ch, count=per_channel_count, instructions=instr, slot=slot
                )
                for ch, instr, slot in channel_specs
            ]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [
                    pool.submit(
                        self._probe_single_channel,
                        spec,
                        plan,
                        channel=ch,
                        count=per_channel_count,
                        instructions=instr,
                        slot=slot,
                    )
                    for ch, instr, slot in channel_specs
                ]
                batches = [f.result() for f in futs]

        train_scenarios: list[ProbedScenario] = []
        dev_scenarios: list[ProbedScenario] = []
        all_rules: list[RuleCandidate] = []

        for batch in batches:
            all_rules.extend(batch.rule_candidates)
            # Stratified deterministic 70/30 Train vs Dev tuning split (at least 1 dev scenario when n >= 2)
            n = len(batch.scenarios)
            dev_n = max(1, round(n * 0.30)) if n >= 2 else 0
            cut = n - dev_n
            for idx, sc in enumerate(batch.scenarios):
                if idx < cut:
                    sc.split = "train"
                    train_scenarios.append(sc)
                else:
                    sc.split = "dev"
                    dev_scenarios.append(sc)

        return train_scenarios, dev_scenarios, all_rules

    def generate_sealed_exam(
        self,
        spec: IndustrySpec,
        plan: StratificationPlan,
        *,
        exam_profile: Literal["release", "quick"] = "quick",
        exam_id: str = "EXAM-01",
    ) -> SealedExamManifest:
        """Generate an independent, SHA-256-locked Sealed Final Exam in Stage 1 (NEVER fed back to compiler!).

        Authored strictly by the ``blind_judge`` role using ONLY industry commercial coordinates —
        ZERO access to Train scenarios, Dev scenarios, or generated code.
        """
        target_count = 12 if exam_profile == "release" else 4
        system = (
            "你是独立的行业本体论出题考官（RFC-0005 v2 封存考卷生成器）。\n"
            "你只能看到行业商业坐标，看不到任何建模训练集、调优集或生成代码。\n"
            f"请独立命制恰好 {target_count} 道覆盖「守恒流 / 舞弊拦截 / 跨期与部分完成 / 法规与政策边界」四大通道的高区分度实战考题（均衡包含正常正向/逆向剧本与 must_reject=true 违规拦截考题）。\n"
            "每道考题的 split 必须为 'sealed_exam'，scenario_id 格式为 'exam_01', 'exam_02', ...。\n"
            "输出严格 JSON（包含 `scenarios` 数组）。"
        )
        schema_hint = json.dumps(_ScenarioBatch.model_json_schema(), ensure_ascii=False)
        user = (
            f"行业名称：{spec.industry_name}（slug={spec.slug}）\n"
            f"业务范围：{spec.description}\n"
            f"商业坐标：法域={plan.jurisdiction}，运行模式={plan.operating_model}，主自治域={plan.primary_domain_focus}\n"
            f"已坍缩语境：{plan.collapsed_context}\n"
            f"内部岗位参考：{plan.internal_roles}\n"
            f"请严格按以下 JSON Schema 命制 {target_count} 道封存考题：\n{schema_hint}"
        )
        batch = self.router.complete_model(
            "blind_judge",
            _ScenarioBatch,
            system=system,
            user=user,
            temperature=0.35,
        )
        sealed_scenarios: list[ProbedScenario] = []
        for idx, sc in enumerate(batch.scenarios[:target_count], start=1):
            sc.split = "sealed_exam"
            sc.scenario_id = f"exam_{idx:02d}"
            sealed_scenarios.append(sc)

        canonical = json.dumps(
            [s.model_dump() for s in sealed_scenarios],
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        author_model = (
            self.router.endpoints["blind_judge"].model
            if hasattr(self.router, "endpoints") and "blind_judge" in self.router.endpoints
            else "independent_exam_author"
        )
        return SealedExamManifest(
            exam_id=exam_id,
            exam_profile=exam_profile,
            author_model=author_model,
            exam_sha256=digest,
            scenarios=sealed_scenarios,
        )


class _ClassifiedBatch(BaseModel):
    classified_rules: list[ClassifiedRule] = Field(default_factory=list)


class TriPartitionClassifier:
    """Stage 2A: Q0-Q3 Structured LLM Classifier with Layer Routing & Evidence Downgrade Guard."""

    def __init__(self, router: DistillLLMRouter, *, max_workers: int = 4) -> None:
        self.router = router
        self.max_workers = max(1, int(max_workers))

    def classify(
        self,
        plan: StratificationPlan,
        candidates: Sequence[RuleCandidate],
    ) -> list[ClassifiedRule]:
        if not candidates:
            return []
        system = (
            "你是 OpenOntology v4 四步结构化规则分类裁判（RFC-0005 v2 Stage 2A：Q0–Q3 + 证据约束）。\n"
            "严格执行以下四步判定，防止「把特定法域法规写死进通用 L1」「把可变阈值写死成硬红线」或「把守恒底线退化为 Prompt」：\n"
            "0. Q0（归属分层 target_layer）：\n"
            "   - 跨行业普适动力学（如单头明细守恒、SoD、台账非负）-> 'L0_kernel'\n"
            "   - 该行业全球/通用动力学骨架 -> 'L1_industry'\n"
            "   - 仅属于特定国家/地区强监管法规（如中国增值税专票、医保细则、某国特定法定天数）-> 'L2_jurisdiction'\n"
            "   - 高度依赖单一企业内部习惯的规则 -> 'enterprise_extension'\n"
            "1. Q1（绝对守恒/强法域红线）：同域内是否存在合法组织可自由改掉此规则？\n"
            "   - 若不可改 -> category='hard_symbolic'，且必须在 `evidence_ref` 写明具体证据出处（守恒律推导 / 法条出处 / 红队攻击编号）；**若无具体证据支撑，禁止强判 hard_symbolic，必须自动降级为 policy_entity！**\n"
            "2. Q2（结构不变、参数可变）：不同组织在此规则上改变的是否仅是阈值/比例/天数/开关/审批级数（含 0 级直批 vs 多级会签的策略驱动可选审批）？\n"
            "   - 若是 -> category='policy_entity'，必须给出合理 default_parameter_hint！\n"
            "3. Q3（语义开放纹理）：是否需要综合非结构化证据、专业例外研判、争议/特批说理或复杂异常权衡？\n"
            "   - 若是 -> category='connectionist_sop'（落为 Role @sop + WorkItem 结构化回执）。\n"
            "输出严格 JSON。"
        )
        schema_hint = json.dumps(_ClassifiedBatch.model_json_schema(), ensure_ascii=False)
        cand_json = json.dumps([c.model_dump() for c in candidates], ensure_ascii=False, indent=2)
        user = (
            f"自治域语境：{plan.collapsed_context}（法域：{plan.jurisdiction}）\n"
            f"待分类规则列表：\n{cand_json}\n\n"
            f"请逐条输出严格符合以下 JSON Schema 的分类结果（保持 rule_id 一一对应，务必填齐 target_layer 与 evidence_ref）：\n{schema_hint}"
        )
        res = self.router.complete_model(
            "red_team",
            _ClassifiedBatch,
            system=system,
            user=user,
            temperature=0.1,
        )
        # Deterministic guardrail (single-package zero-human): any hard_symbolic rule lacking an evidence_ref
        # is automatically downgraded to policy_entity so unsubstantiated assertions never calcify into hard invariants.
        for rule in res.classified_rules:
            if rule.category == "hard_symbolic" and not rule.evidence_ref.strip():
                rule.category = "policy_entity"
                rule.q1_universal_conservation_or_law = False
                rule.q2_parameter_only_variation = True
                rule.justification = (
                    (rule.justification + " ") if rule.justification else ""
                ) + "[自动降级：缺少可追溯证据指针 evidence_ref，按单包零人工规则降级为参数化策略]"
        return res.classified_rules
