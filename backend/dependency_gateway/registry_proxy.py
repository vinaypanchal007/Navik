from __future__ import annotations

import argparse
import asyncio
import base64
import hmac
import ipaddress
import os
import socket
from urllib.parse import urlsplit


REGISTRIES = {
    "pip": frozenset({"pypi.org", "files.pythonhosted.org"}),
    "npm": frozenset({"registry.npmjs.org"}),
    "maven": frozenset({"repo.maven.apache.org"}),
}
HEADER_LIMIT = 8192
CHUNK_SIZE = 64 * 1024


class ProxyError(Exception):
    pass


def _parse_connect_target(target: str, manager_id: str) -> tuple[str, int]:
    if "@" in target or "/" in target or "?" in target or "#" in target:
        raise ProxyError("Invalid CONNECT target.")
    if target.count(":") != 1:
        raise ProxyError("Only DNS hostnames and port 443 are allowed.")
    hostname, port_text = target.rsplit(":", 1)
    hostname = hostname.lower().rstrip(".")
    try:
        port = int(port_text)
    except ValueError as error:
        raise ProxyError("Invalid CONNECT port.") from error
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ProxyError("IP-literal targets are not permitted.")
    if port != 443 or hostname not in REGISTRIES.get(manager_id, frozenset()):
        raise ProxyError("Destination is not an approved registry endpoint.")
    return hostname, port


async def _resolve_pinned(hostname: str, port: int) -> tuple[int, tuple]:
    loop = asyncio.get_running_loop()
    try:
        answers = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as error:
        raise ProxyError("Registry DNS resolution failed.") from error
    if not answers:
        raise ProxyError("Registry DNS returned no addresses.")
    candidates: list[tuple[int, tuple]] = []
    for family, _, _, _, sockaddr in answers:
        address = ipaddress.ip_address(sockaddr[0])
        if not address.is_global:
            raise ProxyError("Registry DNS resolved to a non-public address.")
        candidates.append((family, sockaddr))
    return candidates[0]


class ProxyServer:
    def __init__(
        self,
        manager_id: str,
        token: str,
        byte_limit: int,
        request_limit: int = 10_000,
    ) -> None:
        if manager_id not in REGISTRIES or len(token) < 32 or byte_limit < 1 or request_limit < 1:
            raise ValueError("Proxy configuration is invalid.")
        self.manager_id = manager_id
        self.token = token
        self.byte_limit = byte_limit
        self.request_limit = request_limit
        self.requests = 0
        self.bytes_relayed = 0
        self._counter_lock = asyncio.Lock()
        self._connections = asyncio.Semaphore(16)

    def _authorized(self, headers: list[bytes]) -> bool:
        expected = "Basic " + base64.b64encode(f"devpilot:{self.token}".encode()).decode("ascii")
        values = [
            line.partition(b":")[2].strip().decode("latin-1")
            for line in headers
            if line.partition(b":")[0].strip().lower() == b"proxy-authorization"
        ]
        return len(values) == 1 and hmac.compare_digest(values[0], expected)

    async def handle(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        async with self._connections:
            await self._handle_connection(client_reader, client_writer)

    async def _handle_connection(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            header = await asyncio.wait_for(client_reader.readuntil(b"\r\n\r\n"), timeout=5)
            if len(header) > HEADER_LIMIT:
                raise ProxyError("Proxy request headers exceed the limit.")
            lines = header[:-4].split(b"\r\n")
            method, target, version = lines[0].decode("ascii").split(" ", 2)
            if method != "CONNECT" or version not in {"HTTP/1.0", "HTTP/1.1"}:
                raise ProxyError("Only HTTPS CONNECT requests are supported.")
            if not self._authorized(lines[1:]):
                client_writer.write(
                    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                    b"Proxy-Authenticate: Basic realm=\"DevPilot registry gateway\"\r\n"
                    b"Connection: close\r\n\r\n"
                )
                await client_writer.drain()
                return
            async with self._counter_lock:
                self.requests += 1
                if self.requests > self.request_limit:
                    client_writer.write(b"HTTP/1.1 429 Too Many Requests\r\nConnection: close\r\n\r\n")
                    await client_writer.drain()
                    return
            hostname, port = _parse_connect_target(target, self.manager_id)
            family, sockaddr = await _resolve_pinned(hostname, port)
            upstream_socket = socket.socket(family, socket.SOCK_STREAM)
            upstream_socket.setblocking(False)
            try:
                await asyncio.wait_for(
                    asyncio.get_running_loop().sock_connect(upstream_socket, sockaddr),
                    timeout=10,
                )
                upstream_reader, upstream_writer = await asyncio.open_connection(sock=upstream_socket)
            except Exception:
                upstream_socket.close()
                raise
            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await client_writer.drain()
            await asyncio.wait_for(
                self._relay(client_reader, client_writer, upstream_reader, upstream_writer),
                timeout=120,
            )
        except (ProxyError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError, UnicodeError, ValueError):
            try:
                client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                await client_writer.drain()
            except OSError:
                pass
        finally:
            if upstream_writer is not None:
                upstream_writer.close()
                try:
                    await upstream_writer.wait_closed()
                except OSError:
                    pass
            client_writer.close()
            try:
                await client_writer.wait_closed()
            except OSError:
                pass

    async def _relay(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        upstream_reader: asyncio.StreamReader,
        upstream_writer: asyncio.StreamWriter,
    ) -> None:
        async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            while True:
                chunk = await reader.read(CHUNK_SIZE)
                if not chunk:
                    return
                async with self._counter_lock:
                    if self.bytes_relayed + len(chunk) > self.byte_limit:
                        raise ProxyError("Dependency transfer exceeded its byte limit.")
                    self.bytes_relayed += len(chunk)
                writer.write(chunk)
                await writer.drain()

        tasks = {
            asyncio.create_task(copy(client_reader, upstream_writer)),
            asyncio.create_task(copy(upstream_reader, client_writer)),
        }
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()


async def _serve() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manager", choices=sorted(REGISTRIES), required=True)
    parser.add_argument("--port", type=int, default=3128)
    parser.add_argument("--max-bytes", type=int, required=True)
    parser.add_argument("--max-requests", type=int, required=True)
    args = parser.parse_args()
    token = os.environ.get("DEVPILOT_PROXY_TOKEN", "")
    server = ProxyServer(args.manager, token, args.max_bytes, args.max_requests)
    listener = await asyncio.start_server(server.handle, "0.0.0.0", args.port, limit=HEADER_LIMIT + 1)
    print("DEVPILOT_PROXY_READY", flush=True)
    async with listener:
        await listener.serve_forever()


if __name__ == "__main__":
    asyncio.run(_serve())
