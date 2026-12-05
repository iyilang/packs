from pathlib import Path
import socket
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_egress as egress


def answer(*addresses):
    return [(socket.AF_INET6 if ":" in addr else socket.AF_INET, socket.SOCK_STREAM,
             socket.IPPROTO_TCP, "", (addr, 443, 0, 0) if ":" in addr else (addr, 443))
            for addr in addresses]


def request(host):
    return f"CONNECT {host} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode()


class EgressPolicyTest(unittest.TestCase):
    def test_rejects_non_public_and_translation_addresses(self):
        for address in ("127.0.0.1", "10.0.0.1", "172.16.2.3", "192.168.1.1", "169.254.169.254",
                        "0.0.0.0", "100.64.0.1", "224.0.0.1", "::1", "fe80::1", "fc00::1",
                        "::ffff:169.254.169.254", "64:ff9b::808:808", "64:ff9b:1::808:808",
                        "2002:808:808::", "2001::808:808"):
            with self.subTest(address=address):
                self.assertFalse(egress.is_public(address))
        for address in ("8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8"):
            self.assertTrue(egress.is_public(address), address)

    def test_only_exact_github_https_origin_and_public_dns(self):
        lookup = lambda *_: answer("8.8.8.8")
        accepted = egress.decide(request("GITHUB.COM.:443"), lookup)
        self.assertEqual((accepted.kind, accepted.host, accepted.port), ("allowed", "github.com", 443))
        for target in ("169.254.169.254:443", "127.0.0.1:443", "github.com.evil.test:443",
                       "github.com:80", "evil.test:443", "github.com@:443", "[::1]:443"):
            self.assertEqual(egress.decide(request(target), lookup).kind, "denied", target)
        self.assertEqual(egress.decide(request("github.com:443"), lambda *_: answer("8.8.8.8", "10.0.0.1")).kind, "denied")
        self.assertEqual(egress.decide(b"GET https://github.com/ HTTP/1.1\r\n\r\n", lookup).kind, "malformed")
        self.assertEqual(egress.decide(b"CONNECT github.com:443 HTTP/1.1\r\n" + b"X" * egress.MAX_HEAD, lookup).kind, "malformed")
        self.assertEqual(egress.decide(request("github.com:443"), lambda *_: []).kind, "upstream_error")

    def test_redirect_destinations_are_rechecked_and_dns_is_pinned(self):
        lookups = []
        dials = []
        threads = []

        def resolve(host, port, *_):
            lookups.append((host, port))
            # A rebinding resolver gives a different answer on a later request.
            return answer("8.8.8.8" if len(lookups) == 1 else "1.1.1.1")

        def connect(endpoint):
            dials.append(endpoint)
            client, server = socket.socketpair()
            def upstream():
                with server:
                    server.recv(4096)
                    server.sendall(b"HTTP/1.1 302 Found\r\nLocation: https://169.254.169.254/\r\nContent-Length: 0\r\n\r\n")
            thread = threading.Thread(target=upstream)
            threads.append(thread)
            thread.start()
            return client

        def tunnel(path, host, send=None):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(path)
                client.sendall(request(host))
                response = client.recv(4096)
                if send is not None:
                    client.sendall(send)
                    response += client.recv(4096)
                return response

        with egress.EgressProxy(resolve=resolve, connect=connect) as proxy:
            response = tunnel(proxy.socket_path, "github.com:443", b"GET / HTTP/1.1\r\n\r\n")
            self.assertIn(b"200 Connection Established", response)
            self.assertIn(b"Location: https://169.254.169.254/", response)
            self.assertIn(b"403 Forbidden", tunnel(proxy.socket_path, "169.254.169.254:443"))
            self.assertEqual(len(dials), 1)
            # A second GitHub redirect/connection resolves independently; the
            # connector receives only that request's already-validated address.
            self.assertIn(b"200 Connection Established", tunnel(proxy.socket_path, "github.com:443", b"GET /next HTTP/1.1\r\n\r\n"))
            self.assertEqual([entry[3][0] for entry in dials], ["8.8.8.8", "1.1.1.1"])
            self.assertEqual(lookups, [("github.com", 443), ("github.com", 443)])
            self.assertEqual([entry["kind"] for entry in proxy.log], ["allowed", "denied", "allowed"])
        for thread in threads:
            thread.join(timeout=1)
            self.assertFalse(thread.is_alive())

    def test_dns_error_or_mixed_answer_never_connects(self):
        dials = []
        def unexpected(endpoint):
            dials.append(endpoint)
            raise AssertionError("forbidden destination was dialed")
        for answers in (answer("8.8.8.8", "169.254.169.254"), []):
            with egress.EgressProxy(resolve=lambda *_: answers, connect=unexpected) as proxy:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.settimeout(2)
                    client.connect(proxy.socket_path)
                    client.sendall(request("github.com:443"))
                    self.assertIn(b"403 Forbidden", client.recv(4096))
            self.assertEqual(dials, [])


if __name__ == "__main__":
    unittest.main()
