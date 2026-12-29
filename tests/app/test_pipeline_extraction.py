"""The extraction step: robots.txt, download, paywall, Trafilatura, limits."""

import json
import time
from pathlib import Path

import pytest
import trafilatura.utils

from linkcast.pipeline import clean, extraction
from linkcast.pipeline.step import StepContext, StepError
from pipeline_fakes import LINK_ID, FakeBucket, FakeHttp

URL = "https://example.com/story"
ROBOTS = "https://example.com/robots.txt"
FIXTURES = Path(__file__).parent / "fixtures"
HTML = "text/html; charset=utf-8"


def extract(http, url):
    """(title, text, site) from the function the step uses."""
    title, site, text, _, _, _ = extraction.extract_with_report(http, url)
    return title, text, site


def page(name):
    return (200, (FIXTURES / name).read_bytes(), HTML)


def test_static_article_gives_title_and_text():
    http = FakeHttp({URL: page("article.html")})
    title, text, _ = extract(http, URL)
    assert title == "The Warehouse That Taught a Village"
    assert "Harrowgate" in text
    assert len(text.split()) >= extraction.MIN_WORDS
    assert "Copyright of the example site" not in text


def test_rich_article_is_cleaned_and_keeps_its_prose():
    http = FakeHttp({URL: page("article_rich.html")})
    title, text, site = extract(http, URL)
    assert (title, site) == ("Ten Squared Ideas", "Example Journal")
    lines = text.split("\n")
    assert lines[0] == "Ten Squared Ideas"
    for n in "1234":  # ordinary prose is neither lost nor added
        assert any(f"number {n} met on a rainy evening" in line for line in lines)
    assert "10\u00b2 percent in a decade." in text and "102" not in text
    assert "Call run_plan() to start." in text
    assert "(see Figure 1)" in text  # a reference to a figure is left as the author wrote it
    assert "First item of the list that is long enough" in lines
    assert "A quote from an invented mayor about bridges and bakeries." in lines
    for gone in ("https://", "@mail", "Share", "plan = load", "Growth", "bar chart",
                 "Photo:", "Invented growth by year", "Copyright"):
        assert gone not in text
    assert text.count("\n") == len(lines) - 1 and "" not in lines


def test_figures_are_recovered_from_the_html_with_their_anchor():
    tree = trafilatura.utils.load_html((FIXTURES / "article_rich.html").read_bytes())
    figures = extraction._figures(tree)
    assert [(b.kind, b.text) for _, b in figures] == [
        ("caption", "A bar chart of invented growth"),
        ("caption", "Invented growth by year. Photo: Jane Doe"),
        ("table", "Year | Growth\n2020 | 5\n2021 | 9"),
    ]
    assert figures[0][0]  # the paragraph or heading before the figure


TABLE_HTML = (
    "<p>Prices rose in every region last year.</p>"
    "<table><tr><th>Region</th><th>Rise</th></tr><tr><td>North</td><td>4%</td></tr></table>"
    "<p>The table is followed by a paragraph.</p>"
)


def test_data_tables_are_read_from_the_html_after_their_paragraph():
    tree = trafilatura.utils.load_html(f"<html><body><article>{TABLE_HTML}</article></body></html>".encode())
    ((anchor, block),) = extraction._figures(tree)
    assert anchor == "Prices rose in every region last year."
    assert block.kind == "table" and block.text == "Region | Rise\nNorth | 4%"


@pytest.mark.parametrize(
    "table",
    [
        "<table><tr><td>one</td><td>two</td></tr></table>",  # one row
        "<table><tr><td>a</td></tr><tr><td>b</td></tr></table>",  # one column
        "<table><tr><td><table><tr><td>a</td></tr></table></td><td>x</td></tr>"
        "<tr><td>y</td><td>z</td></tr></table>",  # holds another table (the inner one has one cell)
    ],
)
def test_layout_like_tables_are_not_data_tables(table):
    tree = trafilatura.utils.load_html(f"<html><body><article><p>Intro.</p>{table}</article></body></html>".encode())
    assert [b for _, b in extraction._figures(tree) if b.kind == "table"] == []


def test_tables_do_not_change_the_plain_text_and_are_stored_in_the_blocks():
    table = TABLE_HTML[TABLE_HTML.index("<table>") : TABLE_HTML.index("</table>") + 8]
    plain = extraction.extract_with_report(article_with(TABLE_HTML.replace(table, "")), URL)
    withtable = extraction.extract_with_report(article_with(TABLE_HTML), URL)
    assert not any(b.kind == "table" for b in plain[4])
    assert [b.text for b in withtable[4] if b.kind == "table"] == ["Region | Rise\nNorth | 4%"]
    assert withtable[2] == plain[2] and "North" not in withtable[2]


def test_blocks_file_is_written_before_the_output_in_article_order():
    ctx = StepContext(LINK_ID, "dev", FakeBucket(), "dev/request/x.txt", URL, "")
    out = extraction.run(ctx, article_with(TABLE_HTML)).decode()
    data = json.loads(ctx.bucket.objects[f"dev/extraction/{LINK_ID}.blocks.json"])
    assert data["version"] == 1 and data["blocks"][0]["kind"] == "paragraph"
    assert [b["kind"] for b in data["blocks"]].count("table") == 1
    spoken = "\n".join(b["text"] for b in data["blocks"] if b["kind"] in ("paragraph", "heading", "list_item", "quote"))
    assert out.split("\n", 2)[2] == spoken


def article_with(body: str):
    filler = " ".join(f"The invented committee number {n} met on a rainy evening and talked about bridges." for n in range(12))
    html = f"<html><head><title>Invented</title></head><body><article><p>{filler}</p>{body}</article></body></html>"
    return FakeHttp({URL: (200, html.encode(), HTML)})


def lines_of(body: str) -> list[str]:
    return extract(article_with(body), URL)[1].split("\n")


def test_words_around_inline_elements_are_not_glued():
    body = (
        '<p>The <a href="/q">council</a> <em>really</em> agreed with <strong>Anna</strong> <a href="/r">Rossi</a>'
        " after a long and tiring evening of talks.</p>"
    )
    assert "The council really agreed with Anna Rossi after a long and tiring evening of talks." in lines_of(body)


def test_a_heading_that_is_a_link_keeps_its_words():
    assert "Abstract heading" in lines_of('<h2><a href="#abstract">Abstract heading</a></h2><p>Some words follow here.</p>')


def test_anchor_superscripts_are_removed_and_the_words_of_links_stay():
    body = (
        '<p>The mayor said it plainly<sup><a href="#fn1">1</a></sup> and the <a href="/x">council report</a> agreed, '
        "while 10<sup>2</sup> boats waited for a long time in the harbour.</p>"
    )
    line = [l for l in lines_of(body) if l.startswith("The mayor")][0]
    assert line == "The mayor said it plainly and the council report agreed, while 10\u00b2 boats waited for a long time in the harbour."


def test_text_of_a_quote_with_a_list_survives():
    lines = lines_of("<blockquote><p>Intro words:</p><ul><li>point one</li></ul><p>End words.</p></blockquote>")
    assert {"Intro words:", "point one", "End words."} <= set(lines)


def test_space_after_an_inline_element_is_kept():
    body = "<p>A <i>hallway usability test</i> is where you grab the next person in the hall and ask them to try it.</p>"
    assert "A hallway usability test is where you grab the next person in the hall and ask them to try it." in lines_of(body)


def test_figure_caption_is_not_read_aloud_once_as_a_paragraph():
    body = "<figure><img src='a.png' alt=''><figcaption>Figure 4-1: The memory of a string value</figcaption></figure>"
    assert not any("Figure 4-1" in line for line in lines_of(body))


def test_code_in_the_page_is_not_read_aloud():
    text = "\n".join(lines_of("<pre>plain pre line one\nline two</pre><pre><code>a = 1\nb = 2</code></pre>"))
    assert "plain pre" not in text and "a = 1" not in text


def test_image_text_equal_to_the_heading_is_still_read():
    lines = lines_of('<h2>Visual Studio Code</h2><p><img src="a.png" alt="Visual Studio Code"></p><p>It is an editor of text.</p>')
    assert "Visual Studio Code" in lines and "It is an editor of text." in lines
    lines = lines_of('<ul><li><img src="r.png" alt="Rome"> Rome</li><li><img alt="Oslo"> Oslo is cold</li></ul>')
    assert "Rome" in lines and "Oslo is cold" in lines


def test_double_line_break_is_a_paragraph_break():
    body = "<p>First part here.<br><br>Second part here<br><br>Third part here.</p><p>One line<br>another line follows.</p>"
    lines = lines_of(body)
    assert ["First part here.", "Second part here", "Third part here.", "One line", "another line follows."] == lines[-5:]


def test_one_line_pre_code_is_not_read_aloud():
    assert not any("npm install" in line for line in lines_of("<pre><code>npm install boats</code></pre>"))


def test_superscripts_in_a_page():
    body = (
        "<p>In the decay of uranium, <sup>238</sup>U turns into lead, said the old book, and 10<sup>2</sup> boats waited.<sup>1</sup></p>"
        '<h2><a href="#emc">E = mc<sup>2</sup></a></h2>'
        "<p>It ended.<sup>1 and the rest of the paragraph stays in the text, with many words in it.</p>"
    )
    lines = lines_of(body)
    assert "In the decay of uranium, \u00b2\u00b3\u2078U turns into lead, said the old book, and 10\u00b2 boats waited." in lines
    assert "E = mc\u00b2" in lines
    assert any("and the rest of the paragraph stays in the text, with many words in it." in line for line in lines)


def test_page_with_private_characters_is_read():
    lines = lines_of("<p>A page with \ue0030\ue004 and \ue0001\ue001 marks in the text of the paragraph.</p>")
    assert any(line.startswith("A page with") and "marks in the text" in line for line in lines)


def test_docstring_does_not_speak_of_xml():
    assert "XML" not in extraction.__doc__


def test_unreadable_tree_gives_no_figures():
    assert extraction._figures(None) == []


def test_report_lists_what_was_removed():
    http = FakeHttp({URL: page("article_rich.html")})
    removed = extraction.extract_with_report(http, URL)[3]
    assert {rule for rule, _ in removed} >= {"url", "email", "note-marker", "layout"}


def test_length_limits_apply_to_the_text_after_cleanup():
    urls = " ".join(f"https://b.example/{i}" for i in range(400))
    words = " ".join(f"word{i}" for i in range(100))
    html = f"<html><head><title>T</title></head><body><article><p>{words} {urls}</p></article></body></html>"
    http = FakeHttp({URL: (200, html.encode(), HTML)})
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert error.value.reason == "too short: 100 words"


def with_site_name(name):
    html = (FIXTURES / "article.html").read_bytes().replace(
        b"<head>", f'<head><meta property="og:site_name" content="{name}">'.encode(), 1
    )
    return (200, html, HTML)


def test_site_name_comes_from_the_page():
    http = FakeHttp({URL: with_site_name("Caf\u00e9 &amp; Blog")})
    assert extract(http, URL)[2] == "Caf\u00e9 & Blog"


def test_page_without_site_name_gives_the_host_without_www():
    http = FakeHttp({"https://www.example.com/story": page("article.html"),
                     "https://www.example.com/robots.txt": (404, b"", "text/plain")})
    assert extract(http, "https://www.example.com/story")[2] == "example.com"


def test_site_name_is_one_line_and_cut():
    http = FakeHttp({URL: with_site_name("A   B " + "x" * 400)})
    site = extract(http, URL)[2]
    assert site.startswith("A B xxx") and len(site) == extraction.MAX_SITE_CHARS


def test_windows_1252_page_keeps_its_characters():
    words = " ".join(f"word{i}" for i in range(200))
    html = (
        '<html><head><meta charset="windows-1252"><title>Caf\u00e9 notes</title></head>'
        f"<body><article><p>The caf\u00e9 owner\u2019s story {words}</p></article></body></html>"
    )
    http = FakeHttp({URL: (200, html.encode("cp1252"), "text/html; charset=windows-1252")})
    title, text, _ = extract(http, URL)
    assert "caf\u00e9 owner\u2019s story" in text
    assert "\ufffd" not in title + text


def test_robots_disallow_is_refused():
    http = FakeHttp(
        {URL: page("article.html"), ROBOTS: (200, b"User-agent: *\nDisallow: /\n", "text/plain")}
    )
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert (error.value.status, error.value.reason) == (422, "robots.txt disallows")
    assert URL not in http.requests


def test_robots_missing_is_allowed():
    http = FakeHttp({URL: page("article.html"), ROBOTS: (404, b"", "text/plain")})
    assert extraction.robots_allows(http, URL) is True


def test_robots_server_error_is_allowed():
    http = FakeHttp({URL: page("article.html"), ROBOTS: (503, b"", "text/plain")})
    assert extraction.robots_allows(http, URL) is True


def test_robots_timeout_is_allowed():
    http = FakeHttp({ROBOTS: "timeout"})
    assert extraction.robots_allows(http, URL) is True


def test_unreachable_robots_still_extracts_the_page(caplog):
    http = FakeHttp({URL: page("article.html"), ROBOTS: "timeout"})
    title, _, _ = extract(http, URL)
    assert title == "The Warehouse That Taught a Village"
    assert URL in http.requests
    assert "robots.txt of example.com unavailable" in caplog.text


def test_paywalled_page_is_refused():
    http = FakeHttp({URL: page("paywalled.html")})
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert (error.value.status, error.value.reason) == (422, "paywalled")


@pytest.mark.parametrize(
    "ld",
    [
        '{"isAccessibleForFree": "False"}',
        '[{"@type": "Other"}, {"isAccessibleForFree": false}]',
        '{"@graph": [{"isAccessibleForFree": false}]}',
    ],
)
def test_paywall_json_ld_shapes(ld):
    html = f'<script type="application/ld+json">{ld}</script>'
    assert extraction.is_paywalled(html) is True


def test_free_or_broken_json_ld_is_not_a_paywall():
    free = '<script type="application/ld+json">{"isAccessibleForFree": true}</script>'
    broken = '<script type="application/ld+json">{not json</script>'
    assert extraction.is_paywalled(free) is False
    assert extraction.is_paywalled(broken) is False


def test_short_page_is_refused():
    http = FakeHttp({URL: page("short.html")})
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert error.value.status == 422
    assert error.value.reason.startswith("too short:")


def test_long_page_is_refused():
    words = " ".join(f"word{i}" for i in range(12000))
    html = f"<html><head><title>Long</title></head><body><article><p>{words}</p></article></body></html>"
    http = FakeHttp({URL: (200, html.encode(), HTML)})
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert error.value.status == 422
    assert error.value.reason.startswith("too long:")


def test_pdf_link_has_no_article_text():
    http = FakeHttp({URL: (200, b"%PDF-1.4", "application/pdf")})
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert (error.value.status, error.value.reason) == (422, "no article text")


def test_page_over_5mb_is_refused():
    body = b"a" * (extraction.MAX_PAGE_BYTES + 1)
    http = FakeHttp({URL: (200, body, HTML)})
    with pytest.raises(StepError) as error:
        extraction.fetch(http, URL)
    assert (error.value.status, error.value.reason) == (422, "page too large")


def test_download_timeout_is_transient():
    http = FakeHttp({URL: "timeout"})
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert error.value.status == 503


@pytest.mark.parametrize("status,expected", [(500, 503), (429, 503), (404, 422), (403, 422)])
def test_download_status_mapping(status, expected):
    http = FakeHttp({URL: (status, b"", HTML)})
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert error.value.status == expected
    if expected == 422:
        assert error.value.reason == f"download failed: {status}"


def test_page_without_article_text_is_refused():
    http = FakeHttp({URL: (200, b"<html><body></body></html>", HTML)})
    with pytest.raises(StepError) as error:
        extract(http, URL)
    assert (error.value.status, error.value.reason) == (422, "no article text")


def test_service_writes_request_line_title_text(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    request = f"dev/request/{LINK_ID}.txt"
    bucket = FakeBucket({request: f"{URL} a short brief"})
    app = extraction.create_app(bucket, FakeHttp({URL: page("article.html")}))
    response = app.test_client().post(
        "/", json={"link_id": LINK_ID, "input": request, "attempt": 1}
    )
    assert response.status_code == 200
    lines = bucket.objects[f"dev/extraction/{LINK_ID}.txt"].decode().split("\n")
    assert lines[0] == f"{URL} a short brief"
    assert lines[1] == "The Warehouse That Taught a Village"
    assert "Harrowgate" in "\n".join(lines[2:])
    assert bucket.objects[f"dev/extraction/{LINK_ID}.site.txt"] == "example.com"


def test_service_writes_the_site_name_file_with_the_output(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    request = f"dev/request/{LINK_ID}.txt"
    bucket = FakeBucket({request: f"{URL} "})
    app = extraction.create_app(bucket, FakeHttp({URL: with_site_name("My Site")}))
    app.test_client().post(
        "/", json={"link_id": LINK_ID, "input": request, "attempt": 1}
    )
    assert bucket.objects[f"dev/extraction/{LINK_ID}.site.txt"] == "My Site"


def test_mocked_extraction_builds_no_http_client(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "extraction")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    assert extraction.create_app(FakeBucket()) is not None


def test_figures_of_a_page_with_main_and_article_are_read_once():
    html = (
        "<html><body><main><article><p>Intro text.</p><figure><img src='a.png' alt='An invented chart'>"
        "<figcaption>Chart caption</figcaption></figure>" + TABLE_HTML + "</article></main></body></html>"
    )
    tree = trafilatura.utils.load_html(html.encode())
    kinds = [(b.kind, b.text) for _, b in extraction._figures(tree)]
    assert kinds == [
        ("caption", "An invented chart"),
        ("caption", "Chart caption"),
        ("table", "Region | Rise\nNorth | 4%"),
    ]


def test_a_nested_page_gives_each_figure_once_and_the_same_plain_text():
    nested = f"<main><article>{TABLE_HTML}<figure><figcaption>Only once</figcaption></figure></article></main>"
    flat = f"<article>{TABLE_HTML}<figure><figcaption>Only once</figcaption></figure></article>"
    a = extraction.extract_with_report(article_with(nested), URL)
    b = extraction.extract_with_report(article_with(flat), URL)
    assert [x.text for x in a[4] if x.kind in ("caption", "table")] == ["Region | Rise\nNorth | 4%", "Only once"]
    assert a[2] == b[2]


# -------------------------------------------- the metadata of the list (#15)


def run_context(url=URL):
    return StepContext(LINK_ID, "dev", FakeBucket(), "dev/request/x.txt", url, "")


def test_the_answer_carries_the_title_and_the_source():
    ctx = run_context()
    extraction.run(ctx, FakeHttp({URL: page("article_rich.html")}))
    words = ctx.metadata.pop("extracted_words")
    assert words >= extraction.MIN_WORDS
    assert ctx.metadata.pop("article_bytes") > 0
    assert ctx.metadata == {"title": "Ten Squared Ideas", "source": "Example Journal"}


def test_the_title_is_one_line_cut_and_a_missing_one_is_left_out(monkeypatch):
    for title, expected in (("a\n b " + "x" * 600, ("a b " + "x" * 600)[:500]), ("", None)):
        monkeypatch.setattr(extraction, "extract_with_report", lambda http, url, t=title: (t, "", "text", [], [], None))
        ctx = run_context("https://www.example.org/a")
        extraction.run(ctx, None)
        assert ctx.metadata.get("title") == expected
        assert ctx.metadata["source"] == "example.org"


def test_the_answer_carries_the_bytes_of_the_title_and_the_text(monkeypatch):
    monkeypatch.setattr(extraction, "extract_with_report", lambda http, url: ("Caf\u00e9", "", "perch\u00e9\nsi", [], [], None))
    ctx = run_context()
    output = extraction.run(ctx, None)
    assert ctx.metadata["article_bytes"] == len("Caf\u00e9\nperch\u00e9\nsi".encode()) == 16
    assert output.split(b"\n", 1)[1] == "Caf\u00e9\nperch\u00e9\nsi".encode()


# --- possibly truncated pages (#6) ------------------------------------------------------


def with_json_ld(*scripts):
    """The saved article with JSON-LD scripts in its head."""
    tags = "".join(f'<script type="application/ld+json">{script}</script>' for script in scripts)
    body = (FIXTURES / "article.html").read_bytes().replace(b"</head>", tags.encode() + b"</head>")
    return FakeHttp({URL: (200, body, HTML)})


def measured(http):
    ctx = run_context()
    extraction.run(ctx, http)
    return ctx.metadata


def ld(data):
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def test_a_declared_length_close_to_the_text_is_not_marked():
    n = measured(with_json_ld())["extracted_words"]
    metadata = measured(with_json_ld(json.dumps({"@type": "Article", "wordCount": n})))
    assert (metadata["extracted_words"], metadata["declared_words"]) == (n, n)
    assert "possibly_truncated" not in metadata


def test_a_much_longer_declared_length_marks_the_link_and_logs_no_text(caplog):
    n = measured(with_json_ld())["extracted_words"]
    metadata = measured(with_json_ld(json.dumps({"@type": "Article", "wordCount": str(3 * n)})))
    assert metadata["declared_words"] == 3 * n and metadata["possibly_truncated"] == "true"
    assert f"{LINK_ID} possibly truncated: {n} of {3 * n} words" in caplog.text
    assert "Harrowgate" not in caplog.text


@pytest.mark.parametrize(
    "scripts",
    [(), ("{not json",), ('{"wordCount": "about 900"}',), ('{"wordCount": -1}',), ('{"wordCount": true}',), ('{"wordCount": "' + "9" * 5000 + '"}',), ('{"wordCount": ' + "9" * 30 + '}',)],
)
def test_an_absent_or_invalid_declared_length_is_left_out(scripts):
    metadata = measured(with_json_ld(*scripts))
    assert metadata["extracted_words"] >= extraction.MIN_WORDS
    assert "declared_words" not in metadata and "possibly_truncated" not in metadata


@pytest.mark.parametrize("declared, marked", [(100, False), (125, False), (126, True)])
def test_the_mark_starts_under_80_percent(monkeypatch, declared, marked):
    blocks = [clean.Block(clean.PARAGRAPH, "w " * 100)]
    monkeypatch.setattr(
        extraction, "extract_with_report", lambda http, url: ("T", "S", "text", [], blocks, declared)
    )
    assert ("possibly_truncated" in measured(None)) is marked


def test_word_count_wins_over_article_body_and_the_largest_node_wins():
    graph = {"@graph": [{"wordCount": 10}, {"wordCount": 900}, {"articleBody": "w " * 5000}]}
    assert extraction.declared_words(ld(graph)) == 900


def test_article_body_is_counted_without_markup():
    body = "<p>one <a href='x y'>two</a></p><p>three&nbsp;four</p>"
    assert extraction.declared_words(ld({"articleBody": body})) == 4


def test_unterminated_tags_in_article_body_are_read_in_linear_time():
    page_text = ld({"articleBody": "<a" * 100_000})
    start = time.perf_counter()
    assert extraction.declared_words(page_text) == 1
    assert time.perf_counter() - start < 1


def test_a_measure_that_fails_does_not_fail_the_extraction():
    body = "&#" + "9" * 5000 + ";"
    metadata = measured(with_json_ld(json.dumps({"articleBody": body})))
    assert metadata["extracted_words"] >= extraction.MIN_WORDS
    assert "declared_words" not in metadata


def test_deep_json_ld_does_not_break_the_measure():
    data = "[" * 900 + '{"wordCount": 7}' + "]" * 900
    assert extraction.declared_words(f'<script type="application/ld+json">{data}</script>') == 7


def test_json_ld_too_deep_to_parse_is_ignored():
    data = "[" * 100_000 + "]" * 100_000
    assert extraction.declared_words(f'<script type="application/ld+json">{data}</script>') is None


def test_code_counts_as_extracted_and_captions_and_tables_do_not():
    kinds = (clean.PARAGRAPH, clean.CODE, clean.CAPTION, clean.TABLE)
    assert extraction.extracted_words([clean.Block(kind, "one two") for kind in kinds]) == 4


# ---- text the page hides (#310) -------------------------------------------------------------

HIDDEN_SENTENCE = "ZEBRA words for the model only, in one full sentence."
AFTER_HIDDEN = "<p>A visible sentence after it stays in the article.</p>"


def blocks_text(body: str) -> str:
    return "\n".join(b.text for b in extraction.extract_with_report(article_with(body), URL)[4])


@pytest.mark.parametrize("attr", ["hidden", 'hidden="hidden"', 'style="color: red; DISPLAY : NONE"'])
def test_text_a_reader_cannot_see_is_dropped(attr):
    text = blocks_text(f"<p {attr}>{HIDDEN_SENTENCE}</p>{AFTER_HIDDEN}")
    assert "ZEBRA" not in text and "visible sentence after" in text


def test_hidden_captions_image_texts_and_tables_are_dropped():
    body = (
        '<figure hidden><img alt="ZEBRA alt"><figcaption>ZEBRA caption</figcaption></figure>'
        '<img style="display:none" alt="ZEBRA image">'
        '<img hidden alt="ZEBRA lone">'
        "<table hidden><tr><th>ZEBRA</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>"
    )
    assert "ZEBRA" not in blocks_text(body + AFTER_HIDDEN)


def test_text_after_a_hidden_element_stays():
    text = blocks_text(f"<p>Before the mark <span hidden>ZEBRA</span> and after the mark.</p>{AFTER_HIDDEN}")
    assert "ZEBRA" not in text and "and after the mark." in text


def test_the_text_between_hidden_elements_is_all_kept():
    tree = trafilatura.utils.load_html(
        "<html><body><p><span hidden>a</span>one <span hidden>b</span>two <em>x </em>"
        "<span hidden>c</span><span hidden>d</span>three</p></body></html>"
    )
    clean.drop_hidden(tree)
    assert tree.text_content() == "one two x three"


@pytest.mark.parametrize(
    "markup",
    ['<div hidden="until-found"><p>{}</p></div>', '<div hidden id="S:0"><p>{}</p></div>', '<div hidden id="app-S:1a"><p>{}</p></div>'],
)
def test_text_the_reader_gets_is_kept(markup):
    assert "ZEBRA" in blocks_text(markup.format(HIDDEN_SENTENCE) + AFTER_HIDDEN)


def test_a_react_table_segment_is_kept_and_hidden_text_inside_a_segment_is_not():
    table = '<table hidden><tbody id="S:2"><tr><th>Kept</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></tbody></table>'
    segment = f'<div hidden id="S:0"><p hidden>{HIDDEN_SENTENCE}</p>{AFTER_HIDDEN}</div>'
    text = blocks_text(table + segment)
    assert "Kept | b" in text and "ZEBRA" not in text


@pytest.mark.parametrize("attr", ["hidden", 'style="display:none"'])
def test_a_hidden_body_is_not_emptied(attr):
    tree = trafilatura.utils.load_html(f"<html {attr}><body {attr}><p>Seen later.</p></body></html>")
    clean.drop_hidden(tree)
    assert "Seen later." in tree.text_content()


def test_many_hidden_elements_are_dropped_in_linear_time():
    tree = trafilatura.utils.load_html("<html><body>" + "<span hidden>x</span>tail " * 50_000 + "</body></html>")
    start = time.perf_counter()
    clean.drop_hidden(tree)
    assert time.perf_counter() - start < 2
    assert "x" not in tree.text_content()


def wrapped_page(attr: str, sentences: int = 30):
    """An article inside a wrapper the page hides, as before a script shows it."""
    filler = " ".join(f"The invented committee number {n} met on a rainy evening and talked about bridges." for n in range(sentences))
    html = f"<html><head><title>Invented</title></head><body><div {attr}><article><p>{filler}</p></article></div></body></html>"
    return FakeHttp({URL: (200, html.encode(), HTML)})


@pytest.mark.parametrize("attr", ["hidden", 'style="display:none"'])
def test_an_article_the_page_shows_by_script_is_still_read(attr):
    text = extract(wrapped_page(attr), URL)[1]
    assert "committee number 29 met" in text


def test_a_short_hidden_article_is_still_too_short():
    with pytest.raises(StepError) as error:
        extraction.extract_with_report(wrapped_page("hidden", sentences=3), URL)
    assert error.value.status == 422
