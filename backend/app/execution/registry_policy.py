from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class RegistryPolicy:
    manager_id: str
    hosts: frozenset[str]


REGISTRY_POLICIES = {
    "pip": RegistryPolicy("pip", frozenset({"pypi.org", "files.pythonhosted.org"})),
    "npm": RegistryPolicy("npm", frozenset({"registry.npmjs.org"})),
    "maven": RegistryPolicy("maven", frozenset({"repo.maven.apache.org"})),
}


class RegistryPolicyError(ValueError):
    pass


def policy_for(manager_id: str) -> RegistryPolicy:
    try:
        return REGISTRY_POLICIES[manager_id]
    except KeyError as error:
        raise RegistryPolicyError("Dependency registry is not approved.") from error


def approved_registry_url(manager_id: str, url: str) -> str:
    policy = policy_for(manager_id)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as error:
        raise RegistryPolicyError("Dependency URL is malformed.") from error
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or parsed.hostname.lower().rstrip(".") not in policy.hosts
        or parsed.fragment
        or parsed.query
    ):
        raise RegistryPolicyError("Dependency URL is outside the approved HTTPS registry policy.")
    try:
        ipaddress.ip_address(parsed.hostname)
    except ValueError:
        pass
    else:
        raise RegistryPolicyError("IP-literal registry URLs are not permitted.")
    return parsed.geturl()


def resolve_public_addresses(hostname: str, port: int = 443) -> tuple[tuple[int, tuple], ...]:
    normalized = hostname.lower().rstrip(".")
    if not any(normalized in policy.hosts for policy in REGISTRY_POLICIES.values()):
        raise RegistryPolicyError("Registry host is not approved.")
    try:
        ipaddress.ip_address(normalized)
    except ValueError:
        pass
    else:
        raise RegistryPolicyError("IP-literal registry URLs are not permitted.")

    try:
        addresses = socket.getaddrinfo(normalized, port, type=socket.SOCK_STREAM)
    except OSError as error:
        raise RegistryPolicyError("Approved registry DNS resolution failed.") from error
    if not addresses:
        raise RegistryPolicyError("Approved registry has no DNS addresses.")

    resolved: list[tuple[int, tuple]] = []
    for family, socktype, protocol, _, sockaddr in addresses:
        address = ipaddress.ip_address(sockaddr[0])
        if not address.is_global:
            raise RegistryPolicyError("Registry DNS resolved to a non-public address.")
        resolved.append((family, sockaddr))
    return tuple(resolved)
