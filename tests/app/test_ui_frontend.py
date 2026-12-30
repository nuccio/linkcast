"""The page of the web UI against a fake backend."""

import io
import json
import logging
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from linkcast.pipeline import sections
from linkcast.ui.frontend import app as frontend

ID = "20261222-190512-k3f9qa"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
FEED, ENTRY = "https://feed.example", "https://entry.example"
MASKED_FEED = "https://feed.example/feed/******/feed.xml"
ROOT = Path(__file__).resolve().parents[2]
ACTIONS = [f"/links/{ID}/retry", f"/links/{ID}/delete", "/links"]


def link(**fields) -> dict:
    return {
        "id": ID, "url": "https://example.com/a", "title": "A title", "source": "Site",
        "status": "processed", "stopped": False, "stage": "feed", "reason": None,
        "added": "2026-12-22T18:05:12Z", "updated": "2026-12-22T07:31:00Z", "duration": 342, **fields,
    }


class Backend:
    """A fake backend: the list it holds, the answer to an action, the requests."""

    def __init__(self, links=(), answer=(202, None), pages=(1, 1), down=False, in_progress=(), user="exists", refuses=None, account=None):
        self.links, self.answer, self.pages, self.down = list(links), answer, pages, down
        # ``refuses``: the answer of the backend to every request, as (status, code).
        self.user, self.refuses = user, refuses
        # The address the backend names in every answer; None: a backend not yet updated.
        self.account = account
        # None: the answer of a backend not yet updated, without the field.
        self.in_progress = None if in_progress is None else list(in_progress)
        self.requests, self.responses = [], []
        self.sections = [
            {"name": name, "text": f"text of {name}", "customized": name == "approach", "maximum": sections.MAXIMA[name]}
            for name in sections.FIELDS
        ]

    def __call__(self, request):
        response = self.answer_of(request)
        if self.account:
            response.headers["X-LinkCast-Address"] = quote(self.account, safe="@")
        return response

    def answer_of(self, request):
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("https://secret.example")
        if self.refuses:
            status, code = self.refuses
            return httpx.Response(status, json={"error": code})
        if request.url.path == "/sections":
            return httpx.Response(200, json={"sections": self.sections})
        if request.url.path.startswith("/sections/"):
            status, code = self.answer
            if status == 200:
                sent = json.loads(request.content or b"{}").get("text", "default text")
                return httpx.Response(200, json={"text": sent, "customized": not request.url.path.endswith("/restore")})
            return httpx.Response(status, json={"error": code})
        if request.url.path == "/user":
            if request.method == "GET":
                return httpx.Response(200, json={"user": self.user})
            if self.answer[0] != 201:
                return httpx.Response(self.answer[0], json={"error": self.answer[1]})
            return httpx.Response(201, json={"feed": "new-feed-token", "sending": "new-sending-token"})
        if request.url.path.startswith("/user/tokens/"):
            if self.answer[0] != 200:
                return httpx.Response(self.answer[0], json={"error": self.answer[1]})
            return httpx.Response(200, json={"token": "regenerated-token"})
        if request.url.path.endswith("/audio"):
            headers = {"Content-Type": "audio/mpeg", "Content-Range": "bytes 2-4/10", "Accept-Ranges": "bytes"}
            self.responses.append(httpx.Response(206, stream=httpx.ByteStream(b"234"), headers=headers))
            return self.responses[-1]
        if request.method == "GET":
            body = {"page": self.pages[0], "pages": self.pages[1], "daily_limit": 50, "links": self.links}
            if self.in_progress is not None:
                body["in_progress"] = self.in_progress
            return httpx.Response(200, json=body)
        status, code = self.answer
        return httpx.Response(status, json={"error": code} if code else None)


def client(backend):
    config = frontend.Config("https://api.example", "dev", FEED, ENTRY)
    http = httpx.Client(transport=httpx.MockTransport(backend))
    return frontend.create_app(config, http, token=lambda audience: f"token-for-{audience}").test_client()


def page(*links, path="/", **options) -> str:
    return client(Backend(links, **options)).get(path).get_data(as_text=True)


def test_the_page_calls_the_backend_with_an_id_token():
    backend = Backend()
    client(backend).get("/?page=3")
    request = backend.requests[0]
    assert str(request.url) == "https://api.example/links?page=3"
    assert request.headers["Authorization"] == "Bearer token-for-https://api.example"


def test_every_status_has_its_line_and_buttons():
    html = page(
        link(),
        link(status="in_progress", stage="extraction", title=None, duration=None),
        link(status="failed", stage="extraction", reason="too short: 96 words", title=None),
        link(status="failed", stage="audio", stopped=True),
        link(status="rejected", stage="register", reason="already processed"),
    )
    assert "Processed 22 Dec 8:31, Duration 5:42" in html
    assert "Added 22 Dec 19:05, in progress: extraction" in html
    assert "Failed 22 Dec 8:31 at extraction: too short: 96 words" in html
    assert "Failed 22 Dec 8:31 at audio: the run stopped without a result" in html
    assert "Rejected 22 Dec 8:31: already processed" in html
    assert html.count('class="play"') == 1
    assert html.count(">Retry</button>") == 2
    assert html.count('class="trash"') == 4
    assert "dev" in html


def test_the_links_in_progress_are_in_their_section_above_the_list():
    running = link(status="in_progress", stage="audio", duration=None)
    html = page(link(), in_progress=[running], pages=(2, 3), path="/?page=2")
    section, rest = html.split("</section>")
    section = section.split("<section")[1]
    assert "<h2>In progress</h2>" in section and "Added 22 Dec 19:05, in progress: audio" in section
    assert "<button" not in section
    assert "in progress:" not in rest and "Processed 22 Dec" in rest


def test_no_section_without_links_in_progress():
    html = page(link())
    assert "<section" not in html and "In progress" not in html


def test_only_links_in_progress_do_not_read_as_an_empty_list():
    html = page(in_progress=[link(status="in_progress")])
    assert "<h2>In progress</h2>" in html and "No links yet." not in html and "1 of 1" in html


def test_an_answer_without_the_links_in_progress_is_still_shown():
    html = page(link(), in_progress=None)
    assert "A title" in html and "<section" not in html


def test_a_row_with_and_without_title_and_duration():
    html = page(link())
    assert '<span class="source">Site - </span><strong>A title</strong>' in html
    assert 'href="https://example.com/a" target="_blank" rel="noopener noreferrer"' in html
    html = page(link(title=None, duration=None))
    assert ">example.com/a</a>" in html and "Site" not in html
    assert "Processed 22 Dec 8:31<" in html and "Duration" not in html


@pytest.mark.parametrize("value, shown", [
    (1, "0.0 KB"), (14_249, "14.2 KB"), (14_250, "14.3 KB"), (999_949, "999.9 KB"), (999_950, "1.0 MB"),
    (999_999, "1.0 MB"), (1_000_000, "1.0 MB"), (7_900_000, "7.9 MB"), (12_350_000, "12.4 MB"),
])
def test_a_size_is_in_kb_below_1_mb_and_in_mb_from_there(value, shown):
    assert frontend._size(value) == shown


def sizes_line(**sizes) -> str:
    """The line of the sizes as HTML, empty when the page has none."""
    html = page(link(sizes=sizes))
    found = re.findall(r'<p class="sizes">.*?</p>', html, re.DOTALL)
    assert len(found) <= 1
    return found[0] if found else ""


def visible(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", "", html).split())


ARROW = '<span aria-hidden="true">\u2192 </span>'


def test_the_three_sizes_are_one_line_under_the_player():
    line = sizes_line(article=14_200, rewrite=6_800, mp3=7_900_000)
    assert visible(line) == "Article 14.2 KB \u2192 Rewrite 6.8 KB \u2192 MP3 7.9 MB"
    assert line.startswith('<p class="sizes"><span>Article <b>14.2 KB</b></span> <span>' + ARROW + "Rewrite")
    assert line.count(ARROW) == 2 and line.count("</span> <span>") == 2
    html = page(link(sizes={"mp3": 1}))
    player = html.split('<div class="player" hidden>')[1].split("</div>")[0]
    assert player.index("<audio") < player.index('class="sizes"')
    assert html.count("0.0 KB") == 1


def test_a_missing_size_takes_its_arrow_with_it():
    line = sizes_line(article=14_200, rewrite=None, mp3=7_900_000)
    assert visible(line) == "Article 14.2 KB \u2192 MP3 7.9 MB" and line.count(ARROW) == 1
    line = sizes_line(article=None, rewrite=6_800, mp3=7_900_000)
    assert visible(line) == "Rewrite 6.8 KB \u2192 MP3 7.9 MB" and line.count(ARROW) == 1
    assert line.startswith('<p class="sizes"><span>Rewrite')


def test_no_line_without_sizes_or_from_a_backend_that_sends_none():
    assert sizes_line(article=None, rewrite=None, mp3=None) == ""
    html = page(link())
    assert 'class="sizes"' not in html and 'class="player"' in html


def test_titles_addresses_and_reasons_are_plain_text():
    html = page(
        link(title="<script>x</script>", source='"><b>'),
        link(status="failed", url="javascript:alert(1)", title=None, reason="<img src=x>"),
    )
    assert "<script>x" not in html and "<img src=x>" not in html and '"><b>' not in html
    assert "&lt;script&gt;x&lt;/script&gt;" in html
    assert 'href="javascript' not in html


def test_the_position_and_the_two_page_buttons():
    html = page(link(), pages=(2, 10), path="/?page=2")
    assert "2 of 10" in html and 'href="/?page=1"' in html and 'href="/?page=3"' in html
    html = page(pages=(1, 1))
    assert "1 of 1" in html and "No links yet." in html and "href=\"/?page=" not in html


def test_a_backend_that_does_not_answer_leaves_the_form_and_an_error():
    html = page(down=True)
    assert "The list is not available" in html and 'name="url"' in html and 'class="row"' not in html


@pytest.mark.parametrize("path", ACTIONS)
@pytest.mark.parametrize("headers", [{}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}])
def test_an_action_that_is_not_from_the_page_is_refused(path, headers):
    backend = Backend()
    assert client(backend).post(path, data={"url": "https://example.com"}, headers=headers).status_code == 403
    assert backend.requests == []


@pytest.mark.parametrize(
    "path, answer, code",
    [
        ("/links", (202, None), "added"),
        ("/links", (400, "invalid_url"), "invalid_url"),
        ("/links", (429, "daily_limit"), "daily_limit"),
        ("/links", (503, "unavailable"), "unavailable"),
        (f"/links/{ID}/retry", (202, None), "retried"),
        (f"/links/{ID}/retry", (409, "not_failed"), "not_failed"),
        (f"/links/{ID}/retry", (404, "not_found"), "not_found"),
        (f"/links/{ID}/retry", (429, "daily_limit"), "retry_daily_limit"),
        (f"/links/{ID}/retry", (503, "unavailable"), "retry_unavailable"),
        (f"/links/{ID}/delete", (204, None), "deleted"),
        (f"/links/{ID}/delete", (409, "in_progress"), "in_progress"),
        (f"/links/{ID}/delete", (409, "changed"), "changed"),
        (f"/links/{ID}/delete", (503, "incomplete"), "incomplete"),
        (f"/links/{ID}/delete", (500, None), "delete_unavailable"),
    ],
)
def test_each_result_of_an_action_leads_back_to_the_page_with_a_message(path, answer, code):
    app = client(Backend(answer=answer))
    response = app.post(path, data={"url": "https://secret.example", "page": "2"}, headers=SAME_ORIGIN)
    assert (response.status_code, response.headers["Location"]) == (303, f"/?page=2&msg={code}")
    texts = frontend.load_texts("en")
    assert texts[f"msg.{code}"].format(limit=50) in app.get(response.headers["Location"]).get_data(as_text=True)


def field(html: str) -> str | None:
    """The value of the address field, as a browser reads it."""
    found = []

    class Fields(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == "input" and dict(attrs).get("name") == "url":
                found.append(dict(attrs))

    Fields().feed(html)
    assert len(found) == 1
    assert set(found[0]) <= {"id", "name", "type", "placeholder", "required", "value"}
    return found[0].get("value")


@pytest.mark.parametrize(
    "address",
    [
        "https://example.com/a",
        "http://example.com",
        "https://example.com/a?x=1&y=a%20b+c&url=https://b.example/&msg=added#part",
        "https://example.com/caff\u00e8?q=\"><script>x</script>'&amp;",
    ],
)
def test_the_address_of_the_bookmark_fills_the_field_and_adds_nothing(address):
    backend = Backend()
    html = client(backend).get("/?url=" + quote(address, safe="")).get_data(as_text=True)
    assert field(html) == address
    assert "<script>x" not in html and 'role="status"' not in html
    assert [(request.method, request.url.path) for request in backend.requests] == [("GET", "/links")]


@pytest.mark.parametrize(
    "value",
    ["", "javascript:alert(1)", "file:///a", "example.com", "https://", "https:///a", "https://example.com/a b"],
)
def test_a_value_that_is_not_a_web_address_leaves_the_field_empty(value):
    assert not field(page(path="/?url=" + quote(value, safe="")))
    assert not field(page())


def test_the_field_is_filled_in_without_the_list():
    assert field(page(down=True, path="/?url=https%3A%2F%2Fexample.com%2Fa")) == "https://example.com/a"


def test_an_unknown_message_code_shows_nothing():
    assert 'role="status"' not in page(path="/?msg=nope")


def test_the_audio_passes_through_with_its_range():
    backend = Backend()
    response = client(backend).get(f"/links/{ID}/audio", headers={"Range": "bytes=2-4"})
    assert (response.status_code, response.data) == (206, b"234")
    assert response.headers["Content-Range"] == "bytes 2-4/10"
    assert backend.requests[0].headers["Range"] == "bytes=2-4"
    assert client(Backend(down=True)).get(f"/links/{ID}/audio").status_code == 503


def test_a_head_of_the_audio_closes_the_backend_stream():
    backend = Backend()
    response = client(backend).head(f"/links/{ID}/audio")
    assert (response.status_code, response.data) == (206, b"")
    assert response.headers["Content-Range"] == "bytes 2-4/10"
    assert backend.responses[0].is_closed


@pytest.mark.parametrize("code, start", [("daily_limit", "Not added"), ("retry_daily_limit", "Not retried")])
def test_the_limit_message_needs_no_number_without_the_list(code, start):
    html = client(Backend(down=True)).get(f"/?msg={code}").get_data(as_text=True)
    assert f"{start}: the daily limit is reached." in html


def test_the_page_cannot_be_framed():
    response = client(Backend()).get("/")
    assert response.headers["Content-Security-Policy"] == "frame-ancestors 'none'"


def test_a_text_missing_from_a_language_is_shown_in_english(tmp_path):
    (tmp_path / "en.json").write_text(json.dumps({"add": "Add link", "keep": "Keep"}), encoding="utf-8")
    (tmp_path / "xx.json").write_text(json.dumps({"keep": "K"}), encoding="utf-8")
    assert frontend.load_texts("xx", tmp_path) == {"add": "Add link", "keep": "K"}


def test_the_english_file_has_every_text_the_page_uses():
    texts = frontend.load_texts("en")
    folder = Path(frontend.__file__).parent
    template = "".join(path.read_text(encoding="utf-8") for path in sorted((folder / "templates").glob("*.html")))
    used = set(re.findall(r"\bt\.(\w+)", template)) - {"format"}
    used |= set(re.findall(r"""\bt\[['"]([\w.]+)['"]\]""", template))
    used |= {f"msg.{code}" for code in frontend.MESSAGES}
    used |= {f"msg.{code}_no_limit" for code in frontend.MESSAGES if "{limit}" in texts.get(f"msg.{code}", "")}
    used |= {f"month.{n}" for n in range(1, 13)}
    used |= {f"row.{k}" for k in ("processed", "duration", "in_progress", "failed", "stopped", "rejected")}
    used |= {f"stage.{s}" for s in ("register", "extraction", "rewrite", "audio", "mp3", "feed")}
    used.add("date")
    used |= {f"size.{k}" for k in ("article", "rewrite", "mp3")}
    assert used <= set(texts), used - set(texts)


def test_no_log_line_holds_an_address_or_a_title(caplog):
    caplog.set_level(logging.DEBUG, logger="linkcast.ui")
    app = client(Backend([link(title="secret title")]))
    app.get("/")
    app.get("/?url=https%3A%2F%2Fsecret.example%2Fa")
    app.post("/links", data={"url": "https://secret.example"}, headers=SAME_ORIGIN)
    client(Backend(down=True)).get("/")
    assert "request method=POST route=/links status=303" in caplog.text
    assert "secret" not in caplog.text


def test_the_tab_icon_is_the_cover():
    root = Path(__file__).resolve().parents[2]
    icon = root / "src/linkcast/ui/frontend/static/icon.svg"
    assert icon.read_bytes() == (root / "assets/cover-art/linkcast-cover.svg").read_bytes()


# ------------------------------------------------------- who is signed in (#262)


def test_the_identity_of_iap_is_forwarded_and_nothing_the_browser_names():
    backend = Backend()
    headers = {"x-goog-iap-jwt-assertion": "signed", "X-LinkCast-Identity": "forged", "X-LinkCast-Backend": "forged"}
    client(backend).get("/", headers=headers)
    client(backend).get("/connections", headers=headers)
    for request in backend.requests:
        assert request.headers["X-LinkCast-Identity"] == "signed"
        assert "X-LinkCast-Backend" not in request.headers
    backend = Backend()
    client(backend).get("/", headers={"X-LinkCast-Identity": "forged"})
    assert "X-LinkCast-Identity" not in backend.requests[0].headers


@pytest.mark.parametrize("path", ["/", "/connections"])
def test_a_sign_in_that_could_not_be_checked_shows_no_data(path):
    response = client(Backend([link()], refuses=(401, "unauthorized"))).get(path)
    html = response.get_data(as_text=True)
    assert response.status_code == 401
    assert "Your sign-in could not be checked" in html
    assert "A title" not in html and 'name="url"' not in html and "******" not in html
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Content-Security-Policy"] == "frame-ancestors 'none'"


@pytest.mark.parametrize("path", ["/", "/connections"])
def test_a_revoked_user_sees_that_the_access_is_closed(path):
    response = client(Backend([link()], refuses=(403, "revoked"))).get(path)
    html = response.get_data(as_text=True)
    assert response.status_code == 403 and "Your access to LinkCast is closed" in html
    assert "A title" not in html and 'name="url"' not in html and "******" not in html


def test_the_list_of_a_new_user_redirects_to_connections_and_creates_nothing():
    backend = Backend(refuses=(403, "no_user"))
    response = client(backend).get("/?url=https%3A%2F%2Fexample.com")
    assert (response.status_code, response.headers["Location"]) == (302, "/connections")
    assert [request.method for request in backend.requests] == ["GET"]


def test_the_list_links_to_connections():
    assert 'href="/connections">Connections</a>' in menu(page(link()))


# ------------------------------------------------------------- "Connections"


def connections(**options):
    backend = Backend(**options)
    response = client(backend).get("/connections")
    return backend, response.get_data(as_text=True), response


def test_the_page_always_arrives_masked_and_a_get_creates_nothing():
    for user in ("none", "exists"):
        backend, html, response = connections(user=user, answer=(201, None))
        assert [(r.method, r.url.path) for r in backend.requests] == [("GET", "/user")]
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Content-Security-Policy"] == "frame-ancestors 'none'"
        assert MASKED_FEED in html and ">******<" in html
        assert "new-feed-token" not in html and "new-sending" not in html and "regenerated-token" not in html


def test_the_first_sign_in_shows_the_welcome_and_later_the_way_back():
    _, first, _ = connections(user="none")
    assert "Welcome. Your feed is ready." in first and "Go to the list" in first
    assert "Back to the list" not in first and 'data-start="/connections/start"' in first
    _, later, _ = connections(user="exists")
    assert "Welcome" not in later and "Back to the list" in later and "data-start" not in later


def test_the_addresses_for_the_extension_and_the_connector_are_in_clear():
    _, html, _ = connections()
    assert f">{ENTRY}<" in html and f">{ENTRY}/mcp<" in html
    assert "One token for both the Chrome extension and the Claude connector" in html


def test_each_value_has_its_own_confirmation():
    _, html, _ = connections()
    assert "Regenerate the feed address?" in html and "subscribe again with the new address" in html
    assert "Regenerate the sending token?" in html and "remove the Claude connector and add it again" in html


def test_the_guides_are_closed_and_give_the_steps():
    _, html, _ = connections(user="none")
    assert html.count("<details>") == 2 and "<details open" not in html
    for label in ("Developer mode", "Load unpacked", "Extension options", "Add custom connector",
                  "Sign-in method", "API key", "Send as", "Authorization: Bearer", "Always allow",
                  "send_links", "Team or Enterprise"):
        assert label in html, label
    assert 'href="https://claude.ai/customize/connectors" target="_blank" rel="noopener noreferrer"' in html
    assert 'href="/extension.zip"' in html


def test_without_the_backend_connections_shows_no_value_and_says_to_reload():
    html = client(Backend(down=True)).get("/connections").get_data(as_text=True)
    assert "Reload the page" in html and "******" not in html and "data-start" not in html


def post(backend, path, headers=SAME_ORIGIN):
    return client(backend).post(path, headers=headers)


def test_the_start_answers_the_two_values_once_and_never_cached():
    backend = Backend(answer=(201, None))
    response = post(backend, "/connections/start")
    assert response.get_json() == {"feed": f"{FEED}/feed/new-feed-token/feed.xml", "sending": "new-sending-token"}
    assert (response.status_code, response.headers["Cache-Control"]) == (201, "no-store")
    assert [(r.method, r.url.path) for r in backend.requests] == [("POST", "/user")]


@pytest.mark.parametrize(
    "kind, value", [("feed", f"{FEED}/feed/regenerated-token/feed.xml"), ("sending", "regenerated-token")]
)
def test_a_regeneration_answers_the_new_value_never_cached(kind, value):
    backend = Backend(answer=(200, None))
    response = post(backend, f"/connections/{kind}")
    assert (response.status_code, response.get_json()) == (200, {"value": value})
    assert response.headers["Cache-Control"] == "no-store"
    assert [(r.method, r.url.path) for r in backend.requests] == [("POST", f"/user/tokens/{kind}")]


@pytest.mark.parametrize(
    "answer, status", [((409, "exists"), 409), ((409, "changed"), 409), ((401, "unauthorized"), 401),
                       ((403, "revoked"), 403), ((503, "unavailable"), 503), ((500, "secret detail"), 503)]
)
@pytest.mark.parametrize("path", ["/connections/start", "/connections/feed"])
def test_an_error_of_the_backend_keeps_its_status_and_gives_no_value(path, answer, status):
    response = post(Backend(answer=answer), path)
    assert response.status_code == status and set(response.get_json()) == {"error"}
    assert "secret" not in response.get_data(as_text=True)


def test_a_backend_that_does_not_answer_a_post_is_503():
    assert post(Backend(down=True), "/connections/sending").status_code == 503


@pytest.mark.parametrize("path", ["/connections/start", "/connections/feed", "/connections/sending"])
@pytest.mark.parametrize("headers", [{}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}])
def test_a_post_that_is_not_from_the_page_is_refused(path, headers):
    backend = Backend(answer=(201, None))
    assert post(backend, path, headers).status_code == 403
    assert backend.requests == []


def test_no_other_kind_and_no_get_reaches_a_value():
    backend = Backend(answer=(200, None))
    assert post(backend, "/connections/service").status_code == 404
    for path in ("/connections/start", "/connections/feed", "/connections/sending"):
        assert client(backend).get(path).status_code == 405
    assert backend.requests == []


def test_the_zip_holds_exactly_the_files_of_the_extension():
    response = client(Backend()).get("/extension.zip")
    assert response.status_code == 200 and response.mimetype == "application/zip"
    assert "attachment" in response.headers["Content-Disposition"]
    folder = ROOT / "chrome-extension"
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        expected = {f"chrome-extension/{p.relative_to(folder).as_posix()}": p for p in folder.rglob("*") if p.is_file()}
        assert sorted(archive.namelist()) == sorted(expected)
        assert all(archive.read(name) == path.read_bytes() for name, path in expected.items())


def test_the_image_holds_the_extension():
    text = (ROOT / "src/linkcast/ui/Dockerfile").read_text(encoding="utf-8")
    assert "COPY chrome-extension ./chrome-extension" in text
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    assert "chrome-extension" not in ignored


def test_the_extension_uses_the_names_of_connections():
    texts = frontend.load_texts("en")
    options = (ROOT / "chrome-extension" / "options.html").read_text(encoding="utf-8")
    assert f'>{texts["connections.extension.label"]}</label>' in options
    assert f'>{texts["connections.sending.label"]}</label>' in options


def test_it_refuses_to_start_without_the_addresses():
    environ = {"API_URL": "u", "ENVIRONMENT": "dev", "FEED_URL": "https://f/", "ENTRY_URL": "https://e/"}
    config = frontend.Config.from_env(environ)
    assert (config.feed_url, config.entry_url) == ("https://f", "https://e")
    for name in ("API_URL", "FEED_URL", "ENTRY_URL"):
        with pytest.raises(RuntimeError, match=name):
            frontend.Config.from_env({k: v for k, v in environ.items() if k != name})


def test_no_log_line_of_connections_holds_a_token_or_an_address(caplog):
    caplog.set_level(logging.DEBUG, logger="linkcast.ui")
    headers = {**SAME_ORIGIN, "x-goog-iap-jwt-assertion": "secret-assertion"}
    client(Backend(answer=(201, None))).post("/connections/start", headers=headers)
    client(Backend(answer=(200, None))).post("/connections/feed", headers=headers)
    client(Backend(down=True)).post("/connections/sending", headers=headers)
    client(Backend()).get("/connections", headers=headers)
    client(Backend()).get("/extension.zip", headers=headers)
    assert "route=/connections/start status=201" in caplog.text
    for word in ("new-feed-token", "new-sending-token", "regenerated-token", "secret"):
        assert word not in caplog.text


# ----------------------------------------------------------- customize (#305)


def customize(backend=None) -> str:
    return client(backend or Backend()).get("/customize").get_data(as_text=True)


def test_the_list_links_to_customize():
    assert 'href="/customize">Customize</a>' in menu(page(link()))


def test_customize_shows_eleven_boxes_in_the_order_heard_with_name_state_and_maximum():
    html = customize()
    assert html.count("<textarea") == 11
    positions = [html.index(f'data-name="{name}"') for name in sections.FIELDS]
    assert positions == sorted(positions)
    texts = frontend.load_texts("en")
    for name in sections.FIELDS:
        assert texts[f"customize.name.{name}"] in html and texts[f"customize.about.{name}"] in html
        assert f">\ntext of {name}</textarea>" in html
        assert f"Up to {sections.MAXIMA[name]} words" in html
    assert html.count(">Customized</span>") == 1 and html.count(">Default</span>") == 10
    assert html.count('class="restore">') == 1 and html.count('class="restore" hidden>') == 10
    assert texts["customize.applies"] in html


def test_customize_says_which_texts_apply_to_a_short_article():
    assert (
        "The title and the opening apply to every article. The parts of the body do not apply to a short article, "
        "up to about 750 words: its episode follows the article from beginning to end."
    ) in customize()


def test_customize_says_nothing_technical():
    texts = frontend.load_texts("en")
    words = " ".join(v for k, v in texts.items() if k.startswith("customize.")).lower()
    for term in ("prompt", "model", "field", "markdown", "token", "gemini"):
        assert not re.search(rf"\b{term}\b", words)


def test_a_text_of_the_user_is_plain_text_on_the_page():
    backend = Backend()
    backend.sections[1]["text"] = "</textarea><script>alert(1)</script>"
    html = customize(backend)
    assert "<script>alert" not in html and "&lt;/textarea&gt;&lt;script&gt;" in html


def test_customize_of_an_account_with_no_user_goes_to_connections():
    response = client(Backend(refuses=(403, "no_user"))).get("/customize")
    assert (response.status_code, response.headers["Location"]) == (302, "/connections")


@pytest.mark.parametrize("status, code, text", [(403, "revoked", "closed"), (401, "unauthorized", "sign_in_failed")])
def test_customize_refuses_as_the_list_does(status, code, text):
    response = client(Backend(refuses=(status, code))).get("/customize")
    assert response.status_code == status
    assert frontend.load_texts("en")[text] in response.get_data(as_text=True)


def test_without_the_backend_customize_shows_no_box_and_says_to_reload():
    html = customize(Backend(down=True))
    assert "This page is not available" in html and "<textarea" not in html


@pytest.mark.parametrize("path", ["/customize/approach", "/customize/approach/restore"])
@pytest.mark.parametrize("headers", [{}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}])
def test_a_change_that_is_not_from_the_page_is_refused(path, headers):
    backend = Backend()
    assert client(backend).post(path, json={"text": "x"}, headers=headers).status_code == 403
    assert backend.requests == []


def test_save_and_restore_go_to_the_backend_and_answer_the_text():
    backend = Backend(answer=(200, None))
    app = client(backend)
    saved = app.post("/customize/approach", json={"text": "mine"}, headers=SAME_ORIGIN)
    assert (saved.status_code, saved.get_json()) == (200, {"text": "mine", "customized": True})
    assert saved.headers["Cache-Control"] == "no-store"
    restored = app.post("/customize/approach/restore", headers=SAME_ORIGIN)
    assert restored.get_json() == {"text": "default text", "customized": False}
    assert [r.url.path for r in backend.requests] == ["/sections/approach", "/sections/approach/restore"]


@pytest.mark.parametrize(
    "answer, expected",
    [
        ((400, "empty"), (400, "empty")),
        ((400, "too_long"), (400, "too_long")),
        ((400, "invalid"), (400, "failed")),
        ((503, "unavailable"), (503, "failed")),
        ((403, "revoked"), (403, "failed")),
    ],
)
def test_a_refused_or_failed_save_says_why(answer, expected):
    response = client(Backend(answer=answer)).post("/customize/who", json={"text": "x"}, headers=SAME_ORIGIN)
    assert (response.status_code, response.get_json()["error"]) == expected


@pytest.mark.parametrize("path", ["/customize/nope", "/customize/a%3Fb/restore"])
def test_an_unknown_part_is_not_sent_to_the_backend(path):
    backend = Backend()
    assert client(backend).post(path, json={"text": "x"}, headers=SAME_ORIGIN).status_code == 404
    assert backend.requests == []


# ------------------------------------------------------- the account menu (#354)

ACCOUNT = "name@example.com"
SWITCH = 'href="/?gcp-iap-mode=CLEAR_LOGIN_COOKIE">Switch account</a>'
PAGES = ["/", "/connections", "/customize"]


def menu(html: str) -> str:
    """The popover of the account, the one of the page."""
    assert html.count("popover>") == 1
    return html.split("popover>")[1].split("</div>")[0]


def button(html: str) -> str:
    found = re.findall(r'<button type="button" class="account-button".*?</button>', html, re.DOTALL)
    assert len(found) == 1
    assert 'popovertarget="account-menu"' in found[0] and 'aria-label="Account menu"' in found[0]
    return found[0]


def shown(path: str, **options) -> str:
    return client(Backend(**options)).get(path).get_data(as_text=True)


@pytest.mark.parametrize("path", PAGES)
def test_every_page_has_the_menu_with_the_address_and_the_three_links(path):
    html = shown(path, account=ACCOUNT)
    assert ">N</span>" in button(html)
    inside = menu(html)
    assert "Signed in as" in inside and ACCOUNT in inside and html.count(ACCOUNT) == 1
    assert re.findall(r'href="([^"]*)"', inside) == [
        "/customize", "/connections", "/?gcp-iap-mode=CLEAR_LOGIN_COOKIE",
    ]
    assert SWITCH in inside and 'role="menu' not in html


@pytest.mark.parametrize("path", PAGES)
def test_the_links_are_in_the_menu_only(path):
    html = shown(path, account=ACCOUNT)
    assert html.count('href="/customize"') == 1 and html.count('href="/connections"') == 1
    assert ('class="connections-link"' in html) == (path != "/")


@pytest.mark.parametrize(
    "path, options",
    [
        ("/", {"refuses": (403, "revoked")}),
        ("/", {"refuses": (401, "unauthorized")}),
        ("/connections", {"refuses": (403, "revoked")}),
        ("/customize", {"refuses": (403, "revoked")}),
        ("/connections", {"user": "none"}),
    ],
)
def test_a_notice_and_the_first_sign_in_offer_only_to_switch_account(path, options):
    html = shown(path, account=ACCOUNT, **options)
    inside = menu(html)
    assert ACCOUNT in inside and SWITCH in inside
    assert re.findall(r'href="([^"]*)"', inside) == ["/?gcp-iap-mode=CLEAR_LOGIN_COOKIE"]
    assert 'href="/customize"' not in html and 'href="/connections"' not in html


@pytest.mark.parametrize("path", PAGES)
def test_without_an_address_the_button_shows_a_person(path):
    html = shown(path)
    assert "<svg" in button(html) and "<span" not in button(html)
    inside = menu(html)
    assert "Signed in as" not in inside and SWITCH in inside and 'href="/customize"' in inside


@pytest.mark.parametrize("path", PAGES)
def test_without_the_backend_the_menu_is_whole_and_without_address(path):
    html = shown(path, down=True, account=ACCOUNT)
    inside = menu(html)
    assert ACCOUNT not in html and "Signed in as" not in inside
    assert 'href="/customize"' in inside and 'href="/connections"' in inside and SWITCH in inside


def test_the_address_is_plain_text():
    html = shown("/", account='"><script>x</script>@example.com')
    assert "<script>x" not in html and '"><script' not in html
    assert "&lt;script&gt;x&lt;/script&gt;@example.com" in menu(html)


def test_a_non_ascii_address_is_shown_as_it_is():
    html = shown("/", account="\u00e8va+a%41@example.com")
    assert "\u00e8va+a%41@example.com" in menu(html) and ">\u00c8</span>" in button(html)


@pytest.mark.parametrize("path", PAGES + [f"/links/{ID}/audio"])
def test_the_header_with_the_address_does_not_reach_the_browser(path):
    response = client(Backend(account=ACCOUNT)).get(path)
    assert "X-LinkCast-Address" not in response.headers


def test_no_log_line_holds_the_address_of_the_account(caplog):
    caplog.set_level(logging.DEBUG, logger="linkcast.ui")
    for path in PAGES:
        shown(path, account=ACCOUNT)
    shown("/", account=ACCOUNT, refuses=(403, "revoked"))
    assert "request method=GET route=/ status=200" in caplog.text
    assert ACCOUNT not in caplog.text and "name%40" not in caplog.text
