from linkcast.storage import AudioStorage, is_valid_name

from conftest import COVER
from helpers import AUDIO


def test_lists_only_mp3_under_the_prefix(bucket):
    episodes = AudioStorage(bucket, "test/").list_episodes()
    assert [e.name for e in episodes] == ["test-episode", "second"]
    assert episodes[0].size == len(AUDIO)


def test_size_and_missing_object(bucket):
    storage = AudioStorage(bucket, "test/")
    assert storage.get_size("test-episode") == len(AUDIO)
    assert storage.get_size("nope") is None
    assert storage.get_size("../other/outside") is None


def test_read_range_is_inclusive(bucket):
    storage = AudioStorage(bucket, "test/")
    assert storage.read_range("test-episode", 2, 5) == AUDIO[2:6]


def test_iter_range_joins_chunks(bucket, monkeypatch):
    monkeypatch.setattr("linkcast.storage.CHUNK_SIZE", 100)
    storage = AudioStorage(bucket, "test/")
    assert b"".join(storage.iter_range("test-episode", 10, 1500)) == AUDIO[10:1501]


def test_name_validation():
    assert is_valid_name("test-episode")
    for bad in ["", "a/b", "..", "a..b", ".hidden", "a b", "ok\n"]:
        assert not is_valid_name(bad)


def test_get_file_returns_the_bytes_and_never_lists(bucket):
    storage = AudioStorage(bucket, "test/")
    assert storage.get_file("linkcast-cover-v1.png") == COVER
    assert bucket.reads == [("get", "test/linkcast-cover-v1.png")]


def test_get_file_gives_nothing_for_missing_invalid_or_big(bucket):
    storage = AudioStorage(bucket, "test/")
    assert storage.get_file("nope.png") is None
    assert storage.get_file("big.png") is None
    for bad in ["../other/outside.png", "a/b.png", "..png", "x.PNG", ".png", "notes.txt", "test-episode.mp3", "a" * 100 + ".png"]:
        assert storage.get_file(bad) is None
    assert all(kind == "get" for kind, _ in bucket.reads)
    assert ("get", "test/..png") not in bucket.reads
    assert ("get", "test/notes.txt") not in bucket.reads
