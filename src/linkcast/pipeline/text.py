"""Splits text into chunks: by bytes for the speech API, by whole blocks for the rewrite."""

import re

TTS_CHUNK_BYTES = 4500
REWRITE_CHUNK_CHARS = 4000
UNCOUNTED = ("code", "table", "caption")  # travel with their neighbours, do not count in the length

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_SPACE = re.compile(r"\s+")


def sentences(text: str) -> list[str]:
    """The sentences of a text, split after ``.``, ``!`` or ``?`` followed by a space."""
    return [part for part in _SENTENCE_END.split(text.strip()) if part]


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _split_hard(text: str, max_bytes: int) -> list[str]:
    chunks, current, current_size = [], [], 0
    for char in text:
        size = _size(char)
        if current and current_size + size > max_bytes:
            chunks.append("".join(current))
            current, current_size = [], 0
        current.append(char)
        current_size += size
    if current:
        chunks.append("".join(current))
    return chunks


def _pack(pieces: list[str], joiner: str, max_bytes: int, level: int) -> list[str]:
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        if not piece:
            continue
        if _size(piece) > max_bytes:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split(piece, max_bytes, level + 1))
            continue
        candidate = current + joiner + piece if current else piece
        if _size(candidate) <= max_bytes:
            current = candidate
        else:
            chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return chunks


def _split(text: str, max_bytes: int, level: int) -> list[str]:
    if level == 0:
        return _pack(text.split("\n"), "\n", max_bytes, 0)
    if level == 1:
        return _pack(_SENTENCE_END.split(text), " ", max_bytes, 1)
    if level == 2:
        return _pack(_SPACE.split(text), " ", max_bytes, 2)
    return _split_hard(text, max_bytes)


def chunk_text(text: str, max_bytes: int) -> list[str]:
    """Split text into chunks of at most max_bytes UTF-8 bytes.

    Cuts at paragraph breaks first, then at sentence ends, then at spaces, and
    only as a last resort inside a word, never inside a character. Empty chunks
    are dropped and the words of the text stay in order.
    """
    chunks = [c.strip() for c in _split(text.strip(), max_bytes, 0)]
    return [c for c in chunks if c]


def chunk_blocks(blocks, target: int = REWRITE_CHUNK_CHARS) -> list[list]:
    """Group blocks (with ``kind`` and ``text``) in runs of whole blocks near ``target`` characters.

    The next block is added while that brings the length closer to the target.
    Code, tables and captions do not count (they have no numbered sentence, so
    a chunk of them alone would have nothing to rewrite): they stay with the
    chunk they fall in. Only a block longer than the target is split, at
    sentence ends (``chunk_text``, whose limit is in bytes: the same for ASCII,
    safely lower for other text).
    """
    pieces = []
    for block in blocks:
        if block.kind not in UNCOUNTED and len(block.text) > target:
            pieces += [type(block)(block.kind, part) for part in chunk_text(block.text, target)]
        else:
            pieces.append(block)
    chunks, current, size = [], [], 0
    for block in pieces:
        length = 0 if block.kind in UNCOUNTED else len(block.text)
        if length and size and abs(size + length - target) >= abs(size - target):
            chunks.append(current)
            current, size = [], 0
        current.append(block)
        size += length
    if current:
        chunks.append(current)
    return chunks
