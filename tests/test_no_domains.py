"""Tripwire: no tracked file holds a domain of the project.

A domain is recognised as the product name, a dot and a word that is not one
of the code names in ``src/linkcast/``. It misses a domain without the product
name, one of the form product name, hyphen, word, and a suffix equal to a
code name. It is only a guard; the rule in CLAUDE.md still covers those.
"""

import re

import pytest

from test_repository_language import REPO_ROOT, read_text, tracked_files

# The names in the package, and `git` for the repository address.
KNOWN_WORDS = {p.stem.lower() for p in (REPO_ROOT / "src/linkcast").iterdir()} | {"git"}

# No word boundary before the name: subdomains, emails and joined words count.
DOMAIN_RE = re.compile(r"linkcast\.(\w+)", re.IGNORECASE)


def check_text(name: str, text: str) -> list[str]:
    """Return "name:line" for every line with a domain, never the domain."""
    return [
        f"{name}:{number}"
        for number, line in enumerate(text.splitlines(), start=1)
        # A word with an underscore, such as a table name, is not a suffix.
        if any("_" not in w and w.lower() not in KNOWN_WORDS for w in DOMAIN_RE.findall(line))
    ]


def test_tracked_files_have_no_domain():
    problems = []
    for name in tracked_files():
        path = REPO_ROOT / name
        if not path.is_file():
            continue
        text = read_text(path)
        if text is not None:
            problems.extend(check_text(name, text))
    assert not problems, "Domain of the project found:\n" + "\n".join(problems)


# Self-checks: in-memory strings only, never the repository.

# Every sample is joined at run time, so this file holds no domain.
DOMAIN = ".".join(("linkcast", "example"))


@pytest.mark.parametrize(
    "line",
    [
        DOMAIN,
        "open https://www." + DOMAIN + "/feed",
        "write to someone@" + DOMAIN,
        DOMAIN.upper(),
        "my" + DOMAIN,
    ],
)
def test_finds_a_domain(line):
    assert check_text("a.txt", line) == ["a.txt:1"]


def test_report_names_file_and_line_but_not_the_domain():
    assert check_text("a.txt", "fine\n" + DOMAIN) == ["a.txt:2"]


@pytest.mark.parametrize(
    "line",
    [
        "python -m linkcast.pipeline.clean",
        "the BigQuery table linkcast.step_runs",
        "git clone https://github.com/nuccio/linkcast.git",
        "run linkcast-ctl.sh",
        "a private feed made by linkcast.",
    ],
)
def test_ignores_names_that_are_not_domains(line):
    assert check_text("a.txt", line) == []
