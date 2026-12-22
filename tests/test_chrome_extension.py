"""The Chrome extension of #243: its JavaScript tests, its package and its runbook."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXTENSION = ROOT / "chrome-extension"
JS_TESTS = ROOT / "tests" / "chrome_extension"


def test_javascript_tests():
    node = shutil.which("node")
    if node is None:
        # Never skipped silently in CI.
        assert not os.environ.get("CI"), "node is required to test the Chrome extension"
        pytest.skip("node is not installed")
    files = sorted(str(path) for path in JS_TESTS.glob("*.test.mjs"))
    assert files
    result = subprocess.run([node, "--test", *files], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


def extension_files():
    return sorted(path for path in EXTENSION.rglob("*") if path.is_file())


def test_manifest_has_only_the_permissions_of_the_issue():
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert sorted(manifest["permissions"]) == ["activeTab", "storage"]
    assert manifest["optional_host_permissions"] == ["https://*/*"]
    for key in ("host_permissions", "optional_permissions", "content_scripts", "externally_connectable",
                "web_accessible_resources", "content_security_policy"):
        assert key not in manifest, key


def test_the_files_the_extension_names_exist():
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    named = [
        manifest["background"]["service_worker"],
        manifest["action"]["default_popup"],
        manifest["options_page"],
        manifest["icons"]["128"],
        manifest["action"]["default_icon"]["128"],
    ]
    for page in EXTENSION.glob("*.html"):
        named += re.findall(r'(?:src|href)="([^"]+)"', page.read_text(encoding="utf-8"))
    for name in named:
        assert (EXTENSION / name).is_file(), name


@pytest.mark.parametrize("name", ["popup", "options"])
def test_each_page_has_the_elements_its_script_looks_for(name):
    page = (EXTENSION / f"{name}.html").read_text(encoding="utf-8")
    script = (EXTENSION / f"{name}.js").read_text(encoding="utf-8")
    wanted = set(re.findall(r'getElementById\("([^"]+)"\)', script))
    if name == "options":
        wanted |= {"settings", "entry-url", "token", "remove", "status"}
    assert wanted <= set(re.findall(r'id="([^"]+)"', page))


def test_the_icon_is_the_128_px_cover():
    cover = ROOT / "assets" / "cover-art" / "linkcast-cover-128.png"
    assert (EXTENSION / "icons" / "icon-128.png").read_bytes() == cover.read_bytes()


def test_no_file_holds_an_address_a_token_or_a_console_call_or_remote_code():
    for path in extension_files():
        if path.suffix == ".png":
            continue
        body = path.read_text(encoding="utf-8")
        assert "console." not in body, path.name
        assert not re.search(r"\.run\.app|cloudfunctions\.net", body), path.name
        assert not re.search(r"[A-Za-z0-9_\-]{32,}", body), path.name  # no long token-like value
        assert not re.search(r"(src|href|import|from)\s*=?\s*[\"']https?://", body), path.name


RUNBOOK = ROOT / "infra" / "chrome-extension.md"


def anchors(markdown):
    without_fences = re.sub(r"```.*?```", "", markdown, flags=re.S)
    headings = re.findall(r"^#{1,6} (.+)$", without_fences, flags=re.M)
    return {re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-") for h in headings}


def test_runbook_covers_the_life_of_the_extension():
    assert {"install", "settings", "update", "rotation", "removal"} <= {
        anchor.split("-", 2)[-1] for anchor in anchors(RUNBOOK.read_text(encoding="utf-8"))
    }


def test_runbook_holds_no_identifier_or_secret():
    body = RUNBOOK.read_text(encoding="utf-8")
    assert not re.search(r"https?://[^\s)`\"]*(\.run\.app|cloudfunctions\.net)", body)
    assert not re.search(r"projects/[a-z][a-z0-9-]{4,}", body)
    assert not re.search(r"\.iam\.gserviceaccount\.com", body)
    assert not re.search(r"[A-Za-z0-9_\-]{32,}", body)


def test_runbook_links_resolve():
    for target in re.findall(r"\]\(([^)\s]+)\)", RUNBOOK.read_text(encoding="utf-8")):
        if target.startswith(("http://", "https://")):
            continue
        file_part, _, anchor = target.partition("#")
        linked = (RUNBOOK.parent / file_part).resolve() if file_part else RUNBOOK
        assert linked.is_file(), target
        if anchor:
            assert anchor in anchors(linked.read_text(encoding="utf-8")), target


def test_the_sender_rotation_points_to_the_runbook():
    body = (ROOT / "infra" / "digest-sender.md").read_text(encoding="utf-8")
    assert "chrome-extension.md" in body.split("## Digest 8: Rotation")[1].split("\n## ")[0]
