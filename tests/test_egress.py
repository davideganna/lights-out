"""Egress proxy: allow-list matching, tunnelling and refusals (loopback only)."""

import asyncio
from pathlib import Path

import pytest

from lights_out.integrations.egress import (
    DEFAULT_ALLOW,
    EgressProxy,
    is_allowed,
    parse_allow,
    parse_relay,
    relay_handler,
)

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("github.com", True),
        ("GitHub.com.", True),
        ("raw.githubusercontent.com", True),
        ("githubusercontent.com", False),
        ("evilgithubusercontent.com", False),
        ("github.com.evil.example", False),
        ("evil.github.com", False),
        ("attacker.blob.core.windows.net", False),
        ("140.82.121.4", False),
        ("", False),
    ],
)
def test_is_allowed(host, allowed):
    assert is_allowed(host, DEFAULT_ALLOW) is allowed


def test_parse_allow_extends_defaults():
    assert parse_allow("") == DEFAULT_ALLOW
    assert parse_allow(" Acme.atlassian.net, *.example.com ,")[-2:] == ("acme.atlassian.net", "*.example.com")


@pytest.mark.parametrize("bad", ["*", "*.com", "https://example.com", "example.com:443", "10.0.0.1", "a b.com"])
def test_parse_allow_rejects(bad):
    with pytest.raises(ValueError):
        parse_allow(bad)


def test_parse_relay():
    assert parse_relay("8080=lights-out:8081") == (8080, "lights-out", 8081)
    with pytest.raises(ValueError):
        parse_relay("8080")


async def _echo(reader, writer):
    """Answer only after the client's EOF, so half-closed tunnels are covered."""
    data = await reader.read()
    writer.write(b"echo:" + data)
    await writer.drain()
    writer.close()


async def _exchange(handler, data: bytes) -> bytes:
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
        writer.write(data)
        writer.write_eof()
        out = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        return out


async def _with_echo(make_handler, make_data) -> bytes:
    upstream = await asyncio.start_server(_echo, "127.0.0.1", 0)
    async with upstream:
        port = upstream.sockets[0].getsockname()[1]
        return await _exchange(make_handler(port), make_data(port))


def test_tunnels_to_allowed_host():
    out = asyncio.run(
        _with_echo(
            lambda port: EgressProxy(["localhost"], port=port).handle,
            lambda port: f"CONNECT localhost:{port} HTTP/1.1\r\nHost: x\r\n\r\nhello".encode(),
        )
    )
    assert out == b"HTTP/1.1 200 Connection established\r\n\r\necho:hello"


def test_relay_forwards():
    out = asyncio.run(_with_echo(lambda port: relay_handler("127.0.0.1", port), lambda port: b"hi"))
    assert out == b"echo:hi"


@pytest.mark.parametrize(
    "request_line",
    [
        "CONNECT evil.example:443 HTTP/1.1",
        "CONNECT github.com:22 HTTP/1.1",
        "CONNECT github.com HTTP/1.1",
        "GET http://github.com/ HTTP/1.1",
        "nonsense",
    ],
)
def test_refuses(request_line):
    out = asyncio.run(_exchange(EgressProxy(DEFAULT_ALLOW).handle, f"{request_line}\r\n\r\n".encode()))
    assert out.startswith(b"HTTP/1.1 403 ")


@pytest.mark.parametrize("overlay", ["docker-compose.egress.yml", "deploy/docker-compose.egress.yml"])
def test_overlay_isolates_lights_out(overlay):
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    Loader.add_constructor("!reset", lambda loader, node: None)
    data = yaml.load((ROOT / overlay).read_text(), Loader)
    assert data["networks"]["sandbox"]["internal"] is True
    assert data["services"]["lights-out"]["networks"] == ["sandbox"]
    egress = data["services"]["egress"]
    assert "env_file" not in egress
    assert list(egress["environment"]) == ["EGRESS_ALLOW"]
    assert all(p.startswith("127.0.0.1:") for p in egress["ports"])
