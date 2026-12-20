from linkcast.pipeline.clean import Block
from linkcast.pipeline.text import REWRITE_CHUNK_CHARS, TTS_CHUNK_BYTES, chunk_blocks, chunk_text


def _words(chunks):
    return " ".join(chunks).split()


def test_constants():
    assert REWRITE_CHUNK_CHARS == 4000
    assert TTS_CHUNK_BYTES == 4500


def test_short_text_is_one_chunk():
    assert chunk_text("Hello world.", 100) == ["Hello world."]


def test_empty_text_has_no_chunks():
    assert chunk_text("  \n\n ", 100) == []


def test_paragraphs_are_kept_whole_when_they_fit():
    a, b = "a" * 30, "b" * 30
    assert chunk_text(a + "\n" + b, 40) == [a, b]


def test_long_paragraph_splits_at_sentences():
    text = " ".join(f"Sentence number {i} is here." for i in range(100))
    chunks = chunk_text(text, 200)
    assert len(chunks) > 1
    assert all(len(c.encode("utf-8")) <= 200 for c in chunks)
    assert all(c.endswith(".") for c in chunks)
    assert _words(chunks) == text.split()


def test_sentence_without_punctuation_splits_at_spaces():
    text = "word " * 2000
    chunks = chunk_text(text, 4500)
    assert len(chunks) > 1
    assert all(len(c.encode("utf-8")) <= 4500 for c in chunks)
    assert _words(chunks) == text.split()


def test_limit_counts_utf8_bytes():
    text = "\u00e8" * 3000
    chunks = chunk_text(text, 4500)
    assert all(len(c.encode("utf-8")) <= 4500 for c in chunks)
    assert sum(len(c) for c in chunks) == 3000


def test_hard_split_keeps_characters_whole():
    chunks = chunk_text("€" * 10, 4)
    assert all(len(c.encode("utf-8")) <= 4 for c in chunks)
    assert "".join(chunks) == "€" * 10


def test_mixed_text_preserves_words_and_limit():
    text = "Intro paragraph. Two sentences.\n\nSecond " + "long " * 500 + "end! Done?\nLast"
    chunks = chunk_text(text, 300)
    assert all(len(c.encode("utf-8")) <= 300 for c in chunks)
    assert _words(chunks) == text.split()


def test_speech_chunk_fits_the_request_limit_of_chirp3_hd():
    # "Total bytes per request" is 5,000, with no separate size for Chirp 3: HD:
    # https://docs.cloud.google.com/text-to-speech/quotas
    assert TTS_CHUNK_BYTES <= 5000


def para(n, kind="paragraph"):
    return Block(kind, "x" * n)


def lengths(chunks):
    return [sum(len(b.text) for b in c if b.kind not in ("code", "table")) for c in chunks]


def test_blocks_are_grouped_whole_near_the_target():
    chunks = chunk_blocks([para(1500)] * 5)
    assert [len(c) for c in chunks] == [3, 2] and lengths(chunks) == [4500, 3000]
    # 3 blocks (4,500) is closer to 4,000 than 2 (3,000); the next would be 6,000


def test_the_next_block_is_added_only_when_it_brings_the_length_closer():
    assert lengths(chunk_blocks([para(3500), para(2000)])) == [3500, 2000]
    assert lengths(chunk_blocks([para(2100), para(2000)])) == [4100]


def test_code_and_tables_travel_with_their_neighbours_and_do_not_count():
    blocks = [para(3900), Block("code", "c" * 9000), Block("table", "t" * 9000), para(100), para(3900)]
    chunks = chunk_blocks(blocks)
    assert [[b.kind for b in c] for c in chunks] == [["paragraph", "code", "table", "paragraph"], ["paragraph"]]


def test_only_a_block_longer_than_the_target_is_split_at_sentence_ends():
    text = " ".join(f"Sentence number {i} is here." for i in range(400))
    chunks = chunk_blocks([Block("paragraph", text)])
    assert len(chunks) > 1 and all(len(b.text) <= 4000 for c in chunks for b in c)
    assert " ".join(b.text for c in chunks for b in c) == text
    assert all(b.text.endswith(".") for c in chunks for b in c)


def test_no_blocks_no_chunks():
    assert chunk_blocks([]) == []


def test_captions_travel_with_their_neighbours_and_never_make_a_chunk_of_their_own():
    blocks = [para(4000)] + [Block("caption", "c" * 100) for _ in range(60)]
    chunks = chunk_blocks(blocks)
    assert len(chunks) == 1 and len(chunks[0]) == 61
    blocks = [para(4000), para(4000)] + [Block("caption", "c" * 100) for _ in range(60)]
    assert all(any(b.kind == "paragraph" for b in chunk) for chunk in chunk_blocks(blocks))
