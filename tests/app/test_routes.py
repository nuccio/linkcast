import logging
from xml.etree import ElementTree as ET

import pytest

from conftest import COVER
from helpers import AUDIO, TOKEN

FEED = f"/feed/{TOKEN}/feed.xml"
EPISODE = f"/feed/{TOKEN}/episodes/test-episode.mp3"
COVER_PATH = f"/feed/{TOKEN}/linkcast-cover-v1.png"


def test_feed_with_the_right_token(client):
    response = client.get(FEED, base_url="http://svc.example.test")
    assert response.status_code == 200
    assert response.headers["X-Robots-Tag"] == "noindex"
    assert response.mimetype == "application/rss+xml"
    root = ET.fromstring(response.data)
    urls = [e.get("url") for e in root.iter("enclosure")]
    # Enclosures are built from the request, with https and the same token.
    assert urls == [
        f"https://svc.example.test/feed/{TOKEN}/episodes/test-episode.mp3",
        f"https://svc.example.test/feed/{TOKEN}/episodes/second.mp3",
    ]
    assert b"<itunes:block>Yes</itunes:block>" in response.data


def test_episode_full(client):
    response = client.get(EPISODE)
    assert response.status_code == 200
    assert response.mimetype == "audio/mpeg"
    assert response.headers["Accept-Ranges"] == "bytes"
    assert response.data == AUDIO
    assert response.headers["X-Robots-Tag"] == "noindex"


def test_episode_range(client):
    response = client.get(EPISODE, headers={"Range": "bytes=10-19"})
    assert response.status_code == 206
    assert response.data == AUDIO[10:20]
    assert response.headers["Content-Range"] == f"bytes 10-19/{len(AUDIO)}"
    assert response.headers["Content-Length"] == "10"


def test_episode_open_ended_and_suffix_range(client):
    open_ended = client.get(EPISODE, headers={"Range": "bytes=2000-"})
    assert open_ended.status_code == 206
    assert open_ended.data == AUDIO[2000:]
    suffix = client.get(EPISODE, headers={"Range": "bytes=-5"})
    assert suffix.status_code == 206
    assert suffix.data == AUDIO[-5:]


def test_unsatisfiable_range(client):
    response = client.get(EPISODE, headers={"Range": "bytes=5000-6000"})
    assert response.status_code == 416
    assert response.headers["Content-Range"] == f"bytes */{len(AUDIO)}"


def test_head_has_no_body(client):
    response = client.head(EPISODE)
    assert response.status_code == 200
    assert response.headers["Content-Length"] == str(len(AUDIO))
    assert response.data == b""


def test_missing_episode_is_404(client):
    assert client.get(f"/feed/{TOKEN}/episodes/nope.mp3").status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/feed/wrong-token/feed.xml",
        "/feed/wrong-token/episodes/test-episode.mp3",
        "/feed/feed.xml",
        "/feed//feed.xml",
        "/feed/episodes/test-episode.mp3",
        "/",
        "/feed",
        f"/feed/{TOKEN}",
        f"/feed/{TOKEN}/other.xml",
        f"/feed/{TOKEN}/episodes/",
        f"/feed/{TOKEN}/episodes/..%2Ftest-episode.mp3",
        "/robots.txt",
        "/static/x",
        "/feed/wrong-token//feed.xml",
        "/feed//wrong-token/feed.xml",
        "/feed/wrong-token/episodes//test-episode.mp3",
        f"/feed/{TOKEN}//feed.xml",
        f"/feed//{TOKEN}/feed.xml",
        f"/feed/{TOKEN}/episodes//test-episode.mp3",
    ],
)
def test_every_other_address_gives_the_same_404(client, path):
    reference = client.get("/nothing-here")
    response = client.get(path)
    assert response.status_code == 404
    assert "Location" not in response.headers
    assert response.data == reference.data
    assert dict(response.headers) == dict(reference.headers)


@pytest.mark.parametrize(
    "path", [FEED, EPISODE, "/feed/wrong/feed.xml", "/nothing-here", "/static/x"]
)
@pytest.mark.parametrize("method", ["post", "put", "delete", "patch", "options"])
def test_other_methods_give_the_same_404(client, path, method):
    reference = client.get("/nothing-here")
    response = getattr(client, method)(path)
    assert response.status_code == 404
    assert response.data == reference.data
    assert dict(response.headers) == dict(reference.headers)
    assert "Allow" not in response.headers


def test_wrong_token_does_not_touch_the_bucket(bucket):
    from linkcast.app import Config, create_app
    from linkcast.storage import AudioStorage

    class Exploding(AudioStorage):
        def list_episodes(self):
            raise AssertionError("bucket read without a valid token")

        def get_size(self, name):
            raise AssertionError("bucket read without a valid token")

    config = Config(audio_bucket="b", audio_prefix="dev/", feed_title="LinkCast (dev)")
    client = create_app(config, Exploding(bucket, "dev/"), _database()).test_client()
    assert client.get("/feed/x/feed.xml").status_code == 404
    assert client.get("/feed/x/episodes/test-episode.mp3").status_code == 404


def test_one_log_line_per_request_without_path_or_token(client, caplog):
    caplog.set_level(logging.INFO, logger="linkcast")
    client.get(FEED, headers={"User-Agent": "Castamatic/1.0"})
    client.get(EPISODE, headers={"Range": "bytes=0-9"})
    client.get(f"/feed/wrong-{TOKEN}/feed.xml")
    client.get("/secret-looking-path")
    lines = [r.getMessage() for r in caplog.records if r.name == "linkcast"]
    assert len(lines) == 4
    assert "route=feed status=200" in lines[0] and "user_agent=Castamatic/1.0" in lines[0]
    assert "route=episode status=206 size=10" in lines[1]
    assert "route=feed status=404" in lines[2]
    assert "route=other status=404" in lines[3]
    everything = "\n".join(lines) + caplog.text
    for forbidden in (TOKEN, "wrong-", "secret-looking-path", "test-episode", "/feed/"):
        assert forbidden not in everything


def test_log_line_survives_odd_user_agent(client, caplog):
    caplog.set_level(logging.INFO, logger="linkcast")
    client.get(FEED, headers={"User-Agent": "bad\x01agent\N{LATIN SMALL LETTER E WITH ACUTE}" + "x" * 500})
    line = caplog.records[-1].getMessage()
    assert "\n" not in line and len(line) < 400


def _database():
    """The entry and the links of the ``database`` fixture, for the apps built here."""
    from user_fakes import FakeFirestore, add_user

    store = FakeFirestore()
    add_user(store, "alice@example.com", feed_token=TOKEN)
    store.data["links"] = {
        name: {"environment": "dev", "user": "alice@example.com"}
        for name in ("test-episode", "second")
    }
    return store


def _client_with(bucket, **attrs):
    from linkcast.app import Config, create_app
    from linkcast.storage import AudioStorage

    cls = type("Broken", (AudioStorage,), attrs)
    config = Config(audio_bucket="b", audio_prefix="dev/", feed_title="LinkCast (dev)")
    return create_app(config, cls(bucket, "dev/"), _database()).test_client()


def _boom(*_args, **_kwargs):
    raise RuntimeError(f"failure for /feed/{TOKEN}/feed.xml")


def _assert_clean(caplog, response):
    everything = caplog.text + response.get_data(as_text=True)
    assert TOKEN not in everything
    assert "/feed/" not in everything
    assert "RuntimeError" in caplog.text


@pytest.mark.parametrize(
    "attr, path",
    [("list_episodes", FEED), ("get_size", EPISODE)],
)
def test_storage_error_logs_no_path_or_token(bucket, caplog, attr, path):
    caplog.set_level(logging.INFO)
    client = _client_with(bucket, **{attr: _boom})
    response = client.get(path)
    assert response.status_code == 500
    _assert_clean(caplog, response)


def test_error_while_streaming_logs_no_path_or_token(bucket, caplog):
    caplog.set_level(logging.INFO)

    def flaky(self, name, start, end):
        yield b"x" * 100
        raise RuntimeError(f"failure for /feed/{TOKEN}/episodes/{name}.mp3")

    client = _client_with(bucket, iter_range=flaky)
    response = client.get(EPISODE)
    _assert_clean(caplog, response)
    assert len(response.data) == 100


def test_error_on_the_first_chunk_logs_no_path_or_token(bucket, caplog):
    caplog.set_level(logging.INFO)

    def broken(self, name, start, end):
        raise RuntimeError(f"failure for /feed/{TOKEN}/episodes/{name}.mp3")
        yield  # a generator, like iter_range

    client = _client_with(bucket, iter_range=broken)
    response = client.get(EPISODE)
    _assert_clean(caplog, response)
    assert response.data == b""


@pytest.mark.parametrize("path", ["/feed/wrong/feed.xml", "/nothing-here", "/static/x"])
def test_head_on_a_wrong_address_gives_the_same_404_headers(client, path):
    reference = client.get("/nothing-here")
    response = client.head(path)
    assert response.status_code == 404
    assert dict(response.headers) == dict(reference.headers)


@pytest.mark.parametrize(
    "message, expected",
    [
        (f"GET /feed/{TOKEN}/feed.xml", "GET /feed/<redacted>/feed.xml"),
        (f"GET /feed/{TOKEN}", "GET /feed/<redacted>"),
        (f"GET /FEED/{TOKEN}/", "GET /feed/<redacted>/"),
        (f"GET /feed/{TOKEN}%2Fepisodes%2Fx.mp3", "GET /feed/<redacted>%2Fepisodes%2Fx.mp3"),
        (f"GET /feed/{TOKEN}%2fx", "GET /feed/<redacted>%2fx"),
        (f"GET /feed%2F{TOKEN}/x", "GET /feed/<redacted>/x"),
        (f"GET /feed//{TOKEN}/", "GET /feed/<redacted>/"),
        (f"GET //feed///{TOKEN}/x", "GET /feed/<redacted>/x"),
        ("GET /feed/other-seg/x", "GET /feed/<redacted>/x"),
    ],
)
def test_gunicorn_error_log_is_redacted(client, caplog, message, expected):
    gunicorn_error = logging.getLogger("gunicorn.error")
    gunicorn_error.setLevel(logging.INFO)
    caplog.set_level(logging.INFO, logger="gunicorn.error")
    gunicorn_error.error("Error handling request %s", message)
    gunicorn_error.error(message)
    assert TOKEN not in caplog.text
    assert caplog.text.count(expected) == 2


def test_token_prefix_extension_and_case_change_give_the_same_404(client):
    reference = client.get("/nothing-here")
    for wrong in (TOKEN[:-1], TOKEN + "t", TOKEN[:-1] + "T", TOKEN.upper()):
        for suffix in ("feed.xml", "episodes/test-episode.mp3"):
            response = client.get(f"/feed/{wrong}/{suffix}")
            assert response.status_code == 404
            assert response.data == reference.data
            assert dict(response.headers) == dict(reference.headers)


def test_cover_with_the_right_token(client):
    response = client.get(COVER_PATH)
    assert response.status_code == 200
    assert response.data == COVER
    assert response.mimetype == "image/png"
    assert response.headers["Content-Length"] == str(len(COVER))
    assert response.headers["Cache-Control"] == "private, max-age=31536000, immutable"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Robots-Tag"] == "noindex"


def test_cover_head_has_the_same_headers_and_no_body(client):
    get = client.get(COVER_PATH)
    head = client.head(COVER_PATH)
    assert head.status_code == 200
    assert head.data == b""
    for name in ("Content-Type", "Content-Length", "Cache-Control", "X-Content-Type-Options"):
        assert head.headers[name] == get.headers[name]


def test_cover_ignores_a_range_header(client):
    response = client.get(COVER_PATH, headers={"Range": "bytes=0-3"})
    assert response.status_code == 200
    assert response.data == COVER
    assert "Content-Range" not in response.headers


@pytest.mark.parametrize(
    "path",
    [
        "/feed/wrong-token/linkcast-cover-v1.png",
        "/feed/linkcast-cover-v1.png",
        "/feed//linkcast-cover-v1.png",
        f"/feed/{TOKEN}/missing.png",
        f"/feed/{TOKEN}/notes.txt",
        f"/feed/{TOKEN}/test-episode.mp3",
        f"/feed/{TOKEN}/linkcast-cover-v1.PNG",
        f"/feed/{TOKEN}/.png",
        f"/feed/{TOKEN}/.hidden.png",
        f"/feed/{TOKEN}/" + "a" * 100 + ".png",
        f"/feed/{TOKEN}/big.png",
        f"/feed/{TOKEN}/episodes",
        f"/feed/{TOKEN}/..png",
        f"/feed/{TOKEN}/a..b.png",
        f"/feed/{TOKEN}/..%2Flinkcast-cover-v1.png",
        f"/feed/{TOKEN}/%2Flinkcast-cover-v1.png",
        f"/feed/{TOKEN}/..%252Flinkcast-cover-v1.png",
        f"/feed/{TOKEN}/a%252Fb.png",
        f"/feed/{TOKEN}/a%5Cb.png",
        f"/feed/{TOKEN}/a%20b.png",
        f"/feed/{TOKEN}//linkcast-cover-v1.png",
        f"/feed/{TOKEN}/../other/outside.png",
        f"/feed/{TOKEN}/..%2Fother%2Foutside.png",
    ],
)
def test_file_route_failures_give_the_same_404(client, bucket, path):
    reference = client.get("/nothing-here")
    del bucket.reads[:]
    response = client.get(path)
    assert response.status_code == 404
    assert "Location" not in response.headers
    assert response.data == reference.data
    assert dict(response.headers) == dict(reference.headers)
    # Nothing outside the prefix or of another type is ever read.
    assert not [r for r in bucket.reads if r[0] == "list" or r[1] in (
        "dev/notes.txt", "dev/..png", "dev/a..b.png", "other/outside.png",
    )]


@pytest.mark.parametrize(
    "path", ["/feed/wrong-token/linkcast-cover-v1.png", f"/feed/{TOKEN}/notes.txt",
             f"/feed/{TOKEN}//x.png", f"/feed/{TOKEN}/..png", f"/feed/{TOKEN}/%252F.png"]
)
def test_file_route_does_not_touch_the_bucket_for_a_bad_token_or_name(client, bucket, path):
    del bucket.reads[:]
    assert client.get(path).status_code == 404
    assert bucket.reads == []


@pytest.mark.parametrize("method", ["post", "put", "delete", "patch", "options"])
def test_other_methods_on_the_cover_give_the_same_404(client, method):
    reference = client.get("/nothing-here")
    response = getattr(client, method)(COVER_PATH)
    assert response.status_code == 404
    assert response.data == reference.data
    assert dict(response.headers) == dict(reference.headers)
    assert "Allow" not in response.headers


def test_existing_routes_keep_their_own_handlers(client):
    assert client.get(FEED).mimetype == "application/rss+xml"
    assert client.get(EPISODE).mimetype == "audio/mpeg"
    assert client.get(f"/feed/{TOKEN}/episodes/second.mp3").status_code == 200


def test_cover_log_line_names_the_route_only(client, caplog):
    caplog.set_level(logging.INFO, logger="linkcast")
    client.get(COVER_PATH, headers={"User-Agent": "Castamatic/1.0"})
    lines = [r.getMessage() for r in caplog.records if r.name == "linkcast"]
    assert len(lines) == 1
    assert f"route=file status=200 size={len(COVER)} " in lines[0]
    everything = "\n".join(lines) + caplog.text
    for forbidden in (TOKEN, "linkcast-cover", ".png", "/feed/"):
        assert forbidden not in everything


def test_cover_read_error_logs_route_and_exception_type_only(bucket, caplog):
    caplog.set_level(logging.INFO)
    client = _client_with(bucket, get_file=_boom)
    response = client.get(COVER_PATH)
    assert response.status_code == 500
    _assert_clean(caplog, response)
    assert "route=file exception=RuntimeError" in caplog.text


def test_cover_setting_defaults_and_is_validated():
    from linkcast.app import Config

    base = {"AUDIO_BUCKET": "b", "AUDIO_PREFIX": "dev/", "FEED_TITLE": "T"}
    assert Config.from_env(base).cover_file == "linkcast-cover-v1.png"
    assert Config.from_env({**base, "COVER_FILE": "linkcast-cover-v2.png"}).cover_file == (
        "linkcast-cover-v2.png"
    )
    for bad in ("../x.png", "cover.jpg", "", "a/b.png", "x.PNG"):
        with pytest.raises(ValueError, match="COVER_FILE"):
            Config.from_env({**base, "COVER_FILE": bad})


def test_feed_carries_the_configured_title(client):
    channel = ET.fromstring(client.get(FEED).data).find("channel")
    assert channel.find("title").text == "LinkCast (dev)"


def test_feed_uses_the_configured_cover(bucket):
    from linkcast.app import Config, create_app
    from linkcast.storage import AudioStorage

    config = Config(audio_bucket="b", audio_prefix="dev/", feed_title="LinkCast (dev)", cover_file="linkcast-cover-v2.png")
    client = create_app(config, AudioStorage(bucket, "dev/"), _database()).test_client()
    body = client.get(FEED, base_url="http://svc.example.test").get_data(as_text=True)
    assert f'href="https://svc.example.test/feed/{TOKEN}/linkcast-cover-v2.png"' in body


# The transcript route (#182), as WebVTT (#188).

TRANSCRIPT = "Title text.\nPrimo paragrafo. ü".encode("utf-8")
TRANSCRIPT_PATH = f"/feed/{TOKEN}/episodes/test-episode.vtt"


@pytest.fixture
def with_transcript(bucket):
    from datetime import datetime, timezone

    from conftest import FakeBlob

    bucket.blobs["dev/test-episode.vtt"] = FakeBlob(
        "dev/test-episode.vtt", TRANSCRIPT, datetime(2026, 11, 1, tzinfo=timezone.utc)
    )
    return bucket


def test_transcript_with_the_right_token(client, with_transcript):
    response = client.get(TRANSCRIPT_PATH)
    assert response.status_code == 200
    assert response.mimetype == "text/vtt"
    assert response.data == TRANSCRIPT
    assert response.headers["Content-Length"] == str(len(TRANSCRIPT))
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Robots-Tag"] == "noindex"


def test_transcript_head_has_the_same_headers_and_no_body(client, with_transcript):
    response = client.head(TRANSCRIPT_PATH)
    assert response.status_code == 200
    assert response.data == b""
    assert response.headers["Content-Length"] == str(len(TRANSCRIPT))


def test_missing_transcript_is_404(client):
    assert client.get(TRANSCRIPT_PATH).status_code == 404
    assert client.get(f"/feed/{TOKEN}/episodes/second.vtt").status_code == 404


def test_transcript_with_a_wrong_token_is_404_and_does_not_touch_the_bucket(client, with_transcript):
    with_transcript.reads.clear()
    response = client.get("/feed/wrong-token/episodes/test-episode.vtt")
    assert response.status_code == 404
    assert response.data == client.get("/feed/wrong-token/episodes/nope.vtt").data
    assert with_transcript.reads == []


@pytest.mark.parametrize(
    "name", ["..%2Ftest-episode.vtt", ".vtt", "a%2Fb.vtt", ".hidden.vtt"]
)
def test_transcript_with_a_bad_name_is_404_and_does_not_touch_the_bucket(client, with_transcript, name):
    with_transcript.reads.clear()
    assert client.get(f"/feed/{TOKEN}/episodes/{name}").status_code == 404
    assert with_transcript.reads == []


@pytest.mark.parametrize("method", ["post", "put", "delete"])
def test_other_methods_on_the_transcript_give_the_same_404(client, with_transcript, method):
    response = getattr(client, method)(TRANSCRIPT_PATH)
    assert response.status_code == 404
    assert response.data == client.get("/feed/wrong-token/episodes/nope.vtt").data


def test_the_feed_links_the_transcript_of_an_episode_that_has_one(client, with_transcript):
    root = ET.fromstring(client.get(FEED, base_url="http://svc.example.test").data)
    ns = "{https://podcastindex.org/namespace/1.0}transcript"
    urls = {i.findtext("guid"): i.find(ns) for i in root.iter("item")}
    assert urls["test-episode"].get("url") == (
        f"https://svc.example.test/feed/{TOKEN}/episodes/test-episode.vtt"
    )
    assert urls["second"] is None


def test_the_transcript_is_never_logged(client, with_transcript, caplog):
    with caplog.at_level(logging.INFO, logger="linkcast"):
        client.get(TRANSCRIPT_PATH)
    assert "Primo paragrafo" not in caplog.text
    assert TOKEN not in caplog.text
    assert "route=transcript status=200" in caplog.text


def test_the_plain_text_transcript_is_no_longer_served(client, with_transcript):
    """Only the WebVTT file is public: an old ``.txt`` left in the bucket is not (#188)."""
    blob = with_transcript.blobs["dev/test-episode.vtt"]
    with_transcript.blobs["dev/test-episode.txt"] = blob
    with_transcript.reads.clear()
    assert client.get(f"/feed/{TOKEN}/episodes/test-episode.txt").status_code == 404
    assert with_transcript.reads == []


# -------------------------------------------- separate feeds (#260)

BOB_TOKEN, SERVICE_TOKEN = "b" * 43, "s" * 43
ALICE_LINK, BOB_LINK = "20261222-190501-alice1", "20261222-190502-bobbob"
NOBODY_LINK, PROD_LINK = "20261222-190503-nobody", "20261222-190504-proddd"


@pytest.fixture
def two_users(bucket):
    """Alice (own and service token) and Bob, one episode each with its transcript."""
    from datetime import datetime, timezone

    from conftest import FakeBlob
    from linkcast.app import Config, create_app
    from linkcast.storage import AudioStorage
    from user_fakes import FakeFirestore, add_user

    for number, name in enumerate((ALICE_LINK, BOB_LINK, NOBODY_LINK, PROD_LINK)):
        created = datetime(2026, 11, 10 + number, tzinfo=timezone.utc)
        for extension, data in (("mp3", AUDIO), ("vtt", b"WEBVTT")):
            path = f"dev/{name}.{extension}"
            bucket.blobs[path] = FakeBlob(path, data, created)
    store = FakeFirestore()
    add_user(store, "alice@example.com", feed_token=TOKEN, service_feed_token=SERVICE_TOKEN)
    add_user(store, "bob@example.com", feed_token=BOB_TOKEN)
    store.data["links"] = {
        ALICE_LINK: {"environment": "dev", "user": "alice@example.com"},
        BOB_LINK: {"environment": "dev", "user": "bob@example.com"},
        NOBODY_LINK: {"environment": "dev"},
        PROD_LINK: {"environment": "prod", "user": "alice@example.com"},
    }
    config = Config(audio_bucket="b", audio_prefix="dev/", feed_title="LinkCast (dev)")
    app = create_app(config, AudioStorage(bucket, "dev/"), store)
    return app.test_client(), store


def _listed(client, token):
    response = client.get(f"/feed/{token}/feed.xml")
    assert response.status_code == 200
    return [i.findtext("guid") for i in ET.fromstring(response.data).iter("item")]


def test_each_feed_holds_only_the_episodes_of_its_user(two_users):
    client, _ = two_users
    assert _listed(client, TOKEN) == [ALICE_LINK]
    assert _listed(client, BOB_TOKEN) == [BOB_LINK]
    assert _listed(client, SERVICE_TOKEN) == [ALICE_LINK]


def test_the_addresses_in_the_feed_hold_the_token_of_the_request(two_users):
    client, _ = two_users
    body = client.get(f"/feed/{SERVICE_TOKEN}/feed.xml").get_data(as_text=True)
    assert f"/feed/{SERVICE_TOKEN}/episodes/{ALICE_LINK}.mp3" in body and TOKEN not in body


@pytest.mark.parametrize("extension", ["mp3", "vtt"])
@pytest.mark.parametrize("name", [BOB_LINK, NOBODY_LINK, PROD_LINK, "20261222-190505-absent", "x" * 101])
def test_the_file_of_another_user_is_the_404_of_a_missing_one(two_users, bucket, extension, name):
    client, _ = two_users
    missing = client.get(f"/feed/{TOKEN}/episodes/nothing.{extension}")
    for headers in ({}, {"Range": "bytes=0-9"}):
        response = client.get(f"/feed/{TOKEN}/episodes/{name}.{extension}", headers=headers)
        assert response.status_code == 404
        assert response.data == missing.data and dict(response.headers) == dict(missing.headers)


def test_each_user_reads_their_own_files_also_with_the_service_token(two_users):
    client, _ = two_users
    for token in (TOKEN, SERVICE_TOKEN):
        assert client.get(f"/feed/{token}/episodes/{ALICE_LINK}.mp3").data == AUDIO
        assert client.get(f"/feed/{token}/episodes/{ALICE_LINK}.vtt").status_code == 200
    part = client.get(f"/feed/{BOB_TOKEN}/episodes/{BOB_LINK}.mp3", headers={"Range": "bytes=0-9"})
    assert part.status_code == 206


def test_the_test_episode_has_no_link_is_in_no_feed_and_is_served_to_any_user(two_users):
    client, store = two_users
    for token in (TOKEN, BOB_TOKEN):
        assert client.get(f"/feed/{token}/episodes/test-episode.mp3").status_code == 200
        assert "test-episode" not in _listed(client, token)
        assert client.get(f"/feed/{token}/linkcast-cover-v1.png").status_code == 200
    assert client.get("/feed/unknown/episodes/test-episode.mp3").status_code == 404


def test_a_revoked_user_is_refused_at_once(two_users):
    client, store = two_users
    next(d for d in store.data["users"].values() if d["email"] == "bob@example.com")["state"] = "revoked"
    for path in ("feed.xml", f"episodes/{BOB_LINK}.mp3", "linkcast-cover-v1.png"):
        assert client.get(f"/feed/{BOB_TOKEN}/{path}").status_code == 404
    assert client.get(f"/feed/{TOKEN}/feed.xml").status_code == 200


def test_a_user_with_no_link_has_a_valid_empty_feed(two_users):
    client, store = two_users
    del store.data["links"][BOB_LINK]
    assert _listed(client, BOB_TOKEN) == []


def test_the_links_are_found_with_two_equalities_only(two_users):
    client, store = two_users
    client.get(f"/feed/{TOKEN}/feed.xml")
    assert store.queries[-1] == ("links", (("user", "alice@example.com"), ("environment", "dev")))


@pytest.mark.parametrize(
    "path", ["feed.xml", f"episodes/{ALICE_LINK}.mp3", f"episodes/{ALICE_LINK}.vtt", "linkcast-cover-v1.png"]
)
def test_firestore_down_is_503_with_retry_after(two_users, bucket, caplog, path):
    client, store = two_users
    caplog.set_level(logging.INFO)
    store.down = True
    del bucket.reads[:]
    response = client.get(f"/feed/{TOKEN}/{path}")
    assert response.status_code == 503 and response.headers["Retry-After"] and response.data == b""
    assert bucket.reads == []
    assert "RuntimeError" in caplog.text and TOKEN not in caplog.text


def test_no_address_and_no_token_in_the_logs(two_users, caplog):
    client, store = two_users
    caplog.set_level(logging.DEBUG)
    for token in (TOKEN, BOB_TOKEN, "wrong-token-value"):
        client.get(f"/feed/{token}/feed.xml")
        client.get(f"/feed/{token}/episodes/{ALICE_LINK}.mp3")
    for forbidden in (TOKEN, BOB_TOKEN, "wrong-token-value", "example.com"):
        assert forbidden not in caplog.text
