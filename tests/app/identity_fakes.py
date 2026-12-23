"""Keys made in the test and a fake transport for the certificate addresses of Google, with no network.

Only the HTTP request of the keys is faked: the checks of signature, audience,
issuer and expiry run as they are.
"""

import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from google.auth import crypt, exceptions, jwt
from google.auth.crypt import es

IAP_KEYS = "https://www.gstatic.com/iap/verify/public_key"
GOOGLE_KEYS = "https://www.googleapis.com/oauth2/v1/certs"
IAP_AUDIENCE = "/projects/123/locations/region/services/linkcast-ui-dev"


def _pems(key):
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, public.decode()


class Keys:
    """One key of IAP (ES256) and one of Google (RS256), and another of each that nobody publishes."""

    def __init__(self):
        self.iap = _pems(ec.generate_private_key(ec.SECP256R1()))
        self.other_iap = _pems(ec.generate_private_key(ec.SECP256R1()))
        self.google = _pems(rsa.generate_private_key(public_exponent=65537, key_size=2048))
        self.other_google = _pems(rsa.generate_private_key(public_exponent=65537, key_size=2048))
        self.requests, self.down = [], False

    def assertion(self, email, key=None, audience=IAP_AUDIENCE, issuer="https://cloud.google.com/iap", life=600, issued=-60, **claims):
        now = int(time.time())
        payload = {"email": email, "aud": audience, "iss": issuer, "iat": now + issued, "exp": now + life, **claims}
        if email is None:
            del payload["email"]
        signer = es.EsSigner.from_string((key or self.iap)[0], "iap-key")
        return jwt.encode(signer, payload).decode()

    def id_token(self, email, audience, key=None, issuer="https://accounts.google.com", life=600, verified=True, issued=-60):
        now = int(time.time())
        payload = {
            "email": email, "email_verified": verified, "aud": audience, "iss": issuer,
            "iat": now + issued, "exp": now + life,
        }
        signer = crypt.RSASigner.from_string((key or self.google)[0], "google-key")
        return jwt.encode(signer, payload).decode()

    def transport(self):
        keys = self

        class Request:
            def __call__(self, url, method="GET", timeout=None, **options):
                keys.requests.append((url, timeout))
                if keys.down:
                    raise exceptions.TransportError("secret.example")
                published = {IAP_KEYS: {"iap-key": keys.iap[1]}, GOOGLE_KEYS: {"google-key": keys.google[1]}}
                return type("Response", (), {"status": 200, "data": json.dumps(published[url]).encode()})()

        return Request


@pytest.fixture(scope="session")
def keys_of_the_session():
    return Keys()


@pytest.fixture
def keys(keys_of_the_session, monkeypatch):
    keys_of_the_session.requests, keys_of_the_session.down = [], False
    monkeypatch.setattr("google.auth.transport.requests.Request", keys_of_the_session.transport())
    return keys_of_the_session
