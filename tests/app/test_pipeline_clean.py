"""The cleanup of the extracted article (#176): the rules, one by one, each with
the cases that must stay unchanged. All texts are invented."""

import time
import xml.etree.ElementTree as ET

import pytest
import trafilatura.utils

from linkcast.pipeline import clean
from linkcast.pipeline.clean import Block


def blocks(body: str, figures=()):
    """The blocks of a tree like the ``body`` of Trafilatura (tags p, head, list, item, quote, code, lb)."""
    return clean.blocks_from_tree(ET.fromstring(f"<main>{body}</main>"), figures)


def cleaned(*texts, kind="paragraph"):
    kept, removed = clean.clean([Block(kind, text) for text in texts])
    return [block.text for block in kept], removed


def plain(*texts):
    return clean.plain_text(clean.clean([Block("paragraph", t) for t in texts])[0])


def prepared(html: str) -> str:
    """The text of an HTML snippet after ``prepare``, with the decisions on superscripts."""
    tree = trafilatura.utils.load_html(f"<html><body><p>{html}</p></body></html>")
    clean.prepare(tree)
    return "".join(tree.itertext())


# --- blocks from the tree ---------------------------------------------------------------


def test_kinds_come_from_the_tree():
    result = blocks(
        "<head rend='h2'>A heading</head><p>A paragraph.</p>"
        "<list rend='ul'><item>One</item><item>Two <list><item>Nested</item></list></item></list>"
        "<quote>Quoted words.</quote><code>x = 1\ny = 2</code>",
        figures=[("", Block("caption", "A caption"))],
    )
    assert [(b.kind, b.text) for b in result] == [
        ("heading", "A heading"),
        ("paragraph", "A paragraph."),
        ("list_item", "One"),
        ("list_item", "Two"),
        ("list_item", "Nested"),
        ("quote", "Quoted words."),
        ("code", "x = 1\ny = 2"),
        ("caption", "A caption"),
    ]


def test_inline_code_keeps_its_words_marked_by_backticks():
    (block,) = blocks("<p>Call <code>foo()</code> now.</p>")
    assert block == Block("paragraph", "Call `foo()` now.")
    assert clean.plain_text([block]) == "Call foo() now."


def test_quote_keeps_loose_text_lists_and_headings_in_order():
    result = blocks(
        "<quote><p>Intro:</p><list rend='ul'><item>point one</item></list><p>End.</p></quote>"
        "<quote>Loose only with <p>para</p> and a tail</quote>"
    )
    assert [(b.kind, b.text) for b in result] == [
        ("quote", "Intro:"),
        ("list_item", "point one"),
        ("quote", "End."),
        ("quote", "Loose only with"),
        ("quote", "para"),
        ("quote", "and a tail"),
    ]


def test_text_after_a_nested_list_is_not_glued():
    result = blocks("<list><item>A<list><item>nested</item></list>tail of A</item></list>")
    assert [b.text for b in result] == ["A", "nested", "tail of A"]


def test_line_breaks_end_the_paragraph_as_in_trafilatura():
    result = blocks("<p>First part here.<lb/><lb/>Second part here<lb/>Third.</p>")
    assert [b.text for b in result] == ["First part here.", "Second part here", "Third."]


def test_unknown_wrapper_is_followed():
    assert [b.text for b in blocks("<div><p>Inside.</p></div>")] == ["Inside."]


def test_plain_pre_and_code_blocks_are_code():
    result = blocks(
        "<quote rend='pre'>line 1\nline 2</quote><code><code>npm install boats</code></code>"
        "<list><item>Item: <code>a = 1\nb = 2</code> after</item><item>Use <code>x</code> inline</item></list>"
    )
    assert [(b.kind, b.text) for b in result] == [
        ("code", "line 1\nline 2"),
        ("code", "npm install boats"),
        ("list_item", "Item:"),
        ("code", "a = 1\nb = 2"),
        ("list_item", "after"),
        ("list_item", "Use `x` inline"),
    ]
    assert clean.plain_text(result) == "Item:\nafter\nUse x inline"


# --- superscripts: notes and exponents --------------------------------------------------


@pytest.mark.parametrize(
    "html,expected",
    [
        ("A speed of 10<sup>2</sup> and 10<sup>-3</sup> m/s.", "A speed of 10\u00b2 and 10\u207b\u00b3 m/s."),
        ("On the 5<sup>th</sup> day.", "On the 5th day."),
        ("In the decay of uranium, <sup>238</sup>U turns into lead.", "In the decay of uranium, \u00b2\u00b3\u2078U turns into lead."),
        ("<sup>12</sup>C, <sup>13</sup>C and <sup>14</sup>C", "\u00b9\u00b2C, \u00b9\u00b3C and \u00b9\u2074C"),
        ("Add flour, <sup>1</sup>/<sub>2</sub> cup", "Add flour, \u00b9/2 cup"),
        ("It costs $9.<sup>99</sup> only.", "It costs $9.\u2079\u2079 only."),
        ('<a href="#emc">E = mc<sup>2</sup></a>', "E = mc\u00b2"),
        ("(a + b)<sup>2</sup> is a square.", "(a + b)\u00b2 is a square."),
        ("Said so. <sup>3</sup> with a space.", "Said so. \u00b3 with a space."),
    ],
)
def test_superscripts_that_are_not_notes_keep_their_text(html, expected):
    assert prepared(html) == expected


def test_an_unclosed_sup_does_not_swallow_prose():
    text = prepared("It ended.<sup>1 and the rest of the paragraph stays in the text, with many words.")
    assert "and the rest of the paragraph stays in the text, with many words." in text


@pytest.mark.parametrize(
    "html",
    [
        'It grew.<sup><a href="#fn1">1</a></sup> Later',
        'It grew<a href="/p#n2"><sup>2</sup></a> Later',
        'It grew<sup class="reference"><a href="#cite_note-1">[1]</a></sup> Later',
        "It grew.<sup>3</sup> Later",
        "It grew,<sup>*</sup> Later",
        "It grew.<sup>\u2020</sup> Later",
    ],
)
def test_superscripts_that_are_notes_are_marked_and_removed(html):
    kept, removed = clean.clean([Block("paragraph", prepared(html))])
    assert [rule for rule, _ in removed] == ["note-marker"]
    assert kept[0].text.startswith("It grew") and kept[0].text.endswith(" Later")
    assert clean.NOTE_OPEN not in kept[0].text and "1" not in kept[0].text[8:]


def test_a_page_with_private_characters_does_not_raise():
    text = prepared("A \ue003 and \ue000 here\ue001 and `x` too<sup>2</sup>")
    assert "\ue003" not in text and "\ue000" not in text
    assert cleaned(text)[0] == ["A and here and `x` too\u00b2"]


def test_many_superscripts_in_one_paragraph_take_linear_time():
    start = time.monotonic()
    prepared("x<sup>2</sup> and a.<sup>1</sup> " * 20000)
    assert time.monotonic() - start < 10


# --- what the plain text keeps ----------------------------------------------------------


def test_plain_text_leaves_out_code_and_captions_without_placeholder():
    text = clean.plain_text(
        [
            Block("heading", "Title"),
            Block("paragraph", "First."),
            Block("code", "x = 1"),
            Block("caption", "A chart of growth"),
            Block("list_item", "An item"),
            Block("quote", "A quote."),
        ]
    )
    assert text == "Title\nFirst.\nAn item\nA quote."


def test_structured_form_keeps_code_and_captions():
    kept, removed = clean.clean([Block("code", "x = 1"), Block("caption", "A chart of growth")])
    assert [b.kind for b in kept] == ["code", "caption"]
    assert removed == []


def test_code_keeps_its_own_whitespace_and_is_never_touched():
    kept, _ = clean.clean(
        [Block("code", "if x:\n    y()"), Block("code", "image: nginx:latest https://x.example [1]"), Block("code", "  ")]
    )
    assert kept == [Block("code", "if x:\n    y()"), Block("code", "image: nginx:latest https://x.example [1]")]


# --- text rules: urls, e-mails, note markers, credits -----------------------------------


def test_bare_urls_are_removed_and_punctuation_stays():
    kept, removed = cleaned(
        "Read the notes at https://b.example/a/b?x=1, then www.c.example/page. Done (https://d.example)."
    )
    assert kept == ["Read the notes at, then. Done."]
    assert [rule for rule, _ in removed] == ["url"] * 3


def test_url_followed_by_a_dash_does_not_take_the_next_word():
    assert cleaned("See https://b.example/a\u2014then go home.")[0] == ["See \u2014then go home."]


def test_email_addresses_are_removed():
    assert cleaned("Write to jane.doe+tips@mail.example today.")[0] == ["Write to today."]


def test_a_paragraph_of_only_a_url_disappears():
    assert cleaned("https://b.example/only")[0] == []


def test_text_that_looks_like_a_url_but_is_not_stays():
    text = "The file is called notes.txt and the ratio is 3.5 to 1, a@b is odd."
    assert cleaned(text)[0] == [text]


def test_bracketed_markers_are_removed():
    assert cleaned("It was true.[1] Maybe [12][13] so [citation needed] and [1, 2] more [3\u20135] too.")[0] == [
        "It was true. Maybe so and more too."
    ]


def test_brackets_that_are_not_markers_stay():
    text = "The range [0, 1] and the array [x] hold [many words] here."
    assert cleaned(text)[0] == [text]


@pytest.mark.parametrize(
    "text",
    ["Photo: Jane Doe", "Image credit: Some Agency", "Photograph by John Roe", "Illustration: A. Artist", "Credit: Getty Images"],
)
def test_image_credits_are_dropped(text):
    assert cleaned(text)[0] == []


@pytest.mark.parametrize(
    "text",
    [
        "Images: up to five megabytes each.",
        "Illustration: suppose a bank lends ten euros to a baker.",
        "Photo albums of the village were kept in the old library for decades.",
        "Photo: a long walk through the old town was the best part.",
    ],
)
def test_ordinary_text_that_starts_like_a_credit_stays(text):
    assert cleaned(text)[0] == [text]


def test_credits_urls_and_markers_in_captions_are_removed():
    kept, removed = clean.clean(
        [Block("caption", "Boats at dawn. Photo: Jane Doe https://x.example/a [1]"), Block("caption", "Photo: Jane Doe")]
    )
    assert kept == [Block("caption", "Boats at dawn.")]
    assert {rule for rule, _ in removed} == {"url", "note-marker", "credit"}


def test_the_credit_pattern_is_linear():
    start = time.monotonic()
    for text in (
        "Photo: " + "/".join(["Jane"] * 40000),
        "Photo: " + "/".join(["Jane Doe"] * 25000) + " x",
        "Photo: " + " ".join(["Jane"] * 40000) + " x",
    ):
        clean.clean([Block("caption", text), Block("paragraph", text)])
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    "token",
    ["a" * 200000, "http://" * 30000, "a@" * 100000, "[1," * 70000, "Figure 1 " * 20000, "(" * 200000, "." * 200000, "a.b " * 50000],
)
def test_rules_are_fast_on_very_long_text(token):
    start = time.monotonic()
    plain(token)
    clean.clean([Block("paragraph", token), Block("caption", token)])
    assert time.monotonic() - start < 5


def test_inline_code_is_not_touched_by_the_text_rules():
    text = "Index `a[1]` and `https://x.example/a` or `me@x.example` stay."
    assert cleaned(text)[0] == [text]
    assert plain("Index `a[1]` and see (Figure 2).") == "Index a[1] and see."


def test_tidy_only_where_something_was_removed():
    assert cleaned("a != b, see https://x.example/a . Next .NET and .env.")[0] == ["a != b, see. Next .NET and .env."]
    text = "the .NET framework reads a .env file and a != b holds, a , b ; c ( d )."
    assert cleaned(text)[0] == [text]


# --- spoken rules: references to figures ------------------------------------------------


def test_structured_form_keeps_figure_references_and_the_report_lists_them():
    kept, removed = clean.clean([Block("paragraph", "Sales doubled (see Figure 2).")])
    assert kept == [Block("paragraph", "Sales doubled (see Figure 2).")]
    report = []
    assert clean.plain_text(kept, report) == "Sales doubled."
    assert report == [("figure-ref", "(see Figure 2)")]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Sales doubled (see Figure 2).", "Sales doubled."),
        ("Sales doubled (Fig. 3a) in a year.", "Sales doubled in a year."),
        ("Sales doubled (see Tables 1-2).", "Sales doubled."),
        ("Sales doubled (see the chart below).", "Sales doubled."),
        ("Sales doubled (see Figure 2 and Table 3).", "Sales doubled."),
        ("Sales doubled (Figures 2\u20133).", "Sales doubled."),
        ("As shown in Figure 3, the cost fell.", "The cost fell."),
        ("It rose. As shown in Figures 2 and 3, the cost fell.", "It rose. The cost fell."),
        ("Sales doubled, as shown in Figure 2, in a year.", "Sales doubled, in a year."),
        ("The cost fell, as shown in Figure 3.", "The cost fell."),
        ("It rose, as shown in Figures 2, 3 and 4, a lot.", "It rose, a lot."),
    ],
)
def test_figure_references_are_removed_from_the_plain_text(text, expected):
    assert plain(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "As shown in Figure 3.2, the cost fell.",
        "The cost fell, as shown in Figure 3.2.",
        "As shown in Figure 2(a), the cost fell.",
        "As shown in Table 2 of the report, the cost fell.",
        "As shown in Figure 2 below, the cost fell.",
        "See Figure 7 for details.",
        "(see Table 1 for details)",
        "Figure skating drew a crowd of ten thousand.",
        "She has a figure that shows strength, and the table was set.",
        "The table below the window was old.",
        "We looked at the numbers in figure form.",
        "Prices rose. Figure 2 shows the work of Dr. Rossi in Rome. Then they fell.",
        "Table 3 of the old report was lost.",
    ],
)
def test_doubtful_figure_sentences_are_left_alone(text):
    assert plain(text) == text


def test_a_block_that_only_describes_a_figure_is_dropped():
    assert plain("Figure 2 shows the monthly average.", "Then prices fell.") == "Then prices fell."


# --- block rules ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Subscribe", "Subscribe now!", "Share", "Share this article", "Share on Twitter", "Read more \u00bb",
        "Continue reading", "Advertisement", "ADVERTISEMENT", "Subscribe to our newsletter",
        "Home | News | Opinion | About", "Home > News > Local",
    ],
)
def test_layout_leftovers_are_dropped(text):
    kept, removed = cleaned(text)
    assert kept == [] and removed == [("layout", text)]


@pytest.mark.parametrize("text", ["* * *", "-----", "\u2022"])
def test_lines_of_symbols_are_dropped(text):
    assert cleaned(text) == ([], [("symbols", text)])


@pytest.mark.parametrize(
    "text",
    [
        "Share your thoughts with the neighbours before the vote.",
        "Subscribe to the idea that markets are efficient, and you will be surprised.",
        "Advertisement spending fell by a third last year.",
        "They read more than anyone expected.",
        "Home is where the heart is | and so on",
        "100%",
    ],
)
def test_ordinary_lines_with_such_words_stay(text):
    assert cleaned(text)[0] == [text]


def test_leftover_headings_and_list_items_are_dropped_too():
    kept, _ = clean.clean([Block("heading", "Share"), Block("list_item", "Read more"), Block("heading", "Results")])
    assert [b.text for b in kept] == ["Results"]


def test_a_caption_is_never_a_leftover():
    assert cleaned("Share", kind="caption")[0] == ["Share"]


def test_whitespace_is_normalised_and_empty_blocks_dropped():
    kept, _ = cleaned("  Two   spaces \t here .  ", "", "   ", "Last , one")
    assert kept == ["Two spaces here .", "Last , one"]


def test_paragraph_breaks_survive():
    assert plain("One.", "Two.", "Three.") == "One.\nTwo.\nThree."


def test_the_chains_are_plain_tuples_of_named_functions():
    assert [f.__name__ for f in clean.BLOCK_RULES] == ["keep_code", "drop_symbols", "drop_leftovers"]
    assert [f.__name__ for f in clean.TEXT_RULES] == ["urls", "emails", "note_markers", "credits"]
    assert [f.__name__ for f in clean.SPOKEN_RULES] == ["figure_parentheses", "figure_lead_in", "figure_sentence"]


def test_removed_parts_are_listed_with_their_rule():
    _, removed = cleaned("Share", "Good text https://b.example/a here.")
    assert ("layout", "Share") in removed
    assert ("url", "https://b.example/a") in removed


def test_local_command_prints_removed_parts_and_text(monkeypatch, capsys):
    from linkcast.pipeline import extraction
    from linkcast.pipeline.step import StepError

    monkeypatch.setattr(
        extraction, "extract_with_report", lambda http, url: ("T", "S", "Plain text", [("url", "https://b.example")], [])
    )
    assert clean.main(["https://example.com/a"]) == 0
    out = capsys.readouterr().out
    assert "[url] https://b.example" in out and out.rstrip().endswith("Plain text")

    def refuse(http, url):
        raise StepError(422, "paywalled")

    monkeypatch.setattr(extraction, "extract_with_report", refuse)
    assert clean.main(["https://example.com/a"]) == 1
    assert "paywalled" in capsys.readouterr().err
    assert clean.main([]) == 2


# --- tables and the place of captions (#177) ---------------------------------------------


def test_figures_go_after_the_block_of_their_anchor_and_the_text_is_unchanged():
    body = "<p>First paragraph here.</p><p>Second paragraph here.</p><p>Third paragraph here.</p>"
    figures = [
        ("Second paragraph here.", Block("caption", "A chart")),
        ("Second paragraph here.", Block("table", "a | b\n1 | 2")),
        ("Third paragraph here.", Block("caption", "Another chart")),
    ]
    placed = blocks(body, figures)
    assert [(b.kind, b.text) for b in placed] == [
        ("paragraph", "First paragraph here."),
        ("paragraph", "Second paragraph here."),
        ("caption", "A chart"),
        ("table", "a | b\n1 | 2"),
        ("paragraph", "Third paragraph here."),
        ("caption", "Another chart"),
    ]
    assert clean.plain_text(placed) == clean.plain_text(blocks(body))


def test_a_caption_with_no_anchor_goes_to_the_end_and_a_table_is_dropped():
    body = "<p>First paragraph here.</p><p>Second paragraph here.</p>"
    figures = [
        ("Not in the article.", Block("caption", "Lost caption")),
        ("", Block("table", "a | b\n1 | 2")),
        ("First paragraph here.", Block("table", "c | d\n3 | 4")),
    ]
    placed = blocks(body, figures)
    assert [b.kind for b in placed] == ["paragraph", "table", "paragraph", "caption"]
    assert placed[-1].text == "Lost caption"


def test_a_table_keeps_its_lines_and_is_not_spoken():
    kept, removed = clean.clean([Block("table", "a | b\n1 | 2"), Block("table", " ")])
    assert kept == [Block("table", "a | b\n1 | 2")] and removed == []
    assert clean.plain_text(kept) == ""
