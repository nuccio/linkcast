from datetime import datetime, timezone

from linkcast.storage import MAX_FILE_BYTES, AudioStorage, is_valid_name

from conftest import COVER, FakeBlob
from helpers import AUDIO


def test_lists_only_mp3_under_the_prefix(bucket):
    episodes = AudioStorage(bucket, "dev/").list_episodes()
    assert [e.name for e in episodes] == ["test-episode", "second"]
    assert episodes[0].size == len(AUDIO)


def test_size_and_missing_object(bucket):
    storage = AudioStorage(bucket, "dev/")
    assert storage.get_size("test-episode") == len(AUDIO)
    assert storage.get_size("nope") is None
    assert storage.get_size("../other/outside") is None


def test_read_range_is_inclusive(bucket):
    storage = AudioStorage(bucket, "dev/")
    assert storage.read_range("test-episode", 2, 5) == AUDIO[2:6]


def test_iter_range_joins_chunks(bucket, monkeypatch):
    monkeypatch.setattr("linkcast.storage.CHUNK_SIZE", 100)
    storage = AudioStorage(bucket, "dev/")
    assert b"".join(storage.iter_range("test-episode", 10, 1500)) == AUDIO[10:1501]


def test_iter_range_fetches_the_blob_once(bucket, monkeypatch):
    monkeypatch.setattr("linkcast.storage.CHUNK_SIZE", 100)
    storage = AudioStorage(bucket, "dev/")
    bucket.reads.clear()
    chunks = list(storage.iter_range("test-episode", 10, 1500))
    assert len(chunks) > 1
    assert bucket.reads == [("get", "dev/test-episode.mp3")]


def test_iter_range_of_a_missing_episode_raises(bucket):
    try:
        list(AudioStorage(bucket, "dev/").iter_range("nope", 0, 10))
    except FileNotFoundError:
        return
    raise AssertionError("expected FileNotFoundError")


def test_name_validation():
    assert is_valid_name("test-episode")
    for bad in ["", "a/b", "..", "a..b", ".hidden", "a b", "ok\n"]:
        assert not is_valid_name(bad)


def test_get_file_returns_the_bytes_and_never_lists(bucket):
    storage = AudioStorage(bucket, "dev/")
    assert storage.get_file("linkcast-cover-v1.png") == COVER
    assert bucket.reads == [("get", "dev/linkcast-cover-v1.png")]


def test_get_file_gives_nothing_for_missing_invalid_or_big(bucket):
    storage = AudioStorage(bucket, "dev/")
    assert storage.get_file("nope.png") is None
    assert storage.get_file("big.png") is None
    for bad in ["../other/outside.png", "a/b.png", "..png", "x.PNG", ".png", "notes.txt", "test-episode.mp3", "a" * 100 + ".png"]:
        assert storage.get_file(bad) is None
    assert all(kind == "get" for kind, _ in bucket.reads)
    assert ("get", "dev/..png") not in bucket.reads
    assert ("get", "dev/notes.txt") not in bucket.reads


def _put(bucket, name, data, **kwargs):
    blob = FakeBlob("dev/" + name, data, datetime(2026, 11, 3, tzinfo=timezone.utc), **kwargs)
    bucket.blobs[blob.name] = blob
    return blob


def test_get_file_with_an_unknown_size_gives_nothing(bucket):
    blob = _put(bucket, "unknown.png", COVER, size=None)
    assert AudioStorage(bucket, "dev/").get_file("unknown.png") is None
    assert blob.downloads == []


def test_get_file_serves_exactly_the_cap_and_refuses_one_more(bucket):
    exact = _put(bucket, "exact.png", b"x" * MAX_FILE_BYTES)
    _put(bucket, "over.png", b"x" * (MAX_FILE_BYTES + 1))
    storage = AudioStorage(bucket, "dev/")
    assert storage.get_file("exact.png") == b"x" * MAX_FILE_BYTES
    assert storage.get_file("over.png") is None
    assert exact.downloads == [
        {"start": 0, "end": MAX_FILE_BYTES - 1, "raw_download": True, "if_generation_match": 1}
    ]


def test_get_file_refuses_a_download_that_differs_from_the_size(bucket):
    _put(bucket, "liar.png", COVER, size=len(COVER) - 1)
    _put(bucket, "short.png", COVER, size=len(COVER) + 1)
    storage = AudioStorage(bucket, "dev/")
    assert storage.get_file("liar.png") is None
    assert storage.get_file("short.png") is None


def test_get_file_never_reads_more_than_the_cap_even_if_the_size_lies(bucket):
    blob = _put(bucket, "lie.png", b"x" * (MAX_FILE_BYTES + 10), size=5)
    assert AudioStorage(bucket, "dev/").get_file("lie.png") is None
    assert blob.downloads[0]["end"] == MAX_FILE_BYTES - 1


def test_name_length_limit_is_exactly_100(bucket):
    ok = "a" * 96 + ".png"
    too_long = "a" * 97 + ".png"
    assert len(ok) == 100 and len(too_long) == 101
    _put(bucket, ok, COVER)
    _put(bucket, too_long, COVER)
    storage = AudioStorage(bucket, "dev/")
    assert storage.get_file(ok) == COVER
    assert storage.get_file(too_long) is None


def test_episode_title_comes_from_the_title_metadata(bucket):
    _put(bucket, "titled.mp3", b"abc", metadata={"title": "The Title"})
    _put(bucket, "other-metadata.mp3", b"abc", metadata={"source": "x"})
    episodes = {e.name: e.title for e in AudioStorage(bucket, "dev/").list_episodes()}
    assert episodes["titled"] == "The Title"
    assert episodes["other-metadata"] is None
    assert episodes["test-episode"] is None


def test_episode_reads_source_url_and_abstract_metadata(bucket):
    _put(bucket, "full.mp3", b"abc", metadata={"title": "T", "source": "S", "url": "https://x.example/a", "abstract": "A"})
    _put(bucket, "old.mp3", b"abc")
    episodes = {e.name: e for e in AudioStorage(bucket, "dev/").list_episodes()}
    assert (episodes["full"].source, episodes["full"].url, episodes["full"].abstract) == ("S", "https://x.example/a", "A")
    assert (episodes["old"].source, episodes["old"].url, episodes["old"].abstract) == (None, None, None)


# Transcripts of the episodes (#182), as WebVTT (#188).

TEXT = "Title text.\nPrimo paragrafo.".encode("utf-8")


def test_a_vtt_file_next_to_an_mp3_marks_the_episode_and_is_not_an_episode(bucket):
    _put(bucket, "test-episode.vtt", TEXT)
    episodes = {e.name: e for e in AudioStorage(bucket, "dev/").list_episodes()}
    assert sorted(episodes) == ["second", "test-episode"]
    assert episodes["test-episode"].transcript is True
    assert episodes["second"].transcript is False


def test_a_vtt_file_with_no_mp3_and_one_in_another_folder_mark_nothing(bucket):
    _put(bucket, "lonely.vtt", TEXT)
    bucket.blobs["other/second.vtt"] = FakeBlob(
        "other/second.vtt", TEXT, datetime(2026, 11, 3, tzinfo=timezone.utc)
    )
    episodes = AudioStorage(bucket, "dev/").list_episodes()
    assert [e.name for e in episodes] == ["test-episode", "second"]
    assert not any(e.transcript for e in episodes)


def test_get_transcript_returns_the_bytes(bucket):
    _put(bucket, "test-episode.vtt", TEXT)
    assert AudioStorage(bucket, "dev/").get_transcript("test-episode") == TEXT
    assert bucket.reads == [("get", "dev/test-episode.vtt")]


def test_get_transcript_gives_nothing_for_missing_invalid_unknown_size_or_big(bucket):
    storage = AudioStorage(bucket, "dev/")
    assert storage.get_transcript("nope") is None
    for bad in ["../other/second", "a/b", "..", ".hidden", "a b"]:
        assert storage.get_transcript(bad) is None
    _put(bucket, "unknown.vtt", TEXT, size=None)
    _put(bucket, "over.vtt", b"x" * (MAX_FILE_BYTES + 1))
    assert storage.get_transcript("unknown") is None
    assert storage.get_transcript("over") is None
    assert ("get", "dev/..vtt") not in bucket.reads


def test_get_transcript_serves_exactly_the_cap(bucket):
    _put(bucket, "exact.vtt", b"x" * MAX_FILE_BYTES)
    assert len(AudioStorage(bucket, "dev/").get_transcript("exact")) == MAX_FILE_BYTES


def test_an_old_plain_text_file_is_neither_an_episode_nor_a_transcript(bucket):
    _put(bucket, "test-episode.txt", TEXT)
    episodes = AudioStorage(bucket, "dev/").list_episodes()
    assert [(e.name, e.transcript) for e in episodes] == [("test-episode", False), ("second", False)]
