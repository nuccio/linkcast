"""The users (#260): the Firestore collection ``users``, one entry per person and environment.

A token is stored only as its SHA-256. A request is matched to a user by the hash of
its token, in the field of its kind first (``feed_token`` or ``sending_token``), then
in the field of the service token (``service_...``, held by the maintainer's entry
alone). The entry function is deployed from this folder, so this module lives here;
the feed service, the backend of the page and ``linkcast-ctl`` import it from here.
It never logs an address, a token or a hash.
"""

import hashlib
import logging
import re
import secrets
from dataclasses import dataclass

COLLECTION = "users"
KINDS = ("feed", "sending")
# Each Firestore call of a token check stops after this.
TIMEOUT_SECONDS = 10
# One ``@``, no space, no slash, a dot in the domain.
ADDRESS = re.compile(r"[^@\s/]+@[^@\s/.]+(\.[^@\s/.]+)+")
MAX_ADDRESS_LENGTH = 254
# The form of ``user_id``: anything else never reaches a document path.
USER_ID = re.compile(r"(dev|prod)-[0-9a-f]{32}")


class EntryChanged(Exception):
    """A token was not replaced: the entry changed, is gone or is not active."""


@dataclass(frozen=True)
class User:
    id: str
    data: dict
    # The version of the entry, set when it is read by id (``get``).
    version: object = None

    @property
    def email(self) -> str:
        return self.data["email"]

    @property
    def active(self) -> bool:
        return self.data.get("state") == "active"


def normalize(address: str) -> str | None:
    """The address as it is stored, in lower case; None when it is not an address."""
    address = address.strip().lower()
    if len(address) > MAX_ADDRESS_LENGTH or not ADDRESS.fullmatch(address):
        return None
    return address


def user_id(environment: str, address: str) -> str:
    """The id of the entry: the same for the same person, and it holds no address."""
    return f"{environment}-{hashlib.sha256(address.lower().encode()).hexdigest()[:32]}"


def new_token() -> str:
    """A token of 256 random bits, safe in an address and in a header."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def call_options() -> dict:
    """One attempt of at most ``TIMEOUT_SECONDS``: the default would retry for minutes."""
    from google.api_core import retry

    return {"retry": retry.Retry(predicate=lambda error: False), "timeout": TIMEOUT_SECONDS}


def _matching(client, field: str, digest: str):
    from google.cloud.firestore_v1.base_query import FieldFilter

    query = client.collection(COLLECTION).where(filter=FieldFilter(field, "==", digest))
    return query.stream(**call_options())


def find(client, environment: str, kind: str, token: str) -> User | None:
    """The active user of this environment whose token of this kind this is, or None.

    Only one entry may match. A feed token never matches as a sending token, and
    the reverse. An error of Firestore is raised to the caller.
    """
    if kind not in KINDS:
        raise ValueError("unknown kind of token")
    digest = hash_token(token)
    for field in (f"{kind}_token", f"service_{kind}_token"):
        found = []
        for snapshot in _matching(client, field, digest):
            data = snapshot.to_dict()
            if data.get("environment") == environment and data.get("state") == "active" and data.get("email"):
                found.append(User(snapshot.id, data))
        if found:
            return found[0] if len(found) == 1 else None
    return None


def reference(client, environment: str, address: str):
    """The document of the user with this (normalized) address."""
    return client.collection(COLLECTION).document(user_id(environment, address))


def create(client, environment: str, address: str, hashes: dict, now) -> None:
    """Create the entry only if it does not exist: raises ``Conflict`` when it does.

    ``hashes`` holds the hashed tokens by field name. No ``daily_limit`` is written:
    the default of the environment applies.
    """
    data = {"email": address, "environment": environment, "state": "active", "created": now, **hashes}
    reference(client, environment, address).create(data)


def get(client, environment: str, entry_id) -> User | None:
    """The entry of this environment with this id, in any state, or None.

    An id of another form reads nothing. An error of Firestore is raised.
    """
    if not isinstance(entry_id, str) or not USER_ID.fullmatch(entry_id):
        return None
    snapshot = client.collection(COLLECTION).document(entry_id).get(**call_options())
    data = snapshot.to_dict() if snapshot.exists else {}
    if data.get("environment") != environment or not data.get("email"):
        return None
    return User(entry_id, data, snapshot.update_time)


def create_with_tokens(client, environment: str, address: str, now) -> dict[str, str] | None:
    """Create the user with two new tokens and return them in clear, by kind.

    None when the entry exists, whatever its state: of two creations one wins.
    """
    from google.api_core.exceptions import Conflict

    tokens = {kind: new_token() for kind in KINDS}
    hashes = {f"{kind}_token": hash_token(token) for kind, token in tokens.items()}
    try:
        create(client, environment, address, hashes, now)
    except Conflict:
        return None
    return tokens


def replace_token(client, user: User, kind: str) -> str:
    """A new token of this kind for ``user``, as ``get`` read it: returned in clear.

    It writes that one field, only if the entry has not changed since the read,
    and never for a user who is not active: otherwise ``EntryChanged``.
    """
    from google.api_core.exceptions import FailedPrecondition, NotFound

    if kind not in KINDS:
        raise ValueError("unknown kind of token")
    if not user.active:
        raise EntryChanged
    token = new_token()
    reference = client.collection(COLLECTION).document(user.id)
    option = client.write_option(last_update_time=user.version)
    try:
        reference.update({f"{kind}_token": hash_token(token)}, option=option, **call_options())
    except (FailedPrecondition, NotFound) as error:
        raise EntryChanged from error
    return token


def daily_limit(data: dict, default: int) -> int:
    """The limit of the user when it is a positive integer, otherwise the default."""
    value = data.get("daily_limit")
    if value is None:
        return default
    if type(value) is int and value > 0:
        return value
    logging.warning("invalid daily_limit in a user entry: the default applies")
    return default
