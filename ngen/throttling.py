from rest_framework.throttling import ScopedRateThrottle

from ngen.services.client_address import client_address


class ClientAddressScopedRateThrottle(ScopedRateThrottle):
    """
    The throttle of the views that carry a throttle_scope. A request without
    credentials is counted by the address ngen.services.client_address reads,
    the same one the failed logins are counted by, so that there is one place
    that says who the client is.
    """

    def get_ident(self, request):
        return client_address(request)
