"""
The tokens of a session.
"""

from rest_framework_simplejwt.tokens import RefreshToken


class SessionRefreshToken(RefreshToken):
    """
    A refresh token that names itself: its jti goes in the ``sid`` claim,
    which every access token minted from it carries. The refresh cookie
    only travels to the token endpoints, so a request anywhere else can
    still say which session it belongs to, through its access token.
    """

    SESSION_CLAIM = "sid"

    def set_jti(self):
        super().set_jti()
        self.payload[self.SESSION_CLAIM] = self.payload["jti"]
