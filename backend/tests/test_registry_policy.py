from __future__ import annotations

import asyncio
import base64
import socket

import pytest

from dependency_gateway import registry_proxy
from app.execution.registry_policy import (
    RegistryPolicyError,
    approved_registry_url,
    policy_for,
    resolve_public_addresses,
)
from dependency_gateway.registry_proxy import ProxyError, ProxyServer, _parse_connect_target


@pytest.mark.parametrize(
    ("manager_id", "url"),
    [
        ("pip", "https://pypi.org/simple/requests/"),
        ("pip", "https://files.pythonhosted.org/packages/requests.whl"),
        ("npm", "https://registry.npmjs.org/lodash"),
        ("maven", "https://repo.maven.apache.org/maven2/org/example/a/1/a-1.jar"),
    ],
)
def test_approved_registry_urls_are_https_and_allowlisted(manager_id: str, url: str) -> None:
    assert approved_registry_url(manager_id, url) == url


@pytest.mark.parametrize(
    ("manager_id", "url"),
    [
        ("pip", "http://pypi.org/simple/"),
        ("pip", "https://pypi.org.evil.example/simple/"),
        ("npm", "https://user:secret@registry.npmjs.org/pkg"),
        ("npm", "https://127.0.0.1/pkg"),
        ("maven", "https://repo.maven.apache.org:8443/path"),
        ("maven", "https://repo.maven.apache.org/path#fragment"),
    ],
)
def test_registry_urls_reject_scheme_host_credentials_port_and_fragment(manager_id: str, url: str) -> None:
    with pytest.raises(RegistryPolicyError):
        approved_registry_url(manager_id, url)


def test_unknown_registry_is_not_approved() -> None:
    with pytest.raises(RegistryPolicyError):
        policy_for("composer")


def test_registry_dns_rejects_non_public_answer(monkeypatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ],
    )
    with pytest.raises(RegistryPolicyError, match="non-public"):
        resolve_public_addresses("pypi.org")


@pytest.mark.parametrize(
    "target",
    [
        "registry.npmjs.org:443",
        "repo.maven.apache.org:443",
    ],
)
def test_proxy_only_accepts_manager_approved_connect_destinations(target: str) -> None:
    manager = "npm" if target.startswith("registry.") else "maven"
    assert _parse_connect_target(target, manager) == (target.rsplit(":", 1)[0], 443)


@pytest.mark.parametrize(
    ("manager", "target"),
    [
        ("pip", "127.0.0.1:443"),
        ("pip", "pypi.org:80"),
        ("npm", "registry.npmjs.org.evil.example:443"),
        ("maven", "repo.maven.apache.org:8443"),
    ],
)
def test_proxy_rejects_ip_literals_wrong_ports_and_unapproved_hosts(manager: str, target: str) -> None:
    with pytest.raises(ProxyError):
        _parse_connect_target(target, manager)


def test_proxy_authentication_requires_exact_single_authorization_header() -> None:
    proxy = ProxyServer("pip", "a" * 40, 1024)
    assert not proxy._authorized([b"Proxy-Authorization: Basic dXNlcjpwYXNz"])
    assert not proxy._authorized([
        b"Proxy-Authorization: Basic ZGV2cGlsb3BhbmQ=",
        b"Proxy-Authorization: Basic ZGV2cGlsb3BhbmQ=",
    ])


@pytest.mark.asyncio
async def test_proxy_rejects_non_public_dns_before_connect(monkeypatch) -> None:
    loop = asyncio.get_running_loop()

    async def resolve(*args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", resolve)
    with pytest.raises(ProxyError, match="non-public"):
        await registry_proxy._resolve_pinned("pypi.org", 443)


class _MemoryWriter:
    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        return

    def close(self) -> None:
        return

    async def wait_closed(self) -> None:
        return


@pytest.mark.asyncio
async def test_proxy_enforces_total_connect_request_limit(monkeypatch) -> None:
    token = "t" * 40
    authorization = base64.b64encode(f"devpilot:{token}".encode()).decode()

    async def reject_dns(*args, **kwargs):
        raise ProxyError("blocked for test")

    monkeypatch.setattr(registry_proxy, "_resolve_pinned", reject_dns)
    proxy = ProxyServer("pip", token, 1_024, request_limit=1)

    async def send_request() -> _MemoryWriter:
        reader = asyncio.StreamReader()
        reader.feed_data(
            (
                "CONNECT pypi.org:443 HTTP/1.1\r\n"
                f"Proxy-Authorization: Basic {authorization}\r\n\r\n"
            ).encode()
        )
        reader.feed_eof()
        writer = _MemoryWriter()
        await proxy.handle(reader, writer)
        return writer

    assert b"502 Bad Gateway" in (await send_request()).data
    assert b"429 Too Many Requests" in (await send_request()).data
    assert proxy.requests == 2
