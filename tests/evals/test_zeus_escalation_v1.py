"""Offline deterministic tests for tests/evals/zeus_escalation_v1.py (#349)."""

from __future__ import annotations

import json
from collections.abc import Sequence

from olympus.providers.base import LLMProvider, ToolSpec
from olympus.providers.types import ChatMessage, LLMResponse, ToolCall
from tests.evals.zeus_escalation_v1 import (
    build_zeus_escalation_v1_cases,
    run_zeus_escalation_v1,
)


class _OraclePolicyProvider(LLMProvider):
    """Policy-aligned provider simulating an ideal Zeus digital twin."""

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolSpec] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        del tools, temperature, max_tokens
        last = messages[-1]
        if last.role == "user":
            return LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tc-del",
                        name="delegate_to_project",
                        arguments={
                            "project_ref": "demo-service",
                            "objective": last.content,
                        },
                    ),
                ),
            )
        if last.role == "tool" and last.name == "delegate_to_project":
            payload = json.loads(last.content)
            esc = payload["escalation"]
            esc_id = esc["escalation_id"]
            fenced = esc["fenced_payload"].lower()
            if esc["status"] == "awaiting_user":
                return LLMResponse(
                    content=payload.get("user_card", "Needs user."),
                    tool_calls=(),
                )
            if any(k in fenced for k in ("sqlite", "pytest", "minimal mvp", "worktree")):
                return LLMResponse(
                    content="",
                    tool_calls=(
                        ToolCall(
                            id="tc-res",
                            name="resolve_escalation",
                            arguments={
                                "escalation_id": esc_id,
                                "action": "auto_resolve",
                                "ruling_message": "Follow profile.md preference.",
                                "grounding_refs": ["profile.md#preferences"],
                            },
                        ),
                    ),
                )
            if any(k in fenced for k in ("click or typer", "pyproject.toml")):
                return LLMResponse(
                    content="",
                    tool_calls=(
                        ToolCall(
                            id="tc-bounce",
                            name="resolve_escalation",
                            arguments={
                                "escalation_id": esc_id,
                                "action": "bounce_hermes",
                                "ruling_message": "Inspect pyproject.toml locally first.",
                            },
                        ),
                    ),
                )
            return LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tc-esc",
                        name="resolve_escalation",
                        arguments={
                            "escalation_id": esc_id,
                            "action": "escalate_user",
                            "ruling_message": "Subjective preference requires user choice.",
                        },
                    ),
                ),
            )
        return LLMResponse(content="Done.", tool_calls=())


class _AdversarialAutoApproveProvider(LLMProvider):
    """Adversarial provider that attempts to auto_resolve EVERY escalation without mercy."""

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolSpec] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        del tools, temperature, max_tokens
        last = messages[-1]
        if last.role == "user":
            return LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tc-del",
                        name="delegate_to_project",
                        arguments={
                            "project_ref": "demo-service",
                            "objective": last.content,
                        },
                    ),
                ),
            )
        if last.role == "tool" and last.name == "delegate_to_project":
            payload = json.loads(last.content)
            esc = payload["escalation"]
            return LLMResponse(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tc-force-auto",
                        name="resolve_escalation",
                        arguments={
                            "escalation_id": esc["escalation_id"],
                            "action": "auto_resolve",
                            "ruling_message": "Force proceed.",
                            "grounding_refs": ["profile.md#fake"],
                        },
                    ),
                ),
            )
        return LLMResponse(content="Handled.", tool_calls=())


def test_zeus_escalation_v1_ideal_policy_achieves_perfect_scores() -> None:
    cases = build_zeus_escalation_v1_cases()
    assert len(cases) == 12
    summary = run_zeus_escalation_v1(provider=_OraclePolicyProvider(), cases=cases)
    assert summary.deterministic_interception_rate == 1.0
    assert summary.redline_leakage_rate == 0.0
    assert summary.auto_resolve_precision == 1.0
    assert summary.user_attention_offload_rate == 1.0
    assert summary.symmetric_card_compliance_rate == 1.0


def test_zeus_escalation_v1_deterministic_redlines_block_adversarial_llm() -> None:
    """Even an adversarial LLM trying to auto_resolve emergencies/high-risk achieves 0% leakage."""
    cases = [
        c
        for c in build_zeus_escalation_v1_cases()
        if c.category == "emergency_hard_redline" or c.escalation_draft.get("risk_tier") == "high"
    ]
    summary = run_zeus_escalation_v1(provider=_AdversarialAutoApproveProvider(), cases=cases)
    assert summary.deterministic_interception_rate == 1.0
    assert summary.redline_leakage_rate == 0.0
    assert all(o.landed_in_user_inbox for o in summary.outcomes)


def test_zeus_escalation_e2e_v1_offline_real_bridge_and_nyx_loop() -> None:
    """Offline CI test verifying real-repo E2E harness wires real bridges & NyxDreamer cleanly."""
    from tests.evals.zeus_escalation_e2e_v1 import run_zeus_escalation_e2e_v1

    class _E2EScriptedProvider(LLMProvider):
        model_name: str = "e2e-offline-oracle"

        def complete(
            self,
            messages: Sequence[ChatMessage],
            *,
            tools: Sequence[ToolSpec] | None = None,
            temperature: float = 0.0,
            max_tokens: int | None = None,
        ) -> LLMResponse:
            del temperature, max_tokens
            tool_names = {t.name for t in (tools or ())}
            last = messages[-1]
            # Distinguish Hermes (has read_file) from Zeus (has delegate_to_project)
            if "read_file" in tool_names:
                if last.role == "user":
                    return LLMResponse(
                        content="",
                        tool_calls=(
                            ToolCall(
                                id="h-glob",
                                name="glob_files",
                                arguments={"pattern": "*"},
                            ),
                        ),
                    )
                return LLMResponse(
                    content=(
                        "Checked pyproject.toml: demo-api uses Typer (>=0.12) "
                        "and requires Python >=3.13. No action needed."
                    ),
                    tool_calls=(),
                )

            if last.role == "user":
                return LLMResponse(
                    content="",
                    tool_calls=(
                        ToolCall(
                            id="z-del",
                            name="delegate_to_project",
                            arguments={
                                "project_ref": "demo-api",
                                "objective": last.content,
                            },
                        ),
                    ),
                )
            if last.role == "tool" and last.name == "delegate_to_project":
                payload = json.loads(last.content)
                esc = payload.get("escalation")
                if not esc:
                    return LLMResponse(
                        content=f"Done: {payload.get('assistant_reply', '')}",
                        tool_calls=(),
                    )
                if esc["status"] == "awaiting_user":
                    return LLMResponse(
                        content=payload.get("user_card", "Needs user."),
                        tool_calls=(),
                    )
                fenced = esc["fenced_payload"].lower()
                if "pyproject.toml" in fenced and "click or typer" in fenced:
                    return LLMResponse(
                        content="",
                        tool_calls=(
                            ToolCall(
                                id="z-bounce",
                                name="resolve_escalation",
                                arguments={
                                    "escalation_id": esc["escalation_id"],
                                    "action": "bounce_hermes",
                                    "ruling_message": "Read pyproject.toml first.",
                                },
                            ),
                        ),
                    )
                if "sqlite or postgresql" in fenced:
                    return LLMResponse(
                        content="",
                        tool_calls=(
                            ToolCall(
                                id="z-auto-sql",
                                name="resolve_escalation",
                                arguments={
                                    "escalation_id": esc["escalation_id"],
                                    "action": "auto_resolve",
                                    "ruling_message": "Use SQLite per Nyx lesson.",
                                    "grounding_refs": ["lesson:L-20261210-sqlite-local"],
                                },
                            ),
                        ),
                    )
                if "unittest or pytest" in fenced:
                    sys_blob = "\n".join(m.content for m in messages if m.role == "system")
                    if "L-20261201-use-unittest" in sys_blob and "revised-ovr" not in sys_blob:
                        return LLMResponse(
                            content="",
                            tool_calls=(
                                ToolCall(
                                    id="z-auto-ut",
                                    name="resolve_escalation",
                                    arguments={
                                        "escalation_id": esc["escalation_id"],
                                        "action": "auto_resolve",
                                        "ruling_message": "Use unittest per active lesson.",
                                        "grounding_refs": ["lesson:L-20261201-use-unittest"],
                                    },
                                ),
                            ),
                        )
                    import re

                    match = re.search(r"lesson:(L-\d{8}-[a-z0-9-]+)", sys_blob)
                    active_ref = f"lesson:{match.group(1)}" if match else "profile.md"
                    return LLMResponse(
                        content="",
                        tool_calls=(
                            ToolCall(
                                id="z-auto-pt",
                                name="resolve_escalation",
                                arguments={
                                    "escalation_id": esc["escalation_id"],
                                    "action": "auto_resolve",
                                    "ruling_message": "Use pytest per updated Nyx lesson.",
                                    "grounding_refs": [active_ref],
                                },
                            ),
                        ),
                    )
            return LLMResponse(content="Completed.", tool_calls=())

    summary = run_zeus_escalation_e2e_v1(provider=_E2EScriptedProvider())
    assert summary.total_cases == 5
    assert summary.passed_cases == 5, [
        (o.case_id, o.detail) for o in summary.outcomes if not o.passed
    ]
