"""Unit tests for the shared session _LoopStallGuard."""

from __future__ import annotations

from olympus.session.stall_guard import (
    DEFAULT_SAFETY_MAX_STEPS,
    StallToolEvent,
    _LoopStallGuard,
    format_safety_circuit_breaker_prompt,
)


def test_stall_guard_allows_long_diverse_progress() -> None:
    guard = _LoopStallGuard()
    for step in range(40):
        decision = guard.record_step(
            [
                StallToolEvent(
                    tool_name="read_file",
                    arguments={"path": f"src/mod_{step}.py"},
                    output=f"contents of mod_{step}",
                )
            ]
        )
        assert decision.action == "continue"
    assert DEFAULT_SAFETY_MAX_STEPS >= 120


def test_stall_guard_repeated_call_pivots_once_then_halts() -> None:
    guard = _LoopStallGuard()
    ev = StallToolEvent(tool_name="list_workflows", arguments={}, output="wf-a, wf-b")

    assert guard.record_step([ev]).action == "continue"
    assert guard.record_step([ev]).action == "continue"

    pivot = guard.record_step([ev])
    assert pivot.action == "pivot"
    assert pivot.reason == "repeated_call"
    assert "PIVOT REQUIRED" in pivot.prompt_message

    halt = guard.record_step([ev])
    assert halt.action == "halt"
    assert halt.reason == "repeated_call"
    assert "STALL STOP" in halt.prompt_message
    assert "Tool step limit" not in halt.prompt_message


def test_stall_guard_repeated_call_recovers_after_pivot() -> None:
    guard = _LoopStallGuard()
    same = StallToolEvent(tool_name="read_file", arguments={"path": "a.py"}, output="alpha")

    assert guard.record_step([same]).action == "continue"
    assert guard.record_step([same]).action == "continue"
    assert guard.record_step([same]).action == "pivot"

    # Changing course with new evidence resets the active pivot episode.
    recovered = guard.record_step(
        [StallToolEvent(tool_name="read_file", arguments={"path": "b.py"}, output="beta")]
    )
    assert recovered.action == "continue"
    next_ok = guard.record_step(
        [StallToolEvent(tool_name="read_file", arguments={"path": "c.py"}, output="gamma")]
    )
    assert next_ok.action == "continue"


def test_stall_guard_repeated_error_across_different_args_pivots_then_halts() -> None:
    guard = _LoopStallGuard()
    for idx in range(2):
        res = guard.record_step(
            [
                StallToolEvent(
                    tool_name="read_file",
                    arguments={"path": f"file_{idx}.py"},
                    output="Error: no workspace directory is bound for read-only inspection.",
                )
            ]
        )
        assert res.action == "continue"

    pivot = guard.record_step(
        [
            StallToolEvent(
                tool_name="list_files",
                arguments={"path": "."},
                output="Error: no workspace directory is bound for read-only inspection.",
            )
        ]
    )
    assert pivot.action == "pivot"
    assert pivot.reason == "repeated_error"

    halt = guard.record_step(
        [
            StallToolEvent(
                tool_name="grep_search",
                arguments={"query": "main"},
                output="Error: no workspace directory is bound for read-only inspection.",
            )
        ]
    )
    assert halt.action == "halt"
    assert halt.reason == "repeated_error"


def test_stall_guard_json_error_signature_detected_for_zeus_tools() -> None:
    guard = _LoopStallGuard()
    err_json = '{"ok": false, "error": "Project not found: ghost"}'

    assert guard.record_step(
        [StallToolEvent("get_project_status", {"project": "ghost"}, err_json)]
    ).action == "continue"
    assert guard.record_step(
        [StallToolEvent("delegate_to_project", {"project": "ghost"}, err_json)]
    ).action == "continue"
    pivot = guard.record_step(
        [StallToolEvent("bind_project_context", {"project": "ghost"}, err_json)]
    )
    assert pivot.action == "pivot"
    assert pivot.reason == "repeated_error"

    halt = guard.record_step(
        [StallToolEvent("get_project_status", {"project": "ghost"}, err_json)]
    )
    assert halt.action == "halt"
    assert halt.reason == "repeated_error"


def test_stall_guard_no_progress_catches_ab_oscillation() -> None:
    guard = _LoopStallGuard()
    a = StallToolEvent(tool_name="read_file", arguments={"path": "a.py"}, output="alpha")
    b = StallToolEvent(tool_name="read_file", arguments={"path": "b.py"}, output="beta")

    # Initial reads produce new evidence.
    assert guard.record_step([a]).action == "continue"
    assert guard.record_step([b]).action == "continue"

    # Re-reading A/B alternates args (no consecutive repeat) but yields no new evidence.
    for step in range(4):
        ev = a if step % 2 == 0 else b
        assert guard.record_step([ev]).action == "continue"

    pivot = guard.record_step([a])
    assert pivot.action == "pivot"
    assert pivot.reason == "no_progress"

    halt = guard.record_step([b])
    assert halt.action == "halt"
    assert halt.reason == "no_progress"


def test_stall_guard_polling_tool_with_changing_output_does_not_false_stall() -> None:
    guard = _LoopStallGuard()
    for step in range(8):
        decision = guard.record_step(
            [
                StallToolEvent(
                    tool_name="check_workers",
                    arguments={"wait": True},
                    output=f"worker-1 running: step {step}",
                )
            ]
        )
        assert decision.action == "continue"

    # Once output freezes completely, repeated polling is detected as a stall.
    frozen = StallToolEvent(
        tool_name="check_workers",
        arguments={"wait": True},
        output="worker-1 running: step 7",
    )
    assert guard.record_step([frozen]).action == "continue"
    assert guard.record_step([frozen]).action == "pivot"
    assert guard.record_step([frozen]).action == "halt"


def test_safety_circuit_breaker_prompt_distinct_from_step_limit_wording() -> None:
    msg = format_safety_circuit_breaker_prompt(DEFAULT_SAFETY_MAX_STEPS)
    assert "SAFETY CIRCUIT-BREAKER" in msg
    assert str(DEFAULT_SAFETY_MAX_STEPS) in msg
    assert "Tool step limit" not in msg


def test_stall_guard_multiline_json_failure_distinguishes_distinct_payloads() -> None:
    guard = _LoopStallGuard()
    err_a = '{\n  "status": "failed",\n  "summary": "lint failed on a.py"\n}'
    err_b = '{\n  "status": "failed",\n  "summary": "mypy failed on b.py"\n}'
    err_c = '{\n  "status": "failed",\n  "summary": "pytest failed on c.py"\n}'

    # Distinct multiline JSON failures must not collapse onto "{" as repeated_error.
    ev_a = StallToolEvent("run_local_fast_checks", {}, err_a, ok=False)
    ev_b = StallToolEvent("run_local_fast_checks", {}, err_b, ok=False)
    ev_c = StallToolEvent("run_local_fast_checks", {}, err_c, ok=False)
    assert guard.record_step([ev_a]).action == "continue"
    assert guard.record_step([ev_b]).action == "continue"
    res3 = guard.record_step([ev_c])
    assert res3.reason != "repeated_error"

    # Repeating the exact same multiline JSON failure triggers repeated_error with readable detail.
    guard2 = _LoopStallGuard()
    assert guard2.record_step([ev_a]).action == "continue"
    assert guard2.record_step([ev_a]).action == "continue"
    pivot = guard2.record_step([ev_a])
    assert pivot.action == "pivot"
    assert pivot.reason == "repeated_error"
    assert "lint failed on a.py" in pivot.detail
    assert pivot.detail != "same tool error repeated 3 times ({)"
