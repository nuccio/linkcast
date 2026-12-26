"""The texts of the sections (#305): defaults, Markdown removal, checks and storage, with a fake Firestore."""

import time

import pytest

from linkcast.pipeline import rewrite, sections
from linkcast.pipeline.entry import users
from user_fakes import FakeFirestore

UID = users.user_id("dev", "alice@example.com")
OTHER = users.user_id("dev", "bob@example.com")


def test_there_are_eleven_fields_in_the_order_in_which_the_episode_is_heard():
    assert list(sections.FIELDS) == ["title", *rewrite.OPENING, *rewrite.BODY]
    for name in sections.FIELDS:
        assert sections.FUNCTIONAL[name] and sections.TECHNICAL[name]


def test_the_maximum_written_in_a_technical_part_is_the_one_of_the_field():
    for name, technical in sections.TECHNICAL.items():
        expected = "{max}" if name in rewrite.BODY else str(sections.MAXIMA[name])
        assert f"At most {expected} words" in technical


def test_no_default_loses_anything_to_the_markdown_removal():
    for text in [*sections.FUNCTIONAL.values(), *sections.TECHNICAL.values()]:
        assert sections.plain(text) == text
        assert len(text) <= sections.MAX_CHARS


@pytest.mark.parametrize(
    "typed, expected",
    [
        ("# Title", "Title"),
        ("### Three marks", "Three marks"),
        ("> quoted", "quoted"),
        ("- one\n* two\n+ three\n1. four\n12) five", "one\ntwo\nthree\nfour\nfive"),
        ("  > - nested", "nested"),
        ("say **the word** and `code here`", "say the word and code here"),
        ("**Only** this, l'**approccio**.", "Only this, l'approccio."),
    ],
)
def test_the_markdown_marks_are_removed(typed, expected):
    assert sections.plain(typed) == expected


@pytest.mark.parametrize(
    "text",
    ["C# and F#", "5 * 3 = 15", "2**10 and 3**5", "#1 in the list", "-5 degrees", "a > b", "one ** two", "it's a ` mark", "2026. A year"],
)
def test_text_that_only_looks_like_markdown_is_not_touched(text):
    assert sections.plain(text) == text


@pytest.mark.parametrize(
    "text, code",
    [
        ("", "empty"),
        ("  \n ", "empty"),
        ("#\n> \n- ", "empty"),
        ("x" * 2001, "too_long"),
        ("x" * 2000, None),
        ("**a**", None),
    ],
)
def test_a_text_to_save_is_checked(text, code):
    assert sections.refusal(text) == code


def test_the_markdown_removal_of_a_long_text_is_fast():
    start = time.monotonic()
    for text in ("**a " * 500, "` " * 1000, "- " * 1000, "#" * 2000, " " * 2000):
        sections.plain(text)
    assert time.monotonic() - start < 2


def test_a_user_with_nothing_saved_and_a_link_without_a_user_get_the_defaults():
    database = FakeFirestore()
    for user_id in (UID, None):
        texts = sections.texts_for(database, user_id)
        assert list(texts) == list(sections.FIELDS)
        assert all(t == {"text": sections.FUNCTIONAL[n], "customized": False} for n, t in texts.items())
    assert database.reads == [(sections.COLLECTION, f"{UID}-default")]


def test_save_and_restore_change_one_section_of_one_user():
    database = FakeFirestore()
    sections.save(database, UID, "approach", "**mine**")
    sections.save(database, UID, "results", "figures")
    sections.save(database, OTHER, "approach", "theirs")
    assert database.data[sections.COLLECTION][f"{UID}-default"] == {"approach": "**mine**", "results": "figures"}
    texts = sections.texts_for(database, UID)
    assert texts["approach"] == {"text": "**mine**", "customized": True}
    assert texts["results"]["customized"] and not texts["limits"]["customized"]
    sections.restore(database, UID, "approach")
    assert database.data[sections.COLLECTION][f"{UID}-default"] == {"results": "figures"}
    assert sections.texts_for(database, OTHER)["approach"]["text"] == "theirs"


def test_delete_removes_the_document_of_that_user_only():
    database = FakeFirestore()
    sections.save(database, UID, "approach", "a")
    sections.save(database, OTHER, "approach", "b")
    sections.delete(database, UID)
    assert list(database.data[sections.COLLECTION]) == [f"{OTHER}-default"]
    sections.delete(database, UID)  # nothing to delete is not an error


def test_an_unreadable_firestore_raises():
    database = FakeFirestore()
    database.down = True
    with pytest.raises(RuntimeError):
        sections.texts_for(database, UID)
