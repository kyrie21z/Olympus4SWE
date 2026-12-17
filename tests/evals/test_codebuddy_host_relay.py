"""Unit tests for the host-side CodeBuddy allowlist HTTP CONNECT relay."""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import pytest

from tests.evals.benchmarks.codebuddy_host_relay import (
    DEFAULT_CODEBUDDY_ALLOWED_HOSTS,
    CodeBuddyHostRelay,
    is_host_allowed,
    is_public_ip,
    normalize_allowed_hosts,
    normalize_allowed_ports,
)


class TestAllowlistValidation:
    def test_default_allowlist_matches_codebuddy_domains_only(self) -> None:
        assert is_host_allowed("copilot.tencent.com", 443) is True
        assert is_host_allowed("COPILOT.TENCENT.COM", 443) is True
        assert is_host_allowed("api.codebuddy.ai", 443) is True
        assert is_host_allowed("sub.api.codebuddy.ai", 443) is True

        # Apex / lookalike / non-443 / external domains must be rejected.
        assert is_host_allowed("codebuddy.ai", 443) is False
        assert is_host_allowed("evilcodebuddy.ai", 443) is False
        assert is_host_allowed("copilot.tencent.com", 80) is False
        assert is_host_allowed("github.com", 443) is False
        assert is_host_allowed("pypi.org", 443) is False
        assert is_host_allowed("httpbin.org", 443) is False
        assert is_host_allowed("download.codebuddy.cn", 443) is False

    def test_rejects_ip_literals_and_malformed_hosts(self) -> None:
        assert is_host_allowed("127.0.0.1", 443) is False
        assert is_host_allowed("8.8.8.8", 443) is False
        assert is_host_allowed("::1", 443) is False
        assert is_host_allowed("localhost", 443) is False
        assert is_host_allowed("", 443) is False
        assert is_host_allowed(".copilot.tencent.com", 443) is False
        assert is_host_allowed("copilot.tencent.com.", 443) is False

    def test_is_public_ip_blocks_non_routable_ranges(self) -> None:
        assert is_public_ip("1.1.1.1") is True
        assert is_public_ip("2606:4700:4700::1111") is True

        for blocked in (
            "127.0.0.1",
            "10.0.0.1",
            "100.64.0.1",
            "100.100.100.200",
            "172.16.0.5",
            "192.168.1.1",
            "169.254.169.254",
            "0.0.0.0",
            "::1",
            "::ffff:127.0.0.1",
            "::ffff:100.64.0.1",
            "fc00::1",
            "fe80::1",
            "not-an-ip",
        ):
            assert is_public_ip(blocked) is False, blocked

    def test_normalize_rejects_empty_or_invalid_entries(self) -> None:
        assert normalize_allowed_hosts(None) == DEFAULT_CODEBUDDY_ALLOWED_HOSTS
        assert normalize_allowed_ports(None) == (443,)
        with pytest.raises(ValueError):
            normalize_allowed_hosts([])
        with pytest.raises(ValueError):
            normalize_allowed_hosts(["127.0.0.1"])
        with pytest.raises(ValueError):
            normalize_allowed_hosts(["*"])
        with pytest.raises(ValueError):
            normalize_allowed_ports([0])
        with pytest.raises(ValueError):
            normalize_allowed_ports([True])  # type: ignore[list-item]


class TestCodeBuddyHostRelayRuntime:
    def test_connect_allowed_tunnels_bytes_and_denies_external_hosts(self) -> None:
        async def _run() -> None:
            # Start a tiny local echo server to simulate the upstream TLS peer.
            async def _echo_handler(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                try:
                    data = await reader.read(1024)
                    if data:
                        writer.write(b"ECHO:" + data)
                        await writer.drain()
                finally:
                    writer.close()
                    await writer.wait_closed()

            upstream_srv = await asyncio.start_server(_echo_handler, "127.0.0.1", 0)
            upstream_port = upstream_srv.sockets[0].getsockname()[1]

            connected_targets: list[tuple[str, int]] = []

            async def _fake_connector(
                host: str, port: int
            ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
                connected_targets.append((host, port))
                return await asyncio.open_connection("127.0.0.1", upstream_port)

            try:
                async with CodeBuddyHostRelay(upstream_connector=_fake_connector) as relay:
                    # 1. Allowed host succeeds and tunnels data cleanly.
                    r1, w1 = await asyncio.open_connection("127.0.0.1", relay.port)
                    w1.write(
                        b"CONNECT copilot.tencent.com:443 HTTP/1.1\r\n"
                        b"Host: copilot.tencent.com:443\r\n"
                        b"Proxy-Authorization: Bearer SUPER_SECRET_SHOULD_NOT_APPEAR\r\n\r\n"
                    )
                    await w1.drain()
                    head1 = await r1.readuntil(b"\r\n\r\n")
                    assert head1.startswith(b"HTTP/1.1 200 ")
                    w1.write(b"ping-tls")
                    await w1.drain()
                    reply1 = await r1.read(64)
                    assert reply1 == b"ECHO:ping-tls"
                    w1.close()
                    await w1.wait_closed()

                    # 2. Disallowed host (github.com) is denied with 403.
                    r2, w2 = await asyncio.open_connection("127.0.0.1", relay.port)
                    w2.write(
                        b"CONNECT github.com:443 HTTP/1.1\r\nHost: github.com:443\r\n\r\n"
                    )
                    await w2.drain()
                    head2 = await r2.read(256)
                    assert head2.startswith(b"HTTP/1.1 403 ")
                    w2.close()
                    await w2.wait_closed()

                    # 3. Non-CONNECT HTTP method is denied with 403.
                    r3, w3 = await asyncio.open_connection("127.0.0.1", relay.port)
                    w3.write(
                        b"GET http://copilot.tencent.com/ HTTP/1.1\r\n"
                        b"Host: copilot.tencent.com\r\n\r\n"
                    )
                    await w3.drain()
                    head3 = await r3.read(256)
                    assert head3.startswith(b"HTTP/1.1 403 ")
                    w3.close()
                    await w3.wait_closed()

                    # 4. Malformed request returns 400.
                    r4, w4 = await asyncio.open_connection("127.0.0.1", relay.port)
                    w4.write(b"GARBAGE\r\n\r\n")
                    await w4.drain()
                    head4 = await r4.read(256)
                    assert head4.startswith(b"HTTP/1.1 400 ")
                    w4.close()
                    await w4.wait_closed()

                    audit = relay.audit_summary()
                    assert connected_targets == [("copilot.tencent.com", 443)]
                    assert audit["allowed_connections"] == 1
                    assert audit["denied_connections"] == 3
                    assert audit["allowed_hosts_seen"] == ["copilot.tencent.com:443"]
                    assert "github.com:443" in audit["denied_hosts_seen"]
                    assert "method:GET" in audit["denied_hosts_seen"]
                    assert "SUPER_SECRET_SHOULD_NOT_APPEAR" not in str(audit)
            finally:
                upstream_srv.close()
                await upstream_srv.wait_closed()

        asyncio.run(_run())

    def test_blocks_dns_rebinding_to_loopback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _run() -> None:
            loop = asyncio.get_running_loop()

            async def _fake_getaddrinfo(
                host: str, port: int, **kwargs: Any
            ) -> list[tuple[Any, ...]]:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

            monkeypatch.setattr(loop, "getaddrinfo", _fake_getaddrinfo)

            async with CodeBuddyHostRelay() as relay:
                r, w = await asyncio.open_connection("127.0.0.1", relay.port)
                w.write(
                    b"CONNECT copilot.tencent.com:443 HTTP/1.1\r\n"
                    b"Host: copilot.tencent.com:443\r\n\r\n"
                )
                await w.drain()
                resp = await r.read(256)
                assert resp.startswith(b"HTTP/1.1 403 ")
                w.close()
                await w.wait_closed()

                audit = relay.audit_summary()
                assert audit["allowed_connections"] == 0
                assert audit["denied_connections"] == 1
                assert "non-public:copilot.tencent.com:443" in audit["denied_hosts_seen"]

        asyncio.run(_run())
