"""The page of the web UI against a fake backend."""

import json
import logging
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from linkcast.ui.frontend import app as frontend

ID = "20261222-190512-k3f9qa"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
ACTIONS = [f"/links/{ID}/retry", f"/links/{ID}/delete", "/links"]


def link(**fields) -> dict:
    return {
        "id": ID, "url": "https://example.com/a", "title": "A title", "source": "Site",
        "status": "processed", "stopped": False, "stage": "feed", "reason": None,
        "added": "2026-12-22T18:05:12Z", "updated": "2026-12-22T07:31:00Z", "duration": 342, **fields,
    }


class Backend:
    """A fake backend: the list it holds, the answer to an action, the requests."""

    def __init__(self, links=(), answer=(202, None), pages=(1, 1), down=False, in_progress=()):
        self.links, self.answer, self.pages, self.down = list(links), answer, pages, down
        # None: the answer of a backend not yet updated, without the field.
        self.in_progress = None if in_progress is None else list(in_progress)
        self.requests, self.responses = [], []

    def __call__(self, request):
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("https://secret.example")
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
    config = frontend.Config("https://api.example", "dev")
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
    assert "The list is not available" in html and 'name="url"' in html and "<ul>" not in html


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
    template = (folder / "templates" / "index.html").read_text(encoding="utf-8")
    used = set(re.findall(r"\bt\.(\w+)", template)) - {"format"}
    used |= {f"msg.{code}" for code in frontend.MESSAGES}
    used |= {f"msg.{code}_no_limit" for code in frontend.MESSAGES if "{limit}" in texts.get(f"msg.{code}", "")}
    used |= {f"month.{n}" for n in range(1, 13)}
    used |= {f"row.{k}" for k in ("processed", "duration", "in_progress", "failed", "stopped", "rejected")}
    used |= {f"stage.{s}" for s in ("register", "extraction", "rewrite", "audio", "mp3", "feed")}
    used.add("date")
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
