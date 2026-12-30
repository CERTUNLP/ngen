from django.conf import settings


def client_address(request, num_proxies=None):
    """
    The address a request comes from, for whatever counts by address: the
    request limits and the login attempts.

    Behind reverse proxies the connection is theirs, and each of them appends
    the address it got the request from to X-Forwarded-For. The client is the
    entry settings.NUM_PROXIES places from the end; whatever comes before it
    is what the client chose to send, and is not looked at. An entry that is
    empty is no address: the one of the connection is used.

    This is the only place that reads the header: the throttles go through it
    (ngen.throttling) and so does the count of failed logins.
    """
    if request is None:
        return ""
    if num_proxies is None:
        num_proxies = settings.NUM_PROXIES
    remote = request.META.get("REMOTE_ADDR") or ""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if num_proxies <= 0 or not forwarded:
        return remote
    addresses = forwarded.split(",")
    return addresses[-min(num_proxies, len(addresses))].strip() or remote
