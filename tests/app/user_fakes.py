"""A fake Firestore client for the collections ``users`` and ``links``, with no network."""

from datetime import datetime, timezone

from google.api_core.exceptions import Conflict, FailedPrecondition, NotFound

from linkcast.pipeline.entry import users


class Snapshot:
    def __init__(self, store, name, id):
        self.id, self.reference = id, Reference(store, name, id)
        data = store.data.setdefault(name, {}).get(id)
        self.exists, self._data = data is not None, dict(data or {})
        # Changes when the document does, as Firestore's update_time.
        self.update_time = store.versions.get((name, id), 0)

    def to_dict(self):
        return dict(self._data) if self.exists else None


class Reference:
    def __init__(self, store, name, id):
        self.store, self.name, self.id = store, name, id

    def get(self, **options):
        self.store.check(options)
        self.store.reads.append((self.name, self.id))
        return Snapshot(self.store, self.name, self.id)

    def taken(self):
        return self.id in self.store.data.get(self.name, {})

    def delete(self, option=None):
        if option is not None and option != self.store.versions.get((self.name, self.id), 0):
            raise FailedPrecondition("changed")
        self.store.data.setdefault(self.name, {}).pop(self.id, None)

    def create(self, data):
        documents = self.store.data.setdefault(self.name, {})
        if self.id in documents:
            raise Conflict("exists")
        documents[self.id] = dict(data)
        self.store.changed(self.name, self.id)

    def set(self, fields, merge=False, **options):
        from google.cloud.firestore import DELETE_FIELD

        assert merge
        self.store.check(options)
        document = self.store.data.setdefault(self.name, {}).setdefault(self.id, {})
        for name, value in fields.items():
            if value is DELETE_FIELD:
                document.pop(name, None)
            else:
                document[name] = value
        self.store.changed(self.name, self.id)

    def update(self, fields, option=None, **options):
        self.store.check(options)
        documents = self.store.data.setdefault(self.name, {})
        if self.id not in documents:
            raise NotFound("gone")
        if option is not None and option != self.store.versions.get((self.name, self.id), 0):
            raise FailedPrecondition("changed")
        documents[self.id].update(fields)
        self.store.changed(self.name, self.id)


class Batch:
    """An atomic write: all of the documents are created, or none."""

    def __init__(self):
        self.operations = []

    def create(self, reference, data):
        self.operations.append((reference, data))

    def commit(self):
        if any(reference.taken() for reference, _ in self.operations):
            raise Conflict("exists")
        for reference, data in self.operations:
            reference.create(data)


class Query:
    def __init__(self, store, name, filters=()):
        self.store, self.name, self.filters = store, name, filters

    def where(self, filter):
        """``==`` is kept as (field, value); ``>=`` as (field, value, ">=")."""
        assert filter.op_string in ("==", ">=")
        added = (filter.field_path, filter.value) + ((">=",) if filter.op_string == ">=" else ())
        return Query(self.store, self.name, (*self.filters, added))

    def select(self, fields):
        self.store.selects.append((self.name, list(fields)))
        return self

    def matches(self, data):
        for field, value, *least in self.filters:
            if least:
                if data.get(field) is None or data[field] < value:
                    return False
            elif data.get(field) != value:
                return False
        return True

    def stream(self, **options):
        self.store.check(options)
        documents = self.store.data.setdefault(self.name, {})
        found = [
            Snapshot(self.store, self.name, id)
            for id, data in sorted(documents.items())
            if self.matches(data)
        ]
        self.store.queries.append((self.name, self.filters))
        return found


class Collection(Query):
    def document(self, id):
        return Reference(self.store, self.name, id)

    def list_documents(self):
        return [Reference(self.store, self.name, i) for i in sorted(self.store.data.get(self.name, {}))]


class FakeFirestore:
    """``data`` maps a collection to its documents. ``down`` makes every read fail."""

    def __init__(self, data=None):
        self.data = data or {}
        self.queries, self.selects, self.reads, self.down = [], [], [], False
        self.versions = {}

    def changed(self, name, id):
        self.versions[(name, id)] = self.versions.get((name, id), 0) + 1

    def write_option(self, last_update_time):
        return last_update_time

    def check(self, options):
        # Every read of a token check stops after 10 seconds, with no retry.
        assert options.get("timeout") == users.TIMEOUT_SECONDS
        if self.down:
            raise RuntimeError("firestore down")

    def batch(self):
        return Batch()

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
