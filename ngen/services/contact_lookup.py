import contextvars
import ipaddress
import time
import whois
import whoisit
import socket
import zlib
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as ResolveTimeout
import requests
import logging

from urllib.parse import urljoin, urlparse
from publicsuffix2 import get_sld
from requests.adapters import HTTPAdapter
from requests.utils import select_proxy
from django.conf import settings
from urllib3.exceptions import HTTPError, LocationParseError
from urllib3.util import parse_url

from ngen.models.common.parsing import StringIdentifier, StringType


logger = logging.getLogger(__name__)


# The IPv6 addresses given out as global unicast. What IPv6 calls global
# outside of them is multicast or an IPv4 address in another form (mapped,
# compatible, translated through a NAT64 gateway), private or not; so is a
# 6to4 address, which is inside
IPV6_GLOBAL_UNICAST = ipaddress.ip_network("2000::/3")
IPV6_6TO4 = ipaddress.ip_network("2002::/16")


class Deadline:
    """
    The moment by which a lookup has to be over. A timeout of a socket only
    bounds each wait for it, so an answer that comes a byte at a time is
    never late for it: what is left until the deadline bounds the whole.
    """

    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def remaining(self):
        return self.end - time.monotonic()


# The deadline of the lookup that is running, set by the lookup as a whole.
# A request made outside of one gets a deadline of its own
LOOKUP_DEADLINE = contextvars.ContextVar("lookup_deadline", default=None)


def lookup_deadline():
    return LOOKUP_DEADLINE.get() or Deadline(settings.LOOKUP_TIMEOUT)


class LookupTimeout(requests.exceptions.Timeout):
    """
    The time a lookup is given was over before the answer was.
    """


class SecurityTxtRefused(Exception):
    """
    A security.txt url that is not looked up at all, with the reason to show:
    not http(s), not a web port, a host that is not public, a url written to
    be read in two ways (a user, a backslash, a blank), or plain http when
    the requests leave through a proxy.
    """


class NotPublicURL(requests.exceptions.InvalidURL):
    """
    A url that is not asked for: its host is not a public one on a web port.
    """


class PlainHTTPThroughProxy(NotPublicURL):
    """
    A plain http url that would leave through a proxy. The proxy is handed
    the whole url and resolves the name itself, so the request cannot be kept
    on the address that was checked, and it is not made.
    """


class PublicAdapter(HTTPAdapter):
    """
    Connects to the address that was checked, not to whatever the name
    resolves to by the time of the connection: a name can answer with a
    public address to the check and with a private one right after (dns
    rebinding). The name stays where the server needs it: the Host header,
    the SNI of the TLS handshake and the certificate, which is verified
    against the name and never against the address.

    Through a proxy the tunnel of an https request is asked for the address,
    so the proxy does not resolve the name either. A plain http request has
    no tunnel, and is not made through a proxy (a SOCKS one is given the
    address like a tunnel is).

    The answer is read here, whole, before requests or whoever asked gets to
    it: up to ``max_bytes`` and until the deadline of the lookup, whatever
    the answer is, the body of a redirect included. requests reads that one
    by itself and without a limit to follow it or to tell where it leads.
    """

    READ_SIZE = 8192

    def __init__(self, max_bytes=None):
        # No retries: urllib3 would read the answer it retries, and wait for
        # the next try, before this adapter gets to bound either
        super().__init__(max_retries=0)
        self.max_bytes = max_bytes or ContactLookupService.RDAP_MAX_BYTES

    def send(
        self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None
    ):
        if verify is False:
            raise NotPublicURL(
                f"Not requested without verifying the certificate: {request.url!r}"
            )
        # the proxies as requests finally settled them, the ones of the
        # environment included
        proxy = select_proxy(request.url, proxies)
        if (
            proxy
            and parse_url(request.url).scheme == "http"
            and not proxy.lower().startswith("socks")
        ):
            raise PlainHTTPThroughProxy(
                f"Not requested, plain http through a proxy: {request.url!r}"
            )
        deadline = lookup_deadline()
        remaining = deadline.remaining()
        if remaining <= 0:
            raise LookupTimeout(f"Not requested, the lookup took too long: {request.url!r}")
        # each wait of the socket: never longer than what is left
        waits = timeout if isinstance(timeout, tuple) else (timeout, timeout)
        connect, wait = (
            min(ContactLookupService.SECURITYTXT_TIMEOUT if each is None else each, remaining)
            for each in waits
        )
        try:
            response = super().send(
                request,
                # the body is not read by requests: see read_within_limits
                stream=True,
                timeout=(connect, wait),
                verify=verify,
                cert=cert,
                proxies=proxies,
            )
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if deadline.remaining() <= 0:
                # the wait that ended was the last one the lookup had left
                raise LookupTimeout(
                    f"The lookup took too long, no answer of {request.url!r}"
                )
            raise
        self.read_within_limits(response, deadline, wait)
        return response

    def read_within_limits(self, response, deadline, wait):
        """
        Read the body of ``response`` up to ``max_bytes`` and until the
        deadline, and leave it in the response as if requests had read it.
        What is beyond the limit is not read, and the connection not used
        again. Past the deadline the lookup is over.
        """
        raw = response.raw
        body = b""
        complete = False
        try:
            while len(body) < self.max_bytes:
                remaining = deadline.remaining()
                if remaining <= 0:
                    raise LookupTimeout(
                        f"The lookup took too long, the answer of {response.url!r} "
                        "was not read whole"
                    )
                sock = getattr(getattr(raw, "connection", None), "sock", None)
                if sock is not None:
                    sock.settimeout(min(wait, remaining))
                # What there is, not all that was asked for: a body that
                # comes a byte at a time is back here after each one. (The
                # line that opens a chunk and the ones that close a chunked
                # body are read whole, like the headers: see the task.)
                chunk = raw.read1(
                    min(self.READ_SIZE, self.max_bytes - len(body)),
                    decode_content=False,
                )
                if not chunk:
                    complete = True
                    break
                body += chunk
        except LookupTimeout:
            raw.close()
            raw.release_conn()
            raise
        except (HTTPError, OSError) as error:
            raw.close()
            raw.release_conn()
            if deadline.remaining() <= 0:
                # the wait of the socket that ended was the last one left
                raise LookupTimeout(
                    f"The lookup took too long, the answer of {response.url!r} "
                    "was not read whole"
                )
            raise requests.exceptions.ConnectionError(error, request=response.request)
        if not complete:
            raw.close()
        raw.release_conn()
        response._content = self.decoded(response, body)
        response._content_consumed = True

    def decoded(self, response, body):
        """
        The body without the compression of its transfer, within the same
        limit. The request asked for none, so this is an answer that did not
        listen: gzip and deflate are undone, anything else is left as it is.
        """
        encoding = response.headers.get("Content-Encoding", "").strip().lower()
        if encoding not in ("gzip", "x-gzip", "deflate"):
            return body
        # 47: zlib or gzip, told apart by the header of the stream; -15: a
        # deflate stream without the header it should have, which some send
        for wbits in (47, -15):
            try:
                return zlib.decompressobj(wbits).decompress(body, self.max_bytes)
            except zlib.error:
                continue
        return body

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(
            request, verify, cert
        )
        address = getattr(request, "public_address", None)
        if address is None or verify is False:
            # only PublicSession sends through this adapter, and it sets the
            # address
            raise ValueError(f"Not requested, not checked: {request.url!r}")
        name = host_params["host"]
        host_params["host"] = address
        if host_params["scheme"] == "https":
            pool_kwargs["server_hostname"] = name
            # as urllib3 does with the name it connects to: a certificate
            # never carries the dot that ends a fully qualified name
            pool_kwargs["assert_hostname"] = name.rstrip(".")
        return host_params, pool_kwargs


class PublicSession(requests.Session):
    """
    A session that only asks public hosts on a web port, whatever sent it
    there: the first url, a redirect, or a link found in an answer. The
    libraries that look a contact up follow both on their own.

    Every request, so every hop of a redirect, is resolved and checked here,
    once, and sent to one of those addresses (see PublicAdapter).
    """

    def __init__(self, adapter=None):
        super().__init__()
        adapter = adapter or PublicAdapter()
        self.mount("https://", adapter)
        self.mount("http://", adapter)
        # The adapter reads up to a limit, which a compressed answer would
        # meet in the middle of its stream: none is asked for
        self.headers["Accept-Encoding"] = "identity"

    def send(self, request, **kwargs):
        if ContactLookupService.out_of_time():
            raise LookupTimeout(
                f"Not requested, the lookup took too long: {request.url!r}"
            )
        target = ContactLookupService.public_target(request.url)
        if target is None:
            raise NotPublicURL(
                f"Not requested, not a public web host: {request.url!r}"
            )
        url, addresses = target
        # http.client would write the address of the connection
        request.headers["Host"] = parse_url(url).netloc
        for tried, address in enumerate(addresses, 1):
            request.public_address = address
            try:
                return super().send(request, **kwargs)
            except (
                requests.exceptions.SSLError,
                requests.exceptions.ProxyError,
            ):
                raise
            except requests.exceptions.ConnectionError:
                # an address that does not answer: the next one of the same
                # resolution is tried, as a connection by name would
                if tried == len(addresses):
                    raise


class ContactLookupService:

    @staticmethod
    def clean_email(email):
        """
        Limpia una dirección de correo electrónico eliminando espacios y caracteres no deseados.
        """
        if not email:
            return ""
        return email.strip(" <>'\"\n\r\t").lower()

    @staticmethod
    def whois_lookup(domain, str_type=None):
        """
        Perform WHOIS lookup for a domain.

        https://www.rfc-editor.org/rfc/rfc2142#section-4
        """
        try:
            if not StringIdentifier.network_map[str_type] in [
                StringType.DOMAIN,
                StringType.CIDR,
            ]:
                return {"error": "Invalid domain or IP."}
            if ContactLookupService.out_of_time():
                return {"error": ContactLookupService.LOOKUP_TOOK_TOO_LONG}

            whois_data = whois.whois(domain)
            emails = whois_data.get("emails", [])
            emails = emails if type(emails) == list else [emails]
            emails = [ContactLookupService.clean_email(e) for e in emails if e]
            return {
                "raw": whois_data,
                "abuse_emails": emails,
            }

        except Exception as e:
            logger.error(f"Error in WHOIS lookup: {e}")
            return {"error": str(e)}

    RDAP_SESSION = None

    @staticmethod
    def rdap_session():
        """
        The session whoisit asks through, one that only reaches public hosts.

        whoisit keeps a session of its own and takes the one it is given only
        when it has none, which is never: so ours is put in its place, and a
        whoisit that would still ask through another one is not asked at all.
        """
        if ContactLookupService.RDAP_SESSION is None:
            # Without the retries whoisit gives the adapter of its own
            # session. urllib3 makes them where nothing here bounds them: it
            # reads the body of the answer it retries whole, and waits for as
            # long as that answer says in Retry-After
            ContactLookupService.RDAP_SESSION = PublicSession(
                PublicAdapter(max_bytes=ContactLookupService.RDAP_MAX_BYTES)
            )
        session = ContactLookupService.RDAP_SESSION
        whoisit.utils._default_session["secure"] = session
        # and the one it downloads the list of registries with
        whoisit._bootstrap.session = session
        if whoisit.utils.get_session(session) is not session:
            raise RuntimeError("whoisit does not ask through the session it is given")
        return session

    @staticmethod
    def rdap_lookup(ip_or_domain, str_type=None, url=None):
        """
        Perform RDAP lookup for a domain or IP.

        https://www.rfc-editor.org/rfc/rfc2142#section-4
        """
        try:
            if str_type == None:
                return {"error": "Invalid domaian, IP or ASN value."}
            if ContactLookupService.out_of_time():
                return {"error": ContactLookupService.LOOKUP_TOOK_TOO_LONG}

            res = {}
            # whoisit follows the redirects of a registry and, for a domain,
            # the link to the registrar that the registry answers with: each
            # of those is asked through a session that only reaches public
            # hosts
            session = ContactLookupService.rdap_session()
            whoisit.bootstrap()
            if str_type == StringType.ASN:
                res = whoisit.asn(ip_or_domain, session=session)
            elif StringIdentifier.network_map[str_type] == StringType.CIDR:
                res = whoisit.ip(ip_or_domain, session=session)
            elif StringIdentifier.network_map[str_type] == StringType.DOMAIN:
                res = whoisit.domain(ip_or_domain, session=session)
            else:
                return {"error": "Invalid domain, IP or ASN."}

            res.pop("network", None)

            logger.debug(f"RDAP lookup result: {res}")
            # Using else with this could be dangerous. I don't know what
            # this library does with the string and maybe we should check
            # it for every lookup
            #     res = whoisit.entity(ip_or_domain)
            emails = []
            try:
                e = res.get("entities", {})
                for typ in ["abuse", "technical", "administrative", "registrant"]:
                    if typ in e:
                        for card in e[typ]:
                            if "email" in card:
                                emails.append(card["email"])
                        if len(emails) > 0:
                            break
            except Exception as e:
                logger.error(f"Error in RDAP lookup: {e}")

            emails = [ContactLookupService.clean_email(e) for e in emails if e]

            return {"raw": res, "abuse_emails": emails}

        except Exception as e:
            logger.error(f"Error in RDAP lookup: {e}")
            return {"error": str(e)}

    # A security.txt is fetched from a host that the user named: the request
    # leaves from inside the deployment, so it must not reach anything that
    # only the deployment can reach. The name is resolved once, here, and the
    # request goes to the address that was checked (see PublicAdapter), so a
    # name that changes its answer after the check (dns rebinding) gains
    # nothing
    #
    # SECURITYTXT_TIMEOUT bounds each wait of a socket, not a request: the
    # whole of a lookup is bounded by its deadline (settings.LOOKUP_TIMEOUT),
    # and the task that runs it by the time limits of celery
    SECURITYTXT_TIMEOUT = 10
    DNS_TIMEOUT = SECURITYTXT_TIMEOUT
    SECURITYTXT_MAX_BYTES = 64 * 1024
    # An rdap answer or the list of registries, far below this
    RDAP_MAX_BYTES = 1024 * 1024
    # The addresses of a name that are tried, each for as long as a socket
    # waits: a name may answer with as many as it likes
    MAX_ADDRESSES = 3
    LOOKUP_TOOK_TOO_LONG = "Not looked up: the lookup took too long."
    SECURITYTXT_PORTS = (80, 443)
    SECURITYTXT_REDIRECTS = (301, 302, 303, 307, 308)
    SECURITYTXT_REFUSED = (
        "Not looked up: only a public host on a web port (80, 443) is requested."
    )
    SECURITYTXT_REFUSED_PROXY = (
        "Not looked up: plain http is not requested through a proxy."
    )

    @staticmethod
    def out_of_time():
        """
        Whether the lookup that is running is past its deadline.
        """
        return lookup_deadline().remaining() <= 0

    @staticmethod
    def resolve(hostname):
        """
        The addresses of ``hostname``, waited for as long as the page itself
        and never past the deadline of the lookup: getaddrinfo has no timeout
        of its own, and a resolver that does not answer would hold the worker.
        """
        timeout = min(ContactLookupService.DNS_TIMEOUT, lookup_deadline().remaining())
        if timeout <= 0:
            raise ResolveTimeout()
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            return pool.submit(socket.getaddrinfo, hostname, None).result(
                timeout=timeout
            )
        finally:
            # a resolution still running is left to end on its own
            pool.shutdown(wait=False)

    @staticmethod
    def public_addresses(hostname):
        """
        The addresses of the name to ask, the IPv4 ones first and no more
        than MAX_ADDRESSES, or none when any address the name resolves to is
        not a public one.
        """
        try:
            infos = ContactLookupService.resolve(hostname)
        except (socket.gaierror, UnicodeError, ValueError, ResolveTimeout):
            return []
        addresses = []
        for info in infos or []:
            try:
                address = ipaddress.ip_address(info[4][0])
            except ValueError:
                return []
            if not ContactLookupService.is_public_address(address):
                return []
            if address not in addresses:
                addresses.append(address)
        addresses.sort(key=lambda address: address.version)
        return [
            str(address) for address in addresses[: ContactLookupService.MAX_ADDRESSES]
        ]

    @staticmethod
    def is_public_host(hostname):
        """
        Whether every address the name resolves to is a public one.
        """
        return bool(ContactLookupService.public_addresses(hostname))

    @staticmethod
    def is_public_address(address):
        """
        Whether a page can be asked from ``address``: a global unicast one.
        """
        if not address.is_global or address.is_multicast:
            return False
        if address.version == 4:
            return True
        return address in IPV6_GLOBAL_UNICAST and address not in IPV6_6TO4

    @staticmethod
    def written_url(url):
        """
        The url as requests writes it and its host, or None when it is not
        one to ask for: only http(s), a web port, and no user, backslash,
        blank or control character in it. Nothing is resolved here.

        The host is the one requests connects to. requests reads a url with
        urllib3 and not with urlparse, and the two do not agree on where the
        host ends: in ``http://10.0.0.1\\@example.com/`` urlparse sees
        example.com and requests connects to 10.0.0.1. So the url is prepared
        as requests does and the host is taken from that; a url the two would
        still read differently is refused as well.
        """
        if not isinstance(url, str) or "\\" in url:
            return None
        if any(char.isspace() or not char.isprintable() for char in url):
            return None
        try:
            prepared = requests.Request("GET", url).prepare().url
            target = parse_url(prepared)
            parsed = urlparse(prepared)
            parsed_host, parsed_port = parsed.hostname, parsed.port
        except (requests.RequestException, LocationParseError, ValueError):
            return None
        if target.scheme not in ("http", "https") or not target.host:
            return None
        if target.auth is not None or "@" in parsed.netloc:
            return None
        host = target.host.strip("[]").lower()
        if host != (parsed_host or "").lower() or target.port != parsed_port:
            return None
        if (
            target.port is not None
            and target.port not in ContactLookupService.SECURITYTXT_PORTS
        ):
            return None
        return prepared, host

    @staticmethod
    def public_target(url):
        """
        The url as requests writes it and the addresses to ask it from, or
        None when it is not one to ask for: see written_url, and its host has
        to resolve to public addresses only. The name is resolved here and
        nowhere else: the request goes to one of the addresses returned.
        """
        written = ContactLookupService.written_url(url)
        if written is None:
            return None
        prepared, host = written
        addresses = ContactLookupService.public_addresses(host)
        if not addresses:
            return None
        return prepared, addresses

    @staticmethod
    def checked_public_url(url):
        """
        The url as requests writes it, or None when it is not one to ask for.
        """
        target = ContactLookupService.public_target(url)
        return target[0] if target else None

    @staticmethod
    def validate_securitytxt_url(url):
        """
        Whether the url of a security.txt lookup is one that is looked up.
        """
        return ContactLookupService.checked_public_url(url) is not None

    @staticmethod
    def fetch_securitytxt(url):
        """
        The url finally read and the text behind it, or None when there is
        none. A redirect is followed one hop, to a target that passes the same
        checks: requests would otherwise follow it anywhere, checked or not.
        A first url that fails the checks is refused, not missing. Each hop
        is resolved, checked and sent to the checked address by the session,
        and its answer read up to SECURITYTXT_MAX_BYTES, a redirect as well.
        """
        adapter = PublicAdapter(max_bytes=ContactLookupService.SECURITYTXT_MAX_BYTES)
        with PublicSession(adapter) as session:
            for hop in range(2):
                try:
                    if ContactLookupService.written_url(url) is None:
                        raise NotPublicURL(url)
                    response = session.get(
                        url,
                        timeout=ContactLookupService.SECURITYTXT_TIMEOUT,
                        allow_redirects=False,
                        stream=True,
                    )
                except NotPublicURL as refused:
                    if hop > 0:
                        return None
                    if isinstance(refused, PlainHTTPThroughProxy):
                        raise SecurityTxtRefused(
                            ContactLookupService.SECURITYTXT_REFUSED_PROXY
                        )
                    raise SecurityTxtRefused(ContactLookupService.SECURITYTXT_REFUSED)
                except requests.exceptions.RequestException:
                    raise
                except ValueError:
                    # requests reads the Location of a redirect on its own,
                    # and one that is not a url at all fails there
                    return None
                with response:
                    # the url as it was asked for
                    url = response.url
                    if (
                        response.status_code
                        in ContactLookupService.SECURITYTXT_REDIRECTS
                    ):
                        location = response.headers.get("Location")
                        if not location:
                            return None
                        try:
                            url = urljoin(url, location)
                        except ValueError:
                            # a Location that is not a url at all
                            return None
                        continue
                    if response.status_code != 200:
                        return None
                    # read by the adapter, up to its limit
                    body = response.content
                    try:
                        text = body.decode(
                            response.encoding or "utf-8", errors="replace"
                        )
                    except LookupError:
                        # a charset that the server made up
                        text = body.decode("utf-8", errors="replace")
                    return url, text
        return None

    @staticmethod
    def securitytxt_lookup(domain, str_type=None, url=None):
        """
        Perform security.txt lookup for a domain.

        https://datatracker.ietf.org/doc/html/rfc9116#section-2.5.3
        """
        try:
            if (
                not StringIdentifier.network_map[str_type]
                in [StringType.DOMAIN, StringType.CIDR]
                and not str_type == StringType.URL
            ):
                return {"error": "Invalid domain or URL."}

            if url and str_type == StringType.URL:
                server = "/".join(url.split("/")[:3])
                parsed_url = f"{server}/.well-known/security.txt"
            else:
                parsed_url = f"https://{domain}/.well-known/security.txt"

            try:
                found = ContactLookupService.fetch_securitytxt(parsed_url)
            except SecurityTxtRefused as refused:
                # Refused, not missing: the analyst is told why nothing came back
                return {"error": str(refused)}
            except LookupTimeout:
                return {"error": ContactLookupService.LOOKUP_TOOK_TOO_LONG}
            if found is None:
                return {"error": "No security.txt found."}
            # the url read, after a redirect, is the one shown
            parsed_url, text = found

            abuse_emails = [
                l.split(":")[-1].strip()
                for l in text.lower().split("\n")
                if l.startswith("contact: mailto:")
            ]
            abuse_emails = [
                ContactLookupService.clean_email(e) for e in abuse_emails if e
            ]
            return {
                "url": parsed_url,
                "raw": text,
                "abuse_emails": abuse_emails,
            }

        except Exception as e:
            logger.error(f"Error in security txt lookup: {e}")
            return {"error": str(e)}

    @staticmethod
    def ngen_lookup(domain_or_ip):
        """
        Perform a search for contact info based on self database.
        """
        from ngen.models.constituency import Network

        # Get the domain value from the filter
        if domain_or_ip:
            # Create an address-like object to pass to the parents_of method
            # Assuming you're looking for domain-based parents
            address = Network(
                address_value=domain_or_ip
            )  # You could adjust this based on the value type

            # Call the parents_of method to get parent networks
            network = Network.objects.parents_of(address).first()
            if network:
                emails = []
                contacts = network.contacts.all()
                if contacts:
                    emails = [
                        ContactLookupService.clean_email(c.username)
                        for c in contacts
                        if c.type == "email" and c.username
                    ]
                entity = network.network_entity
                return {
                    "query": domain_or_ip,
                    "type": address.sid.network_type,
                    "data": {
                        "network": network.address_value,
                        "entity": entity.name if entity else None,
                        "abuse_emails": emails,
                    },
                    "abuse_emails": emails,
                }
        return {"error": "No contact info found."}

    @staticmethod
    def resolve_ip(domain):
        """
        Resuelve la dirección IP de un dominio.
        """
        try:
            # through the resolver that is waited for DNS_TIMEOUT and no
            # more: gethostbyname waits as long as the system resolver does
            for info in ContactLookupService.resolve(domain):
                if info[0] == socket.AF_INET:
                    return info[4][0]
            raise socket.gaierror(f"No IPv4 address for {domain}")

        except Exception as e:
            logger.error(f"Error in resolving domain: {e}")
            raise e

    @staticmethod
    def get_contact_info_for_type(domain_or_ip, str_type4, url=None):
        """
        Realiza la búsqueda de información de contacto basica de WHOIS, RDAP y security.txt.
        """
        contact_info = {
            "whois": ContactLookupService.whois_lookup(domain_or_ip, str_type4),
            "rdap": ContactLookupService.rdap_lookup(domain_or_ip, str_type4),
            "securitytxt": ContactLookupService.securitytxt_lookup(
                domain_or_ip, str_type4, url=url
            ),
        }

        return {
            "query": domain_or_ip,
            "type": str_type4,
            "data": contact_info,
            "abuse_emails": [
                r
                for r in list(
                    set(
                        contact_info["whois"].get("abuse_emails", [])
                        + contact_info["rdap"].get("abuse_emails", [])
                        + contact_info["securitytxt"].get("abuse_emails", [])
                    )
                )
                if r
            ],
        }

    @staticmethod
    def get_contact_info_of_type(domain_or_ip, str_type, url=None):
        """
        Realiza la búsqueda de información de contacto combinada de WHOIS, RDAP y security.txt.
        """
        return ContactLookupService.get_contact_info_for_type(
            domain_or_ip, str_type, url=url
        )

    @staticmethod
    def get_contact_info_external(url_ip_domain, scope=None):
        """
        The lookup of contact_info_external, as a whole, within the time a
        lookup is given (settings.LOOKUP_TIMEOUT): every name it resolves and
        every page it asks for is waited for what is left of it, and what is
        still to be looked up when it is over is answered as not looked up.
        """
        token = LOOKUP_DEADLINE.set(Deadline(settings.LOOKUP_TIMEOUT))
        try:
            return ContactLookupService.contact_info_external(url_ip_domain, scope)
        finally:
            LOOKUP_DEADLINE.reset(token)

    @staticmethod
    def contact_info_external(url_ip_domain, scope=None):
        """
        Perform combined WHOIS, RDAP and security.txt lookup for a domain, IP or URL.
        scope: "internal" for Ngen data, "external" for whois/rdap data or None for both

        Returns a dictionary with the results of the lookups with the following
        keys:
        - ngen: Lookup results from the internal NGEN database.
        - original: Lookup results for the original input.
        - hostname: Lookup results for the hostname extracted from the URL. If the
            input is a domain, this will be the same as the original lookup. If the original
            input is an IP, this will be None.
        - solved_domain: Lookup results for the IP of the domain. If the original input
            is a IP, this will be None. If the original input is a domain, this will be the
            lookup results for the IP of the domain. If the original input is a URL, this will
            be the lookup results for the IP of the hostname.
        - sld: Lookup results for the second level domain of the hostname. If the original
            input is an IP, this will be None. If the original input is a domain, this will be
            the lookup results for the second level domain of the domain. If the original input
            is a URL, this will be the lookup results for the second level domain of the hostname
            if the hostname is a domain. If the original input is a SLD this will be the same as
            the hostname lookup and the original lookup.
        - abuse_emails: List of unique abuse emails found in all the lookups.
        """
        result = {}

        if scope == "internal" or scope is None:
            result["ngen"] = ContactLookupService.ngen_lookup(url_ip_domain)

        if scope == "external" or scope is None:
            # Guess the type of the query input
            original_type = StringIdentifier.guess(url_ip_domain)

            # Get the lookup for the original query input
            result["original"] = ContactLookupService.get_contact_info_of_type(
                url_ip_domain, original_type
            )

            hostname_query = None
            hostname_type = None
            solved_domain_query = None
            url = None

            try:
                if original_type == StringType.URL:
                    # Extract the hostname from the URL
                    url = url_ip_domain
                    hostname_query = urlparse(url_ip_domain).hostname
                    hostname_type = StringIdentifier.guess(hostname_query)
                elif original_type == StringType.DOMAIN:
                    # Use the domain as the hostname
                    hostname_query = url_ip_domain
                    hostname_type = StringType.DOMAIN
            except Exception as e:
                logger.error(f"Error in extracting hostname <{url_ip_domain}>: {e}")

            if hostname_query:
                # Get the lookup for the hostname
                result["hostname"] = ContactLookupService.get_contact_info_of_type(
                    hostname_query, hostname_type, url=url
                )

                if hostname_type == StringType.DOMAIN:
                    # If original input is a domain or an url with a domain
                    # Ex: example.com or http://sub.example.com/path

                    try:
                        # Get the IP of domain
                        solved_domain_query = ContactLookupService.resolve_ip(
                            hostname_query
                        )
                        # The name is resolved by the resolver of the
                        # deployment: an address that is not public is
                        # neither shown nor looked up outside
                        if ContactLookupService.is_public_address(
                            ipaddress.ip_address(solved_domain_query)
                        ):
                            solved_domain_type = StringIdentifier.guess(
                                solved_domain_query
                            )
                            result["solved_domain"] = (
                                ContactLookupService.get_contact_info_of_type(
                                    solved_domain_query, solved_domain_type, url=url
                                )
                            )
                        else:
                            solved_domain_query = None
                            logger.debug(
                                f"<{hostname_query}> resolves to an address that is not public"
                            )
                    except Exception as e:
                        logger.debug(
                            f"Error in resolving domain <{hostname_query}> from <{url_ip_domain}>: {e}"
                        )

                    try:
                        # Get the second level domain
                        sld = get_sld(hostname_query)

                        if sld == hostname_query:
                            result["sld_hostname"] = result["hostname"]
                        elif sld == solved_domain_query:
                            result["sld_solved_domain"] = result["solved_domain"]
                        else:
                            result["sld"] = (
                                ContactLookupService.get_contact_info_of_type(
                                    sld, StringType.DOMAIN, url=url
                                )
                            )
                    except Exception as e:
                        logger.debug(
                            f"Error in getting SLD <{hostname_query}> from <{url_ip_domain}>: {e}"
                        )

        result["abuse_emails"] = list(
            set(
                result.get("original", {}).get("abuse_emails", [])
                + result.get("ngen", {}).get("abuse_emails", [])
                + result.get("hostname", {}).get("abuse_emails", [])
                + result.get("solved_domain", {}).get("abuse_emails", [])
                + result.get("sld", {}).get("abuse_emails", [])
            )
        )

        return result

    @staticmethod
    def get_address_info(
        domain_or_ip,
        with_contacts=False,
        with_networks=False,
        with_entity=False,
        with_events=False,
    ):
        """
        Perform a search for address info based on self database.
        if with_contacts is True, should have permission ngen.can_view_contacts,
        if with_events is True, should have permission ngen.can_view_events,
        if with_networks is True, should have permission ngen.can_view_networks,
        if with_entity is True, should have permission ngen.can_view_entities,
        if with_cases is True, should have permission ngen.can_view_cases.
        Returns a dictionary with the results of the lookups with the following
        keys:
        - query: The original query input.
        - type: The guessed type of the input (IP, DOMAIN, URL, ASN).
        - data: A dictionary with the following keys:
            - network: The network that contains the IP or domain.
            - parent_networks: A list of parent networks of the network.
            - entity: The entity associated with the network.
            - contacts: A list of contacts associated with the network.
        """
        from ngen.models.constituency import Network

        # Get the domain value from the filter
        if domain_or_ip:
            # Create an address-like object to pass to the parents_of method
            # Assuming you're looking for domain-based parents
            address = Network(
                address_value=domain_or_ip
            )  # You could adjust this based on the value type

            result = {"query": domain_or_ip, "type": address.sid.network_type}
            data = {
                "parent_networks": [],
                "entity": None,
                "contacts": [],
                "events": [],
            }

            # Call the parents_of method to get parent networks
            parent_networks = Network.objects.parents_of(address).all()
            network = parent_networks[0] if parent_networks else None

            if with_networks:
                data["parent_networks"] = [str(n) for n in parent_networks]

            if network:
                if with_contacts:
                    contacts = network.contacts.all()
                    if contacts:
                        data["contacts"] = [
                            {
                                "type": c.type,
                                "username": c.username,
                                "name": c.name,
                                "role": c.role,
                            }
                            for c in contacts
                        ]
                if with_entity:
                    data["entity"] = str(network.network_entity)

            if with_events:
                from ngen.models import Event

                events = Event.objects.children_of_by_string(domain_or_ip)
                if events:
                    data["events"] = [
                        {
                            "uuid": str(e.uuid),
                            "address": e.address_value,
                            "taxonomy": e.taxonomy.name if e.taxonomy else None,
                            "feed": e.feed.name if e.feed else None,
                            "date": e.date,
                        }
                        for e in events
                    ]

            result["data"] = data
            return result
        return {"error": "No contact info found."}
