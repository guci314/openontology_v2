"""多视角并发软件验收委员会运行态装配（PSM 身体层，兼容零参 build_runtime）。

接线拓扑：
* ``ReleaseCoordinator``（验收总控调度岗）-> 人类工作台在环岗位（``bind_human_role``）；
* ``PerspectiveEvaluator``（五路独立黑盒评委岗）-> ``A2ARolePushAdapter``，同时支持：
  1. 人类评委在各自视角工作台认领并提交回执；
  2. 外部异构自治 Agent（如 Claude/Codex/Gemini 评委）通过 A2A 下行推送 + Streamable HTTP MCP / REST
     短期 Bearer ``RoleLease`` 并发入驻；
* ``BlindSpotAuditor``（独立只读盲区质询官）-> ``RoleRunner``（默认离线确定性桩，零外网调用；
  生产/实盘可替换为多模态视觉模型，汇合栅栏封口后原子单次唤醒）；
* ``ReleaseIntakeDesk``（对外验收受理服务台）-> 对外公开对话柜台（默认人工值守，可随时一键切 AI 值守）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from examples.multi_perspective_qa.domain.multi_perspective_qa_domain import (
    BlindSpotAuditor,
    PerspectiveEvaluator,
    ReleaseCoordinator,
    ReleaseIntakeDesk,
    multi_perspective_qa,
)
from openontology import Actor
from openontology.runtime import (
    A2ARolePushAdapter,
    AttachmentStore,
    LLMResponse,
    MultimodalPolicy,
    OntologyRuntime,
    RoleRunner,
    RuntimeGateway,
    set_counter_default_mode,
)


class _DeterministicAuditorLLM:
    """离线确定性盲区质询官桩（零外部网络调用，确保离线单测与 FDE 证伪可复现）。"""

    def complete(
        self,
        *,
        system_prompt: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        return LLMResponse(
            text="[离线质询官桩] 已收到五路汇合栅栏封口事件，待审阅全部视角证据与截图后签发终审裁决。"
        )


def build_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    relay_db_path: str | Path | None = None,
    instance_id: str | None = None,
    display_name: str | None = None,
    world_uri: str | None = None,
    dispatch_mode: str = "inline",
    max_dispatch_workers: int = 6,
    host_mcp_url: str = "",
    a2a_transport: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
    auditor_llm: Any | None = None,
    auditor_supports_vision: bool = True,
) -> OntologyRuntime:
    """装配多视角并发软件验收委员会运行态（支持零参调用与生产/沙盘持久化路径注入）。"""
    eff_db = db_url or "sqlite:///:memory:"
    rt = OntologyRuntime(
        multi_perspective_qa,
        db_url=eff_db,
        world_uri=world_uri or (f"world://multi_perspective_qa/{instance_id}" if instance_id else None),
        dispatch_mode=dispatch_mode,
        max_dispatch_workers=max_dispatch_workers,
    )

    if adapter_state_dir is not None:
        att_root = Path(adapter_state_dir) / "attachments"
        att_root.mkdir(parents=True, exist_ok=True)
        rt.attach_attachment_store(AttachmentStore(att_root))

    rt.configure_multimodal(
        policy=MultimodalPolicy(
            max_images_per_run=12,
            max_images_per_turn=4,
            allow_text_only_fallback_sidecar=True,
        )
    )

    # 1. 验收总控调度岗：人类在环操作
    rt.bind_human_role(ReleaseCoordinator)

    # 2. 五路独立评委岗：A2A 下行适配器（支持外部自治 Agent 租约入驻 + 人类工作台协同）
    rt.bind(
        PerspectiveEvaluator,
        A2ARolePushAdapter(
            transport=a2a_transport,
            host_mcp_url=host_mcp_url,
            sandbox_safe=False,
        ),
    )

    # 3. 独立盲区质询官（Meta-Auditor）：接收汇合栅栏封口原子单次唤醒
    rt.bind(
        BlindSpotAuditor,
        RoleRunner(
            auditor_llm or _DeterministicAuditorLLM(),
            supports_vision=auditor_supports_vision,
        ),
    )

    # 4. 对外验收受理服务台：绑定人工值守槽位并设默认人工接待（工作台可随时切换 AI 接待）
    rt.bind_human_role(ReleaseIntakeDesk)
    set_counter_default_mode(rt, ReleaseIntakeDesk, "human")

    # 注册默认基础岗位账号（幂等），便于在 oo-run / 虚拟社会工作台开箱即用
    _default_actors = (
        ("coord:qa_lead", "质控总控官", "ReleaseCoordinator", {}),
        ("auditor:meta", "独立盲区质询官", "BlindSpotAuditor", {}),
        ("eval:biz", "业务视角评委", "PerspectiveEvaluator", {"perspective": "biz"}),
        ("eval:ux", "交互体验评委", "PerspectiveEvaluator", {"perspective": "ux"}),
        ("eval:authz", "权限合规评委", "PerspectiveEvaluator", {"perspective": "authz"}),
        ("eval:chaos", "并发混沌评委", "PerspectiveEvaluator", {"perspective": "chaos"}),
        ("eval:arch", "架构契约评委", "PerspectiveEvaluator", {"perspective": "arch"}),
    )
    for aid, dname, rname, rtags in _default_actors:
        if rt.actors.get(aid) is None:
            rt.actors.register(
                actor_id=aid,
                display_name=dname,
                target_name=rname,
                rls_tags=rtags,
            )

    if relay_db_path is not None:
        from openontology.runtime import SQLiteFederationRelay

        rt._federation_relay = SQLiteFederationRelay(Path(relay_db_path))  # type: ignore[attr-defined]
    if display_name:
        setattr(rt, "_world_display_name", str(display_name))
    return rt


def build_gateway(runtime: OntologyRuntime) -> RuntimeGateway:
    """构造仅暴露对外公开服务与公开柜台的受控入站网关（严禁解析出 admin）。"""

    def _resolve_public_actor(ctx: Mapping[str, Any]) -> Actor:
        caller_id = str(ctx.get("caller_id") or ctx.get("remote_addr") or "public:visitor").strip()
        return Actor(actor_id=caller_id, role="__public__", rls_tags={}, unmasked=False)

    return RuntimeGateway(runtime, resolve_actor=_resolve_public_actor, sync_agent_timeout_seconds=30.0)
