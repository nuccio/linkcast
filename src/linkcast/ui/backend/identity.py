"""Who is signed in to the web page: the identity that IAP signs, checked here (#262).

The frontend forwards IAP's assertion; this module alone decides whether it is
valid and which address it holds. Signature (ES256, Google's public keys),
audience and expiry are checked by ``google-auth``, the issuer here. It logs
nothing.
"""

import functools

from linkcast.pipeline.entry import users

KEYS_URL = "https://www.gstatic.com/iap/verify/public_key"
ISSUER = "https://cloud.google.com/iap"
# The wait for the keys, read at every check: a changed key works at once.
KEYS_TIMEOUT_SECONDS = 10
CLOCK_SKEW_SECONDS = 30


def address_of(assertion: str, audience: str) -> str | None:
    """The address of a valid assertion for this service, as users store it, or None.

    Raises ``TransportError`` when the keys cannot be read.
    """
    from google.auth import exceptions
    from google.auth.transport import requests
    from google.oauth2 import id_token

    if not assertion:
        return None
    transport = functools.partial(requests.Request(), timeout=KEYS_TIMEOUT_SECONDS)
    try:
        claims = id_token.verify_token(
            assertion, transport, audience, certs_url=KEYS_URL, clock_skew_in_seconds=CLOCK_SKEW_SECONDS
        )
    except exceptions.TransportError:
        raise
    except (ValueError, exceptions.GoogleAuthError):
        return None
    email = claims.get("email")
    if claims.get("iss") != ISSUER or not isinstance(email, str):
        return None
    return users.normalize(email)
