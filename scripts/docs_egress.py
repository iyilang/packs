#!/usr/bin/env python3
"""Bounded HTTPS CONNECT proxy for the networkless documentation fetcher."""
import ipaddress
import select
import socket
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

MAX_HEAD = 8192
HEAD_TIMEOUT = 10
CONNECT_TIMEOUT = 10
IDLE_TIMEOUT = 60
MAX_TUNNELS = 16
MAX_REQUESTS = 256
HEALTH_REQUEST = b"IYI_DOCS_PROXY_HEALTH\n"
HEALTH_RESPONSE = b"IYI_DOCS_PROXY_READY\n"


@dataclass(frozen=True)
class Decision:
    kind: str
    host: str = ""
    port: int = 0
    addresses: tuple = ()
    reason: str = ""


def is_public(address):
    """Refuse non-global addresses and IPv6 translation or tunneling prefixes."""
    try:
        if "%" in str(address):
            return False
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public(ip.ipv4_mapped)
        for prefix in ("::/96", "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32"):
            if ip in ipaddress.ip_network(prefix):
                return False
    return (ip.is_global and not (ip.is_private or ip.is_reserved or ip.is_multicast
                                  or ip.is_loopback or ip.is_link_local or ip.is_unspecified))


def decide(head, resolve=None):
    """Parse a complete CONNECT header and retain exactly the validated endpoints."""
    if len(head) > MAX_HEAD or not head.endswith(b"\r\n\r\n"):
        return Decision("malformed", reason="invalid request headers")
    try:
        first = head.split(b"\r\n", 1)[0].decode("ascii")
        method, authority, version = first.split(" ")
        host, port_text = authority.rsplit(":", 1)
    except (UnicodeError, ValueError):
        return Decision("malformed", reason="invalid request line")
    if method != "CONNECT" or version not in ("HTTP/1.0", "HTTP/1.1"):
        return Decision("malformed", reason="only CONNECT is supported")
    if not host or port_text != "443" or any(c in host for c in "/@?#%[]\\"):
        return Decision("denied", host=host, reason="invalid origin")
    host = host.lower().removesuffix(".")
    if host != "github.com":
        return Decision("denied", host=host, port=443, reason="origin is not allowed")
    try:
        answers = (resolve or socket.getaddrinfo)(host, 443, 0, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    except OSError:
        return Decision("upstream_error", host=host, port=443, reason="DNS resolution failed")
    addresses = []
    for family, socktype, proto, _, sockaddr in answers:
        if family not in (socket.AF_INET, socket.AF_INET6) or socktype != socket.SOCK_STREAM:
            return Decision("denied", host=host, port=443, reason="invalid DNS response")
        if (len(sockaddr) < 2 or sockaddr[1] != 443 or not is_public(sockaddr[0])
                or (family == socket.AF_INET6 and (len(sockaddr) != 4 or sockaddr[3] != 0))):
            return Decision("denied", host=host, port=443, reason="DNS response contains a non-public address")
        endpoint = (family, socktype, proto, sockaddr)
        if endpoint not in addresses:
            addresses.append(endpoint)
    if not addresses:
        return Decision("upstream_error", host=host, port=443, reason="DNS returned no addresses")
    return Decision("allowed", host=host, port=443, addresses=tuple(addresses))


def connect_address(endpoint):
    family, socktype, proto, sockaddr = endpoint
    upstream = socket.socket(family, socktype, proto)
    try:
        upstream.settimeout(CONNECT_TIMEOUT)
        upstream.connect(sockaddr)
        return upstream
    except BaseException:
        upstream.close()
        raise


class EgressProxy:
    """Allow only GitHub's validated public endpoints over a Unix socket."""

    def __init__(self, resolve=None, connect=None):
        self.resolve = resolve
        self.connect = connect or connect_address
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._slots = threading.BoundedSemaphore(MAX_TUNNELS)
        self._clients = set()
        self._threads = set()
        self._log = []
        self._count = 0
        self._healthy = False
        self._temp = None
        self._server = None
        self._thread = None

    @property
    def log(self):
        with self._lock:
            return tuple(self._log)

    @property
    def healthy(self):
        return self._healthy and self._thread is not None and self._thread.is_alive()

    def _record(self, kind, host="", port=0, address="", reason=""):
        with self._lock:
            if len(self._log) <= MAX_REQUESTS:
                self._log.append(dict(kind=kind, host=host, port=port, address=address, reason=reason))

    def __enter__(self):
        self._temp = tempfile.TemporaryDirectory(prefix="iyi-eg-", dir="/tmp")
        try:
            Path(self._temp.name).chmod(0o711)
            self.socket_path = str(Path(self._temp.name) / "proxy.sock")
            self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._server.bind(self.socket_path)
            Path(self.socket_path).chmod(0o666)
            self._server.listen(MAX_TUNNELS)
            self._server.settimeout(0.2)
            self._healthy = True
            self._thread = threading.Thread(target=self._accept, daemon=True)
            self._thread.start()
            return self
        except BaseException:
            if self._server is not None:
                self._server.close()
            self._temp.cleanup()
            raise

    def __exit__(self, *_):
        self._stop.set()
        self._server.close()
        self._thread.join(timeout=1)
        with self._lock:
            clients = tuple(self._clients)
            threads = tuple(self._threads)
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.close()
        for thread in threads:
            thread.join(timeout=1)
        self._temp.cleanup()

    def _accept(self):
        try:
            while not self._stop.is_set():
                try:
                    client, _ = self._server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if self._stop.is_set():
                        break
                    raise
                with self._lock:
                    self._count += 1
                    over_budget = self._count > MAX_REQUESTS
                if over_budget or not self._slots.acquire(blocking=False):
                    self._record("budget" if over_budget else "busy")
                    try:
                        client.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n")
                    except OSError:
                        pass
                    client.close()
                    continue
                thread = threading.Thread(target=self._handle, args=(client,), daemon=True)
                with self._lock:
                    self._clients.add(client)
                    self._threads.add(thread)
                thread.start()
        except BaseException:
            self._healthy = False

    def _handle(self, client):
        upstream = None
        try:
            deadline = time.monotonic() + HEAD_TIMEOUT
            head = b""
            while not head.endswith(b"\r\n\r\n") and head != HEALTH_REQUEST:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or len(head) >= MAX_HEAD:
                    self._record("malformed", reason="request headers exceeded limit")
                    return
                client.settimeout(remaining)
                data = client.recv(min(4096, MAX_HEAD - len(head)))
                if not data:
                    return
                head += data
            if head == HEALTH_REQUEST:
                client.sendall(HEALTH_RESPONSE)
                return
            decision = decide(head, self.resolve)
            if decision.kind != "allowed":
                self._record(decision.kind, decision.host, decision.port, reason=decision.reason)
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                return
            for endpoint in decision.addresses:
                if self._stop.is_set():
                    return
                try:
                    upstream = self.connect(endpoint)
                    break
                except OSError:
                    continue
            if upstream is None:
                self._record("upstream_error", decision.host, decision.port, reason="connection failed")
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                return
            if self._stop.is_set():
                return
            with self._lock:
                self._clients.add(upstream)
            self._record("allowed", decision.host, decision.port, endpoint[3][0])
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            client.settimeout(CONNECT_TIMEOUT)
            upstream.settimeout(CONNECT_TIMEOUT)
            while not self._stop.is_set():
                ready, _, _ = select.select((client, upstream), (), (), IDLE_TIMEOUT)
                if not ready:
                    return
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is client else client).sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            with self._lock:
                self._clients.discard(client)
                if upstream is not None:
                    self._clients.discard(upstream)
                self._threads.discard(threading.current_thread())
            client.close()
            if upstream is not None:
                upstream.close()
            self._slots.release()


def self_test():
    """Fail closed unless the policy refuses non-public and mixed answers before any connection."""
    def resolver(*addresses):
        answers = [(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM,
                    socket.IPPROTO_TCP, "", (address, 443, 0, 0) if ":" in address else (address, 443))
                   for address in addresses]
        return lambda *_: answers
    checks = (
        (("169.254.169.254",), "denied"),
        (("127.0.0.1",), "denied"),
        (("10.0.0.1",), "denied"),
        (("8.8.8.8", "169.254.169.254"), "denied"),
        (("8.8.8.8",), "allowed"),
    )
    for addresses, expected in checks:
        kind = decide(request_head("github.com:443"), resolver(*addresses)).kind
        if kind != expected:
            raise RuntimeError(f"egress self-test: {addresses} gave {kind}, expected {expected}")
    for host in ("169.254.169.254:443", "127.0.0.1:443", "example.com:443", "github.com:80"):
        if decide(request_head(host), resolver("8.8.8.8")).kind != "denied":
            raise RuntimeError(f"egress self-test: {host} was not denied")


def request_head(authority):
    return f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode()
