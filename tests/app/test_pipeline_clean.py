"""The cleanup of the extracted article (#176): the rules, one by one, each with
the cases that must stay unchanged. All texts are invented."""

import pytest
import trafilatura.utils

from linkcast.pipeline import clean
from linkcast.pipeline.clean import Block


def doc(body: str) -> str:
    return f"<doc><main>{body}</main><comments/></doc>"


def blocks(body: str, captions=()):
    return clean.blocks_from_xml(doc(body), captions)


def cleaned(*texts, kind="paragraph"):
    kept, removed = clean.clean([Block(kind, text) for text in texts])
    return [block.text for block in kept], removed


def plain(*texts):
    return clean.plain_text(clean.clean([Block("paragraph", t) for t in texts])[0])


# --- structure from Trafilatura's XML -------------------------------------------------


def test_kinds_come_from_the_xml():
    result = blocks(
        "<head rend='h2'>A heading</head><p>A paragraph.</p>"
        "<list rend='ul'><item>One</item><item>Two <list><item>Nested</item></list></item></list>"
        "<quote>Quoted words.</quote><code>x = 1\ny = 2</code>"
        "<table><row><cell>A</cell><cell>B</cell></row><row><cell>1</cell><cell>2</cell></row></table>",
        captions=["A caption"],
    )
    assert [(b.kind, b.text) for b in result] == [
        ("heading", "A heading"),
        ("paragraph", "A paragraph."),
        ("list_item", "One"),
        ("list_item", "Two"),
        ("list_item", "Nested"),
        ("quote", "Quoted words."),
        ("code", "x = 1\ny = 2"),
        ("table", "A | B\n1 | 2"),
        ("caption", "A caption"),
    ]


def test_inline_code_keeps_its_words_marked_by_backticks():
    (block,) = blocks("<p>Call <code>foo()</code> now.</p>")
    assert block == Block("paragraph", "Call `foo()` now.")
    assert clean.plain_text([block]) == "Call foo() now."


def test_emphasis_and_links_keep_their_words():
    (block,) = blocks(
        '<p>It is <hi rend="#i">very</hi> <hi rend="#b">good</hi>, see <ref target="https://x.example/a">the report</ref>.</p>'
    )
    assert block.text == "It is very good, see the report."


def test_exponent_stays_an_exponent():
    (block,) = blocks('<p>A speed of 10<hi rend="#sup">2</hi> and 10<hi rend="#sup">-3</hi> m/s.</p>')
    assert block.text == "A speed of 10\u00b2 and 10\u207b\u00b3 m/s."


def test_ordinal_superscript_keeps_its_letters():
    (block,) = blocks('<p>On the 5<hi rend="#sup">th</hi> day.</p>')
    assert block.text == "On the 5th day."


def test_superscript_linking_to_a_note_anchor_is_marked_and_removed():
    tree = trafilatura.utils.load_html(
        '<html><body><p>It grew.<sup><a href="#fn1">1</a></sup> Later it shrank<a href="/p#n2"><sup>2</sup></a> a lot, '
        'x<sup>2</sup> and <sup><a href="/other">see</a></sup>.</p></body></html>'
    )
    clean.mark_superscripts(tree)
    text = clean._decide_superscripts("".join(tree.itertext()))
    assert text.count(clean.NOTE_OPEN) == 2 and "x\u00b2" in text and "see" in text
    kept, removed = clean.clean([Block("paragraph", text)])
    assert kept[0].text == "It grew. Later it shrank a lot, x\u00b2 and see."
    assert [rule for rule, _ in removed] == ["note-marker", "note-marker"]


def test_bracketed_or_after_punctuation_superscript_is_a_note():
    kept, _ = clean.clean(blocks('<p>Said so.<hi rend="#sup">3</hi> Also <hi rend="#sup">[4]</hi>here.</p>'))
    assert [b.text for b in kept] == ["Said so. Also here."]


def test_layout_table_gives_its_prose_back():
    prose = "A long paragraph of the article inside a layout table. " * 5
    result = blocks(f"<table><row><cell><p>{prose}</p><p>Second paragraph.</p></cell></row></table>")
    assert [(b.kind, b.text) for b in result] == [
        ("paragraph", prose.strip()),
        ("paragraph", "Second paragraph."),
    ]


def test_single_cell_table_is_layout():
    result = blocks("<table><row><cell>Short text in one cell.</cell></row></table>")
    assert [(b.kind, b.text) for b in result] == [("paragraph", "Short text in one cell.")]


def test_unknown_wrapper_is_followed():
    assert [b.text for b in blocks("<div><p>Inside.</p></div>")] == ["Inside."]


# --- what the plain text keeps ----------------------------------------------------------


def test_plain_text_leaves_out_code_tables_and_captions_without_placeholder():
    text = clean.plain_text(
        [
            Block("heading", "Title"),
            Block("paragraph", "First."),
            Block("code", "x = 1"),
            Block("table", "A | B"),
            Block("caption", "A chart of growth"),
            Block("list_item", "An item"),
            Block("quote", "A quote."),
        ]
    )
    assert text == "Title\nFirst.\nAn item\nA quote."


def test_structured_form_keeps_code_tables_and_captions():
    kept, removed = clean.clean(
        [Block("code", "x = 1"), Block("table", "A | B"), Block("caption", "A chart of growth")]
    )
    assert [b.kind for b in kept] == ["code", "table", "caption"]
    assert removed == []


# --- bare URLs and e-mail addresses -----------------------------------------------------


def test_bare_urls_are_removed_and_punctuation_stays():
    kept, removed = cleaned(
        "Read the notes at https://b.example/a/b?x=1, then www.c.example/page. Done (https://d.example)."
    )
    assert kept == ["Read the notes at, then. Done."]
    assert any(rule == "url" for rule, _ in removed)


def test_email_addresses_are_removed():
    assert cleaned("Write to jane.doe+tips@mail.example today.")[0] == ["Write to today."]


def test_a_paragraph_of_only_a_url_disappears():
    assert cleaned("https://b.example/only")[0] == []


def test_text_that_looks_like_a_url_but_is_not_stays():
    assert cleaned("The file is called notes.txt and the ratio is 3.5 to 1.")[0] == [
        "The file is called notes.txt and the ratio is 3.5 to 1."
    ]


# --- references to figures --------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Sales doubled (see Figure 2).", "Sales doubled."),
        ("Sales doubled (Fig. 3a) in a year.", "Sales doubled in a year."),
        ("Sales doubled, as shown in Figure 2, in a year.", "Sales doubled, in a year."),
        ("Sales doubled (see Tables 1-2).", "Sales doubled."),
        ("Sales doubled (see the chart below).", "Sales doubled."),
    ],
)
def test_figure_references_are_removed_from_the_plain_text(text, expected):
    assert plain(text) == expected


def test_a_sentence_that_only_describes_a_figure_is_dropped():
    assert plain("Prices rose. Figure 2 shows the monthly average. Then they fell.") == "Prices rose. Then they fell."


@pytest.mark.parametrize(
    "text",
    [
        "Figure skating drew a crowd of ten thousand.",
        "She has a figure that shows strength, and the table was set.",
        "The table below the window was old.",
        "We looked at the numbers in figure form.",
    ],
)
def test_ordinary_sentences_with_figure_or_table_stay(text):
    assert plain(text) == text


# --- credits ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["Photo: Jane Doe", "Image credit: Some Agency", "Photograph by John Roe / Example Press", "Illustration: A. Artist"],
)
def test_image_credits_are_dropped(text):
    assert cleaned(text)[0] == []


def test_a_sentence_that_starts_with_photo_stays():
    text = "Photo albums of the village were kept in the old library for decades."
    assert cleaned(text)[0] == [text]


# --- note and citation markers ----------------------------------------------------------


def test_bracketed_markers_are_removed():
    assert cleaned("It was true.[1] Maybe [12][13] so [citation needed] and more.")[0] == [
        "It was true. Maybe so and more."
    ]


def test_superscript_digits_after_punctuation_are_removed_but_units_stay():
    assert cleaned("It was true.\u00b9 The area is 12 km\u00b2 and 10\u00b2 is 100.")[0] == [
        "It was true. The area is 12 km\u00b2 and 10\u00b2 is 100."
    ]


def test_brackets_that_are_not_markers_stay():
    text = "The range [0, 1] and the array [x] hold [many words] here."
    assert cleaned(text)[0] == [text]


# --- layout leftovers -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Subscribe",
        "Subscribe now!",
        "Share",
        "Share this article",
        "Share on Twitter",
        "Read more \u00bb",
        "Continue reading",
        "Advertisement",
        "ADVERTISEMENT",
        "Subscribe to our newsletter",
        "Home | News | Opinion | About",
        "Home > News > Local",
        "* * *",
        "-----",
        "\u2022",
    ],
)
def test_layout_leftovers_are_dropped(text):
    assert cleaned(text)[0] == []


@pytest.mark.parametrize(
    "text",
    [
        "Share your thoughts with the neighbours before the vote.",
        "Subscribe to the idea that markets are efficient, and you will be surprised.",
        "Advertisement spending fell by a third last year.",
        "They read more than anyone expected.",
        "Home is where the heart is | and so on",
        "Table 3 of the old report was lost.",
        "100%",
    ],
)
def test_ordinary_lines_with_such_words_stay(text):
    assert cleaned(text)[0] == [text]


def test_leftover_headings_and_list_items_are_dropped_too():
    kept, _ = clean.clean([Block("heading", "Share"), Block("list_item", "Read more"), Block("heading", "Results")])
    assert [b.text for b in kept] == ["Results"]


# --- whitespace -------------------------------------------------------------------------


def test_whitespace_is_normalised_and_empty_blocks_dropped():
    kept, _ = cleaned("  Two   spaces \t here .  ", "", "   ", "Last , one")
    assert kept == ["Two spaces here .", "Last , one"]


def test_code_keeps_its_own_whitespace():
    kept, _ = clean.clean([Block("code", "if x:\n    y()\n")])
    assert kept == [Block("code", "if x:\n    y()")]


def test_paragraph_breaks_survive():
    assert plain("One.", "Two.", "Three.") == "One.\nTwo.\nThree."


def test_removed_parts_are_listed_with_their_rule():
    _, removed = cleaned("Share", "Good text https://b.example/a here.")
    assert ("layout", "Share") in removed
    assert ("url", "https://b.example/a") in removed


def test_empty_parentheses_of_inline_code_stay():
    assert plain("Call `run_plan()` and `x`.") == "Call run_plan() and x."


def test_local_command_prints_removed_parts_and_text(monkeypatch, capsys):
    from linkcast.pipeline import extraction
    from linkcast.pipeline.step import StepError

    monkeypatch.setattr(
        extraction, "extract_with_report", lambda http, url: ("T", "S", "Plain text", [("url", "https://b.example")])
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


# --- review of PR 181 ----------------------------------------------------------------------


def test_structured_form_keeps_figure_references_and_the_report_lists_them():
    kept, removed = clean.clean([Block("paragraph", "Sales doubled (see Figure 2).")])
    assert kept == [Block("paragraph", "Sales doubled (see Figure 2).")]
    report = []
    assert clean.plain_text(kept, report) == "Sales doubled."
    assert report == [("figure-ref", "(see Figure 2)")]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("As shown in Figure 3, the cost fell.", "The cost fell."),
        ("It rose. As shown in Figures 2 and 3, the cost fell.", "It rose. The cost fell."),
        ("It rose, as shown in Figures 2, 3 and 4, a lot.", "It rose, a lot."),
        ("Sales doubled (see Figure 2 and Table 3).", "Sales doubled."),
        ("Sales doubled (Figures 2\u20133).", "Sales doubled."),
        ("See Figure 7 for details.", "See Figure 7 for details."),
        ("Figure 2 shows the work of Dr. Rossi in Rome.", "Figure 2 shows the work of Dr. Rossi in Rome."),
        ("Figure 2 shows the work of the U.S. Navy in Rome.", "Figure 2 shows the work of the U.S. Navy in Rome."),
        ("Figure 2 shows the work of Rossi. The boats came later.", "The boats came later."),
    ],
)
def test_figure_references_leave_whole_sentences(text, expected):
    assert plain(text) == expected


@pytest.mark.parametrize("text", ["(a + b)\u00b2 is the square.", "Then (a+b)\u00b2 holds.", "x\u00b2 and (y)\u00b3"])
def test_exponent_after_a_closing_parenthesis_stays(text):
    assert cleaned(text)[0] == [text]


def test_exponent_after_a_closing_parenthesis_stays_in_the_tree():
    (block,) = blocks('<p>The (a + b)<hi rend="#sup">2</hi> is a square.</p>')
    assert cleaned(block.text)[0] == ["The (a + b)\u00b2 is a square."]


@pytest.mark.parametrize(
    "text",
    [
        "the .NET framework reads a .env file and a != b holds.",
        "Use a , b ; or c ( d ) here.",
        "Images: up to five megabytes each.",
        "Illustration: suppose a bank lends ten euros to a baker.",
        "Photo: a long walk through the old town was the best part.",
    ],
)
def test_ordinary_text_is_not_touched(text):
    assert cleaned(text)[0] == [text]


def test_inline_code_is_not_touched():
    assert cleaned("Index `a[1]` and `https://x.example/a` or `me@x.example` stay.")[0] == [
        "Index `a[1]` and `https://x.example/a` or `me@x.example` stay."
    ]
    assert plain("Index `a[1]` and see (Figure 2) `(Figure 3)`.") == "Index a[1] and see `(Figure 3)`.".replace("`", "")


def test_tidy_only_where_something_was_removed():
    assert cleaned("a != b, see https://x.example/a . Next .NET.")[0] == ["a != b, see. Next .NET."]


def test_credit_rule_needs_a_name_after_the_label():
    assert cleaned("Photo: Jane Doe / Example Press")[0] == []
    assert cleaned("Photograph by Jane de Roe")[0] == []
    assert cleaned("Credit: Getty Images")[0] == []


def test_credits_urls_and_markers_in_captions_are_removed():
    kept, removed = clean.clean(
        [Block("caption", "Boats at dawn. Photo: Jane Doe https://x.example/a [1]"), Block("caption", "Photo: Jane Doe")]
    )
    assert kept == [Block("caption", "Boats at dawn.")]
    assert {rule for rule, _ in removed} >= {"url", "note-marker", "credit"}


def test_caption_figure_reference_stays_in_the_structured_form():
    kept, _ = clean.clean([Block("caption", "Growth (see Figure 2).")])
    assert kept == [Block("caption", "Growth (see Figure 2).")]


def test_table_rows_survive_the_cleanup():
    kept, _ = clean.clean([Block("table", "City | Boats\nRome | 4")])
    assert kept == [Block("table", "City | Boats\nRome | 4")]


def test_credit_rule_never_applies_to_code():
    kept, _ = clean.clean([Block("code", "image: nginx:latest")])
    assert kept == [Block("code", "image: nginx:latest")]


def test_note_marker_forms():
    assert cleaned("It is so [1, 2] and [3\u20135] and [0, 1].")[0] == ["It is so and and [0, 1]."]


def test_data_table_with_paragraphs_in_cells_stays_a_table():
    (block,) = blocks(
        "<table><row><cell role='head'><p>City</p></cell><cell role='head'><p>Boats</p></cell></row>"
        "<row><cell><p>Rome</p></cell><cell><p>4</p></cell></row></table>"
    )
    assert block == Block("table", "City | Boats\nRome | 4")


def test_table_with_long_prose_in_a_cell_is_layout():
    prose = "word " * 45
    kinds = [b.kind for b in blocks(f"<table><row><cell><p>{prose}</p></cell><cell><p>Menu</p></cell></row></table>")]
    assert kinds == ["paragraph", "paragraph"]


def test_layout_cell_keeps_its_heading():
    result = blocks("<table><row><cell><head rend='h2'>Title</head><p>Body.</p></cell></row></table>")
    assert [(b.kind, b.text) for b in result] == [("heading", "Title"), ("paragraph", "Body.")]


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


def test_plain_pre_and_multiline_code_in_a_list_item_are_code():
    result = blocks(
        "<quote rend='pre'>line 1\nline 2</quote>"
        "<list><item>Item: <code>a = 1\nb = 2</code> after</item><item>Use <code>x</code> inline</item></list>"
    )
    assert [(b.kind, b.text) for b in result] == [
        ("code", "line 1\nline 2"),
        ("list_item", "Item:"),
        ("code", "a = 1\nb = 2"),
        ("list_item", "after"),
        ("list_item", "Use `x` inline"),
    ]
    assert clean.plain_text(result) == "Item:\nafter\nUse x inline"


@pytest.mark.parametrize(
    "token",
    ["a" * 200000, "http://" * 30000, "a@" * 100000, "[1," * 70000, "Figure 1 " * 20000, "(" * 200000,
     "\u00b9" * 200000, "." * 200000, "a.b " * 50000],
)
def test_rules_are_fast_on_very_long_text(token):
    import time

    start = time.monotonic()
    plain(token)
    clean.clean([Block("paragraph", token), Block("caption", token)])
    assert time.monotonic() - start < 5


def test_no_duplicate_name_for_the_unspoken_kinds():
    assert not hasattr(clean, "VERBATIM")


def test_a_paragraph_equal_to_a_caption_becomes_the_caption():
    result = clean.blocks_from_xml(doc("<p>Real prose.</p><p>Figure 4-1: A drawing.</p>"), ["Figure 4-1: A drawing.", "Other."])
    assert [(b.kind, b.text) for b in result] == [
        ("paragraph", "Real prose."),
        ("caption", "Figure 4-1: A drawing."),
        ("caption", "Other."),
    ]
