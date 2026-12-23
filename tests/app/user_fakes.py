"""A fake Firestore client for the collections ``users`` and ``links``, with no network."""

from datetime import datetime, timezone

from google.api_core.exceptions import Conflict

from linkcast.pipeline.entry import users


class Snapshot:
    def __init__(self, store, name, id):
        self.id, self.reference = id, Reference(store, name, id)
        data = store.data.setdefault(name, {}).get(id)
        self.exists, self._data = data is not None, dict(data or {})

    def to_dict(self):
        return dict(self._data) if self.exists else None


class Reference:
    def __init__(self, store, name, id):
        self.store, self.name, self.id = store, name, id

    def get(self, **options):
        self.store.check(options)
        self.store.reads.append((self.name, self.id))
        return Snapshot(self.store, self.name, self.id)

    def create(self, data):
        documents = self.store.data.setdefault(self.name, {})
        if self.id in documents:
            raise Conflict("exists")
        documents[self.id] = dict(data)


class Query:
    def __init__(self, store, name, filters=()):
        self.store, self.name, self.filters = store, name, filters

    def where(self, filter):
        assert filter.op_string == "=="
        return Query(self.store, self.name, (*self.filters, (filter.field_path, filter.value)))

    def select(self, fields):
        return self

    def stream(self, **options):
        self.store.check(options)
        documents = self.store.data.setdefault(self.name, {})
        found = [
            Snapshot(self.store, self.name, id)
            for id, data in sorted(documents.items())
            if all(data.get(field) == value for field, value in self.filters)
        ]
        self.store.queries.append((self.name, self.filters))
        return found


class Collection(Query):
    def document(self, id):
        return Reference(self.store, self.name, id)


class FakeFirestore:
    """``data`` maps a collection to its documents. ``down`` makes every read fail."""

    def __init__(self, data=None):
        self.data = data or {}
        self.queries, self.reads, self.down = [], [], False

    def check(self, options):
        # Every read of a token check stops after 10 seconds, with no retry.
        assert options.get("timeout") == users.TIMEOUT_SECONDS
        if self.down:
            raise RuntimeError("firestore down")

    def collection(self, name):
        return Collection(self, name)


def add_user(store, address, environment="dev", state="active", **tokens):
    """Store a user; ``tokens`` are clear tokens by field name, stored hashed."""
    entry = {
        "email": address,
        "environment": environment,
        "state": state,
        "created": datetime(2026, 12, 23, tzinfo=timezone.utc),
        **{field: users.hash_token(value) for field, value in tokens.items() if field.endswith("_token")},
        **{field: value for field, value in tokens.items() if not field.endswith("_token")},
    }
    id = users.user_id(environment, address)
    store.data.setdefault("users", {})[id] = entry
    return id
