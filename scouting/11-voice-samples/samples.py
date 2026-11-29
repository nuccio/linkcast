"""Make one short MP3 sample per Italian Text-to-Speech voice (#11).

Translates a short original English text into Italian with Cloud Translation
(v2), then synthesizes it with every it-IT voice through the synchronous
`synthesizeSpeech`, which accepts the restricted scouting API key and returns
the audio directly, so nothing is written to the bucket. Episodes will use
Long Audio Synthesis: the voice chosen here still has to be tried there.

Writes samples/<voice>.mp3, samples/text.txt and samples/index.html (a page
with one player per voice) next to this script. The samples folder is ignored
by git.

The key is read by this script only, from ~/.config/linkcast/scouting.env
(see "API key for scouting" in scouting/README.md), sent only in the
X-Goog-Api-Key header and never printed.

    python3 -I samples.py
"""

import base64
import html
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ENV_FILE = Path.home() / ".config" / "linkcast" / "scouting.env"
OUT = Path(__file__).resolve().parent / "samples"
TRANSLATE_URL = "https://translation.googleapis.com/language/translate/v2"
TTS_BASE = "https://texttospeech.googleapis.com/v1"

# Original text written for these samples, not taken from any article: it has
# a number, a name, a quotation and a question, to hear how each voice reads them.
SAMPLE = (
    "On Tuesday, 3 December, the city library opened a new reading room. "
    "\"We wanted a quiet place for everyone,\" said the director, Anna Ricci. "
    "The room has 120 seats and stays open until ten in the evening. "
    "Will it be enough for the students during the exams?"
)


def fail(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def load_key() -> str:
    if not ENV_FILE.is_file():
        fail("the scouting configuration file is missing")
    for line in ENV_FILE.read_text().splitlines():
        if line.strip().startswith("GOOGLE_API_KEY="):
            key = line.split("=", 1)[1].strip().strip('"').strip("'")
            if key:
                return key
    fail("GOOGLE_API_KEY is not set in the scouting configuration file")
    return ""


def call(method: str, url: str, key: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("X-Goog-Api-Key", key)
    if data is not None:
        request.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace").replace(key, "<redacted>")
        try:
            err = json.loads(detail).get("error", {})
            detail = f"{err.get('status')}: {err.get('message')}"
        except ValueError:
            pass
        raise RuntimeError(f"HTTP {error.code}: {re.sub(r'[0-9]{6,}', '<number>', detail)}") from None


def main() -> None:
    key = load_key()
    OUT.mkdir(exist_ok=True)
    try:
        translated = call(
            "POST", TRANSLATE_URL, key, {"q": [SAMPLE], "source": "en", "target": "it", "format": "text"}
        )["data"]["translations"][0]["translatedText"]
    except RuntimeError as error:
        fail(f"translation failed: {error}")
    text = html.unescape(translated)
    (OUT / "text.txt").write_text(text + "\n")
    print(f"text: {len(text)} characters")

    voices = call("GET", f"{TTS_BASE}/voices?languageCode=it-IT", key).get("voices", [])
    rows, failures = [], []
    for voice in sorted(voices, key=lambda v: v["name"]):
        name, gender = voice["name"], voice.get("ssmlGender", "")
        body = {
            "input": {"text": text},
            "voice": {"languageCode": "it-IT", "name": name},
            "audioConfig": {"audioEncoding": "MP3"},
        }
        try:
            audio = call("POST", f"{TTS_BASE}/text:synthesize", key, body)["audioContent"]
        except RuntimeError as error:
            failures.append(name)
            print(f"{name}: failed, {error}")
            continue
        (OUT / f"{name}.mp3").write_bytes(base64.b64decode(audio))
        family = name.split("-")[2]
        rows.append((family, name, gender))
        print(f"{name}: ok")

    items = "\n".join(
        f"<tr><td>{html.escape(f)}</td><td>{html.escape(n)}</td><td>{html.escape(g.lower())}</td>"
        f"<td><audio controls preload=\"none\" src=\"{html.escape(n)}.mp3\"></audio></td></tr>"
        for f, n, g in rows
    )
    (OUT / "index.html").write_text(
        "<!doctype html><meta charset=\"utf-8\"><title>Italian voice samples</title>"
        "<style>body{font:15px system-ui;margin:16px}td{padding:4px 10px}"
        "audio{height:32px}</style>"
        f"<h1>Italian voice samples</h1><p>{html.escape(text)}</p>"
        f"<table><tr><th>Family</th><th>Voice</th><th>Gender</th><th></th></tr>{items}</table>\n"
    )
    print(f"{len(rows)} samples, {len(failures)} failures, in {OUT.name}/")


if __name__ == "__main__":
    main()
