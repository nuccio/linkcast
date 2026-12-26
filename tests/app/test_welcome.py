"""The welcome episode of a new user (#267): the creation and the template."""

import re
import types

import pytest
from google.api_core import exceptions as google_exceptions

from linkcast import welcome
from linkcast.app import Config, create_app
from linkcast.pipeline import episode as structure
from linkcast.pipeline.entry import users
from linkcast.pipeline.step import LINK_ID
from linkcast.storage import AudioStorage
from user_fakes import FakeFirestore
from welcome_fakes import NOW, PAGE, TITLE, WelcomeBucket, add_template

ALICE = "alice@example.com"
HASHES = {"feed_token": users.hash_token("alice-feed"), "sending_token": users.hash_token("alice-own")}


@pytest.fixture
def bucket():
    return add_template(WelcomeBucket())


@pytest.fixture
def database():
    return FakeFirestore()


def create(database, bucket, address=ALICE, page=PAGE, environment="dev"):
    welcome.create_user(database, bucket, environment, address, HASHES, page, NOW)


def the_link(database):
    ((link_id, data),) = database.data["links"].items()
    return link_id, data


def test_the_user_and_a_processed_link_are_created_with_the_copies(database, bucket):
    create(database, bucket)
    link_id, data = the_link(database)
    assert LINK_ID.fullmatch(link_id) and link_id.startswith("20261223-120000-")
    assert data == {
        "url": PAGE, "brief": "", "user": ALICE, "environment": "dev", "execution": "",
        "status": "processed", "stage": "feed", "outputs": {}, "created": NOW, "updated": NOW,
        "metadata": {"title": TITLE, "duration": "61"},
    }
    assert database.data["users"] == {
        users.user_id("dev", ALICE): users.entry("dev", ALICE, HASHES, NOW)
    }
    assert "daily_limits" not in database.data
    mp3, vtt = bucket.blobs[f"dev/{link_id}.mp3"], bucket.blobs[f"dev/{link_id}.vtt"]
    assert (mp3.data, mp3.content_type, mp3.metadata) == (b"mp3-welcome", "audio/mpeg", {"title": TITLE, "url": PAGE})
    assert (vtt.data, vtt.content_type) == (b"WEBVTT\n", "text/vtt; charset=utf-8")


def test_with_no_web_page_the_title_has_no_link(database, bucket):
    create(database, bucket, page="", environment="prod")
    link_id, data = the_link(database)
    assert data["url"] == ""
    assert bucket.blobs[f"prod/{link_id}.mp3"].metadata == {"title": TITLE}


def test_the_episode_is_in_the_feed_of_that_user_only(database, bucket):
    create(database, bucket)
    database.data["users"][users.user_id("dev", "bob@example.com")] = users.entry(
        "dev", "bob@example.com", {"feed_token": users.hash_token("bob-feed")}, NOW
    )
    config = Config(audio_bucket="b", audio_prefix="dev/", feed_title="T")
    client = create_app(config, AudioStorage(bucket, "dev/"), database).test_client()
    link_id, _ = the_link(database)
    mine = client.get("/feed/alice-feed/feed.xml").get_data(as_text=True)
    assert f"<title>{TITLE}</title>" in mine and mine.count("<item>") == 1
    assert f"<link>{PAGE}</link>" in mine and f"episodes/{link_id}.vtt" in mine
    assert "<item>" not in client.get("/feed/bob-feed/feed.xml").get_data(as_text=True)


@pytest.mark.parametrize("missing", [welcome.MP3, welcome.VTT])
def test_a_missing_template_creates_nothing(database, bucket, missing):
    del bucket.blobs[missing]
    with pytest.raises(welcome.NoTemplate):
        create(database, bucket)
    assert bucket.writes == [] and database.data.get("users", {}) == {} and "links" not in database.data


def test_a_user_who_exists_gets_no_copy(database, bucket):
    create(database, bucket)
    bucket.writes.clear()
    with pytest.raises(google_exceptions.Conflict):
        create(database, bucket)
    assert bucket.writes == [] and len(database.data["links"]) == 1


def test_two_creations_at_once_leave_one_user_with_one_episode(database, bucket, monkeypatch):
    commit = type(database.batch()).commit

    def the_other_wins_first(batch):
        monkeypatch.setattr(type(batch), "commit", commit)
        create(database, bucket)
        commit(batch)

    monkeypatch.setattr(type(database.batch()), "commit", the_other_wins_first)
    with pytest.raises(google_exceptions.Conflict):
        create(database, bucket)
    assert len(database.data["users"]) == 1 and len(database.data["links"]) == 1


@pytest.mark.parametrize("failing", [".vtt", ".mp3"])
def test_a_failed_copy_creates_nothing_and_a_second_run_works(database, bucket, failing):
    bucket.fail = {failing}
    with pytest.raises(google_exceptions.ServiceUnavailable):
        create(database, bucket)
    assert database.data.get("users", {}) == {} and "links" not in database.data
    bucket.fail = set()
    create(database, bucket)
    assert len(database.data["users"]) == 1 and len(database.data["links"]) == 1


def test_a_failed_write_creates_nothing_and_a_second_run_works(database, bucket, monkeypatch):
    commit = type(database.batch()).commit

    def fails(batch):
        raise google_exceptions.ServiceUnavailable("secret.example")

    monkeypatch.setattr(type(database.batch()), "commit", fails)
    with pytest.raises(google_exceptions.ServiceUnavailable):
        create(database, bucket)
    assert database.data.get("users", {}) == {} and "links" not in database.data
    monkeypatch.setattr(type(database.batch()), "commit", commit)
    create(database, bucket)
    link_id, _ = the_link(database)
    assert f"dev/{link_id}.mp3" in bucket.blobs


class Speech:
    """Cloud Text-to-Speech: each request is one MP3 frame, of 0.024 seconds."""

    FRAME = b"\xff\xf3\x84\xc4" + bytes(188)

    def __init__(self):
        self.spoken, self.voices = [], []

    def synthesize_speech(self, input, voice, audio_config):
        self.spoken.append(input.text)
        self.voices.append(voice.name)
        return types.SimpleNamespace(audio_content=self.FRAME * 50)


@pytest.mark.usefixtures("fixed_sound")
def test_publish_writes_the_template_with_the_mp3_last():
    speech, bucket = Speech(), WelcomeBucket()
    welcome.publish(bucket, speech, "a-voice", "A title", "First paragraph.\nSecond paragraph.\n")
    assert bucket.writes == [welcome.TEXT, welcome.VTT, welcome.MP3]
    assert speech.spoken == ["A title.", "First paragraph.\nSecond paragraph."]
    assert set(speech.voices) == {"a-voice"}
    mp3 = bucket.blobs[welcome.MP3]
    piece = speech.FRAME * 50
    assert mp3.data == structure.assemble(piece, b"", piece) and mp3.content_type == "audio/mpeg"
    # Sound 2.4 s and 0.504; title 1.2; 1.488; body 1.2; final 1.992.
    assert mp3.metadata == {"title": "A title", "duration": "9"}
    vtt = bucket.blobs[welcome.VTT]
    assert vtt.content_type == "text/vtt; charset=utf-8"
    assert re.findall(r"^[A-Z].*\.$", vtt.data.decode(), flags=re.MULTILINE) == [
        "A title.", "First paragraph.", "Second paragraph.",
    ]
    starts = re.findall(r"^(\S+) -->", vtt.data.decode(), flags=re.MULTILINE)
    assert starts[:2] == ["00:00:02.904", "00:00:05.592"]
    assert bucket.blobs[welcome.TEXT].data.decode() == "A title\nFirst paragraph.\nSecond paragraph.\n"


@pytest.mark.parametrize("text, expected", [
    ("A title\n\nBody one.\nBody two.\n", ("A title", "Body one.\nBody two.")),
    ("\ufeff A title \r\nBody.\r\n", ("A title", "Body.")),
    ("A title\n\n  \n", None),
    ("\nBody.\n", None),
    ("", None),
])
def test_a_template_file_has_a_title_and_a_body(text, expected):
    assert welcome.parse(text) == expected
