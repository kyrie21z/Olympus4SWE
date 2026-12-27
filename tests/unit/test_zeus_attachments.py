"""Unit & API tests for Zeus image attachments and dual-track CLI/RPC forwarding."""

from __future__ import annotations

import base64
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from olympus.core.contracts import ZeusAttachment
from olympus.core.global_store import GlobalStore
from olympus.core.store import RunStore
from olympus.harness.codebuddy import _CodeBuddyTurn
from olympus.harness.driver import (
    DriverImage,
    DriverTurnRequest,
    encode_driver_images_for_rpc,
    format_prompt_with_images,
)
from olympus.harness.opencode import _OpenCodeTurn
from olympus.harness.pi import _PiTurn
from olympus.harness.zcode import _ZCodeTurn
from olympus.session.attachments import (
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENTS_PER_MESSAGE,
    AttachmentNotFoundError,
    AttachmentTooLargeError,
    AttachmentValidationError,
    ZeusAttachmentStore,
    parse_multipart_first_file,
    sniff_image_magic,
)
from olympus.web.server import AriadneApp, create_fastapi_app
from olympus.web.zeus_schemas import SendZeusMessageRequest, SteerZeusThreadRequest

# Minimal valid image byte fixtures for all 4 allowed formats.
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)
_JPEG_MIN = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_GIF_MIN = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
    b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)
_WEBP_MIN = (
    b"RIFF\x1a\x00\x00\x00WEBPVP8 \x0e\x00\x00\x000\x01\x00\x9d\x01*"
    b"\x01\x00\x01\x00\x02\x004%\xa4\x00\x03p\x00\xfe\xfb\xfdP\x00"
)


# ---------------------------------------------------------------------------
# 1. Magic-byte sniffing & validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected_mime", "expected_ext"),
    [
        (_PNG_1X1, "image/png", "png"),
        (_JPEG_MIN, "image/jpeg", "jpg"),
        (_GIF_MIN, "image/gif", "gif"),
        (_WEBP_MIN, "image/webp", "webp"),
    ],
)
def test_sniff_image_magic_accepts_allowed_formats(
    payload: bytes, expected_mime: str, expected_ext: str
) -> None:
    mime, ext = sniff_image_magic(payload)
    assert mime == expected_mime
    assert ext == expected_ext


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
        b"<?xml version='1.0'?><svg></svg>",
        b"<html><body>not an image</body></html>",
        b"RIFF\x00\x00\x00\x00WAVEfmt ",
        b"not-a-png-header-at-all",
    ],
)
def test_sniff_image_magic_rejects_svg_and_spoofed_payloads(payload: bytes) -> None:
    with pytest.raises(AttachmentValidationError):
        sniff_image_magic(payload)


# ---------------------------------------------------------------------------
# 2. Storage lifecycle, path/symlink guards, limits, and TTL cleanup
# ---------------------------------------------------------------------------


def test_attachment_store_pending_claim_and_idempotency(tmp_path: Path) -> None:
    store = ZeusAttachmentStore(tmp_path)
    saved = store.save_pending(_PNG_1X1, filename="Screenshot 2026.png")
    assert saved.attachment_id.startswith("pending-")
    assert saved.attachment_id.endswith(".png")
    assert saved.mime_type == "image/png"
    assert saved.size_bytes == len(_PNG_1X1)
    assert (store.root_dir / saved.attachment_id).is_file()

    claimed = store.claim_attachments("zeus_thread_42", [(saved.attachment_id, saved.name)])
    assert len(claimed) == 1
    att, abs_path = claimed[0]
    assert att.attachment_id.startswith("zeus_thread_42-")
    assert att.attachment_id.endswith(".png")
    assert abs_path.is_file()
    assert not (store.root_dir / saved.attachment_id).exists()

    # Re-claiming for the same thread is idempotent.
    reclaimed = store.claim_attachments("zeus_thread_42", [(att.attachment_id, att.name)])
    assert reclaimed[0][0].attachment_id == att.attachment_id
    assert reclaimed[0][1] == abs_path

    # Re-claiming from a different thread is rejected.
    with pytest.raises(AttachmentValidationError, match="another thread"):
        store.claim_attachments("zeus_other_thread", [(att.attachment_id, att.name)])


def test_attachment_store_blocks_traversal_null_bytes_and_symlinks(tmp_path: Path) -> None:
    store = ZeusAttachmentStore(tmp_path)
    store.save_pending(_PNG_1X1, filename="ok.png")

    for bad_id in [
        "",
        "../secret.png",
        "pending-" + "a" * 32 + ".png\x00.txt",
        "subdir/pending-" + "a" * 32 + ".png",
        "pending-" + "a" * 32 + ".svg",
        "not-a-valid-id.png",
    ]:
        with pytest.raises(AttachmentValidationError):
            store.read_attachment(bad_id)

    # Create a symlink inside attachments/ pointing to an external PNG file.
    outside_png = tmp_path / "outside.png"
    outside_png.write_bytes(_PNG_1X1)
    evil_id = f"pending-{'f' * 32}.png"
    (store.root_dir / evil_id).symlink_to(outside_png)
    with pytest.raises(AttachmentValidationError, match="Symlink"):
        store.read_attachment(evil_id)
    with pytest.raises(AttachmentValidationError, match="Symlink"):
        store.claim_attachments("zeus_1", [(evil_id, "evil.png")])

    # Missing file returns AttachmentNotFoundError.
    with pytest.raises(AttachmentNotFoundError):
        store.read_attachment(f"pending-{'0' * 32}.png")


def test_attachment_store_enforces_size_and_count_limits(tmp_path: Path) -> None:
    store = ZeusAttachmentStore(tmp_path)
    oversized_chunks = [_PNG_1X1, b"\x00" * MAX_ATTACHMENT_BYTES]
    with pytest.raises(AttachmentTooLargeError):
        store.save_pending(oversized_chunks, filename="huge.png")
    # Failed stream must clean up its .part file.
    assert list(store.root_dir.glob("*.part")) == []

    saved = [
        store.save_pending(_PNG_1X1, filename=f"img-{i}.png")
        for i in range(MAX_ATTACHMENTS_PER_MESSAGE + 1)
    ]
    with pytest.raises(AttachmentValidationError, match=str(MAX_ATTACHMENTS_PER_MESSAGE)):
        store.claim_attachments(
            "zeus_limit", [(item.attachment_id, item.name) for item in saved]
        )


def test_attachment_store_cleanup_expired(tmp_path: Path) -> None:
    store = ZeusAttachmentStore(tmp_path)
    fresh_pending = store.save_pending(_PNG_1X1, filename="fresh.png")
    stale_pending = store.save_pending(_PNG_1X1, filename="stale.png")
    claimed_seed = store.save_pending(_PNG_1X1, filename="claimed.png")
    claimed_att, claimed_path = store.claim_attachments(
        "zeus_keep", [(claimed_seed.attachment_id, claimed_seed.name)]
    )[0]

    stale_part = store.root_dir / ".old-upload.part"
    stale_part.write_bytes(b"partial")
    fresh_part = store.root_dir / ".fresh-upload.part"
    fresh_part.write_bytes(b"partial")

    now = time.time()
    os.utime(stale_part, (now - 7200, now - 7200))
    os.utime(fresh_part, (now - 10, now - 10))
    os.utime(store.root_dir / stale_pending.attachment_id, (now - 90000, now - 90000))
    os.utime(claimed_path, (now - 200000, now - 200000))

    removed = store.cleanup_expired(now=now)
    assert removed == 2
    assert not stale_part.exists()
    assert not (store.root_dir / stale_pending.attachment_id).exists()
    assert fresh_part.is_file()
    assert (store.root_dir / fresh_pending.attachment_id).is_file()
    assert (store.root_dir / claimed_att.attachment_id).is_file()


def test_parse_multipart_first_file() -> None:
    boundary = "----OlympusBoundary7MA4YWxkTrZu0gW"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="clip.png"\r\n'
        f"Content-Type: image/png\r\n\r\n"
    ).encode() + _PNG_1X1 + f"\r\n--{boundary}--\r\n".encode()
    raw, filename = parse_multipart_first_file(
        body, f"multipart/form-data; boundary={boundary}"
    )
    assert raw == _PNG_1X1
    assert filename == "clip.png"


# ---------------------------------------------------------------------------
# 3. Dual-track driver forwarding (path-text fallback + Pi RPC images)
# ---------------------------------------------------------------------------


def test_format_prompt_with_images_and_idempotency(tmp_path: Path) -> None:
    img_path = tmp_path / "shot.png"
    img_path.write_bytes(_PNG_1X1)
    img = DriverImage(path=img_path, mime_type="image/png", name='bug "1".png')

    rendered = format_prompt_with_images("Check this error", [img])
    expected_note = f'[Attached image "bug 1.png" is saved at: {img_path.resolve()}]'
    assert rendered == f"Check this error\n\n{expected_note}"
    # Calling twice never duplicates the attachment note.
    assert format_prompt_with_images(rendered, [img]) == rendered


def test_pi_driver_rpc_prompt_steer_and_follow_up_include_images(tmp_path: Path) -> None:
    img1 = tmp_path / "a.png"
    img2 = tmp_path / "b.jpg"
    img1.write_bytes(_PNG_1X1)
    img2.write_bytes(_JPEG_MIN)
    driver_img1 = DriverImage(path=img1, mime_type="image/png", name="a.png")
    driver_img2 = DriverImage(path=img2, mime_type="image/jpeg", name="b.jpg")

    request = DriverTurnRequest(
        workspace_path=tmp_path,
        env_root=tmp_path,
        system_prompt="",
        user_prompt="Analyze screenshot",
        actor="zeus",
        images=[driver_img1],
    )
    turn = _PiTurn(
        request=request,
        binary="pi",
        supports_rpc=True,
        store=None,
        run_id=None,
        cancel_grace_seconds=1.0,
        term_grace_seconds=1.0,
        scope_guard_path=tmp_path / "missing-guard.ts",
        emit=None,
    )
    written: list[dict[str, Any]] = []
    turn._write_command = lambda payload, **_: (written.append(payload) or True)  # type: ignore[method-assign]

    turn._send_prompt()
    assert len(written) == 1
    prompt_cmd = written[0]
    assert prompt_cmd["type"] == "prompt"
    assert f'[Attached image "a.png" is saved at: {img1.resolve()}]' in prompt_cmd["message"]
    assert prompt_cmd["images"] == [
        {
            "type": "image",
            "data": base64.b64encode(_PNG_1X1).decode("ascii"),
            "mimeType": "image/png",
        }
    ]

    assert turn.steer("Look at this second one", source="user_web", images=[driver_img2]) is True
    steer_cmd = written[1]
    assert steer_cmd["type"] == "steer"
    assert f'[Attached image "b.jpg" is saved at: {img2.resolve()}]' in steer_cmd["message"]
    assert steer_cmd["images"] == [
        {
            "type": "image",
            "data": base64.b64encode(_JPEG_MIN).decode("ascii"),
            "mimeType": "image/jpeg",
        }
    ]

    assert turn.follow_up("", source="user_web", images=[driver_img1]) is True
    fu_cmd = written[2]
    assert fu_cmd["type"] == "follow_up"
    assert f'[Attached image "a.png" is saved at: {img1.resolve()}]' in fu_cmd["message"]
    assert fu_cmd["images"][0]["mimeType"] == "image/png"


def test_cli_drivers_inject_path_fallback_and_native_file_flags(tmp_path: Path) -> None:
    img_path = tmp_path / "trace.png"
    img_path.write_bytes(_PNG_1X1)
    img = DriverImage(path=img_path, mime_type="image/png", name="trace.png")
    expected_note = f'[Attached image "trace.png" is saved at: {img_path.resolve()}]'

    req = DriverTurnRequest(
        workspace_path=tmp_path,
        env_root=tmp_path,
        system_prompt="",
        user_prompt="Fix layout",
        actor="zeus",
        images=[img],
    )

    # Pi non-RPC CLI mode adds @path and text fallback.
    pi_cli = _PiTurn(
        request=req,
        binary="pi",
        supports_rpc=False,
        store=None,
        run_id=None,
        cancel_grace_seconds=1.0,
        term_grace_seconds=1.0,
        scope_guard_path=tmp_path / "missing-guard.ts",
        emit=None,
    )
    pi_cmd = pi_cli._build_command()
    assert f"@{img_path.resolve()}" in pi_cmd
    assert expected_note in pi_cmd[-1]

    # OpenCode adds --file and text fallback.
    oc_turn = _OpenCodeTurn(
        request=req,
        binary="opencode",
        store=None,
        run_id=None,
        provider=None,
        context_window=None,
        cancel_grace_seconds=1.0,
        term_grace_seconds=1.0,
        on_event=None,
    )
    oc_cmd = oc_turn._build_command()
    assert "--file" in oc_cmd
    assert str(img_path.resolve()) in oc_cmd
    assert expected_note in oc_cmd[-1]

    # CodeBuddy and ZCode receive universal path-text fallback.
    cb_turn = _CodeBuddyTurn(
        request=req,
        binary="codebuddy",
        store=None,
        run_id=None,
        context_window=None,
        cancel_grace_seconds=1.0,
        term_grace_seconds=1.0,
        on_event=None,
    )
    assert expected_note in cb_turn._build_command()[-1]

    zc_turn = _ZCodeTurn(
        request=req,
        binary="zcode",
        supports_stream_json=True,
        store=None,
        run_id=None,
        context_window=None,
        cancel_grace_seconds=1.0,
        term_grace_seconds=1.0,
        on_event=None,
    )
    assert expected_note in zc_turn._prompt_text()

    # Symlink images are ignored by RPC encoder.
    sym = tmp_path / "sym.png"
    sym.symlink_to(img_path)
    assert encode_driver_images_for_rpc([DriverImage(path=sym, mime_type="image/png")]) == []


# ---------------------------------------------------------------------------
# 4. GlobalStore migration & Zeus Web API integration
# ---------------------------------------------------------------------------


def test_global_store_persists_message_attachments(tmp_path: Path) -> None:
    store = GlobalStore(tmp_path / "global.sqlite")
    thread = store.get_or_create_zeus_thread(title="Attachments")
    att = ZeusAttachment(
        attachment_id=f"zeus_t-{'a' * 32}.png",
        name="ui.png",
        mime_type="image/png",
        size_bytes=len(_PNG_1X1),
        url=f"/api/zeus/attachments/zeus_t-{'a' * 32}.png",
    )
    msg = store.append_zeus_message(
        thread_id=thread.thread_id,
        role="user",
        content="See attached",
        attachments=[att],
    )
    assert len(msg.attachments) == 1
    assert msg.attachments[0].attachment_id == att.attachment_id

    listed = store.list_zeus_messages(thread.thread_id)
    assert len(listed) == 1
    assert listed[0].attachments[0].name == "ui.png"


def test_zeus_attachment_http_endpoints_and_message_echo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    olympus_home = tmp_path / "home"
    monkeypatch.setenv("OLYMPUS_HOME", str(olympus_home))
    store = RunStore(tmp_path / ".olympus" / "state.db")
    app = create_fastapi_app(
        AriadneApp(store=store, workspace_root=tmp_path, olympus_home=olympus_home)
    )
    client = TestClient(app)

    # 1) Raw binary upload succeeds and serves with security headers.
    up_resp = client.post(
        "/api/zeus/attachments",
        content=_PNG_1X1,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Attachment-Name": "pasted-shot.png",
        },
    )
    assert up_resp.status_code == 200
    body = up_resp.json()
    assert body["ok"] is True
    att = body["attachment"]
    assert att["attachment_id"].startswith("pending-")
    assert att["mime_type"] == "image/png"
    assert att["name"] == "pasted-shot.png"

    get_resp = client.get(att["url"])
    assert get_resp.status_code == 200
    assert get_resp.content == _PNG_1X1
    assert get_resp.headers["content-type"] == "image/png"
    assert get_resp.headers["x-content-type-options"] == "nosniff"
    assert "private" in get_resp.headers["cache-control"]
    assert "sandbox" in get_resp.headers["content-security-policy"]

    # 2) Multipart upload also works.
    boundary = "----TestMultipartBoundary"
    mp_body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="photo.jpg"\r\n'
        f"Content-Type: image/png\r\n\r\n"
    ).encode() + _JPEG_MIN + f"\r\n--{boundary}--\r\n".encode()
    mp_resp = client.post(
        "/api/zeus/attachments",
        content=mp_body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert mp_resp.status_code == 200
    # Magic bytes win over client-claimed image/png.
    assert mp_resp.json()["attachment"]["mime_type"] == "image/jpeg"
    assert mp_resp.json()["attachment"]["attachment_id"].endswith(".jpg")

    # 3) SVG upload is rejected with 400.
    svg_resp = client.post(
        "/api/zeus/attachments",
        content=b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
        headers={"Content-Type": "image/svg+xml", "X-Attachment-Name": "xss.svg"},
    )
    assert svg_resp.status_code == 400

    # 4) Oversized upload is rejected with 413.
    big_resp = client.post(
        "/api/zeus/attachments",
        content=_PNG_1X1 + (b"\x00" * MAX_ATTACHMENT_BYTES),
        headers={"Content-Type": "image/png"},
    )
    assert big_resp.status_code == 413

    # 5) Path traversal GET is rejected with 400 or 404.
    trav_resp = client.get("/api/zeus/attachments/..%2Fsecret.png")
    assert trav_resp.status_code in (400, 404)

    # 6) Send message with attachment (and verify backward-compatible plain-text schemas).
    assert SendZeusMessageRequest(message="plain").attachments == []
    assert SteerZeusThreadRequest(message="plain").attachments == []

    thread_resp = client.post("/api/zeus/threads", json={"title": "Image Thread"})
    assert thread_resp.status_code == 200
    thread_id = thread_resp.json()["thread"]["thread_id"]

    send_resp = client.post(
        f"/api/zeus/threads/{thread_id}/messages",
        json={
            "message": "Check this screenshot",
            "provider": "mock",
            "attachments": [
                {"attachment_id": att["attachment_id"], "name": att["name"]}
            ],
        },
    )
    assert send_resp.status_code == 200
    turn_id = send_resp.json()["turn"]["turn_id"]

    # Wait briefly for background mock turn completion.
    deadline = time.time() + 10.0
    while time.time() < deadline:
        t_resp = client.get(f"/api/zeus/turns/{turn_id}")
        assert t_resp.status_code == 200
        if t_resp.json()["turn"]["status"] != "running":
            break
        time.sleep(0.05)

    detail_resp = client.get(f"/api/zeus/threads/{thread_id}")
    assert detail_resp.status_code == 200
    messages = detail_resp.json()["messages"]
    user_msgs = [m for m in messages if m["role"] == "user"]
    assert len(user_msgs) == 1
    assert len(user_msgs[0]["attachments"]) == 1
    claimed_att = user_msgs[0]["attachments"][0]
    assert not claimed_att["attachment_id"].startswith("pending-")
    assert claimed_att["mime_type"] == "image/png"
    assert claimed_att["name"] == "pasted-shot.png"

    # Claimed attachment URL serves immutable cache headers + CORP same-origin.
    claimed_get = client.get(claimed_att["url"])
    assert claimed_get.status_code == 200
    assert claimed_get.content == _PNG_1X1
    assert "immutable" in claimed_get.headers["cache-control"]
    assert claimed_get.headers["cross-origin-resource-policy"] == "same-origin"


def test_attachment_upload_rejects_cross_site_and_origin_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    olympus_home = tmp_path / "home"
    monkeypatch.setenv("OLYMPUS_HOME", str(olympus_home))
    store = RunStore(tmp_path / ".olympus" / "state.db")
    app = create_fastapi_app(
        AriadneApp(store=store, workspace_root=tmp_path, olympus_home=olympus_home)
    )
    client = TestClient(app)

    for bad_headers in [
        {"Content-Type": "image/png", "Sec-Fetch-Site": "cross-site"},
        {"Content-Type": "image/png", "Sec-Fetch-Site": "same-site"},
        {"Content-Type": "image/png", "Origin": "https://evil.example"},
        {"Content-Type": "image/png", "Origin": "null"},
        {"Content-Type": "image/png", "Origin": "http://testserver:9999"},
    ]:
        resp = client.post("/api/zeus/attachments", content=_PNG_1X1, headers=bad_headers)
        assert resp.status_code == 403, f"expected 403 for headers {bad_headers}"

    # Same-origin browser upload is allowed.
    ok_resp = client.post(
        "/api/zeus/attachments",
        content=_PNG_1X1,
        headers={
            "Content-Type": "image/png",
            "Sec-Fetch-Site": "same-origin",
            "Origin": "http://testserver",
        },
    )
    assert ok_resp.status_code == 200


def test_pending_quota_evicts_oldest_and_preserves_claimed(tmp_path: Path) -> None:
    store = ZeusAttachmentStore(
        tmp_path,
        max_pending_files=3,
        max_pending_bytes=len(_PNG_1X1) * 3,
    )
    claimed_seed = store.save_pending(_PNG_1X1, filename="keep-claimed.png")
    claimed_att, _ = store.claim_attachments(
        "zeus_keep", [(claimed_seed.attachment_id, claimed_seed.name)]
    )[0]

    saved_ids: list[str] = []
    base_ts = time.time() - 100
    for idx in range(5):
        att = store.save_pending(_PNG_1X1, filename=f"p-{idx}.png")
        os.utime(store.root_dir / att.attachment_id, (base_ts + idx, base_ts + idx))
        saved_ids.append(att.attachment_id)

    remaining_pending = sorted(
        p.name for p in store.root_dir.iterdir() if p.name.startswith("pending-")
    )
    assert len(remaining_pending) == 3
    assert saved_ids[0] not in remaining_pending
    assert saved_ids[1] not in remaining_pending
    assert set(saved_ids[2:]) == set(remaining_pending)
    assert (store.root_dir / claimed_att.attachment_id).is_file()

    # Single payload larger than pending byte quota is rejected.
    tiny_store = ZeusAttachmentStore(tmp_path / "tiny", max_pending_bytes=16)
    with pytest.raises(AttachmentTooLargeError):
        tiny_store.save_pending(_PNG_1X1, filename="too-big-for-quota.png")


def test_concurrent_claim_and_batch_rollback_do_not_leak_host_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ZeusAttachmentStore(tmp_path)
    saved = store.save_pending(_PNG_1X1, filename="race.png")

    barrier = threading.Barrier(2)
    successes: list[str] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def _worker(tid: str) -> None:
        barrier.wait()
        try:
            res = store.claim_attachments(tid, [(saved.attachment_id, saved.name)])
            with lock:
                successes.append(res[0][0].attachment_id)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    t1 = threading.Thread(target=_worker, args=("zeus_a",))
    t2 = threading.Thread(target=_worker, args=("zeus_b",))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(successes) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], AttachmentNotFoundError)
    assert str(tmp_path) not in str(errors[0])

    # Batch claim rollback: if the 2nd os.replace raises FileNotFoundError, the 1st is restored.
    a1 = store.save_pending(_PNG_1X1, filename="one.png")
    a2 = store.save_pending(_PNG_1X1, filename="two.png")
    real_replace = os.replace
    calls = 0

    def _flaky_replace(src: Any, dst: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise FileNotFoundError(2, "No such file", str(src))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    with pytest.raises(AttachmentNotFoundError) as exc_info:
        store.claim_attachments(
            "zeus_batch",
            [(a1.attachment_id, a1.name), (a2.attachment_id, a2.name)],
        )
    assert str(tmp_path) not in str(exc_info.value)
    assert (store.root_dir / a1.attachment_id).is_file()
    assert not any(p.name.startswith("zeus_batch-") for p in store.root_dir.iterdir())


def test_send_message_409_preserves_pending_for_steer_fallback_and_releases_on_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from olympus.providers.types import LLMResponse, MockLLMProvider, UsageStats
    from olympus.session.zeus import ZeusConfig, ZeusService

    olympus_home = tmp_path / "home"
    monkeypatch.setenv("OLYMPUS_HOME", str(olympus_home))
    started_ev = threading.Event()
    release_ev = threading.Event()

    def _factory(**kwargs: Any) -> ZeusService:
        svc = ZeusService(
            provider=MockLLMProvider(
                [
                    LLMResponse(
                        content="Done",
                        usage=UsageStats(input_tokens=5, output_tokens=5),
                    )
                ]
            ),
            config=ZeusConfig(
                olympus_home=kwargs["olympus_home"],
                use_external_host_driver=False,
            ),
        )
        orig_send = svc.send_message

        def _blocking_send(message: str, **send_kwargs: Any):
            if message == "HOLD_TURN":
                started_ev.set()
                release_ev.wait(timeout=5.0)
            return orig_send(message, **send_kwargs)

        svc.send_message = _blocking_send  # type: ignore[method-assign]
        return svc

    store = RunStore(tmp_path / ".olympus" / "state.db")
    app = create_fastapi_app(
        AriadneApp(
            store=store,
            workspace_root=tmp_path,
            olympus_home=olympus_home,
            zeus_service_factory=_factory,
        )
    )
    client = TestClient(app)

    thread_id = client.post("/api/zeus/threads", json={"title": "Conflict Test"}).json()[
        "thread"
    ]["thread_id"]

    # Invalid attachment in send_message must release the reserved turn (no sticky 409).
    bad_resp = client.post(
        f"/api/zeus/threads/{thread_id}/messages",
        json={
            "message": "bad attachment",
            "attachments": [{"attachment_id": f"pending-{'0' * 32}.png", "name": "missing.png"}],
        },
    )
    assert bad_resp.status_code == 404

    # Start a long-running active turn on the same thread (proves reservation was released).
    first = client.post(
        f"/api/zeus/threads/{thread_id}/messages",
        json={"message": "HOLD_TURN"},
    )
    assert first.status_code == 200
    assert started_ev.wait(timeout=5.0)

    # Upload pending attachment and hit 409 on send_message.
    up = client.post(
        "/api/zeus/attachments",
        content=_PNG_1X1,
        headers={"Content-Type": "image/png", "X-Attachment-Name": "retry.png"},
    )
    assert up.status_code == 200
    pending_att = up.json()["attachment"]
    pending_path = olympus_home / "attachments" / pending_att["attachment_id"]

    conflict = client.post(
        f"/api/zeus/threads/{thread_id}/messages",
        json={
            "message": "Follow-up with screenshot",
            "attachments": [
                {"attachment_id": pending_att["attachment_id"], "name": pending_att["name"]}
            ],
        },
    )
    assert conflict.status_code == 409
    # Crucial: pending file was NOT prematurely renamed on 409.
    assert pending_path.is_file()

    # Fallback to steer with the same pending attachment succeeds and claims it.
    steer = client.post(
        f"/api/zeus/threads/{thread_id}/steer",
        json={
            "message": "Follow-up with screenshot",
            "mode": "steer",
            "attachments": [
                {"attachment_id": pending_att["attachment_id"], "name": pending_att["name"]}
            ],
        },
    )
    assert steer.status_code == 200
    assert not pending_path.exists()
    queued = steer.json().get("queued_message")
    assert queued is not None
    assert len(queued["attachments"]) == 1
    assert not queued["attachments"][0]["attachment_id"].startswith("pending-")

    release_ev.set()
