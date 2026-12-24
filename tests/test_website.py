"""Checks on the website of linkcast.it (``website/``, #291)."""

import importlib.util
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"


def load_builder():
    spec = importlib.util.spec_from_file_location("website_build", WEBSITE / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = load_builder()


# ---------------------------------------------------------------- the build


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "source"
    (folder / "languages").mkdir(parents=True)
    (folder / "static" / "audio").mkdir(parents=True)
    (folder / "static" / "audio" / "welcome.mp3").write_bytes(b"mp3")
    (folder / "static" / "site.css").write_text("a{}")
    (folder / "template.html").write_text(
        '<html lang="{{page.language}}"><link href="{{page.address}}"><p title="{{a.b}}">{{a.b}}</p>'
    )
    (folder / "languages" / "en.json").write_text('{"a": {"b": "Hello"}}')
    return folder


def test_a_text_is_escaped():
    page = builder.render('<p title="{{a.b}}">{{a.b}}</p>', {"a": {"b": '<b>"R&D"</b>'}})
    escaped = "&lt;b&gt;&quot;R&amp;D&quot;&lt;/b&gt;"
    assert page == f'<p title="{escaped}">{escaped}</p>'


def test_a_missing_text_stops_the_build():
    with pytest.raises(builder.BuildError, match="missing.*a.c"):
        builder.render("{{a.b}}{{a.c}}", {"a": {"b": "x"}})


def test_an_unused_text_stops_the_build():
    with pytest.raises(builder.BuildError, match="does not use.*a.c"):
        builder.render("{{a.b}}", {"a": {"b": "x", "c": "y"}})


@pytest.mark.parametrize("value", ["", "  ", None, 3, ["x"]])
def test_a_value_that_is_not_a_text_stops_the_build(value):
    with pytest.raises(builder.BuildError, match="a.b is not a text"):
        builder.render("{{a.b}}", {"a": {"b": value}})


def test_a_second_language_has_its_own_path(source, tmp_path):
    (source / "languages" / "fr.json").write_text('{"a": {"b": "Bonjour"}}')
    output = tmp_path / "dist"
    builder.build(source, output)
    english, french = (output / "index.html").read_text(), (output / "fr" / "index.html").read_text()
    assert "Hello" in english and 'lang="en"' in english and 'href="https://linkcast.it/"' in english
    assert "Bonjour" in french and 'lang="fr"' in french and 'href="https://linkcast.it/fr/"' in french
    assert (output / "audio" / "welcome.mp3").is_file()


def test_without_the_episode_the_build_stops_and_keeps_the_old_site(source, tmp_path):
    output = tmp_path / "dist"
    builder.build(source, output)
    (source / "static" / "audio" / "welcome.mp3").unlink()
    with pytest.raises(builder.BuildError, match="static/audio/welcome.mp3"):
        builder.build(source, output)
    assert (output / "index.html").is_file()


def test_an_error_names_the_language_file(source, tmp_path):
    (source / "languages" / "fr.json").write_text("{}")
    with pytest.raises(builder.BuildError, match="fr.json.*a.b"):
        builder.build(source, tmp_path / "dist")


def test_two_builds_are_equal_and_leave_no_old_file(source, tmp_path):
    output = tmp_path / "dist"
    builder.build(source, output)
    first = {path.name: path.read_bytes() for path in output.rglob("*") if path.is_file()}
    (output / "old.html").write_text("old")
    builder.build(source, output)
    assert {path.name: path.read_bytes() for path in output.rglob("*") if path.is_file()} == first


# ---------------------------------------------------------------- the page

CARD = {"ink": "#14171C", "orange": "#FF6B35", "ivory": "#F3EFE6"}


class Page(HTMLParser):
    """The tags, the visible texts and the headings of a page."""

    def __init__(self, text: str):
        super().__init__()
        self.tags, self.texts, self.headings, self.links = [], [], [], {}
        self.open, self.heading, self.link = [], None, None
        self.feed(text)

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        self.tags.append((tag, attributes))
        if tag in ("h1", "h2"):
            self.headings.append("")
            self.heading = True
        if tag == "a":
            self.link = attributes.get("href")

    def handle_endtag(self, tag):
        if tag in ("h1", "h2"):
            self.heading = None
        if tag == "a":
            self.link = None

    def handle_data(self, data):
        if data.strip():
            self.texts.append(data.strip())
            if self.heading:
                self.headings[-1] = f"{self.headings[-1]} {data.strip()}".strip()
            if self.link:
                self.links[data.strip()] = self.link


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    output = tmp_path_factory.mktemp("site") / "dist"
    builder.build(WEBSITE, output)
    return output


@pytest.fixture(scope="module")
def page(site):
    return Page((site / "index.html").read_text(encoding="utf-8"))


def static(name: str) -> str:
    return (WEBSITE / "static" / name).read_text(encoding="utf-8")


def test_the_parts_are_in_order(page):
    wanted = [
        "Tune in to what's worth reading.",
        "Hear it first. Read what matters.",
        "A podcast for each thing you follow.",
    ]
    assert [heading for heading in page.headings if heading in wanted] == wanted
    texts = page.texts
    parts = [
        "Tune in to what's worth reading.",
        "Hear it first.",
        "You choose twice.",
        "Something catches your eye",
        "You hear what it's about",
        "Now you can tell",
        "A few seconds",
        "A few minutes",
        "All the time it deserves",
        "A podcast for each thing you follow.",
        "Pick a preset",
        "Fine-tune it",
        "Build your own",
    ]
    assert [text for text in texts if text in parts] == parts


def test_every_text_is_in_the_language_file():
    template = Page((WEBSITE / "template.html").read_text(encoding="utf-8"))
    assert not [text for text in template.texts if not re.fullmatch(r"(\{\{[\w.]+\}\}\s*)+", text)]
    for tag, attributes in template.tags:
        for name in ("aria-label", "alt", "title"):
            if name in attributes:
                assert attributes[name].startswith("{{"), (tag, name)


def test_only_one_podcast_is_ready(page):
    assert page.texts.count("Ready today") == 1
    assert page.texts.count("Coming") == 3


def test_the_page_makes_no_external_request(page, site):
    for tag, attributes in page.tags:
        assert "style" not in attributes, tag
        for name in ("src", "srcset", "poster", "action", "data"):
            assert attributes.get(name, "/").startswith("/"), (tag, name)
        if tag == "link" and attributes["rel"] != "canonical":
            assert re.match(r"/(?!/)", attributes["href"])
    css = static("site.css")
    assert "@import" not in css
    assert re.findall(r"url\(([^)]*)\)", css) == ['"/fonts/archivo-latin.woff2"']
    assert not re.search(r"https?:|fetch|XMLHttpRequest|sendBeacon|import\(", static("site.js"))


def test_every_local_address_exists(page, site):
    ids = {attributes["id"] for _, attributes in page.tags if "id" in attributes}
    for tag, attributes in page.tags:
        for name in ("src", "href"):
            address = attributes.get(name, "")
            if address.startswith("#"):
                assert address[1:] in ids, address
            elif address.startswith("/") and address != "/":
                assert (site / address[1:]).is_file(), address


def test_there_is_no_form_cookie_or_storage(page):
    assert not {"form", "input", "iframe"} & {tag for tag, _ in page.tags}
    assert not re.search(r"cookie|localStorage|sessionStorage", static("site.js"))


def test_the_page_asks_for_no_choice(page):
    assert not [a for tag, a in page.tags if tag == "button" and "data-choice" in a]


def test_the_choice_is_told_in_three_ordered_steps(site):
    html = (site / "index.html").read_text(encoding="utf-8")
    (steps,) = re.findall(r'<ol class="steps">(.*?)</ol>', html, re.DOTALL)
    assert steps.count("<li>") == 3


def test_every_example_links_to_its_source(page):
    articles = (ROOT / "scouting" / "articles.md").read_text(encoding="utf-8")
    links = {title: address for title, address in page.links.items() if address.startswith("http")}
    assert len(links) == 3
    for title, address in links.items():
        assert f"| {title} | {address} |" in articles


def test_the_episode_loads_only_on_play(page):
    players = [attributes for tag, attributes in page.tags if tag == "audio"]
    assert len(players) == 1
    assert players[0]["preload"] == "none" and players[0]["src"] == "/audio/welcome.mp3"
    assert "controls" in players[0] and "autoplay" not in players[0]


def test_the_motion_is_only_for_who_accepts_it():
    css = static("site.css")
    still, motion = css.split("@media (prefers-reduced-motion: no-preference) {")
    assert not re.search(r"\banimation|@keyframes|\btransition|view-timeline", still)
    needle, scroll = motion.split("@supports ((animation-timeline: view()) and (animation-range: entry)) {")
    assert "animation-timeline" not in needle and "view-timeline" not in needle
    assert "animation-timeline" in scroll


# ---------------------------------------------------------------- contrast


def luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(one: str, two: str) -> float:
    light, dark = sorted((luminance(one), luminance(two)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize(
    "text, background",
    [
        ("ivory", "ink"),
        ("ink", "ivory"),
        ("ink", "orange"),
        ("orange", "ink"),
        ("orange", "panel"),
        ("ivory", "panel"),
        ("soft", "ink"),
        ("soft", "panel"),
        ("quiet", "panel"),
    ],
)
def test_the_contrast_is_sufficient(text, background):
    colors = dict(re.findall(r"--(\w+): (#[0-9A-F]{6});", static("site.css")))
    assert {name: colors[name] for name in CARD} == CARD
    assert contrast(colors[text], colors[background]) >= 4.5


def test_no_colour_is_outside_the_list():
    css = re.sub(r"/\*.*?\*/", "", static("site.css"), flags=re.DOTALL)
    root = css[css.index(":root {") : css.index("}", css.index(":root {"))]
    assert not re.findall(r"#[0-9A-Fa-f]{3,8}\b", css.replace(root, ""))


# ---------------------------------------------------------------- hosting


def hosting() -> dict:
    return json.loads((WEBSITE / "firebase.json").read_text(encoding="utf-8"))["hosting"]


def test_a_deploy_builds_the_site_and_publishes_only_it():
    assert hosting()["public"] == "dist"
    assert hosting()["predeploy"] == "python3 build.py"


def test_the_browser_is_told_to_load_only_from_the_site():
    (rule,) = hosting()["headers"]
    assert rule["source"] == "**"
    policy = {header["key"]: header["value"] for header in rule["headers"]}["Content-Security-Policy"]
    rules = dict(part.strip().split(" ", 1) for part in policy.split(";"))
    assert rules["default-src"] == "'none'"
    assert set(rules.values()) == {"'none'", "'self'"}


def test_terraform_describes_the_same_site():
    code = (ROOT / "infra" / "terraform" / "prod" / "website.tf").read_text(encoding="utf-8")
    assert re.findall(r'site_id\s*=\s*"([^"]+)"', code) == [hosting()["site"]]
    assert builder.ADDRESS == "https://linkcast.it"


def test_no_heading_level_is_skipped(page):
    levels = [int(tag[1]) for tag, _ in page.tags if re.fullmatch(r"h[1-6]", tag)]
    assert levels[0] == 1 and levels.count(1) == 1
    assert all(after <= before + 1 for before, after in zip(levels, levels[1:]))
