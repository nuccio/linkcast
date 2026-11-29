"""Probe Long Audio Synthesis with the restricted scouting API key (#16).

Translates a short English sample into Italian with Cloud Translation (v2,
API key), then synthesizes it with Text-to-Speech Long Audio Synthesis into a
folder of the bucket, and polls the operation, printing the elapsed time and
`progress_percentage` each time it changes.

Configuration, read by this script only (see "API key for scouting" in
scouting/README.md), from ~/.config/linkcast/scouting.env:

    GOOGLE_API_KEY=...        restricted to Translation and Text-to-Speech
    PROJECT_ID=...            the GCP project id, as in setup.sh
    BUCKET_NAME=...           the bucket, as in setup.sh; output goes under scouting/

The script never prints the key, the project id or the bucket name: error
messages from the APIs are printed with long digit runs, gs:// URIs and the
project id replaced by placeholders.

Usage, standard library only:

    python3 -I probe.py --list-voices
    python3 -I probe.py --voice it-IT-Neural2-A --encoding LINEAR16

Long Audio Synthesis does not accept the API key alone: the service writes the
object as the caller, and a key-only caller is anonymous (tried on
2026-11-29, HTTP 403). With --gcloud-login the synthesis and the polling use
the access token of the current gcloud login instead. Only the maintainer runs
that mode, between `gcloud auth login` and `gcloud auth revoke --all`.
"""

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ENV_FILE = Path.home() / ".config" / "linkcast" / "scouting.env"
TRANSLATE_URL = "https://translation.googleapis.com/language/translate/v2"
TTS_BASE = "https://texttospeech.googleapis.com/v1"

# Original sample text written for this probe; repeated to reach a typical
# article length. Not taken from any article.
SAMPLE = (
    "Every morning a long list of links waits to be read, and most of them are "
    "never opened. A private podcast changes the habit: the articles become "
    "episodes, and they can be heard while walking, cooking or driving. The "
    "text of each page is extracted, translated and read by a synthetic voice. "
    "The result is not a radio programme, but a quiet way to keep up with "
    "what was saved for later. The voice has to be clear and calm, the pauses "
    "have to fall in the right places, and numbers, names and quotations have "
    "to be read without surprises. When an article is long, the listener "
    "wants to know how far the episode has come, and when it fails, the "
    "listener wants to know why, in plain words."
)

SECRET_VALUES: list[str] = []


def fail(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def load_config() -> dict[str, str]:
    if not ENV_FILE.is_file():
        fail("the scouting configuration file is missing")
    config = {}
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            config[key.strip()] = value.strip().strip('"').strip("'")
    for name in ("GOOGLE_API_KEY", "PROJECT_ID", "BUCKET_NAME"):
        if not config.get(name):
            fail(f"{name} is not set in the scouting configuration file")
    SECRET_VALUES.extend(
        [config["GOOGLE_API_KEY"], config["PROJECT_ID"], config["BUCKET_NAME"]]
    )
    return config


def redact(text: str) -> str:
    for value in SECRET_VALUES:
        text = text.replace(value, "<redacted>")
    text = re.sub(r"gs://[^\s\"']+", "gs://<redacted>", text)
    return re.sub(r"\d{6,}", "<number>", text)


AUTH: dict[str, str] = {}


def use_gcloud_login(project: str) -> None:
    token = subprocess.run(
        ["gcloud", "auth", "print-access-token"], capture_output=True, text=True, check=False
    ).stdout.strip()
    if not token:
        fail("no gcloud login: run gcloud auth login first")
    SECRET_VALUES.append(token)
    AUTH.update({"Authorization": f"Bearer {token}", "x-goog-user-project": project})


def call(method: str, url: str, key: str, body: dict | None = None, login: bool = False) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if login:
        for name, value in AUTH.items():
            request.add_header(name, value)
    else:
        request.add_header("X-Goog-Api-Key", key)
    if data is not None:
        request.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")
        try:
            err = json.loads(detail).get("error", {})
            detail = f"{err.get('status')}: {err.get('message')}"
        except ValueError:
            pass
        fail(f"HTTP {error.code} from {url.split('?')[0].split('/projects/')[0]}: {redact(detail)}")
    except urllib.error.URLError as error:
        fail(f"network error: {redact(str(error.reason))}")
    return {}


def list_voices(key: str) -> None:
    result = call("GET", f"{TTS_BASE}/voices?languageCode=it-IT", key)
    for voice in sorted(result.get("voices", []), key=lambda v: v["name"]):
        print(voice["name"], voice.get("ssmlGender", ""), voice.get("naturalSampleRateHertz", ""))


def translate(key: str, repeat: int) -> str:
    started = time.monotonic()
    result = call(
        "POST",
        TRANSLATE_URL,
        key,
        {"q": [SAMPLE] * repeat, "source": "en", "target": "it", "format": "text"},
    )
    parts = [t["translatedText"] for t in result["data"]["translations"]]
    text = "\n\n".join(parts)
    print(
        f"translation: {len(SAMPLE) * repeat} characters in, {len(text)} out, "
        f"{time.monotonic() - started:.1f} s"
    )
    return text


def synthesize(
    config: dict[str, str], text: str, voice: str, encoding: str, timeout: int, login: bool
) -> None:
    key = config["GOOGLE_API_KEY"]
    project = config["PROJECT_ID"]
    folder = f"gs://{config['BUCKET_NAME']}/scouting"
    extension = "wav" if encoding == "LINEAR16" else encoding.lower()
    object_name = f"16-progress/probe-{time.strftime('%Y%m%d-%H%M%S')}-{voice}.{extension}"
    body = {
        "input": {"text": text},
        "audioConfig": {"audioEncoding": encoding},
        "voice": {"languageCode": "it-IT", "name": voice},
        "outputGcsUri": f"{folder}/{object_name}",
    }
    started = time.monotonic()
    operation = call(
        "POST",
        f"{TTS_BASE}/projects/{project}/locations/global:synthesizeLongAudio",
        key,
        body,
        login,
    )
    print(f"synthesis started: {len(text)} characters, voice {voice}, {encoding}, object .../{object_name}")
    last = None
    while True:
        elapsed = time.monotonic() - started
        progress = operation.get("metadata", {}).get("progressPercentage", 0)
        if progress != last:
            print(f"{elapsed:7.1f} s  progress {progress}")
            last = progress
        if operation.get("done"):
            break
        if elapsed > timeout:
            fail(f"no result after {timeout} s")
        time.sleep(2)
        operation = call("GET", f"{TTS_BASE}/{operation['name']}", key, login=login)
    if "error" in operation:
        err = operation["error"]
        fail(f"synthesis failed: {err.get('code')} {redact(str(err.get('message')))}")
    print(f"done in {time.monotonic() - started:.1f} s")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--list-voices", action="store_true", help="list the it-IT voices and stop")
    parser.add_argument("--voice", default="it-IT-Neural2-A")
    parser.add_argument("--encoding", default="LINEAR16", help="LINEAR16, MP3, ...")
    parser.add_argument("--repeat", type=int, default=6, help="copies of the sample text")
    parser.add_argument("--timeout", type=int, default=900, help="seconds")
    parser.add_argument(
        "--gcloud-login", action="store_true", help="synthesize with the gcloud login (maintainer only)"
    )
    args = parser.parse_args()
    config = load_config()
    if args.list_voices:
        list_voices(config["GOOGLE_API_KEY"])
        return
    if args.gcloud_login:
        use_gcloud_login(config["PROJECT_ID"])
    text = translate(config["GOOGLE_API_KEY"], args.repeat)
    synthesize(config, text, args.voice, args.encoding, args.timeout, args.gcloud_login)


if __name__ == "__main__":
    main()
