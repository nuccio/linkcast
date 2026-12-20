"""Read access to the private bucket: listing, ranged reads and small files."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

# Object names served to the podcast app: a plain file name, no slashes.
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_EXTENSION = ".mp3"
# The transcript files of an episode, in the order the feed offers them: the
# extension and the content type (never taken from the bucket).
TRANSCRIPT_TYPES = {".vtt": "text/vtt", ".txt": "text/plain"}
CHUNK_SIZE = 1024 * 1024

# Files other than episodes served by the file route: the allow-list maps an
# exact, lowercase extension to its content type (never taken from the bucket).
FILE_TYPES = {".png": "image/png"}
MAX_FILE_NAME_LENGTH = 100
MAX_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_COVER_FILE = "linkcast-cover-v1.png"


@dataclass(frozen=True)
class Episode:
    """One MP3 object: its name without the extension, size and creation time.

    ``title`` is the custom metadata ``title`` the feed step writes (#156), None
    for an episode published before it. ``source``, ``url`` and ``abstract`` are
    the metadata of the same names (#159): the site, the address of the article
    and the abstract; None for an episode published before it. ``transcripts``
    holds the extensions of ``TRANSCRIPT_TYPES``, in that order, for which a file
    of the same name sits next to the MP3 (#182, #188).
    """

    name: str
    size: int
    created: datetime
    title: str | None = None
    source: str | None = None
    url: str | None = None
    abstract: str | None = None
    transcripts: tuple[str, ...] = ()


def is_valid_name(name: str) -> bool:
    return bool(_NAME_RE.fullmatch(name)) and ".." not in name


def file_content_type(name: str) -> str | None:
    """Return the content type of a servable file name, or None if it is not one."""
    if not is_valid_name(name) or len(name) > MAX_FILE_NAME_LENGTH:
        return None
    for extension, content_type in FILE_TYPES.items():
        if name.endswith(extension) and len(name) > len(extension):
            return content_type
    return None


class AudioStorage:
    """Lists and reads the MP3 objects under a prefix of one bucket.

    ``bucket`` is a ``google.cloud.storage.Bucket`` (or anything with the same
    ``list_blobs`` and ``get_blob`` methods, which is how the tests fake it).
    """

    def __init__(self, bucket, prefix: str):
        self._bucket = bucket
        self._prefix = prefix

    @classmethod
    def from_bucket_name(cls, bucket_name: str, prefix: str) -> "AudioStorage":
        # Imported here so that the tests and the token check do not need the
        # Google client to be configured.
        from google.cloud import storage

        return cls(storage.Client().bucket(bucket_name), prefix)

    def list_episodes(self) -> list[Episode]:
        """Return the MP3 objects directly under the prefix, oldest first."""
        episodes = []
        blobs = list(self._bucket.list_blobs(prefix=self._prefix))
        names = {blob.name for blob in blobs}
        for blob in blobs:
            file_name = blob.name[len(self._prefix):]
            if not file_name.endswith(_EXTENSION):
                continue
            name = file_name[: -len(_EXTENSION)]
            if not is_valid_name(name):
                continue
            metadata = getattr(blob, "metadata", None) or {}
            episodes.append(
                Episode(
                    name=name,
                    size=blob.size or 0,
                    created=blob.time_created,
                    title=metadata.get("title"),
                    source=metadata.get("source"),
                    url=metadata.get("url"),
                    abstract=metadata.get("abstract"),
                    transcripts=tuple(
                        e for e in TRANSCRIPT_TYPES if self._prefix + name + e in names
                    ),
                )
            )
        episodes.sort(key=lambda e: (e.created, e.name))
        return episodes

    def get_size(self, name: str) -> int | None:
        """Return the size in bytes of an episode, or None if it does not exist."""
        if not is_valid_name(name):
            return None
        blob = self._bucket.get_blob(self._prefix + name + _EXTENSION)
        return None if blob is None else blob.size or 0

    def read_range(self, name: str, start: int, end: int) -> bytes:
        """Read bytes ``start`` to ``end`` inclusive of an episode."""
        blob = self._bucket.get_blob(self._prefix + name + _EXTENSION)
        if blob is None:
            raise FileNotFoundError(name)
        return blob.download_as_bytes(start=start, end=end)

    def iter_range(self, name: str, start: int, end: int) -> Iterator[bytes]:
        """Yield bytes ``start`` to ``end`` inclusive in chunks."""
        position = start
        while position <= end:
            last = min(position + CHUNK_SIZE - 1, end)
            yield self.read_range(name, position, last)
            position = last + 1

    def get_file(self, name: str) -> bytes | None:
        """Return the bytes of a file directly under the prefix, read-only.

        Returns None if the name is not servable, the object is missing, its size is
        unknown or bigger than ``MAX_FILE_BYTES``, or the bytes read do not match.
        The bucket is never listed.
        """
        if file_content_type(name) is None:
            return None
        blob = self._bucket.get_blob(self._prefix + name)
        # An unknown size counts as too big: the cap must hold in every case.
        if blob is None or blob.size is None or blob.size > MAX_FILE_BYTES:
            return None
        options = {"start": 0, "end": MAX_FILE_BYTES - 1, "raw_download": True}
        generation = getattr(blob, "generation", None)
        if generation is not None:
            options["if_generation_match"] = generation
        data = blob.download_as_bytes(**options)
        if len(data) > MAX_FILE_BYTES or len(data) != blob.size:
            return None
        return data

    def get_transcript(self, name: str, extension: str) -> bytes | None:
        """Return the bytes of the transcript of an episode, or None.

        None when the name or the extension is not valid, the object is missing, its size is
        unknown or bigger than ``MAX_FILE_BYTES``, or the bytes read do not match.
        """
        if not is_valid_name(name) or extension not in TRANSCRIPT_TYPES:
            return None
        blob = self._bucket.get_blob(self._prefix + name + extension)
        if blob is None or blob.size is None or blob.size > MAX_FILE_BYTES:
            return None
        options = {"start": 0, "end": MAX_FILE_BYTES - 1, "raw_download": True}
        generation = getattr(blob, "generation", None)
        if generation is not None:
            options["if_generation_match"] = generation
        data = blob.download_as_bytes(**options)
        if len(data) > MAX_FILE_BYTES or len(data) != blob.size:
            return None
        return data
