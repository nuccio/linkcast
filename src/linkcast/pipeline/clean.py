"""Cleanup of the extracted article (#176): pure functions, no network, no bucket.

The extraction removes only what is noise in every case and keeps the rest
labelled by kind, in a small ordered list of blocks that #177 will store and
fix the format of. The plain text the next steps read is derived from it.

    python -m linkcast.pipeline.clean <url>

prints the removed parts and the plain text of a real page, for the maintainer
to judge the rules. It writes no file and needs no GCP access.
"""

import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass

PARAGRAPH, HEADING, LIST_ITEM, QUOTE = "paragraph", "heading", "list_item", "quote"
CODE, TABLE, CAPTION = "code", "table", "caption"
# Kept in the structured form, left out of the plain text.
NOT_SPOKEN = (CODE, TABLE, CAPTION)

# Private-use characters that never occur in a page: a note marker found in the
# page, the place where something was removed, and a masked inline-code span.
NOTE_OPEN, NOTE_CLOSE = "\ue000", "\ue001"
GAP = "\ue002"
SUP_OPEN, SUP_CLOSE = "\ue005", "\ue006"  # a superscript of the page, decided when the blocks are built
CODE_OPEN, CODE_CLOSE = "\ue003", "\ue004"
LAYOUT_CELL_WORDS = 40
SUPERSCRIPT_CHARS = "0123456789+-()n"
SUPERSCRIPTS = str.maketrans(SUPERSCRIPT_CHARS, "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u207a\u207b\u207d\u207e\u207f")
INLINE_TAGS = {"hi", "ref", "lb", "del", "code", "sub", "sup", "small"}


@dataclass(frozen=True)
class Block:
    """One block of the article. Inline code is marked by backticks in ``text``."""

    kind: str
    text: str


# --- notes in the page ---------------------------------------------------------------------


def mark_superscripts(tree) -> None:
    """Replace every superscript of the HTML tree by a marker in the text.

    One that links to an anchor of a page is a note marker; any other is kept
    between two markers and decided when the blocks are built. Trafilatura then
    runs without its formatting option, which drops the space after an inline
    element.
    """
    for sup in tree.xpath("//sup"):
        note = bool(sup.xpath(".//a[contains(@href,'#')]") or sup.xpath("ancestor::a[contains(@href,'#')]"))
        node = sup
        outer = sup.xpath("ancestor::a[contains(@href,'#')][1]")
        if outer and outer[0].text_content().strip() == sup.text_content().strip():
            node = outer[0]
        parent = node.getparent()
        if parent is None:
            continue
        before, after = (NOTE_OPEN, NOTE_CLOSE) if note else (SUP_OPEN, SUP_CLOSE)
        text = before + sup.text_content().strip() + after + (node.tail or "")
        previous = node.getprevious()
        if previous is not None:
            previous.tail = (previous.tail or "") + text
        else:
            parent.text = (parent.text or "") + text
        parent.remove(node)


def _superscript(text: str, before: str) -> str:
    """A superscript that is not a link to a note: a note marker or an exponent."""
    if _is_note(text, before):
        return f"{NOTE_OPEN}{text}{NOTE_CLOSE}"
    if text.strip() and all(c in SUPERSCRIPT_CHARS for c in text.strip()):
        return text.strip().translate(SUPERSCRIPTS)
    return text


def _decide_superscripts(text: str) -> str:
    return re.sub(rf"{SUP_OPEN}([^{SUP_CLOSE}]*){SUP_CLOSE}", lambda m: _superscript(m.group(1), text[: m.start()]), text)


# --- structure from Trafilatura's tree -----------------------------------------------------


def _is_note(text: str, before: str) -> bool:
    if re.fullmatch(r"\[[^\]]*\]", text.strip()):
        return True
    return bool(re.search(r"[.,;:!?\"\u201d\u2019]\s*$", before))


def _render(child, before: str) -> str:
    """One inline element, without its tail. ``before`` is the text of the run up to it."""
    if child.tag == "code":
        return f"`{_inline(child)}`"
    if child.tag == "hi" and child.get("rend") == "#sup":
        return _superscript(_inline(child), before)
    if child.tag == "lb":
        return " "
    return _inline(child)


def _inline(element) -> str:
    parts = [element.text or ""]
    for child in element:
        if isinstance(child.tag, str):
            parts.append(_render(child, "".join(parts)))
        parts.append(child.tail or "")
    return "".join(parts)


def _squash(text: str) -> str:
    return " ".join(text.split())


def _is_block(child) -> bool:
    if not isinstance(child.tag, str):
        return False
    if child.tag == "code":  # several lines of code are a block, even inside a list item
        return "\n" in "".join(child.itertext())
    return child.tag not in INLINE_TAGS


def _flow(element, out: list, kind: str) -> None:
    """The content of an element in order: loose text, inline elements, tails and blocks."""
    run = [element.text or ""]

    def flush():
        text = _squash("".join(run))
        run.clear()
        if text:
            out.append(Block(kind, text))

    for child in element:
        if not isinstance(child.tag, str):
            run.append(child.tail or "")
        elif _is_block(child):
            flush()
            _block(child, out, kind)
            run.append(child.tail or "")
        else:
            run.append(_render(child, "".join(run)))
            run.append(child.tail or "")
    flush()


def _code(element) -> Block:
    return Block(CODE, "".join(element.itertext()).strip("\n"))


def _cell(cell) -> str:
    found: list[Block] = []
    _flow(cell, found, PARAGRAPH)
    return " ".join(b.text for b in found)


def _table(table, out: list) -> None:
    rows = [[cell for cell in row if cell.tag == "cell"] for row in table.iter("row")]
    cells = [cell for row in rows for cell in row]
    # A table used for the page layout holds prose; a data table holds short cells.
    if len(cells) == 1 or any(len(_cell(cell).split()) >= LAYOUT_CELL_WORDS for cell in cells):
        for cell in cells:
            _flow(cell, out, PARAGRAPH)
    else:
        out.append(Block(TABLE, "\n".join(" | ".join(_cell(c) for c in row) for row in rows)))


def _block(child, out: list, parent_kind: str) -> None:
    tag = child.tag
    if tag == "p":
        _flow(child, out, parent_kind if parent_kind in (QUOTE, LIST_ITEM) else PARAGRAPH)
    elif tag == "head":
        _flow(child, out, HEADING)
    elif tag == "list":
        for item in child:
            if isinstance(item.tag, str):
                _flow(item, out, LIST_ITEM)
    elif tag == "quote":
        if child.get("rend") == "pre":  # a <pre> without <code>
            out.append(_code(child))
        else:
            _flow(child, out, QUOTE)
    elif tag == "code":
        out.append(_code(child))
    elif tag == "table":
        _table(child, out)
    else:
        _flow(child, out, PARAGRAPH)


def blocks_from_tree(body, captions=()) -> list[Block]:
    """The blocks of the ``body`` tree of Trafilatura; ``captions`` (from the HTML) go at the end.

    A paragraph that is one of the captions (Trafilatura keeps some figure
    captions as text) becomes the caption block, where it stands.
    """
    out: list[Block] = []
    _flow(body, out, PARAGRAPH)
    wanted = {_key(c) for c in captions}
    found = set()
    blocks = []
    for block in out:
        text = _decide_superscripts(block.text) if block.kind != CODE else block.text
        kind = block.kind
        if kind not in (CODE, TABLE) and _key(text) in wanted:
            found.add(_key(text))
            kind = CAPTION
        blocks.append(Block(kind, text))
    blocks += [Block(CAPTION, _squash(c)) for c in captions if _key(c) not in found]
    return [b for b in blocks if b.text.strip()]


def _key(text: str) -> str:
    """A text for comparing a paragraph with a caption: no markers, no backticks, one space."""
    return _squash(re.sub(rf"[{NOTE_OPEN}{NOTE_CLOSE}`]", "", text))


def blocks_from_xml(xml: str, captions=()) -> list[Block]:
    """The same from Trafilatura's XML string (used by the tests)."""
    main = ET.fromstring(xml).find("main")
    return blocks_from_tree(main, captions) if main is not None else blocks_from_tree(ET.Element("main"), captions)


# --- rules ---------------------------------------------------------------------------------

TRAILING = ".,;:!?)]\"'\u201d\u2019"
URL = re.compile(r"(?:https?://|www\.)[^\s<>`\u2013\u2014" + CODE_OPEN + r"]+", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
_NUM = r"\d+[a-z]?"
_REF = rf"(?:figures?|figs?\.?|tables?|charts?|graphs?|exhibits?)\s+{_NUM}(?:\s*(?:[-\u2013,&]|and|or)\s*{_NUM}){{0,6}}"
_REFS = rf"{_REF}(?:\s*(?:,|and|&)\s*{_REF}){{0,4}}"
FIGURE_PAREN = re.compile(
    rf"\(\s*(?:(?:see|cf\.?|compare)\s+)?{_REFS}\s*\)"
    r"|\(\s*(?:see\s+)?(?:the\s+)?(?:chart|figure|table|graph|diagram)\s+(?:below|above)\s*\)",
    re.IGNORECASE,
)
AS_SHOWN_FIRST = re.compile(
    rf"(?:^|(?<=[.!?]\s))as\s+(?:shown|seen|illustrated|depicted)\s+in\s+{_REFS}\s*,?\s*(\S)", re.IGNORECASE
)
AS_SHOWN = re.compile(rf",?\s*\bas\s+(?:shown|seen|illustrated|depicted)\s+in\s+{_REFS}", re.IGNORECASE)
FIGURE_SENTENCE = re.compile(
    r"(?:^|(?<=[.!?]\s))(?:figures?|figs?\.|tables?|charts?|graphs?)\s+\d+[a-z]?\s+"
    r"(?:shows?|illustrates?|depicts?|plots?|compares?|lists?|summari[sz]es?|presents?|displays?)\b",
    re.IGNORECASE,
)
SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
ABBREVIATIONS = {"dr", "mr", "mrs", "ms", "prof", "st", "vs", "etc", "inc", "ltd", "no", "fig", "figs", "eq", "approx", "jr", "sr", "mt", "co"}
NOTE_MARKERS = re.compile(
    rf"{NOTE_OPEN}[^{NOTE_CLOSE}]*{NOTE_CLOSE}|\[[1-9]\d{{0,2}}(?:\s*[-\u2013,]\s*[1-9]\d{{0,2}}){{0,6}}\]"
    r"|\[citation needed\]|(?<=[.,;:!?\"\u201d\u2019])[\u00b9\u00b2\u00b3\u2070-\u2079]+",
    re.IGNORECASE,
)
_CAP = r"[A-Z][\w.'\u2019&-]*(?:/[A-Z][\w.'\u2019&-]*)*"
_NAME = rf"{_CAP}(?:\s+(?:{_CAP}|of|de|van|von|the|and|&)){{0,5}}"
_CREDIT = (
    rf"(?:(?i:photos?|images?|pictures?|photographs?|illustrations?|credits?)(?i:\s+credits?)?\s*[:/]"
    rf"|(?i:photos?|photographs?|images?|illustrations?)\s+(?i:by))\s*{_NAME}(?:\s*[/|,]\s*{_NAME})*\.?"
)
CREDIT_BLOCK = re.compile(_CREDIT)
CREDIT_END = re.compile(rf"(?:^|(?<=[.!?])\s+){_CREDIT}\s*$")
LAYOUT_LINES = {
    "subscribe", "subscribe now", "subscribe to our newsletter", "subscribe to the newsletter",
    "sign up for our newsletter", "share", "share this", "share this article", "share this story",
    "share this post", "read more", "read more here", "continue reading", "keep reading",
    "advertisement", "advertisment", "sponsored content", "sponsored", "related articles",
    "related stories", "related posts", "related reading", "follow us", "skip to content",
    "back to top", "leave a comment",
}  # fmt: skip
SHARE_ON = re.compile(r"share (?:on|via) (?:\w+ ?){1,3}", re.IGNORECASE)
NAV_SEPARATOR = re.compile(r"\s[|\u203a\u00bb\u00b7\u2022/>]\s")


def _layout_line(text: str) -> bool:
    words = re.sub(r"[\W_]+", " ", text).strip().lower()
    if re.fullmatch(r"[\W_]+", text):  # only symbols: "* * *", "-----"
        return True
    if words in LAYOUT_LINES or SHARE_ON.fullmatch(words):
        return True
    parts = NAV_SEPARATOR.split(text)
    return len(parts) >= 3 and all(len(p.split()) <= 4 and not p.rstrip().endswith((".", "!", "?")) for p in parts)


def _strip(text: str, pattern: re.Pattern, rule: str, removed: list) -> str:
    def take(match):
        removed.append((rule, match.group(0)))
        return GAP

    return pattern.sub(take, text)


def _strip_urls(text: str, removed: list) -> str:
    def take(match):
        found = match.group(0)
        core = found.rstrip(TRAILING)
        removed.append(("url", core))
        return GAP + found[len(core):]

    return URL.sub(take, text)


def _abbreviation(token: str) -> bool:
    word = token.rstrip(".!?")
    return "." in word or len(word) <= 1 or word.lower() in ABBREVIATIONS


def _sentence_end(text: str, start: int):
    """Where the sentence that goes on at ``start`` ends, None when that is not certain."""
    for match in SENTENCE_END.finditer(text, start):
        if _abbreviation(text[start : match.end()].split()[-1]):
            return None
        return match.end()
    return len(text)


def _drop_figure_sentences(text: str, removed: list) -> str:
    out, pos = [], 0
    for match in FIGURE_SENTENCE.finditer(text):
        if match.start() < pos:
            continue
        end = _sentence_end(text, match.end())
        if end is None:
            return text  # not sure where the sentence ends: keep the whole text
        out += [text[pos : match.start()], GAP]
        removed.append(("figure-sentence", text[match.start() : end]))
        pos = end
    return "".join(out) + text[pos:]


def _figure_refs(text: str, removed: list) -> str:
    def first(match):
        removed.append(("figure-ref", match.group(0)[: -len(match.group(1))]))
        return GAP + match.group(1).upper()

    text = AS_SHOWN_FIRST.sub(first, text)
    text = _strip(text, FIGURE_PAREN, "figure-ref", removed)
    text = _strip(text, AS_SHOWN, "figure-ref", removed)
    return _drop_figure_sentences(text, removed)


def _close_gaps(text: str) -> str:
    """Tidy the spaces and punctuation around the places where something was removed, only there."""
    gap = rf"[{GAP}\s]*"
    text = re.sub(rf"\(\s*{GAP}{gap}\)", GAP, text)
    text = re.sub(rf"^{gap}", "", text)
    text = re.sub(rf"\s*{GAP}{gap}(?=[,.;:!?)\]]|$)", "", text)
    return re.sub(rf"\s*{GAP}{gap}", " ", text)


def _rewrite(text: str, rules, removed: list) -> str:
    """Apply the rules outside inline code, then close the gaps they leave."""
    spans: list[str] = []

    def mask(match):
        spans.append(match.group(0))
        return f"{CODE_OPEN}{len(spans) - 1}{CODE_CLOSE}"

    text = re.sub(r"`[^`]*`", mask, text)
    for rule in rules:
        text = _close_gaps(rule(text, removed))
    return re.sub(rf"{CODE_OPEN}(\d+){CODE_CLOSE}", lambda m: spans[int(m.group(1))], text)


def _noise(text: str, removed: list) -> str:
    text = _strip_urls(text, removed)
    if "@" in text:
        text = _strip(text, EMAIL, "email", removed)
    return _strip(text, NOTE_MARKERS, "note-marker", removed)


def _credit_end(text: str, removed: list) -> str:
    return _strip(text, CREDIT_END, "credit", removed)


def clean(blocks) -> tuple[list[Block], list[tuple[str, str]]]:
    """Remove the noise that is noise in every case.

    Returns the kept blocks and the removed parts as (rule, text). Figure
    references stay: only ``plain_text`` removes them.
    """
    kept: list[Block] = []
    removed: list[tuple[str, str]] = []
    for block in blocks:
        if block.kind == CODE:
            text = block.text.strip("\n")
            if text.strip():
                kept.append(Block(CODE, text))
            continue
        if block.kind == TABLE:
            text = "\n".join(_squash(line) for line in block.text.split("\n") if line.strip())
            if text:
                kept.append(Block(TABLE, text))
            continue
        rules = [_noise, _credit_end] if block.kind == CAPTION else [_noise]
        text = _squash(_rewrite(_squash(block.text), rules, removed))
        if not re.search(r"\w", text):
            if text:
                removed.append(("layout", text))
            continue
        if block.kind != CAPTION and _layout_line(text):
            removed.append(("layout", text))
        elif block.kind != CAPTION and CREDIT_BLOCK.fullmatch(text):
            removed.append(("credit", text))
        else:
            kept.append(Block(block.kind, text))
    return kept, removed


def plain_text(blocks, removed: list | None = None) -> str:
    """The text the next steps read: one block per line, without code, tables and captions.

    Figure references are removed here; they are added to ``removed`` when given.
    """
    removed = [] if removed is None else removed
    lines = []
    for block in blocks:
        if block.kind in NOT_SPOKEN:
            continue
        text = _squash(_rewrite(block.text, [_figure_refs], removed)).replace("`", "")
        if re.search(r"\w", text):
            lines.append(text)
    return "\n".join(lines)


# --- local command -----------------------------------------------------------------------


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m linkcast.pipeline.clean <url>", file=sys.stderr)
        return 2
    import httpx

    from linkcast.pipeline import extraction

    from linkcast.pipeline.step import StepError

    try:
        with httpx.Client(headers={"User-Agent": extraction.USER_AGENT}, timeout=20, follow_redirects=True) as http:
            _, _, text, removed = extraction.extract_with_report(http, args[0])
    except StepError as exc:
        print(f"no text: {exc.reason}", file=sys.stderr)
        return 1
    print("== removed ==")
    for rule, part in removed:
        print(f"[{rule}] {part}")
    print("\n== plain text ==")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
