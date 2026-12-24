"""Writes the static files of the website (#291): the template filled with the
texts of each language, and the files of ``static/``.

Only the standard library. Usage: ``python3 website/build.py``, which writes
``website/dist/``. English is served at ``/``, any other language at ``/<code>/``.
"""

import html
import json
import re
import shutil
import sys
from pathlib import Path

WEBSITE = Path(__file__).resolve().parent
ADDRESS = "https://linkcast.it"
DEFAULT_LANGUAGE = "en"
EPISODE = Path("static") / "audio" / "welcome.mp3"
PLACEHOLDER = re.compile(r"\{\{([a-z0-9_.]+)\}\}")


class BuildError(Exception):
    """The site cannot be built; the message says what to correct."""


def flatten(texts: dict, prefix: str = "") -> dict[str, str]:
    """``{"a": {"b": "text"}}`` as ``{"a.b": "text"}``."""
    flat = {}
    for key, value in texts.items():
        if isinstance(value, dict):
            flat.update(flatten(value, f"{prefix}{key}."))
        elif isinstance(value, str) and value.strip():
            flat[f"{prefix}{key}"] = value
        else:
            raise BuildError(f"{prefix}{key} is not a text")
    return flat


def render(template: str, texts: dict) -> str:
    """The template with every ``{{section.key}}`` replaced by its text, escaped."""
    flat = flatten(texts)
    used = set(PLACEHOLDER.findall(template))
    if missing := sorted(used - set(flat)):
        raise BuildError(f"texts missing from the language file: {', '.join(missing)}")
    if unused := sorted(set(flat) - used):
        raise BuildError(f"texts the template does not use: {', '.join(unused)}")
    return PLACEHOLDER.sub(lambda match: html.escape(flat[match.group(1)]), template)


def build(source: Path, output: Path) -> None:
    """Replaces ``output`` with the site. Nothing is written if a page fails."""
    if not (source / EPISODE).is_file():
        raise BuildError(f"the welcome episode is missing: {EPISODE.as_posix()}")
    template = (source / "template.html").read_text(encoding="utf-8")
    pages = {}
    for path in sorted((source / "languages").glob("*.json")):
        language = path.stem
        folder = "" if language == DEFAULT_LANGUAGE else f"{language}/"
        try:
            texts = json.loads(path.read_text(encoding="utf-8"))
            texts["page"] = {"language": language, "address": f"{ADDRESS}/{folder}"}
            pages[f"{folder}index.html"] = render(template, texts)
        except (BuildError, ValueError) as error:
            raise BuildError(f"{path.name}: {error}") from error
    if "index.html" not in pages:
        raise BuildError(f"languages/{DEFAULT_LANGUAGE}.json is missing")

    if output.exists():
        shutil.rmtree(output)
    shutil.copytree(source / "static", output, ignore=shutil.ignore_patterns(".*"))
    for name, page in pages.items():
        (output / name).parent.mkdir(parents=True, exist_ok=True)
        (output / name).write_text(page, encoding="utf-8")


if __name__ == "__main__":
    try:
        build(WEBSITE, WEBSITE / "dist")
    except BuildError as error:
        sys.exit(f"Error: {error}")
    print("Written: website/dist")
