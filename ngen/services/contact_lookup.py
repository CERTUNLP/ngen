import ipaddress
import whois
import whoisit
import socket
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as ResolveTimeout
import requests
import logging

from urllib.parse import urljoin, urlparse
from publicsuffix2 import get_sld
from urllib3.exceptions import LocationParseError
from urllib3.util import parse_url

from ngen.models.common.parsing import StringIdentifier, StringType


logger = logging.getLogger(__name__)


# The IPv6 addresses given out as global unicast. What IPv6 calls global
# outside of them is multicast or an IPv4 address in another form (mapped,
# compatible, translated through a NAT64 gateway), private or not; so is a
# 6to4 address, which is inside
IPV6_GLOBAL_UNICAST = ipaddress.ip_network("2000::/3")
IPV6_6TO4 = ipaddress.ip_network("2002::/16")


class SecurityTxtRefused(Exception):
    """
    A security.txt url that is not looked up at all: not http(s), not a web
    port, a host that is not public, or a url written to be read in two ways
    (a user, a backslash, a blank).
    """


class PublicSession(requests.Session):
    """
    A session that only asks public hosts on a web port, whatever sent it
    there: the first url, a redirect, or a link found in an answer. The
    libraries that look a contact up follow both on their own.
    """

    def send(self, request, **kwargs):
        if ContactLookupService.checked_public_url(request.url) is None:
            raise requests.exceptions.InvalidURL(
                f"Not requested, not a public web host: {request.url!r}"
            )
        return super().send(request, **kwargs)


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
            session = PublicSession()
            # the adapter whoisit gives its own session: it waits and asks
            # again when a registry answers that it is asked too often
            session.mount(
                "https://", whoisit.utils.create_session().get_adapter("https://")
            )
            ContactLookupService.RDAP_SESSION = session
        session = ContactLookupService.RDAP_SESSION
        whoisit.utils._default_session["secure"] = session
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

            res = {}
            whoisit.bootstrap()
            # whoisit follows the redirects of a registry and, for a domain,
            # the link to the registrar that the registry answers with: each
            # of those is asked through a session that only reaches public
            # hosts
            session = ContactLookupService.rdap_session()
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
    # only the deployment can reach. The name is resolved here and again by
    # requests, so a name that changes its answer between the two (dns
    # rebinding) is not covered: the lookup is only for users trusted with
    # can_do_whois_full
    SECURITYTXT_TIMEOUT = 10
    DNS_TIMEOUT = SECURITYTXT_TIMEOUT
    SECURITYTXT_MAX_BYTES = 64 * 1024
    SECURITYTXT_PORTS = (80, 443)
    SECURITYTXT_REDIRECTS = (301, 302, 303, 307, 308)
    SECURITYTXT_REFUSED = (
        "Not looked up: only a public host on a web port (80, 443) is requested."
    )

    @staticmethod
    def resolve(hostname):
        """
        The addresses of ``hostname``, waited for as long as the page itself:
        getaddrinfo has no timeout of its own, and a resolver that does not
        answer would hold the worker.
        """
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            return pool.submit(socket.getaddrinfo, hostname, None).result(
                timeout=ContactLookupService.DNS_TIMEOUT
            )
        finally:
            # a resolution still running is left to end on its own
            pool.shutdown(wait=False)

    @staticmethod
    def is_public_host(hostname):
        """
        Whether every address the name resolves to is a public one.
        """
        try:
            infos = ContactLookupService.resolve(hostname)
        except (socket.gaierror, UnicodeError, ValueError, ResolveTimeout):
            return False
        if not infos:
            return False
        for info in infos:
            try:
                address = ipaddress.ip_address(info[4][0])
            except ValueError:
                return False
            if not ContactLookupService.is_public_address(address):
                return False
        return True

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
    def checked_public_url(url):
        """
        The url as requests writes it, or None when it is not one to ask for:
        only http(s), a public host, a web port, and no user, backslash,
        blank or control character in it.

        The host checked is the one requests connects to. requests reads a
        url with urllib3 and not with urlparse, and the two do not agree on
        where the host ends: in ``http://10.0.0.1\\@example.com/`` urlparse
        sees example.com and requests connects to 10.0.0.1. So the url is
        prepared as requests does and the host is taken from that; a url the
        two would still read differently is refused as well.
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
        if not ContactLookupService.is_public_host(host):
            return None
        return prepared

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
        A first url that fails the checks is refused, not missing. The url
        asked for is the checked one, as requests wrote it.
        """
        for hop in range(2):
            checked = ContactLookupService.checked_public_url(url)
            if checked is None:
                if hop == 0:
                    raise SecurityTxtRefused(url)
                return None
            url = checked
            with requests.get(
                url,
                timeout=ContactLookupService.SECURITYTXT_TIMEOUT,
                allow_redirects=False,
                stream=True,
            ) as response:
                if response.status_code in ContactLookupService.SECURITYTXT_REDIRECTS:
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
                body = response.raw.read(
                    ContactLookupService.SECURITYTXT_MAX_BYTES, decode_content=True
                )
                try:
                    text = body.decode(response.encoding or "utf-8", errors="replace")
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
            except SecurityTxtRefused:
                # Refused, not missing: the analyst is told why nothing came back
                return {"error": ContactLookupService.SECURITYTXT_REFUSED}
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
            return socket.gethostbyname(domain)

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
