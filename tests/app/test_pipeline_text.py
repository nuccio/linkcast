from linkcast.pipeline.text import TRANSLATE_CHUNK_BYTES, TTS_CHUNK_BYTES, chunk_text


def _words(chunks):
    return " ".join(chunks).split()


def test_constants():
    assert TRANSLATE_CHUNK_BYTES == 5000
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
