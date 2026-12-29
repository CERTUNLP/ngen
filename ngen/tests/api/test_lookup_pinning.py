"""
A request of the contact lookup goes to the address that was checked, under
the name it was asked by: the name is not resolved a second time, by the
worker or by a proxy, and the certificate is verified against the name.

The servers are real ones on loopback addresses. 127.0.0.2 and 127.0.0.3 play
the public hosts and 127.0.0.1 the host inside the deployment, all three on
the same port, so that only the address tells them apart.
"""

import datetime
import gzip
import http.server
import ipaddress
import json
import os
import select
import shutil
import socket
import ssl
import tempfile
import threading
import time
from unittest.mock import patch

import requests
import whoisit
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.test import SimpleTestCase, override_settings

from ngen.models.common.parsing import StringType
from ngen.services.contact_lookup import (
    LOOKUP_DEADLINE,
    ContactLookupService,
    Deadline,
    LookupTimeout,
    NotPublicURL,
    PublicAdapter,
    PublicSession,
    SecurityTxtRefused,
)

PUBLIC = "127.0.0.2"
OTHER_PUBLIC = "127.0.0.3"
# public as well, and nothing listens there
SILENT = tuple(f"127.0.0.{last}" for last in range(4, 10))
SILENT_PUBLIC = SILENT[0]
INSIDE = "127.0.0.1"
REAL_GETADDRINFO = socket.getaddrinfo


class Handler(http.server.BaseHTTPRequestHandler):
    """
    Answers with the name of its server, and writes down what it was asked.
    /to/<name>/<path> redirects to <path> on <name>, same scheme and port.
    """

    protocol_version = "HTTP/1.1"

    BIG = 32 * 1024 * 1024

    def write_big(self):
        """
        Write BIG bytes, or as many as the client takes, and note how many.
        """
        server = self.server
        chunk = b"#" * 65536
        try:
            while server.sent < self.BIG:
                self.wfile.write(chunk)
                server.sent += len(chunk)
        except OSError:
            pass
        server.done.set()

    def drip(self):
        """
        A byte every few hundredths of a second, for as long as it is read.
        """
        try:
            for _ in range(150):
                self.wfile.write(b"a")
                self.wfile.flush()
                self.server.sent += 1
                time.sleep(0.02)
        except OSError:
            pass
        self.server.done.set()

    def do_GET(self):
        server = self.server
        server.asked.append((self.headers.get("Host"), self.path))
        server.encodings.append(self.headers.get("Accept-Encoding"))
        if self.path.startswith("/big-to/"):
            # a redirect with a body far beyond any limit
            name, _, path = self.path[len("/big-to/") :].partition("/")
            self.send_response(302)
            self.send_header(
                "Location", f"{server.scheme}://{name}:{server.server_port}/{path}"
            )
            self.send_header("Content-Length", str(self.BIG))
            self.end_headers()
            self.write_big()
            return
        if self.path == "/busy":
            # asked too often, come back in an hour, and a body to read first
            self.send_response(429)
            self.send_header("Retry-After", "3600")
            self.send_header("Content-Length", str(self.BIG))
            self.end_headers()
            self.write_big()
            return
        if self.path == "/big":
            self.send_response(200)
            self.send_header("Content-Length", str(self.BIG))
            self.end_headers()
            self.write_big()
            return
        if self.path == "/drip":
            self.send_response(200)
            self.send_header("Content-Length", "65536")
            self.end_headers()
            self.drip()
            return
        if self.path == "/drip-chunked":
            # one chunk announced whole and sent a byte at a time
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"10000\r\n")
            self.drip()
            return
        if self.path == "/gzip":
            # a little on the wire, a lot once inflated
            body = gzip.compress(b"\0" * self.BIG)
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/to/"):
            name, _, path = self.path[len("/to/") :].partition("/")
            self.send_response(302)
            self.send_header(
                "Location", f"{server.scheme}://{name}:{server.server_port}/{path}"
            )
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/domain/"):
            body = {"objectClassName": "domain", "handle": "X-1", "ldhName": "x.test"}
            if server.related:
                body["links"] = [{"rel": "related", "href": server.related}]
            body = json.dumps(body).encode()
            content_type = "application/rdap+json"
        else:
            body = f"Contact: mailto:abuse@{server.label}.test\n".encode()
            content_type = "text/plain"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, label, address, port=0, context=None):
        super().__init__((address, port), Handler)
        self.label = label
        self.scheme = "https" if context else "http"
        self.asked = []
        self.encodings = []
        self.sent = 0
        self.done = threading.Event()
        self.connections = 0
        self.names = []
        self.related = None
        if context:
            context.sni_callback = lambda sock, name, ctx: self.names.append(name)
            self.socket = context.wrap_socket(
                self.socket, server_side=True, do_handshake_on_connect=False
            )
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def verify_request(self, request, client_address):
        self.connections += 1
        return True

    def handle_error(self, request, client_address):
        # a handshake the client gave up, which is what some tests are about
        pass


class Proxy(threading.Thread):
    """
    An http proxy that tunnels (CONNECT) and writes down what it was asked.
    A request that is not a tunnel is answered with an error.
    """

    def __init__(self):
        super().__init__(daemon=True)
        self.asked = []
        self.listener = socket.create_server((INSIDE, 0))
        self.port = self.listener.getsockname()[1]
        self.start()

    def run(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(client,), daemon=True).start()

    def serve(self, client):
        with client:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
            method, target, _ = head.split(b"\r\n", 1)[0].decode().split(" ", 2)
            self.asked.append((method, target))
            if method != "CONNECT":
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            host, _, port = target.rpartition(":")
            try:
                # the proxy resolves a name with its own resolver
                upstream = socket.create_connection((host, int(port)), timeout=5)
            except OSError:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            with upstream:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                while True:
                    readable, _, _ = select.select([client, upstream], [], [], 5)
                    if not readable:
                        return
                    for sock in readable:
                        try:
                            data = sock.recv(65536)
                            if not data:
                                return
                            (upstream if sock is client else client).sendall(data)
                        except OSError:
                            # one side gave up, as a refused handshake does
                            return

    def close(self):
        self.listener.close()


def certificate_authority(directory, *names):
    """
    A certificate authority and a server certificate for ``names``, made for
    the test: the path of the authority and the context of the server.
    """
    now = datetime.datetime.now(datetime.timezone.utc)

    def certificate(subject, issuer, key, signing_key, extension):
        name = lambda cn: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        return (
            x509.CertificateBuilder()
            .subject_name(name(subject))
            .issuer_name(name(issuer))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(extension, critical=True)
            .sign(signing_key, hashes.SHA256())
        )

    pem = serialization.Encoding.PEM
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = certificate(
        "test ca", "test ca", ca_key, ca_key, x509.BasicConstraints(True, None)
    )
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = certificate(
        names[0],
        "test ca",
        key,
        ca_key,
        # the address of the server as well: a certificate checked against
        # the address of the connection would pass under any name
        x509.SubjectAlternativeName(
            [x509.DNSName(name) for name in names]
            + [x509.IPAddress(ipaddress.ip_address(PUBLIC))]
        ),
    )
    ca_path = os.path.join(directory, "ca.pem")
    leaf_path = os.path.join(directory, "leaf.pem")
    with open(ca_path, "wb") as file:
        file.write(ca.public_bytes(pem))
    with open(leaf_path, "wb") as file:
        file.write(leaf.public_bytes(pem))
        file.write(
            key.private_bytes(
                pem,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(leaf_path)
    return ca_path, context


class TestPinnedAddress(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.directory = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.directory, ignore_errors=True)
        cls.ca, context = certificate_authority(
            cls.directory, "good.test", "registrar.test"
        )
        cls.servers = []
        for attempt in range(5):
            # the three hosts share a port, free on the first address and
            # then hoped free on the other two
            try:
                cls.public = cls.serve("public", PUBLIC)
                cls.port = cls.public.server_port
                cls.other = cls.serve("other", OTHER_PUBLIC, cls.port)
                cls.inside = cls.serve("inside", INSIDE, cls.port)
                cls.tls = cls.serve("tls", PUBLIC, context=context)
                cls.tls_port = cls.tls.server_port
                cls.inside_tls = cls.serve("inside-tls", INSIDE, cls.tls_port)
                break
            except OSError:
                if attempt == 4:
                    raise
                cls.doClassCleanups()
                cls.servers = []
        cls.proxy = Proxy()
        cls.addClassCleanup(cls.proxy.close)

    @classmethod
    def serve(cls, *args, **kwargs):
        server = Server(*args, **kwargs)
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.servers.append(server)
        return server

    def setUp(self):
        for server in self.servers:
            server.asked.clear()
            server.encodings.clear()
            server.sent = 0
            server.done.clear()
            server.names.clear()
            server.connections = 0
            server.related = None
        self.proxy.asked.clear()
        # what each name answers, resolution after resolution: the last
        # answer is the one that stays
        self.answers = {}
        self.resolved = []
        patches = (
            patch(
                "ngen.services.contact_lookup.socket.getaddrinfo",
                side_effect=self.getaddrinfo,
            ),
            patch.object(
                ContactLookupService,
                "is_public_address",
                staticmethod(
                    lambda address: str(address) in (PUBLIC, OTHER_PUBLIC)
                    or str(address) in SILENT
                ),
            ),
            patch.object(
                ContactLookupService,
                "SECURITYTXT_PORTS",
                (self.port, self.tls_port),
            ),
            # the suite may run behind a proxy of its own
            patch.dict(os.environ, clear=False),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        for variable in list(os.environ):
            if variable.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
                del os.environ[variable]

    def getaddrinfo(self, host, *args, **kwargs):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            return REAL_GETADDRINFO(host, *args, **kwargs)
        self.resolved.append(host)
        answers = self.answers[host]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        port = args[0] if args and isinstance(args[0], int) else 0
        # one answer may carry several addresses
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in ([answer] if isinstance(answer, str) else answer)
        ]

    def url(self, name, path="", scheme="http"):
        port = self.tls_port if scheme == "https" else self.port
        return f"{scheme}://{name}:{port}/{path}"

    def assertNothingInside(self):
        self.assertEqual(self.inside.connections, 0)
        self.assertEqual(self.inside_tls.connections, 0)

    # dns rebinding

    def test_the_setup_reproduces_a_rebinding(self):
        # checked as before, by name, and then asked by name: the second
        # resolution sends the request inside the deployment
        self.answers["rebind.test"] = [PUBLIC, INSIDE]
        self.assertTrue(ContactLookupService.is_public_host("rebind.test"))
        response = requests.get(self.url("rebind.test"), timeout=5)
        self.assertIn("inside", response.text)
        self.assertEqual(self.inside.connections, 1)

    def test_a_name_that_changes_its_answer_is_asked_at_the_checked_address(self):
        self.answers["rebind.test"] = [PUBLIC, INSIDE]
        with PublicSession() as session:
            response = session.get(self.url("rebind.test", "x"), timeout=5)
        self.assertEqual(response.status_code, 200)
        self.assertIn("public", response.text)
        # under its name, at the address of the first and only resolution
        self.assertEqual(
            self.public.asked, [(f"rebind.test:{self.port}", "/x")]
        )
        self.assertEqual(self.resolved, ["rebind.test"])
        self.assertNothingInside()

    def test_the_security_txt_is_read_from_the_checked_address(self):
        self.answers["rebind.test"] = [PUBLIC, INSIDE]
        url, text = ContactLookupService.fetch_securitytxt(
            self.url("rebind.test", ".well-known/security.txt")
        )
        self.assertEqual(url, self.url("rebind.test", ".well-known/security.txt"))
        self.assertIn("abuse@public.test", text)
        self.assertEqual(self.resolved, ["rebind.test"])
        self.assertNothingInside()

    def test_a_name_that_is_inside_from_the_start_is_not_asked(self):
        self.answers["inside.test"] = [INSIDE]
        with PublicSession() as session, self.assertRaises(NotPublicURL):
            session.get(self.url("inside.test"), timeout=5)
        with self.assertRaises(SecurityTxtRefused):
            ContactLookupService.fetch_securitytxt(self.url("inside.test"))
        self.assertNothingInside()

    def test_the_next_address_is_tried_when_one_does_not_answer(self):
        # both from the one resolution that was checked
        self.answers["two.test"] = [(SILENT_PUBLIC, PUBLIC), INSIDE]
        with PublicSession() as session:
            response = session.get(self.url("two.test", "x"), timeout=5)
        self.assertIn("public", response.text)
        self.assertEqual(self.resolved, ["two.test"])
        self.assertNothingInside()
        # and one address inside among them refuses the name whole
        self.answers["mixed.test"] = [(PUBLIC, INSIDE)]
        with PublicSession() as session, self.assertRaises(NotPublicURL):
            session.get(self.url("mixed.test", "x"), timeout=5)
        self.assertNothingInside()

    def test_a_name_with_many_addresses_is_tried_at_three(self):
        # the one that answers is the sixth: it is not reached
        self.answers["many.test"] = [SILENT[:5] + (PUBLIC,)]
        with PublicSession() as session:
            with self.assertRaises(requests.exceptions.ConnectionError):
                session.get(self.url("many.test", "x"), timeout=5)
        self.assertEqual(self.public.connections, 0)
        self.assertEqual(self.resolved, ["many.test"])

    # the size of an answer

    def test_the_setup_reproduces_a_redirect_read_whole(self):
        # as before: requests reads the body of a redirect by itself to tell
        # where it leads, before the caller reads a byte, limit or not
        self.answers["first.test"] = [PUBLIC]
        response = requests.get(
            self.url("first.test", "big-to/second.test/security.txt"),
            allow_redirects=False,
            stream=True,
            timeout=5,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.public.sent, Handler.BIG)
        self.assertEqual(len(response.content), Handler.BIG)

    def test_the_body_of_a_redirect_is_read_up_to_the_limit(self):
        self.answers["first.test"] = [PUBLIC]
        self.answers["second.test"] = [OTHER_PUBLIC]
        url, text = ContactLookupService.fetch_securitytxt(
            self.url("first.test", "big-to/second.test/security.txt")
        )
        self.assertEqual(url, self.url("second.test", "security.txt"))
        self.assertIn("abuse@other.test", text)
        # the server gave up long before the end: nobody was reading
        self.assertTrue(self.public.done.wait(5))
        self.assertLess(self.public.sent, Handler.BIG // 2)

    def test_the_redirects_that_requests_follows_are_read_up_to_the_limit(self):
        # as whoisit asks: requests follows the redirect by itself
        self.answers["first.test"] = [PUBLIC]
        self.answers["second.test"] = [OTHER_PUBLIC]
        with PublicSession(PublicAdapter(max_bytes=1000)) as session:
            response = session.get(
                self.url("first.test", "big-to/second.test/final"), timeout=5
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("other", response.text)
        self.assertEqual(len(response.history), 1)
        self.assertEqual(len(response.history[0].content), 1000)
        self.assertTrue(self.public.done.wait(5))
        self.assertLess(self.public.sent, Handler.BIG // 2)

    def test_an_answer_is_read_up_to_the_limit(self):
        self.answers["big.test"] = [PUBLIC]
        url, text = ContactLookupService.fetch_securitytxt(self.url("big.test", "big"))
        self.assertEqual(len(text), ContactLookupService.SECURITYTXT_MAX_BYTES)
        self.assertTrue(self.public.done.wait(5))
        self.assertLess(self.public.sent, Handler.BIG // 2)
        # whoever reads the answer afterwards gets what was read, no more
        with PublicSession(PublicAdapter(max_bytes=1000)) as session:
            response = session.get(self.url("big.test", "big"), timeout=5, stream=True)
            self.assertEqual(len(response.content), 1000)
            self.assertEqual(len(b"".join(response.iter_content(100))), 1000)

    def test_a_compressed_answer_is_read_up_to_the_limit(self):
        self.answers["zip.test"] = [PUBLIC]
        with PublicSession(PublicAdapter(max_bytes=1000)) as session:
            response = session.get(self.url("zip.test", "gzip"), timeout=5)
        # no compression was asked for, and the one that came is undone up
        # to the limit and no further
        self.assertEqual(self.public.encodings, ["identity"])
        self.assertEqual(response.content, b"\0" * 1000)

    def test_an_answer_to_ask_again_later_is_not_waited_for(self):
        # urllib3 would read the body whole and sleep for as long as the
        # answer says before asking again: the rdap session does neither
        self.answers["busy.test"] = [PUBLIC]
        theirs = whoisit.utils._default_session["secure"]
        self.addCleanup(whoisit.utils._default_session.__setitem__, "secure", theirs)
        session = ContactLookupService.rdap_session()
        session.close()
        self.addCleanup(session.close)
        started = time.monotonic()
        response = session.get(self.url("busy.test", "busy"), timeout=5)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(len(response.content), ContactLookupService.RDAP_MAX_BYTES)
        self.assertEqual(self.public.connections, 1)
        self.assertTrue(self.public.done.wait(5))
        self.assertLess(self.public.sent, Handler.BIG // 2)

    # the time of a lookup

    def test_the_setup_reproduces_an_answer_that_outlasts_its_timeout(self):
        # as before: the timeout is of each wait, and no wait is that long
        self.answers["slow.test"] = [PUBLIC]
        started = time.monotonic()
        response = requests.get(self.url("slow.test", "drip"), stream=True, timeout=0.5)
        with self.assertRaises(Exception):
            response.raw.read(64 * 1024)
        self.assertGreater(time.monotonic() - started, 2)

    def test_an_answer_that_comes_a_byte_at_a_time_ends_with_the_lookup(self):
        self.answers["slow.test"] = [PUBLIC]
        for path in ("drip", "drip-chunked"):
            with self.subTest(path=path), override_settings(LOOKUP_TIMEOUT=0.5):
                started = time.monotonic()
                with PublicSession() as session, self.assertRaises(LookupTimeout):
                    session.get(self.url("slow.test", path), timeout=5)
                self.assertLess(time.monotonic() - started, 2)
                started = time.monotonic()
                with self.assertRaises(LookupTimeout):
                    ContactLookupService.fetch_securitytxt(self.url("slow.test", path))
                self.assertLess(time.monotonic() - started, 2)

    def test_the_time_is_of_the_lookup_and_not_of_each_request(self):
        self.answers["slow.test"] = [PUBLIC]
        token = LOOKUP_DEADLINE.set(Deadline(0.5))
        self.addCleanup(LOOKUP_DEADLINE.reset, token)
        started = time.monotonic()
        with self.assertRaises(LookupTimeout):
            ContactLookupService.fetch_securitytxt(self.url("slow.test", "drip"))
        connections = self.public.connections
        # what the lookup still had to ask is not asked
        with self.assertRaises(LookupTimeout):
            ContactLookupService.fetch_securitytxt(self.url("slow.test", "drip"))
        with PublicSession() as session, self.assertRaises(LookupTimeout):
            session.get(self.url("slow.test", "x"), timeout=5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.public.connections, connections)

    # redirects

    def test_each_hop_of_a_redirect_is_resolved_checked_and_pinned(self):
        self.answers["first.test"] = [PUBLIC, INSIDE]
        self.answers["second.test"] = [OTHER_PUBLIC, INSIDE]
        with PublicSession() as session:
            response = session.get(
                self.url("first.test", "to/second.test/final"), timeout=5
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("other", response.text)
        self.assertEqual(
            self.other.asked, [(f"second.test:{self.port}", "/final")]
        )
        self.assertEqual(self.resolved, ["first.test", "second.test"])
        self.assertNothingInside()

    def test_the_redirect_of_a_security_txt_is_pinned_too(self):
        self.answers["first.test"] = [PUBLIC, INSIDE]
        self.answers["second.test"] = [OTHER_PUBLIC, INSIDE]
        url, text = ContactLookupService.fetch_securitytxt(
            self.url("first.test", "to/second.test/security.txt")
        )
        self.assertEqual(url, self.url("second.test", "security.txt"))
        self.assertIn("abuse@other.test", text)
        self.assertNothingInside()

    def test_a_redirect_to_a_name_inside_is_not_followed(self):
        self.answers["first.test"] = [PUBLIC]
        self.answers["inside.test"] = [INSIDE]
        with PublicSession() as session, self.assertRaises(NotPublicURL):
            session.get(self.url("first.test", "to/inside.test/final"), timeout=5)
        self.assertIsNone(
            ContactLookupService.fetch_securitytxt(
                self.url("first.test", "to/inside.test/security.txt")
            )
        )
        self.assertNothingInside()

    # tls

    def test_the_certificate_is_verified_against_the_name(self):
        self.answers["good.test"] = [PUBLIC, INSIDE]
        with PublicSession() as session:
            response = session.get(
                self.url("good.test", "x", "https"), timeout=5, verify=self.ca
            )
        self.assertEqual(response.status_code, 200)
        # the handshake named the host, and so did the request
        self.assertEqual(self.tls.names, ["good.test"])
        self.assertEqual(self.tls.asked, [(f"good.test:{self.tls_port}", "/x")])
        self.assertEqual(self.resolved, ["good.test"])
        self.assertNothingInside()

    def test_a_name_that_ends_in_a_dot_is_verified_without_it(self):
        self.answers["good.test."] = [PUBLIC]
        with PublicSession() as session:
            response = session.get(
                self.url("good.test.", "x", "https"), timeout=5, verify=self.ca
            )
        self.assertEqual(response.status_code, 200)

    def test_a_certificate_of_another_name_is_refused(self):
        # the same server, so the same certificate, under a name that the
        # certificate does not have. The certificate does have the address
        # of the server: it is not what the certificate is checked against
        self.answers["wrong.test"] = [PUBLIC]
        with PublicSession() as session:
            with self.assertRaises(requests.exceptions.SSLError):
                session.get(
                    self.url("wrong.test", "x", "https"), timeout=5, verify=self.ca
                )
        self.assertEqual(self.tls.asked, [])

    def test_a_certificate_of_an_unknown_authority_is_refused(self):
        self.answers["good.test"] = [PUBLIC]
        with PublicSession() as session:
            with self.assertRaises(requests.exceptions.SSLError):
                session.get(self.url("good.test", "x", "https"), timeout=5)
        self.assertEqual(self.tls.asked, [])

    def test_the_verification_cannot_be_turned_off(self):
        self.answers["wrong.test"] = [PUBLIC]
        with PublicSession() as session, self.assertRaises(NotPublicURL):
            session.get(self.url("wrong.test", "x", "https"), timeout=5, verify=False)
        with PublicSession() as session, self.assertRaises(NotPublicURL):
            session.verify = False
            session.get(self.url("wrong.test", "x", "https"), timeout=5)
        self.assertEqual(self.tls.connections, 0)

    # an outbound proxy

    def test_an_https_request_through_a_proxy_is_tunnelled_to_the_address(self):
        # the proxy would resolve the name to the host inside: it is asked
        # for a tunnel to the checked address and never sees the name
        self.answers["good.test"] = [PUBLIC, INSIDE]
        proxies = {"https": f"http://{INSIDE}:{self.proxy.port}"}
        with PublicSession() as session:
            response = session.get(
                self.url("good.test", "x", "https"),
                timeout=5,
                verify=self.ca,
                proxies=proxies,
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.proxy.asked, [("CONNECT", f"{PUBLIC}:{self.tls_port}")])
        self.assertEqual(self.tls.names, ["good.test"])
        self.assertEqual(self.tls.asked, [(f"good.test:{self.tls_port}", "/x")])
        self.assertEqual(self.resolved, ["good.test"])
        self.assertNothingInside()

    def test_a_certificate_of_another_name_is_refused_through_a_proxy(self):
        self.answers["wrong.test"] = [PUBLIC]
        proxies = {"https": f"http://{INSIDE}:{self.proxy.port}"}
        with PublicSession() as session:
            with self.assertRaises(requests.exceptions.SSLError):
                session.get(
                    self.url("wrong.test", "x", "https"),
                    timeout=5,
                    verify=self.ca,
                    proxies=proxies,
                )
        self.assertEqual(self.tls.asked, [])

    def test_the_proxy_of_the_environment_is_tunnelled_the_same_way(self):
        self.answers["good.test"] = [PUBLIC, INSIDE]
        os.environ["HTTPS_PROXY"] = f"http://{INSIDE}:{self.proxy.port}"
        os.environ["REQUESTS_CA_BUNDLE"] = self.ca
        url, text = ContactLookupService.fetch_securitytxt(
            self.url("good.test", ".well-known/security.txt", "https")
        )
        self.assertIn("abuse@tls.test", text)
        self.assertEqual(self.proxy.asked, [("CONNECT", f"{PUBLIC}:{self.tls_port}")])
        self.assertNothingInside()

    def test_plain_http_is_not_asked_through_a_proxy(self):
        # a proxy is handed the whole url of a plain http request and
        # resolves the name itself: nothing is asked
        self.answers["rebind.test"] = [PUBLIC, INSIDE]
        proxies = {"http": f"http://{INSIDE}:{self.proxy.port}"}
        with PublicSession() as session, self.assertRaises(NotPublicURL):
            session.get(self.url("rebind.test", "x"), timeout=5, proxies=proxies)
        os.environ["HTTP_PROXY"] = f"http://{INSIDE}:{self.proxy.port}"
        self.answers["rebind.test"] = [PUBLIC]
        with self.assertRaises(SecurityTxtRefused) as refused:
            ContactLookupService.fetch_securitytxt(self.url("rebind.test"))
        self.assertEqual(
            str(refused.exception), ContactLookupService.SECURITYTXT_REFUSED_PROXY
        )
        # nor when the request is handed to the session already prepared,
        # which is when requests reads the proxy of the environment last
        prepared = requests.Request("GET", self.url("rebind.test", "x")).prepare()
        with PublicSession() as session, self.assertRaises(NotPublicURL):
            session.send(prepared, timeout=5)
        self.assertEqual(self.proxy.asked, [])
        self.assertEqual(self.public.asked, [])
        self.assertNothingInside()

    # rdap

    def test_rdap_and_the_link_to_the_registrar_are_pinned(self):
        # whoisit asks the registry and then the registrar that the registry
        # names: both names answer with the host inside the second time
        self.answers["good.test"] = [PUBLIC, INSIDE]
        self.answers["registrar.test"] = [PUBLIC, INSIDE]
        registry = self.url("good.test", "domain/example.com", "https")
        registrar = self.url("registrar.test", "domain/example.com", "https")
        self.tls.related = registrar
        theirs = whoisit.utils._default_session["secure"]
        self.addCleanup(whoisit.utils._default_session.__setitem__, "secure", theirs)
        session = ContactLookupService.rdap_session()
        # no connection kept from another test
        session.close()
        self.addCleanup(session.close)
        with patch("whoisit.bootstrap"), patch(
            "whoisit.build_query", return_value=("GET", registry, True)
        ), patch.object(session, "verify", self.ca):
            result = ContactLookupService.rdap_lookup("example.com", StringType.DOMAIN)
        self.assertNotIn("error", result)
        self.assertEqual(
            self.tls.asked,
            [
                (f"good.test:{self.tls_port}", "/domain/example.com"),
                (f"registrar.test:{self.tls_port}", "/domain/example.com"),
            ],
        )
        self.assertEqual(self.tls.names, ["good.test", "registrar.test"])
        self.assertEqual(self.resolved, ["good.test", "registrar.test"])
        self.assertNothingInside()

    def test_a_registrar_inside_is_not_asked(self):
        self.answers["good.test"] = [PUBLIC]
        self.answers["inside.test"] = [INSIDE]
        registry = self.url("good.test", "domain/example.com", "https")
        self.tls.related = self.url("inside.test", "domain/example.com", "https")
        theirs = whoisit.utils._default_session["secure"]
        self.addCleanup(whoisit.utils._default_session.__setitem__, "secure", theirs)
        session = ContactLookupService.rdap_session()
        # no connection kept from another test
        session.close()
        self.addCleanup(session.close)
        with patch("whoisit.bootstrap"), patch(
            "whoisit.build_query", return_value=("GET", registry, True)
        ), patch.object(session, "verify", self.ca):
            result = ContactLookupService.rdap_lookup("example.com", StringType.DOMAIN)
        self.assertIn("error", result)
        self.assertNothingInside()
