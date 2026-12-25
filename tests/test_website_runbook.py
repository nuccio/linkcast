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
        "terraform init ",
        "terraform plan ",
        "terraform apply prod.tfplan",
        "terraform output website_dns",
    ):
        assert command in text, command
    assert "https://github.com/nuccio/linkcast-website" in body()


def test_it_enables_the_apis_of_the_code_and_names_every_domain():
    code = (ROOT / "infra" / "terraform" / "prod" / "website.tf").read_text(encoding="utf-8")
    apis = set(re.findall(r'"([a-z]+\.googleapis\.com)"', code))
    assert apis == set(re.findall(r"[a-z]+\.googleapis\.com", commands()))
    for domain in ("linkcast.it", "www.linkcast.it", "linkcast.online", "linkcast.org"):
        assert f'"{domain}"' in code and domain in body()


def test_a_block_that_loads_the_values_starts_in_the_checkout():
    for block in runbook.bash_blocks(body()):
        if "source config/" in block:
            assert block.startswith("cd ~/Dev/LinkCast\n"), block
