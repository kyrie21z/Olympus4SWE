"""Host-side allowlisted HTTP CONNECT relay for isolated CodeBuddy eval containers.

Eval containers run with ``--network none`` (Olympus ``network="isolated"``).
This relay binds strictly to a host loopback port (exposed inside the container
through ``LocalGatewayRelay`` over a mounted Unix domain socket) and forwards
**only** ``HTTP CONNECT`` tunnels targeting explicitly allowlisted CodeBuddy
HTTPS endpoints (``copilot.tencent.com:443`` and ``*.codebuddy.ai:443`` by
default).

Security invariants:
- Non-CONNECT HTTP methods (``GET``, ``POST``, etc.) are rejected with ``403``.
- Non-allowlisted hostnames (e.g. ``github.com``, ``pypi.org``, ``httpbin.org``),
  IP literals, and non-443 ports are rejected with ``403``.
- Resolved upstream IPs are checked against private, loopback, link-local,
  reserved, multicast, and unspecified ranges before connecting (blocks DNS
  rebinding to host localhost/LAN services).
- Request headers, credentials, and tunnel payloads are never logged or stored;
  audit output records only target ``host:port`` strings and counts.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from typing import Any

DEFAULT_CODEBUDDY_ALLOWED_HOSTS: tuple[str, ...] = (
    "copilot.tencent.com",
    "*.codebuddy.ai",
)
DEFAULT_CODEBUDDY_ALLOWED_PORTS: tuple[int, ...] = (443,)

_MAX_HEADER_BYTES = 16 * 1024
_DEFAULT_HEADER_TIMEOUT_SEC = 10.0
_DEFAULT_UPSTREAM_CONNECT_TIMEOUT_SEC = 15.0
_MAX_AUDIT_HOSTS = 64

_RESPONSE_200 = b"HTTP/1.1 200 Connection Established\r\n\r\n"
_RESPONSE_400 = (
    b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
)
_RESPONSE_403 = (
    b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
)
_RESPONSE_502 = (
    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
)

UpstreamConnector = Callable[
    [str, int],
    Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]],
]


def _is_valid_hostname_label(label: str) -> bool:
    if not label or len(label) > 63:
        return False
    if label.startswith("-") or label.endswith("-"):
        return False
    return all(ch.isalnum() or ch == "-" for ch in label)


def _is_valid_hostname(host: str) -> bool:
    if not host or len(host) > 253 or host.startswith(".") or host.endswith("."):
        return False
    # Reject IPv4/IPv6 literals so callers cannot bypass domain allowlists by IP.
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    labels = host.split(".")
    if len(labels) < 2:
        return False
    return all(_is_valid_hostname_label(label) for label in labels)


def normalize_allowed_hosts(hosts: Sequence[str] | None) -> tuple[str, ...]:
    """Validate and normalize host patterns (exact hostname or ``*.suffix``)."""
    raw_items = DEFAULT_CODEBUDDY_ALLOWED_HOSTS if hosts is None else hosts
    normalized: list[str] = []
    for item in raw_items:
        pattern = item.strip().lower()
        if not pattern:
            continue
        if pattern.startswith("*."):
            suffix = pattern[2:]
            if not _is_valid_hostname(suffix):
                raise ValueError(f"invalid allowlist wildcard host pattern: {item!r}")
        elif not _is_valid_hostname(pattern):
            raise ValueError(f"invalid allowlist hostname: {item!r}")
        if pattern not in normalized:
            normalized.append(pattern)
    if not normalized:
        raise ValueError("CodeBuddy host allowlist cannot be empty")
    return tuple(normalized)


def normalize_allowed_ports(ports: Sequence[int] | None) -> tuple[int, ...]:
    """Validate and normalize allowed upstream TCP ports."""
    raw_items = DEFAULT_CODEBUDDY_ALLOWED_PORTS if ports is None else ports
    normalized: list[int] = []
    for raw in raw_items:
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1 or raw > 65535:
            raise ValueError(f"invalid allowlist port: {raw!r}")
        if raw not in normalized:
            normalized.append(raw)
    if not normalized:
        raise ValueError("CodeBuddy port allowlist cannot be empty")
    return tuple(normalized)


def is_host_allowed(
    host: str,
    port: int,
    *,
    allowed_hosts: Sequence[str] = DEFAULT_CODEBUDDY_ALLOWED_HOSTS,
    allowed_ports: Sequence[int] = DEFAULT_CODEBUDDY_ALLOWED_PORTS,
) -> bool:
    """Return True iff ``host:port`` strictly matches the domain and port allowlist."""
    if isinstance(port, bool) or not isinstance(port, int) or port not in allowed_ports:
        return False
    cleaned = host.strip().lower()
    if not _is_valid_hostname(cleaned):
        return False
    for pattern in allowed_hosts:
        pat = pattern.strip().lower()
        if pat.startswith("*."):
            suffix = pat[1:]  # includes leading dot, e.g. ".codebuddy.ai"
            if cleaned.endswith(suffix) and len(cleaned) > len(suffix):
                return True
        elif cleaned == pat:
            return True
    return False


def is_public_ip(address: str) -> bool:
    """Return True iff ``address`` is a globally routable public IP."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _parse_connect_request_line(request_line: str) -> tuple[str, str, int] | None:
    """Parse ``METHOD target HTTP/1.x``; returns ``(method, host, port)`` or None."""
    parts = request_line.strip().split()
    if len(parts) != 3:
        return None
    method, target, version = parts
    if not version.upper().startswith("HTTP/1."):
        return None
    method_upper = method.upper()
    if method_upper != "CONNECT":
        return (method_upper, "", 0)
    if target.startswith("[") or ":" not in target:
        return None
    host, port_text = target.rsplit(":", 1)
    if ":" in host or not port_text.isdigit():
        return None
    port = int(port_text)
    if port < 1 or port > 65535:
        return None
    return ("CONNECT", host.strip().lower(), port)


async def _read_http_head(
    reader: asyncio.StreamReader,
    *,
    timeout_sec: float,
) -> bytes | None:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        remaining = _MAX_HEADER_BYTES - len(buf)
        if remaining <= 0:
            return None
        chunk = await asyncio.wait_for(reader.read(min(4096, remaining)), timeout=timeout_sec)
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


class CodeBuddyHostRelay:
    """Host-side loopback HTTP CONNECT relay strictly allowlisting CodeBuddy endpoints."""

    def __init__(
        self,
        *,
        allowed_hosts: Sequence[str] = DEFAULT_CODEBUDDY_ALLOWED_HOSTS,
        allowed_ports: Sequence[int] = DEFAULT_CODEBUDDY_ALLOWED_PORTS,
        bind_host: str = "127.0.0.1",
        bind_port: int = 0,
        header_timeout_sec: float = _DEFAULT_HEADER_TIMEOUT_SEC,
        upstream_connect_timeout_sec: float = _DEFAULT_UPSTREAM_CONNECT_TIMEOUT_SEC,
        upstream_connector: UpstreamConnector | None = None,
    ) -> None:
        self.allowed_hosts: tuple[str, ...] = normalize_allowed_hosts(allowed_hosts)
        self.allowed_ports: tuple[int, ...] = normalize_allowed_ports(allowed_ports)
        self._bind_host = bind_host
        self._bind_port = bind_port
        self._header_timeout_sec = header_timeout_sec
        self._upstream_connect_timeout_sec = upstream_connect_timeout_sec
        self._upstream_connector = upstream_connector

        self._server: asyncio.AbstractServer | None = None
        self._bound_port: int | None = None
        self._client_tasks: set[asyncio.Task[Any]] = set()

        self.allowed_connections: int = 0
        self.denied_connections: int = 0
        self.upstream_errors: int = 0
        self._allowed_hosts_seen: set[str] = set()
        self._denied_hosts_seen: set[str] = set()

    @property
    def port(self) -> int:
        if self._bound_port is None:
            raise RuntimeError("CodeBuddyHostRelay has not been started")
        return self._bound_port

    @property
    def proxy_url(self) -> str:
        return f"http://{self._bind_host}:{self.port}"

    def audit_summary(self) -> dict[str, Any]:
        """Return a non-secret summary of allowed/denied relay connection attempts."""
        return {
            "allowed_hosts": list(self.allowed_hosts),
            "allowed_ports": list(self.allowed_ports),
            "allowed_connections": self.allowed_connections,
            "denied_connections": self.denied_connections,
            "upstream_errors": self.upstream_errors,
            "allowed_hosts_seen": sorted(self._allowed_hosts_seen),
            "denied_hosts_seen": sorted(self._denied_hosts_seen),
        }

    def _record_seen(self, bucket: set[str], label: str) -> None:
        if len(bucket) < _MAX_AUDIT_HOSTS:
            bucket.add(label)

    @staticmethod
    async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            if writer.can_write_eof():
                with suppress(OSError):
                    writer.write_eof()

    async def _open_verified_upstream(
        self,
        host: str,
        port: int,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._upstream_connector is not None:
            return await asyncio.wait_for(
                self._upstream_connector(host, port),
                timeout=self._upstream_connect_timeout_sec,
            )

        loop = asyncio.get_running_loop()
        infos = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=socket.SOCK_STREAM),
            timeout=self._upstream_connect_timeout_sec,
        )
        public_addrs: list[tuple[int, str]] = []
        for family, _socktype, _proto, _canon, sockaddr in infos:
            addr = str(sockaddr[0])
            if not is_public_ip(addr):
                raise PermissionError(
                    f"blocked non-public DNS resolution for {host!r}"
                )
            pair = (family, addr)
            if pair not in public_addrs:
                public_addrs.append(pair)
        if not public_addrs:
            raise OSError(f"no public addresses resolved for {host}:{port}")

        last_exc: OSError | None = None
        for family, addr in public_addrs:
            try:
                return await asyncio.wait_for(
                    asyncio.open_connection(addr, port, family=family),
                    timeout=self._upstream_connect_timeout_sec,
                )
            except OSError as exc:
                last_exc = exc
        raise last_exc or OSError(f"failed to connect to {host}:{port}")

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            try:
                raw_head = await _read_http_head(reader, timeout_sec=self._header_timeout_sec)
            except (TimeoutError, OSError):
                return
            if not raw_head:
                writer.write(_RESPONSE_400)
                await writer.drain()
                return

            head_end = raw_head.find(b"\r\n\r\n")
            trailing = raw_head[head_end + 4 :] if head_end != -1 else b""
            first_line = raw_head.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
            parsed = _parse_connect_request_line(first_line)
            if parsed is None:
                self.denied_connections += 1
                self._record_seen(self._denied_hosts_seen, "<malformed>")
                writer.write(_RESPONSE_400)
                await writer.drain()
                return

            method, host, port = parsed
            if method != "CONNECT":
                self.denied_connections += 1
                self._record_seen(self._denied_hosts_seen, f"method:{method}")
                writer.write(_RESPONSE_403)
                await writer.drain()
                return

            if not is_host_allowed(
                host,
                port,
                allowed_hosts=self.allowed_hosts,
                allowed_ports=self.allowed_ports,
            ):
                self.denied_connections += 1
                self._record_seen(self._denied_hosts_seen, f"{host}:{port}")
                writer.write(_RESPONSE_403)
                await writer.drain()
                return

            try:
                upstream_reader, upstream_writer = await self._open_verified_upstream(host, port)
            except PermissionError:
                self.denied_connections += 1
                self._record_seen(self._denied_hosts_seen, f"non-public:{host}:{port}")
                writer.write(_RESPONSE_403)
                await writer.drain()
                return
            except (OSError, TimeoutError):
                self.upstream_errors += 1
                writer.write(_RESPONSE_502)
                await writer.drain()
                return

            self.allowed_connections += 1
            self._record_seen(self._allowed_hosts_seen, f"{host}:{port}")
            writer.write(_RESPONSE_200)
            await writer.drain()
            if trailing:
                upstream_writer.write(trailing)
                await upstream_writer.drain()

            await asyncio.gather(
                self._pump(reader, upstream_writer),
                self._pump(upstream_reader, writer),
                return_exceptions=True,
            )
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            if upstream_writer is not None:
                upstream_writer.close()
                with suppress(OSError, asyncio.CancelledError):
                    await upstream_writer.wait_closed()
            writer.close()
            with suppress(OSError, asyncio.CancelledError):
                await writer.wait_closed()

    async def start(self) -> int:
        if self._server is not None and self._bound_port is not None:
            return self._bound_port

        def _on_connect(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            task = asyncio.create_task(self._handle_client(r, w))
            self._client_tasks.add(task)
            task.add_done_callback(self._client_tasks.discard)

        server = await asyncio.start_server(
            _on_connect,
            host=self._bind_host,
            port=self._bind_port,
        )
        sockets = server.sockets or ()
        if not sockets:
            server.close()
            await server.wait_closed()
            raise RuntimeError("CodeBuddyHostRelay failed to bind a loopback socket")
        self._server = server
        self._bound_port = int(sockets[0].getsockname()[1])
        return self._bound_port

    async def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.close()
            with suppress(OSError, asyncio.CancelledError):
                await server.wait_closed()
        tasks = list(self._client_tasks)
        self._client_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def __aenter__(self) -> CodeBuddyHostRelay:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()
