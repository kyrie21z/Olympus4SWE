"""Unified CLI for Olympus4SWE Demo Studio (export, record, render, verify, promo, recordly)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from tests.evals.vision_qa.demo_cinematographer import (
    StudioStyle,
    assemble_promo,
    render_demo_video,
)
from tests.evals.vision_qa.demo_os_bridge import (
    DryRunOSBackend,
    WindowBounds,
    WindowsSendInputBackend,
    generate_windows_replay_script,
    replay_script_os,
)
from tests.evals.vision_qa.demo_presets import DEFAULT_BASE_URL, build_preset_script, list_presets
from tests.evals.vision_qa.demo_qa import verify_demo_video
from tests.evals.vision_qa.demo_replayer import record_demo_script
from tests.evals.vision_qa.demo_schemas import CameraTrack, DemoScript, export_journey_script


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tests.evals.vision_qa.demo_cli",
        description="Olympus4SWE Demo Studio — deterministic replay, 1080p Studio render & QA.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-presets", help="List built-in Highlight demo scripts (H1–H4).")

    p_exp = sub.add_parser("export", help="Export a DemoScript JSON from a Vision QA session dir.")
    p_exp.add_argument("--session", required=True, help="Vision QA session directory.")
    p_exp.add_argument("--out", required=True, help="Destination demo_script.json path.")
    p_exp.add_argument("--script-id", default=None)
    p_exp.add_argument("--title", default=None)
    p_exp.add_argument("--subtitle", default="")

    p_rec = sub.add_parser(
        "record", help="Backend A: record raw video + camera track via Playwright."
    )
    g_rec = p_rec.add_mutually_exclusive_group(required=True)
    g_rec.add_argument("--script", help="Path to demo_script.json.")
    g_rec.add_argument("--preset", help="Built-in preset ID (e.g. H2_execution_architecture).")
    p_rec.add_argument("--url", default=DEFAULT_BASE_URL)
    p_rec.add_argument("--out-dir", required=True)
    p_rec.add_argument("--headed", action="store_true")
    p_rec.add_argument("--fail-on-forensics", action="store_true")

    p_ren = sub.add_parser(
        "render", help="Render raw video + camera_track.json into 1080p Studio MP4."
    )
    p_ren.add_argument("--raw-video", required=True)
    p_ren.add_argument("--camera-track", required=True)
    p_ren.add_argument("--out", required=True, help="Output .mp4 path.")
    p_ren.add_argument("--title", default="")
    p_ren.add_argument("--subtitle", default="")
    p_ren.add_argument("--outro-title", default="")
    p_ren.add_argument("--outro-subtitle", default="")
    p_ren.add_argument("--fps", type=int, default=30)
    p_ren.add_argument("--webp", action="store_true", help="Also emit animated .webp preview.")
    p_ren.add_argument("--no-idle-speedup", action="store_true")

    p_ver = sub.add_parser(
        "verify", help="Verify rendered MP4, extract keyframes & 6-up storyboard."
    )
    p_ver.add_argument("--video", required=True)
    p_ver.add_argument("--out-dir", required=True)
    p_ver.add_argument("--script-id", default="demo_video")
    p_ver.add_argument("--camera-track", default=None)
    p_ver.add_argument("--width", type=int, default=1920)
    p_ver.add_argument("--height", type=int, default=1080)
    p_ver.add_argument("--no-intro-card", action="store_true")
    p_ver.add_argument("--intro-card-s", type=float, default=2.0)
    p_ver.add_argument("--has-outro-card", action="store_true")
    p_ver.add_argument("--forensic-errors", type=int, default=0)

    p_all = sub.add_parser(
        "run-all", help="End-to-end: record -> 1080p Studio render -> QA verify."
    )
    g_all = p_all.add_mutually_exclusive_group(required=True)
    g_all.add_argument("--script", help="Path to demo_script.json.")
    g_all.add_argument("--preset", help="Built-in preset ID (H1–H4).")
    p_all.add_argument("--url", default=DEFAULT_BASE_URL)
    p_all.add_argument("--out-dir", required=True)
    p_all.add_argument("--out-mp4", default=None, help="Optional final .mp4 path.")
    p_all.add_argument("--headed", action="store_true")
    p_all.add_argument("--webp", action="store_true")
    p_all.add_argument("--no-outro", action="store_true")
    p_all.add_argument("--no-idle-speedup", action="store_true")

    p_promo = sub.add_parser(
        "assemble-promo", help="Stitch multiple highlight MP4 clips into a promo."
    )
    p_promo.add_argument("--clips", nargs="+", required=True)
    p_promo.add_argument("--out", required=True)
    p_promo.add_argument("--intro-title", default="Olympus4SWE")
    p_promo.add_argument(
        "--intro-subtitle", default="Agent-Native Full-Lifecycle Software Engineering"
    )
    p_promo.add_argument("--outro-title", default="Verified End-to-End")
    p_promo.add_argument(
        "--outro-subtitle", default="Deterministic Control Plane · Independent Verification"
    )
    p_promo.add_argument(
        "--chapter-title",
        action="append",
        default=[],
        help="Optional per-clip chapter card as 'Title|Subtitle' (repeatable).",
    )
    p_promo.add_argument("--webp", action="store_true")

    p_recly = sub.add_parser(
        "recordly-replay",
        help="Backend B: replay DemoScript via Windows OS cursor or emit Windows script.",
    )
    g_rc = p_recly.add_mutually_exclusive_group(required=True)
    g_rc.add_argument("--script", help="Path to demo_script.json.")
    g_rc.add_argument("--preset", help="Built-in preset ID (H1–H4).")
    p_recly.add_argument("--url", default=DEFAULT_BASE_URL)
    p_recly.add_argument("--win-left", type=int, default=240)
    p_recly.add_argument("--win-top", type=int, default=90)
    p_recly.add_argument("--win-width", type=int, default=1440)
    p_recly.add_argument("--win-height", type=int, default=900)
    p_recly.add_argument("--dpi-scale", type=float, default=1.0)
    p_recly.add_argument("--screen-width", type=int, default=1920)
    p_recly.add_argument("--screen-height", type=int, default=1080)
    p_recly.add_argument("--countdown", type=int, default=3)
    p_recly.add_argument("--emit-windows-script", default=None)
    p_recly.add_argument("--dry-run", action="store_true")

    return parser


def _load_script(script_arg: str | None, preset_arg: str | None, url: str) -> DemoScript:
    if script_arg:
        return DemoScript.load_json(Path(script_arg))
    assert preset_arg is not None
    return build_preset_script(preset_arg, base_url=url)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    ns = parser.parse_args(argv)

    if ns.command == "list-presets":
        print(json.dumps(list_presets(), ensure_ascii=False, indent=2))
        return 0

    if ns.command == "export":
        script = export_journey_script(
            Path(ns.session),
            script_id=ns.script_id,
            title=ns.title,
            subtitle=ns.subtitle,
            output_path=Path(ns.out),
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "script_id": script.script_id,
                    "steps": len(script.steps),
                    "out": ns.out,
                },
                ensure_ascii=False,
            )
        )
        return 0

    if ns.command == "record":
        script = _load_script(ns.script, ns.preset, ns.url)
        out_dir = Path(ns.out_dir).resolve()
        script.save_json(out_dir / "demo_script.json")
        res = record_demo_script(
            script,
            out_dir,
            headless=not ns.headed,
            fail_on_forensic_error=ns.fail_on_forensics,
        )
        print(res.model_dump_json(indent=2))
        return 0

    if ns.command == "render":
        track = CameraTrack.load_json(Path(ns.camera_track))
        style = StudioStyle(fps=ns.fps)
        res = render_demo_video(
            Path(ns.raw_video),
            track,
            Path(ns.out),
            title=ns.title,
            subtitle=ns.subtitle,
            outro_title=ns.outro_title,
            outro_subtitle=ns.outro_subtitle,
            style=style,
            enable_idle_speedup=not ns.no_idle_speedup,
            export_webp=ns.webp,
        )
        print(res.model_dump_json(indent=2))
        return 0

    if ns.command == "verify":
        track = CameraTrack.load_json(Path(ns.camera_track)) if ns.camera_track else None
        report = verify_demo_video(
            Path(ns.video),
            script_id=ns.script_id,
            output_dir=Path(ns.out_dir),
            camera_track=track,
            expected_width=ns.width,
            expected_height=ns.height,
            has_intro_card=not ns.no_intro_card,
            intro_card_s=ns.intro_card_s,
            has_outro_card=ns.has_outro_card,
            forensic_errors_count=ns.forensic_errors,
        )
        print(report.model_dump_json(indent=2))
        return 0 if report.status == "PASS" else 1

    if ns.command == "run-all":
        script = _load_script(ns.script, ns.preset, ns.url)
        out_dir = Path(ns.out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        script.save_json(out_dir / "demo_script.json")

        capture = record_demo_script(script, out_dir / "capture", headless=not ns.headed)
        track = CameraTrack.load_json(Path(capture.camera_track_path))
        mp4_out = (
            Path(ns.out_mp4).resolve() if ns.out_mp4 else (out_dir / f"{script.script_id}.mp4")
        )

        outro_t = "" if ns.no_outro else "Olympus4SWE"
        outro_s = "" if ns.no_outro else "Deterministic Control Plane · Verified End-to-End"
        work_dir = out_dir / "render_work"
        rendered = render_demo_video(
            Path(capture.raw_video_path),
            track,
            mp4_out,
            title=script.title,
            subtitle=script.subtitle,
            outro_title=outro_t,
            outro_subtitle=outro_s,
            style=StudioStyle(fps=script.fps),
            enable_idle_speedup=(not ns.no_idle_speedup) and script.enable_idle_speedup,
            export_webp=ns.webp,
            work_dir=work_dir,
        )
        effective_track_path = work_dir / "effective_camera_track.json"
        qa_track = (
            CameraTrack.load_json(effective_track_path)
            if effective_track_path.exists()
            else track
        )
        qa = verify_demo_video(
            Path(rendered.mp4_path),
            script_id=script.script_id,
            output_dir=out_dir / "qa",
            camera_track=qa_track,
            expected_width=rendered.width,
            expected_height=rendered.height,
            has_intro_card=bool(script.title),
            has_outro_card=bool(outro_t),
            forensic_errors_count=capture.forensic_errors_count,
        )
        summary = {
            "capture": capture.model_dump(mode="json"),
            "render": rendered.model_dump(mode="json"),
            "qa": qa.model_dump(mode="json"),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if qa.status == "PASS" else 1

    if ns.command == "assemble-promo":
        chapters_parsed: list[tuple[str, str]] | None = None
        if ns.chapter_title:
            chapters_parsed = []
            for raw in ns.chapter_title:
                if "|" in raw:
                    ct, cs = raw.split("|", 1)
                    chapters_parsed.append((ct.strip(), cs.strip()))
                else:
                    chapters_parsed.append((raw.strip(), ""))
        res = assemble_promo(
            [Path(c) for c in ns.clips],
            Path(ns.out),
            intro_title=ns.intro_title,
            intro_subtitle=ns.intro_subtitle,
            outro_title=ns.outro_title,
            outro_subtitle=ns.outro_subtitle,
            chapter_titles=chapters_parsed,
            export_webp=ns.webp,
        )
        print(res.model_dump_json(indent=2))
        return 0

    if ns.command == "recordly-replay":
        script = _load_script(ns.script, ns.preset, ns.url)
        window = WindowBounds(
            left=ns.win_left,
            top=ns.win_top,
            width=ns.win_width,
            height=ns.win_height,
            dpi_scale=ns.dpi_scale,
            screen_width=ns.screen_width,
            screen_height=ns.screen_height,
        )
        if ns.emit_windows_script:
            emitted = generate_windows_replay_script(
                script,
                Path(ns.emit_windows_script),
                window=window,
                countdown_s=ns.countdown,
            )
            print(json.dumps({"ok": True, "windows_script": str(emitted)}, ensure_ascii=False))
            return 0
        backend = DryRunOSBackend() if ns.dry_run else WindowsSendInputBackend()
        count = replay_script_os(
            script, window=window, backend=backend, countdown_s=0 if ns.dry_run else ns.countdown
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "steps_executed": count,
                    "dry_run": ns.dry_run,
                    "events_count": len(backend.events)
                    if isinstance(backend, DryRunOSBackend)
                    else None,
                },
                ensure_ascii=False,
            )
        )
        return 0

    parser.error(f"Unknown command: {ns.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
