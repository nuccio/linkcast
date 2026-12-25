"""Checks on the runbook of the website (``infra/website.md``, #291)."""

import json
import re
from pathlib import Path

import test_infra_runbook as runbook

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = ROOT / "infra" / "website.md"
SITE = json.loads((ROOT / "website" / "firebase.json").read_text(encoding="utf-8"))["hosting"]["site"]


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


def test_it_covers_the_first_set_up_the_deploy_and_the_way_back():
    text = commands()
    for command in (
        "terraform init ",
        "terraform plan ",
        "terraform apply prod.tfplan",
        "terraform output website_dns",
        "firebase login",
        "./website-deploy.sh --dry-run\n",
        "./website-deploy.sh\n",
        "./website-ctl.sh status\n",
        "./website-ctl.sh stop\n",
        "./website-ctl.sh start\n",
        f'firebase hosting:clone "{SITE}@${{VERSION}}" {SITE}:live',
    ):
        assert command in text, command


def test_it_enables_the_apis_of_the_code_and_names_every_domain():
    code = (ROOT / "infra" / "terraform" / "prod" / "website.tf").read_text(encoding="utf-8")
    apis = set(re.findall(r'"([a-z]+\.googleapis\.com)"', code))
    assert apis == set(re.findall(r"[a-z]+\.googleapis\.com", commands()))
    for domain in ("linkcast.it", "www.linkcast.it", "linkcast.online", "linkcast.org"):
        assert f'"{domain}"' in code and domain in body()


def test_every_firebase_command_names_the_project():
    for line in commands().splitlines():
        if re.search(r"\bfirebase (?!login)", line):
            assert '--project "$PROJECT_ID"' in line, line


def test_a_block_that_loads_the_values_starts_in_the_checkout():
    for block in runbook.bash_blocks(body()):
        if "source config/" in block or "website/" in block:
            assert block.startswith("cd ~/Dev/LinkCast\n"), block


def test_the_version_to_return_to_is_not_read_from_the_clipboard():
    # Copying the block to paste would replace what the clipboard holds.
    assert "pbpaste" not in commands()
    asks = [block for block in runbook.bash_blocks(body()) if "read -r" in block]
    assert len(asks) == 1 and len(asks[0].strip().splitlines()) == 1
