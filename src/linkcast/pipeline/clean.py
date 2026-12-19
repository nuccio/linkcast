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
# Not prose: no inline rule runs on them.
VERBATIM = NOT_SPOKEN

NOTE_OPEN, NOTE_CLOSE = "\ue000", "\ue001"  # a note marker found in the page structure
LAYOUT_CELL_WORDS = 40
SUPERSCRIPTS = str.maketrans("0123456789+-()n", "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u207a\u207b\u207d\u207e\u207f")


@dataclass(frozen=True)
class Block:
    """One block of the article. Inline code is marked by backticks in ``text``."""

    kind: str
    text: str


# --- structure from Trafilatura's XML ---------------------------------------------------


def _is_note(sup: ET.Element, text: str, before: str) -> bool:
    if any("#" in (ref.get("target") or "") for ref in sup.iter("ref")):
        return True
    if re.fullmatch(r"\[[^\]]*\]", text.strip()):
        return True
    return bool(re.search(r"[.,;:!?)\"\u201d\u2019]\s*$", before))


def _inline(element: ET.Element, skip=()) -> str:
    """The text of an element with its inline children, exponents and notes decided."""
    parts: list[str] = [element.text or ""]
    for child in element:
        if child.tag in skip:
            pass
        elif child.tag == "code":
            parts.append(f"`{_inline(child)}`")
        elif child.tag == "hi" and child.get("rend") == "#sup":
            text = _inline(child)
            if _is_note(child, text, "".join(parts)):
                parts.append(f"{NOTE_OPEN}{text}{NOTE_CLOSE}")
            elif all(c in "0123456789+-()n" for c in text.strip()) and text.strip():
                parts.append(text.strip().translate(SUPERSCRIPTS))
            else:
                parts.append(text)
        elif child.tag == "lb":
            parts.append(" ")
        else:
            parts.append(_inline(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _squash(text: str) -> str:
    return " ".join(text.split())


def _table(table: ET.Element) -> list[Block]:
    rows = [[cell for cell in row if cell.tag == "cell"] for row in table.iter("row")]
    cells = [cell for row in rows for cell in row]
    layout = len(cells) == 1 or any(
        cell.find("p") is not None or len(_inline(cell).split()) >= LAYOUT_CELL_WORDS for cell in cells
    )
    if layout:  # a table used for the page layout: its prose is the article's
        result: list[Block] = []
        for cell in cells:
            paragraphs = cell.findall("p") or [cell]
            result += [Block(PARAGRAPH, _squash(_inline(p))) for p in paragraphs]
        return result
    return [Block(TABLE, "\n".join(" | ".join(_squash(_inline(c)) for c in row) for row in rows))]


def _list(element: ET.Element, out: list[Block]) -> None:
    for item in element:
        out.append(Block(LIST_ITEM, _squash(_inline(item, skip=("list",)))))
        for nested in item.findall("list"):
            _list(nested, out)


def _blocks(element: ET.Element, out: list[Block]) -> None:
    for child in element:
        tag = child.tag
        if tag == "p":
            out.append(Block(PARAGRAPH, _squash(_inline(child))))
        elif tag == "head":
            out.append(Block(HEADING, _squash(_inline(child))))
        elif tag == "list":
            _list(child, out)
        elif tag == "quote":
            paragraphs = child.findall("p")
            if paragraphs:
                out.extend(Block(QUOTE, _squash(_inline(p))) for p in paragraphs)
            else:
                out.append(Block(QUOTE, _squash(_inline(child))))
        elif tag == "code":
            out.append(Block(CODE, (child.text or "").strip("\n")))
        elif tag == "table":
            out.extend(_table(child))
        elif tag == "graphic":
            out.append(Block(CAPTION, _squash(child.get("alt") or "")))
        elif len(child):
            _blocks(child, out)
        else:
            out.append(Block(PARAGRAPH, _squash(_inline(child))))


def blocks_from_xml(xml: str, captions=()) -> list[Block]:
    """The blocks of Trafilatura's XML output; ``captions`` (from the HTML) go at the end."""
    main = ET.fromstring(xml).find("main")
    out: list[Block] = []
    if main is not None:
        _blocks(main, out)
    out.extend(Block(CAPTION, _squash(caption)) for caption in captions)
    return [b for b in out if b.text.strip()]


# --- rules -------------------------------------------------------------------------------

URL = re.compile(r"(?:https?://|www\.)[^\s<>`]*[^\s<>`.,;:!?)\]\"'\u201d\u2019]", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_REF = r"(?:figures?|figs?\.?|tables?|charts?|graphs?|exhibits?)\s+\d+[a-z]?(?:\s*[-\u2013,&]\s*\d+[a-z]?)*"
FIGURE_PAREN = re.compile(
    rf"\(\s*(?:(?:see|cf\.?|compare)\s+)?{_REF}\s*\)|\(\s*(?:see\s+)?(?:the\s+)?(?:chart|figure|table|graph|diagram)\s+(?:below|above)\s*\)",
    re.IGNORECASE,
)
FIGURE_AS_SHOWN = re.compile(rf",?\s*\bas\s+(?:shown|seen|illustrated|depicted)\s+in\s+{_REF}", re.IGNORECASE)
FIGURE_SENTENCE = re.compile(
    r"(?:figures?|figs?\.|tables?|charts?|graphs?)\s+\d+[a-z]?\s+"
    r"(?:shows?|illustrates?|depicts?|plots?|compares?|lists?|summari[sz]es?|presents?|displays?)\b",
    re.IGNORECASE,
)
SENTENCE_END = re.compile(r"(?<!Fig\.)(?<!Figs\.)(?<=[.!?])\s+(?=[A-Z0-9\u201c\"(])")
NOTE_MARKERS = re.compile(
    rf"{NOTE_OPEN}[^{NOTE_CLOSE}]*{NOTE_CLOSE}|\[\d{{1,3}}(?:\s*[-\u2013]\s*\d{{1,3}})?\]|\[citation needed\]"
    r"|(?<=[.,;:!?)\"\u201d\u2019])[\u00b9\u00b2\u00b3\u2070-\u2079]+",
    re.IGNORECASE,
)
CREDIT_LABEL = re.compile(
    r"(?:photos?|images?|pictures?|photographs?|illustrations?)\s*(?::|/|credits?\b|courtesy\b)", re.IGNORECASE
)
CREDIT_BY = re.compile(r"(?:photos?|images?|photographs?|illustrations?)\s+by\b", re.IGNORECASE)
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
    if not words or text.strip().isdigit():
        return False
    if re.fullmatch(r"[\W_]+", text):  # only symbols: "* * *", "-----"
        return True
    if words in LAYOUT_LINES or SHARE_ON.fullmatch(words):
        return True
    parts = NAV_SEPARATOR.split(text)
    return len(parts) >= 3 and all(len(p.split()) <= 4 and not p.rstrip().endswith((".", "!", "?")) for p in parts)


def _credit(text: str) -> bool:
    words = len(text.split())
    if CREDIT_LABEL.match(text):
        return words <= 12
    return bool(CREDIT_BY.match(text)) and words <= 8 and not text.rstrip().endswith((".", "!", "?"))


def _strip(text: str, pattern: re.Pattern, rule: str, removed: list, repl: str = "") -> str:
    def take(match):
        removed.append((rule, match.group(0)))
        return repl

    return pattern.sub(take, text)


def _tidy(text: str) -> str:
    text = re.sub(r"(?<![\w`])\(\s*\)|``", "", text)
    text = " ".join(text.split())
    return re.sub(r"\s+([,.;:!?])", r"\1", text)


def _prose(text: str, removed: list) -> str:
    text = _strip(text, URL, "url", removed)
    text = _strip(text, EMAIL, "email", removed)
    text = _strip(text, NOTE_MARKERS, "note-marker", removed)
    text = _strip(text, FIGURE_PAREN, "figure-ref", removed)
    text = _strip(text, FIGURE_AS_SHOWN, "figure-ref", removed)
    sentences = SENTENCE_END.split(text)
    kept = []
    for sentence in sentences:
        if FIGURE_SENTENCE.match(sentence.strip()):
            removed.append(("figure-sentence", sentence))
        else:
            kept.append(sentence)
    return _tidy(" ".join(kept))


def clean(blocks) -> tuple[list[Block], list[tuple[str, str]]]:
    """Remove the noise; return the kept blocks and the removed parts as (rule, text)."""
    kept: list[Block] = []
    removed: list[tuple[str, str]] = []
    for block in blocks:
        if block.kind in VERBATIM:
            text = block.text.strip() if block.kind == CODE else _squash(block.text)
        else:
            text = _prose(block.text, removed)
        if not re.search(r"\w", text):
            if text:
                removed.append(("layout", text))
            continue
        if block.kind not in VERBATIM and _layout_line(text):
            removed.append(("layout", text))
        elif _credit(text):
            removed.append(("credit", text))
        else:
            kept.append(Block(block.kind, text))
    return kept, removed


def plain_text(blocks) -> str:
    """The text the next steps read: one block per line, no code, tables or captions."""
    return "\n".join(b.text.replace("`", "") for b in blocks if b.kind not in NOT_SPOKEN)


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
