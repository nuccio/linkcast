"""The texts of the eleven sections of an episode (#305).

Each field has a functional part, what the section tells, and a technical part,
the sentences for the model. Both defaults are here and a change to them is the
maintainer's. A user may replace the functional part in the page "Customize":
only the replaced sections are stored, in one Firestore document per user,
``section_texts/<user id>-default``, as written. ``texts_for`` is the one place
that knows whether a text comes from here or from Firestore. The rewrite step
and the backend of the page use it; the technical parts never leave the code.
"""

import re

from linkcast.pipeline.entry import users

COLLECTION = "section_texts"
TEXT_SET = "default"  # the one set of texts, for now
MAX_CHARS = 2000

# In the order in which the episode is heard.
FUNCTIONAL = {
    "title": "the title of the article in Italian, short and faithful.",
    "who": "who made the thing the article is about, a company, a research group or a person, in one complete sentence that also says in a few words what kind of thing it is.",
    "what": "what is new, only when the article itself presents it as new, first, changed or just released. Otherwise one sentence that states the subject directly, taken from the text, without calling it new.",
    "maturity": "whether it is an experiment, a prototype or something in production, in one short sentence.",
    "key_result": "the single most important result, in one sentence, with its figure when there is one.",
    "context_goals": "the situation or the problem the work starts from, then what its authors wanted to achieve.",
    "approach": "how it works or how it was done. Start from the main idea, then give the steps or the components in the order that is easiest to follow by ear, with the reasons for the choices when the article gives them. When the article argues a position or reports an event, this is the argument or the event, step by step.",
    "implementations": "the concrete things that the article presents and that exist today, such as a product, a tool, a library, a model, a dataset or an integration. For each one give the name and, in one or two sentences, what it does. Say how to get it when the article says so. Leave out the tools that are only mentioned, used as a means or compared against. When there are more than five, keep the main ones.",
    "results": "the results in detail, figures first. For each figure say what it measures, on what, and compared with what, when the article says so. When there are many figures, choose the ones the article itself stresses. From a table take only the rows that matter. Results without figures come after, only when the article presents them as results.",
    "limits": "the limits, the cases where it does not work, the costs and the risks that the article itself states.",
    "open_questions": "the questions the authors leave open and the next steps they announce, as they state them.",
}
FIELDS = tuple(FUNCTIONAL)

# ``{max}`` is the maximum of the field, lowered for a short article and raised for a long one.
TECHNICAL = {
    "title": "At most 15 words, no full stop at the end.",
    "who": "When the article speaks in the first person and names no one, the author is the source given at the top, but only when that source is the organisation that did the work. When the source only publishes or reports the work of others, such as a newspaper, an archive of papers or a community blog, and the article names no author, leave this field empty. At most 20 words.",
    "what": "At most 33 words.",
    "maturity": "Only when the article says so, or says that it is in use by customers or users, which means in production. That it was published, released or measured says nothing about its maturity. At most 12 words.",
    "key_result": 'Take it from the latest version of "results" written above, with the same figure. When "results" is empty, leave this field empty. At most 25 words.',
    "context_goals": "Do not say how they did it, nor what they obtained. At most {max} words.",
    "approach": 'Do not give measured results here, and do not present one by one the products or tools that belong in "implementations". At most {max} words.',
    "implementations": "At most {max} words.",
    "results": "At most {max} words.",
    "limits": "Do not add criticism of your own. At most {max} words.",
    "open_questions": "Do not write a conclusion, a moral or a goodbye. At most {max} words.",
}

# The maximum words of each field, before they are lowered or raised for the length of the article.
MAXIMA = {
    "title": 15, "context_goals": 120, "approach": 210, "implementations": 130, "results": 160,
    "limits": 80, "open_questions": 60, "who": 20, "what": 33, "maturity": 12, "key_result": 25,
}

# Heading, quote and list marks at the start of a line, one or more.
_LINE_MARKS = re.compile(r"^(?:[ \t]*(?:#{1,6}(?=\s|$)|>|[-*+](?=\s|$)|\d{1,2}[.)](?=\s)))+[ \t]*", re.MULTILINE)
# A pair around words: not inside a word and with no space against the marks, so ``C#`` and ``2**10`` stay.
_BOLD = re.compile(r"(?<![\w*])\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?![\w*])")
_CODE = re.compile(r"(?<![\w`])(`+)(?=[^\s`])(.+?)(?<=[^\s`])\1(?![\w`])")


def plain(text: str) -> str:
    """The text without the Markdown marks a user may have typed."""
    text = _LINE_MARKS.sub("", text)
    text = _BOLD.sub(r"\1", text)
    return _CODE.sub(r"\2", text)


def refusal(text: str) -> str | None:
    """Why this text is not saved, ``empty`` or ``too_long``; None when it is."""
    if len(text) > MAX_CHARS:
        return "too_long"
    if not plain(text).strip():
        return "empty"
    return None


def reference(database, user_id: str):
    return database.collection(COLLECTION).document(f"{user_id}-{TEXT_SET}")


def texts_for(database, user_id: str | None) -> dict[str, dict]:
    """The eleven functional texts in use for a user: ``{field: {"text", "customized"}}``.

    Without a user they are the defaults. An error of Firestore is raised: the
    defaults never stand in for texts that cannot be read.
    """
    stored = {}
    if user_id:
        snapshot = reference(database, user_id).get(**users.call_options())
        stored = (snapshot.to_dict() or {}) if snapshot.exists else {}
    result = {}
    for name, default in FUNCTIONAL.items():
        customized = isinstance(stored.get(name), str)
        result[name] = {"text": stored[name] if customized else default, "customized": customized}
    return result


def save(database, user_id: str, name: str, text: str) -> None:
    """Store one section; a merge, so a change to another section at the same time is kept."""
    reference(database, user_id).set({name: text}, merge=True, **users.call_options())


def restore(database, user_id: str, name: str) -> None:
    """Back to the default: the section is no longer stored."""
    from google.cloud.firestore import DELETE_FIELD

    reference(database, user_id).set({name: DELETE_FIELD}, merge=True, **users.call_options())


def delete(database, user_id: str) -> None:
    reference(database, user_id).delete()
