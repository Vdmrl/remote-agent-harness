"""Forward HTTP and CONNECT to configured DNS names and ports."""

from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import os
import re
import select
import socket
import threading
import time
from urllib.parse import urlsplit


INTERNAL_NAMES = {"gateway", "harness", "llm-proxy", "sandbox-manager", "mount-manager", "egress-proxy"}
HOP_HEADERS = {"connection", "proxy-connection", "proxy-authorization", "proxy-authenticate",
               "keep-alive", "te", "trailer", "transfer-encoding", "upgrade"}
MAX_BODY = 1024 * 1024
TIMEOUT = 8
NAT64 = ipaddress.ip_network("64:ff9b::/96")


def target(authority, default_port=None):
    match = re.fullmatch(r"([A-Za-z0-9.-]{1,253})(?::([0-9]{1,5}))?", authority)
    if not match:
        raise ValueError("invalid authority")
    host, port = match.groups()
    host = host.lower().removesuffix(".")
    parts = host.split(".")
    if (len(parts) < 2 or parts[0] in INTERNAL_NAMES or
            host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".arpa")) or
            not re.search(r"[a-z]", parts[-1]) or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in parts)):
        raise ValueError("invalid egress hostname")
    number = int(port) if port else default_port
    if number is None or not 1 <= number <= 65535:
        raise ValueError("invalid port")
    return host, number


def destinations(authority, allowlist, default_port=None):
    host, port = target(authority, default_port)
    if (host, port) not in allowlist:
        raise ValueError("destination is not allowlisted")
    # Use the validated socket addresses directly. Never resolve again at connect time.
    records = socket.getaddrinfo(host + ".", port, type=socket.SOCK_STREAM)
    for _, _, _, _, address in records:
        ip = ipaddress.ip_address(address[0])
        # Exclude IPv6 transition ranges as well as private or reserved addresses.
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or
                (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in NAT64 or address[3]))):
            raise ValueError("non-public destination")
    return host, port, records


def dial(records):
    for family, kind, protocol, _, address in records:
        peer = socket.socket(family, kind, protocol)
        peer.settimeout(TIMEOUT)
        try:
            peer.connect(address)
            return peer
        except OSError:
            peer.close()
    raise OSError("egress destination unavailable")


def without_hops(headers):
    excluded = HOP_HEADERS | {name.strip().lower() for item in headers.get_all("Connection", [])
                              for name in item.split(",")}
    return [(name, value) for name, value in headers.items() if name.lower() not in excluded]


class ProxyHandler(BaseHTTPRequestHandler):
    timeout = TIMEOUT
    rbufsize = 0

    def log_message(self, *_):
        pass

    def do_CONNECT(self):
        try:
            _, _, records = destinations(self.path, self.server.allowlist)
            if "Transfer-Encoding" in self.headers or self.headers.get_all("Content-Length", []) not in ([], ["0"]):
                raise ValueError("invalid CONNECT framing")
        except ValueError:
            self.send_error(403)
            return
        except OSError:
            self.send_error(502)
            return
        try:
            peer = dial(records)
        except OSError:
            self.send_error(502)
            return
        with peer:
            self.send_response(200, "Connection established")
            self.end_headers()
            deadline = time.monotonic() + 120
            sockets = {self.connection: peer, peer: self.connection}
            while time.monotonic() < deadline:
                pending, _, _ = select.select(list(sockets), [], [], TIMEOUT)
                if not pending:
                    break
                for source in pending:
                    data = source.recv(65536)
                    if not data:
                        return
                    sockets[source].sendall(data)

    def forward(self):
        try:
            url = urlsplit(self.path)
            if url.scheme != "http" or not url.netloc or url.fragment or url.path.startswith("//") or "\\" in self.path:
                raise ValueError("expected an absolute HTTP URL")
            host, port, records = destinations(url.netloc, self.server.allowlist, 80)
            lengths = self.headers.get_all("Content-Length", [])
            if ("Transfer-Encoding" in self.headers or len(lengths) > 1 or
                    lengths and not re.fullmatch(r"[0-9]{1,7}", lengths[0])):
                raise ValueError("invalid request framing")
            length = int(lengths[0]) if lengths else 0
        except ValueError:
            self.send_error(403)
            return
        except OSError:
            self.send_error(502)
            return
        if length > MAX_BODY:
            self.send_error(413)
            return
        body = self.rfile.read(length)
        if len(body) != length:
            self.send_error(400)
            return
        upstream = HTTPConnection(host, port, timeout=TIMEOUT)
        try:
            upstream.sock = dial(records)
            path = url._replace(scheme="", netloc="", path=url.path or "/").geturl()
            upstream.putrequest(self.command, path, skip_accept_encoding=True)
            for name, value in without_hops(self.headers):
                if name.lower() not in {"host", "content-length", "expect"}:
                    upstream.putheader(name, value)
            if lengths:
                upstream.putheader("Content-Length", str(length))
            upstream.putheader("Connection", "close")
            upstream.endheaders(body)
            response = upstream.getresponse()
        except (OSError, ValueError, HTTPException):
            self.send_error(502)
            return
        else:
            self.send_response(response.status)
            for name, value in without_hops(response.headers):
                if name.lower() != "content-length" or not response.chunked:
                    self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                data = response.read1(65536)
                if not data:
                    break
                self.wfile.write(data)
        finally:
            upstream.close()

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = forward


class Proxy(ThreadingHTTPServer):
    def __init__(self, address, allowlist):
        self.allowlist = frozenset(target(value.strip()) for value in allowlist.split(",") if value.strip())
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, ProxyHandler)

    def process_request(self, request, client_address):
        if self.slots.acquire(blocking=False):
            super().process_request(request, client_address)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


if __name__ == "__main__":
    with Proxy((os.environ["SANDBOX_EGRESS_PROXY_IP"], 8000), os.environ.get("SANDBOX_EGRESS_ALLOWLIST", "")) as proxy:
        proxy.serve_forever()
