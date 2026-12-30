"""Checks on the runbook of the website (``infra/website.md``, #291)."""

import re
from pathlib import Path

import test_infra_runbook as runbook

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = ROOT / "infra" / "website.md"


def body() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def commands() -> str:
    return "".join(f"{block.rstrip()}\n" for block in runbook.bash_blocks(body()))


def test_the_runbook_has_no_identifiers_and_no_placeholders():
    assert not runbook.identifier_problems(body())
    assert not re.findall(r"<[A-Z_]+>", body())


def test_the_links_resolve():
    anchors = {runbook.github_anchor(heading) for heading in runbook.headings(body())}
    links = [link for link in re.findall(r"\]\(([^)]+)\)", body()) if not link.startswith("https://")]
    assert links
    for link in links:
        if link.startswith("#"):
            assert link[1:] in anchors, link
        else:
            assert (RUNBOOK.parent / link).is_file(), link


def test_it_covers_the_set_up_and_names_the_repository_of_the_page():
    text = commands()
    for command in (
        "./terraform.sh --env prod foundations plan",
        "./terraform.sh --env prod foundations apply",
        "terraform apply -refresh-only",
        "terraform output website_dns",
    ):
        assert command in text, command
    assert "https://github.com/nuccio/linkcast-website" in body()


def test_it_enables_the_apis_of_the_code():
    code = (ROOT / "infra" / "terraform" / "prod" / "website.tf").read_text(encoding="utf-8")
    apis = set(re.findall(r'"([a-z]+\.googleapis\.com)"', code))
    assert apis == set(re.findall(r"[a-z]+\.googleapis\.com", commands()))


def test_it_takes_the_site_and_the_domains_from_the_local_file():
    for name in ("WEBSITE_SITE_ID", "WEBSITE_DOMAIN", "WEBSITE_REDIRECT_DOMAINS"):
        assert name in body(), name
    assert "https://${WEBSITE_DOMAIN}/" in commands()
    # zsh does not split an unquoted variable: the list is split with tr.
    assert """echo "$WEBSITE_REDIRECT_DOMAINS" | tr ',' '\\n' | while read -r name""" in commands()
    # No host of the website is written (#309).
    hosts = set(re.findall(r"https?://([^/\s)`\"']+)", body()))
    assert hosts <= {"console.firebase.google.com", "github.com", "${WEBSITE_DOMAIN}", "${name}"}


def test_a_block_that_loads_the_values_starts_in_the_checkout():
    for block in runbook.bash_blocks(body()):
        if "source config/" in block:
            assert block.startswith("cd ~/Dev/LinkCast\n"), block
