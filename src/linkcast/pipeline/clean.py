"""Cleanup of the extracted article (#176): pure functions, no network, no bucket.

The extraction removes only what is noise in every case and keeps the rest
labelled by kind, in a small ordered list of blocks that #177 will store and
fix the format of. The plain text the next steps read is derived from it.
A doubtful case leaves the text alone.

Two chains of small functions: ``BLOCK_RULES`` look at a whole block (the first
answer wins, a block no rule knows is kept); ``TEXT_RULES`` run in order on the
text of a block (never on code), and ``SPOKEN_RULES`` only on the plain text.
The name a rule reports is what the local command shows:

    python -m linkcast.pipeline.clean <url>

prints the removed parts and the plain text of a real page, for the maintainer
to judge the rules. It writes no file and needs no GCP access.
"""

import re
import sys
from dataclasses import dataclass

PARAGRAPH, HEADING, LIST_ITEM, QUOTE = "paragraph", "heading", "list_item", "quote"
CODE, CAPTION, TABLE = "code", "caption", "table"
NOT_SPOKEN = (CODE, CAPTION, TABLE)  # kept in the structured form, left out of the plain text

# Private-use characters, stripped from the page first: a note marker, the place
# where something was removed, a masked inline-code span.
NOTE_OPEN, NOTE_CLOSE, GAP, CODE_MASK = "\ue000", "\ue001", "\ue002", "\ue003"
PRIVATE = re.compile("[\ue000-\ue00f]")
SUPERSCRIPT_CHARS = "0123456789+-()n"
SUPERSCRIPTS = str.maketrans(SUPERSCRIPT_CHARS, "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u207a\u207b\u207d\u207e\u207f")
INLINE_TAGS = {"hi", "ref", "del", "code", "sub", "sup", "small"}


@dataclass(frozen=True)
class Block:
    """One block of the article. Inline code is marked by backticks in ``text``."""

    kind: str
    text: str


# --- the page: superscripts -------------------------------------------------------------


def _short_text(element) -> str:
    text = ""
    for part in element.itertext():
        text += part
        if len(text) > 4:
            break
    return text.strip()


def _before(node) -> str:
    previous = node.getprevious()
    if previous is not None:
        return previous.tail or ""
    parent = node.getparent()
    return (parent.text or "") if parent is not None else ""


def _is_note(sup, text: str) -> bool:
    """A note marker: short, right after the text, and linked to an anchor or after punctuation."""
    parent = sup.getparent()
    link = parent if parent is not None and parent.tag == "a" else (sup[0] if len(sup) == 1 and sup[0].tag == "a" else None)
    node = parent if link is parent and link is not None else sup
    before = _before(node)
    if not re.fullmatch(r"\[?\d{1,3}\]?|[*\u2020\u2021\u00a7]", text) or not before or before[-1].isspace():
        return False
    linked = link is not None and "#" in (link.get("href") or "") and _short_text(link) == text
    return linked or bool(re.search(r"(?<!\d)[.,;:!?\"\u201d\u2019]$", before))


def prepare(tree) -> None:
    """Make the HTML tree ready: no private characters; notes and exponents decided.

    A note marker becomes a marker in the text; an exponent becomes Unicode
    superscripts; any other superscript is left as it is. Nothing is concatenated
    to a neighbour: the element itself is rewritten, so a long paragraph is linear.
    """
    for node in tree.iter():
        node.text = PRIVATE.sub("", node.text) if node.text else node.text
        node.tail = PRIVATE.sub("", node.tail) if node.tail else node.tail
    for sup in list(tree.iter("sup")):
        text = _short_text(sup)
        if len(text) > 3 or sup.getparent() is None:
            continue
        if _is_note(sup, text):
            target = sup.getparent() if sup.getparent().tag == "a" and _short_text(sup.getparent()) == text else sup
            target.clear(keep_tail=True)
            target.tag, target.text = "span", NOTE_OPEN + text + NOTE_CLOSE
        elif len(sup) == 0 and text and all(c in SUPERSCRIPT_CHARS for c in text):
            sup.clear(keep_tail=True)
            sup.tag, sup.text = "span", text.translate(SUPERSCRIPTS)


# --- blocks from Trafilatura's tree -------------------------------------------------------


def _inline(element) -> str:
    parts = [element.text or ""]
    for child in element:
        if isinstance(child.tag, str):
            inner = _inline(child)
            parts.append(f"`{inner}`" if child.tag == "code" else inner)
        parts.append(child.tail or "")
    return "".join(parts)


def _squash(text: str) -> str:
    return " ".join(text.split())


def _is_inline(child, top: bool) -> bool:
    if child.tag == "code":  # at the top, or on several lines, code is a block
        return not top and "\n" not in "".join(child.itertext())
    return child.tag in INLINE_TAGS


def _flow(element, out: list, kind: str, top: bool = False) -> None:
    """The content of an element in order: loose text, inline elements, tails and blocks."""
    run = [element.text or ""]

    def flush():
        text = _squash("".join(run))
        run.clear()
        if text:
            out.append(Block(kind, text))

    for child in element:
        if isinstance(child.tag, str) and _is_inline(child, top):
            run.append(f"`{_inline(child)}`" if child.tag == "code" else _inline(child))
        elif isinstance(child.tag, str):
            flush()
            if child.tag != "lb":  # a line break ends the paragraph, as in Trafilatura's text
                _block(child, out, kind)
        run.append(child.tail or "")
    flush()


def _code(element) -> Block:
    return Block(CODE, "".join(element.itertext()).strip("\n"))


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
    elif tag == "quote" and child.get("rend") != "pre":
        _flow(child, out, QUOTE)
    elif tag in ("code", "quote"):  # a <pre> without <code> arrives as a quote
        out.append(_code(child))
    else:
        _flow(child, out, PARAGRAPH)


def _key(text: str) -> str:
    return re.sub(r"\W+", "", PRIVATE.sub("", text).lower())[:40]


def place(blocks: list, figures) -> list:
    """Put each figure (anchor, block) after the block that has the text of its anchor.

    The anchor is the paragraph or heading that comes before the figure in the
    page; the blocks are searched in order. A caption with no match goes at the
    end; a table with no match is dropped (it is probably not part of the article).
    """
    keys = [_key(b.text) for b in blocks]
    after, tail, pos = {}, [], 0
    for anchor, figure in figures:
        key = _key(anchor)
        index = next((i for i in range(pos, len(blocks)) if key and keys[i] == key), None)
        if index is not None:
            after.setdefault(index, []).append(figure)
            pos = index
        elif figure.kind == CAPTION:
            tail.append(figure)
    out: list = []
    for index, block in enumerate(blocks):
        out.append(block)
        out += after.get(index, [])
    return out + tail


def blocks_from_tree(body, figures=()) -> list[Block]:
    """The blocks of the ``body`` tree of Trafilatura, with the figures (anchor, block) of the HTML placed."""
    out: list[Block] = []
    _flow(body, out, PARAGRAPH, top=True)
    return [b for b in place(out, figures) if b.text.strip()]


# --- text rules: (text, removed) -> text, the removed part replaced by GAP --------------------

TRAILING = ".,;:!?)]\"'\u201d\u2019"
URL = re.compile(r"(?:https?://|www\.)[^\s<>`\u2013\u2014" + CODE_MASK + "]+", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
NOTE_MARKER = re.compile(
    rf"{NOTE_OPEN}[^{NOTE_CLOSE}]*{NOTE_CLOSE}|\[[1-9]\d{{0,2}}(?:\s*[-\u2013,]\s*[1-9]\d{{0,2}}){{0,6}}\]|\[citation needed\]",
    re.IGNORECASE,
)
_NAME = r"[A-Z][\w.'\u2019&-]*"
_NAMES = rf"{_NAME}(?:\s+(?:{_NAME}|of|de|van|von|the|and|&)){{0,5}}"
_LABEL = r"(?i:photos?|images?|pictures?|photographs?|illustrations?|credits?)(?i:\s+credits?)?\s*[:/]|(?i:photos?|photographs?|images?|illustrations?)\s+(?i:by)"
CREDIT = re.compile(rf"(?:^|(?<=[.!?]\s))(?:{_LABEL})\s*{_NAMES}(?:\s*[/|,]\s*{_NAMES}){{0,4}}\.?\s*$")


def _cut(pattern: re.Pattern, name: str, text: str, removed: list) -> str:
    def take(match):
        removed.append((name, match.group(0)))
        return GAP

    return pattern.sub(take, text)


def urls(text: str, removed: list) -> str:
    def take(match):
        core = match.group(0).rstrip(TRAILING)
        removed.append(("url", core))
        return GAP + match.group(0)[len(core):]

    return URL.sub(take, text)


def emails(text: str, removed: list) -> str:
    return _cut(EMAIL, "email", text, removed) if "@" in text else text


def note_markers(text: str, removed: list) -> str:
    return _cut(NOTE_MARKER, "note-marker", text, removed)


def credits(text: str, removed: list) -> str:
    return _cut(CREDIT, "credit", text, removed)


_NUM = r"\d+[a-z]?"
_REF = rf"(?:figures?|figs?\.?|tables?|charts?|graphs?|exhibits?)\s+{_NUM}(?:\s*(?:[-\u2013,&]|and)\s*{_NUM}){{0,6}}"
_REFS = rf"{_REF}(?:\s*(?:,|and|&)\s*{_REF}){{0,4}}"
_AS = rf"as\s+(?:shown|seen|illustrated|depicted)\s+in\s+{_REFS}"
FIGURE_PAREN = re.compile(
    rf"\(\s*(?:(?:see|cf\.?|compare)\s+)?{_REFS}\s*\)"
    r"|\(\s*(?:see\s+)?(?:the\s+)?(?:chart|figure|table|graph|diagram)\s+(?:below|above)\s*\)",
    re.IGNORECASE,
)
AS_SHOWN_FIRST = re.compile(rf"(?:^|(?<=[.!?]\s)){_AS},\s*(\S)", re.IGNORECASE)
AS_SHOWN_END = re.compile(rf",\s*{_AS}(?=[.!?](?:\s|$)|,|$)", re.IGNORECASE)
FIGURE_SENTENCE = re.compile(
    r"(?:figures?|figs?\.|tables?|charts?|graphs?)\s+\d+[a-z]?\s+"
    r"(?:shows?|illustrates?|depicts?|plots?|compares?|lists?|summari[sz]es?|presents?|displays?)\b[^.!?]*[.!?]?",
    re.IGNORECASE,
)


def figure_parentheses(text: str, removed: list) -> str:
    return _cut(FIGURE_PAREN, "figure-ref", text, removed)


def figure_lead_in(text: str, removed: list) -> str:
    """"As shown in Figure 3, ..." and ", as shown in Figure 3." go; anything else stays."""

    def first(match):
        removed.append(("figure-ref", match.group(0)[: -len(match.group(1))]))
        return GAP + match.group(1).upper()

    return _cut(AS_SHOWN_END, "figure-ref", AS_SHOWN_FIRST.sub(first, text), removed)


def figure_sentence(text: str, removed: list) -> str:
    """A block that only describes a figure ("Figure 2 shows the monthly average.") is dropped."""
    return _cut(FIGURE_SENTENCE, "figure-sentence", text, removed) if FIGURE_SENTENCE.fullmatch(text) else text


TEXT_RULES = (urls, emails, note_markers, credits)
SPOKEN_RULES = (figure_parentheses, figure_lead_in, figure_sentence)


def _close_gaps(text: str) -> str:
    """Tidy the spaces and punctuation around the places where something was removed, only there."""
    gap = rf"[{GAP}\s]*"
    text = re.sub(rf"\(\s*{GAP}{gap}\)", GAP, text)
    text = re.sub(rf"^{gap}", "", text)
    text = re.sub(rf"\s*{GAP}{gap}(?=[,.;:!?)\]]|$)", "", text)
    return re.sub(rf"\s*{GAP}{gap}", " ", text)


def _apply(text: str, rules, removed: list) -> str:
    """Run the rules on the text outside inline code, then close the gaps they leave."""
    spans = iter(re.findall(r"`[^`]*`", text))
    text = re.sub(r"`[^`]*`", CODE_MASK, text)
    for rule in rules:
        text = _close_gaps(rule(text, removed))
    return re.sub(CODE_MASK, lambda _: next(spans), text)


# --- block rules: (block, removed) -> True keep, False drop, None not mine ---------------------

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


def keep_code(block: Block, removed: list):
    if block.kind in (CODE, TABLE):
        return bool(block.text.strip())


def drop_symbols(block: Block, removed: list):
    """Empty after the text rules, or only symbols ("* * *", "-----")."""
    if not re.search(r"\w", block.text):
        if block.text:
            removed.append(("symbols", block.text))
        return False


def drop_leftovers(block: Block, removed: list):
    """Page leftovers: "Share", "Read more", a navigation line."""
    text = block.text
    words = re.sub(r"[\W_]+", " ", text).strip().lower()
    parts = NAV_SEPARATOR.split(text)
    navigation = len(parts) >= 3 and all(len(p.split()) <= 4 and not p.rstrip().endswith((".", "!", "?")) for p in parts)
    if block.kind != CAPTION and (words in LAYOUT_LINES or SHARE_ON.fullmatch(words) or navigation):
        removed.append(("layout", text))
        return False


BLOCK_RULES = (keep_code, drop_symbols, drop_leftovers)


def clean(blocks) -> tuple[list[Block], list[tuple[str, str]]]:
    """Remove the noise that is noise in every case.

    Returns the kept blocks and the removed parts as (rule, text). Figure
    references stay: only ``plain_text`` removes them.
    """
    kept: list[Block] = []
    removed: list[tuple[str, str]] = []
    for block in blocks:
        if block.kind not in (CODE, TABLE):
            block = Block(block.kind, _squash(_apply(_squash(block.text), TEXT_RULES, removed)))
        verdict = next((v for rule in BLOCK_RULES if (v := rule(block, removed)) is not None), True)
        if verdict:
            kept.append(block)
    return kept, removed


def plain_text(blocks, removed: list | None = None) -> str:
    """The text the next steps read: one block per line, without code and captions.

    Figure references are removed here; they are added to ``removed`` when given.
    """
    removed = [] if removed is None else removed
    lines = []
    for block in blocks:
        if block.kind not in NOT_SPOKEN:
            text = _squash(_apply(block.text, SPOKEN_RULES, removed)).replace("`", "")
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
            _, _, text, removed, _ = extraction.extract_with_report(http, args[0])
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
