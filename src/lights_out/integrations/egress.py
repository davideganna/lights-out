"""Egress proxy: the only way out of the sandbox network, and only to allowed hosts.

Run as its own container by the `docker-compose.egress.yml` overlays (`lights-out egress-proxy`). It holds no
credentials and never decrypts traffic: clients ask for `CONNECT host:443` and it tunnels or refuses.
Inbound ports (dashboard, webhooks) can't be published from an internal network, so it also relays those.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable

log = logging.getLogger(__name__)

# Exact host names, or `*.example.com` for every subdomain (not example.com itself).
DEFAULT_ALLOW = (
    # Claude
    "api.anthropic.com",
    "platform.claude.com",
    # GitHub; job logs are downloaded from GitHub's own storage accounts (no wildcard: anyone can create one)
    "github.com",
    "api.github.com",
    "codeload.github.com",
    "*.githubusercontent.com",
    *(f"productionresultssa{n}.blob.core.windows.net" for n in range(20)),
    # Trackers (Jira sites are per customer: add yours to EGRESS_ALLOW)
    "api.trello.com",
    # Package registries
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
)

_HOST = re.compile(r"(\*\.)?([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")
HEAD_TIMEOUT_S = 10
CONNECT_TIMEOUT_S = 15


def parse_allow(extra: str) -> tuple[str, ...]:
    """The default allow-list plus comma-separated extra hosts. Raises ValueError on anything but a host name."""
    hosts = [h.strip().lower() for h in extra.split(",") if h.strip()]
    for host in hosts:
        if not _HOST.fullmatch(host):
            raise ValueError(f"EGRESS_ALLOW: {host!r} is not a host name (use example.com or *.example.com)")
    return (*DEFAULT_ALLOW, *hosts)


def parse_relay(spec: str) -> tuple[int, str, int]:
    """`8080=lights-out:8080` -> (8080, "lights-out", 8080)."""
    m = re.fullmatch(r"(\d+)=([A-Za-z0-9._-]+):(\d+)", spec)
    if not m:
        raise ValueError(f"--relay: {spec!r} is not PORT=HOST:PORT")
    return int(m[1]), m[2], int(m[3])


def is_allowed(host: str, allow: Iterable[str]) -> bool:
    host = host.lower().removesuffix(".")
    return any(host.endswith(p[1:]) if p.startswith("*.") else host == p for p in allow)


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def _tunnel(
    a: tuple[asyncio.StreamReader, asyncio.StreamWriter], b: tuple[asyncio.StreamReader, asyncio.StreamWriter]
) -> None:
    """Copy both ways until both sides are done, or until either one fails."""
    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_copy(a[0], b[1]))
            tg.create_task(_copy(b[0], a[1]))
    except* OSError:
        pass  # a reset connection is a normal way to end
    finally:
        b[1].close()


async def _refuse(writer: asyncio.StreamWriter, status: str, message: str) -> None:
    body = f"lights-out egress proxy: {message}\n".encode()
    head = f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    writer.write(head.encode() + body)
    await writer.drain()


class EgressProxy:
    def __init__(self, allow: Iterable[str], *, port: int = 443):
        self.allow = tuple(allow)
        self.port = port  # the only destination port

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._handle(reader, writer)
        except OSError:
            pass  # the client went away
        finally:
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT_S)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            return
        method, _, rest = head.split(b"\r\n", 1)[0].decode("latin-1").partition(" ")
        target = rest.partition(" ")[0]
        if method != "CONNECT":
            log.warning("refused %s %r: not HTTPS", method[:10], target[:200])
            return await _refuse(writer, "403 Forbidden", "only HTTPS is allowed")
        host, _, port = target.rpartition(":")
        if port != str(self.port) or not is_allowed(host, self.allow):
            log.warning("refused %r", target[:200])
            return await _refuse(writer, "403 Forbidden", f"{target[:200]} is not allowed; see EGRESS_ALLOW")
        try:
            upstream = await asyncio.wait_for(
                asyncio.open_connection(host, self.port, happy_eyeballs_delay=0.25), CONNECT_TIMEOUT_S
            )
        except (OSError, TimeoutError, ValueError) as e:  # ValueError: not a valid name after all
            log.warning("cannot reach %s: %s", host, e or type(e).__name__)
            return await _refuse(writer, "502 Bad Gateway", f"cannot reach {host}")
        log.debug("open %s", host)
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await _tunnel((reader, writer), upstream)


def relay_handler(host: str, port: int):
    """Forward every connection to one fixed address inside the sandbox network."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            upstream = await asyncio.wait_for(asyncio.open_connection(host, port), CONNECT_TIMEOUT_S)
            await _tunnel((reader, writer), upstream)
        except (OSError, TimeoutError):
            pass  # the service is not up (yet): the client sees a closed connection
        finally:
            writer.close()

    return handle


async def serve(allow: Iterable[str], relays: Iterable[tuple[int, str, int]], *, port: int = 3128) -> None:
    proxy = EgressProxy(allow)
    servers = [await asyncio.start_server(proxy.handle, "0.0.0.0", port)]
    for listen, host, target in relays:
        servers.append(await asyncio.start_server(relay_handler(host, target), "0.0.0.0", listen))
    log.info("egress proxy on port %d, %d allowed hosts", port, len(proxy.allow))
    await asyncio.gather(*(s.serve_forever() for s in servers))
