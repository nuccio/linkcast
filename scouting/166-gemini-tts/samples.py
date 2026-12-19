"""Synthesize the Italian samples of scouting issue #166: Chirp 3 HD against Gemini-TTS.

Standard library only. Run from anywhere:

    python3 -I scouting/166-gemini-tts/samples.py plan
    python3 -I scouting/166-gemini-tts/samples.py probe
    python3 -I scouting/166-gemini-tts/samples.py translate
    python3 -I scouting/166-gemini-tts/samples.py synth

With `--auth gcloud` (or `--auth stdin`, the token on standard input) the script uses the
maintainer's own login instead of the scouting key: a bearer token in the Authorization header
only, and `--project PROJECT_ID` as the quota project. No key is read in that case. The token is
never printed, never put in a URL and never written to a file.

The API key is read from ~/.config/linkcast/scouting.env by this script only and is sent in
the X-Goog-Api-Key header only (scouting/README.md). Nothing about the key is ever printed.
Articles come from scouting/test-pages/data/ (local, ignored by git); the Italian text, the
MP3 chunks and the samples are written to OUT_DIR, outside git. Finished requests are cached
there, so a second run does not pay twice.
"""

import base64
import importlib.util
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DATA = REPO / "scouting" / "test-pages" / "data"
OUT_DIR = Path(os.environ.get("SAMPLES_DIR", Path.home() / "linkcast-scouting" / "166-gemini-tts"))
ENV_FILE = Path.home() / ".config" / "linkcast" / "scouting.env"

TRANSLATE_URL = "https://translation.googleapis.com/language/translate/v2"
TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"

CHIRP_VOICE = "it-IT-Chirp3-HD-Sadachbia"
GEMINI_VOICE = "Sadachbia"
GEMINI_CHUNK_BYTES = 3900  # the limit is 4,000 bytes for the text field
CHIRP_CHUNK_BYTES = 4500  # TTS_CHUNK_BYTES of the pipeline
TRANSLATE_CHUNK_BYTES = 5000  # TRANSLATE_CHUNK_BYTES of the pipeline

# Article number -> bytes of English text kept (cut at a paragraph). The long one gives several chunks.
ARTICLES = {7: 4000, 6: 7500, 2: 15000}

PROMPTS = {
    "host": (
        "Read this as a calm, engaging podcast host narrating an article in Italian for a curious "
        "listener. Natural Italian intonation, rhythm that follows the meaning of each sentence, "
        "short pauses between ideas, warm but not theatrical."
    ),
    "journalist": (
        "You are a radio journalist reading an in-depth feature in Italian. Clear and steady pace, "
        "stress the key terms, let the pitch fall at the end of statements and rise slightly on "
        "questions, brief pauses at paragraph breaks."
    ),
    "plain": "Read the following text aloud in Italian, naturally.",
}

# name, model (None = Chirp 3 HD), prompt key, article numbers
SAMPLES = [
    ("chirp3hd", None, None, [7, 6, 2]),
    ("gemini25flash-host", "gemini-2.5-flash-tts", "host", [7, 6, 2]),
    ("gemini25pro-host", "gemini-2.5-pro-tts", "host", [7, 6, 2]),
    ("gemini31flash-host", "gemini-3.1-flash-tts-preview", "host", [7, 6, 2]),
    ("gemini25pro-journalist", "gemini-2.5-pro-tts", "journalist", [7, 6]),
    ("gemini25pro-plain", "gemini-2.5-pro-tts", "plain", [7, 6]),
]


def load_chunker():
    spec = importlib.util.spec_from_file_location("linkcast_text", REPO / "src/linkcast/pipeline/text.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.chunk_text


chunk_text = load_chunker()


def api_key() -> str:
    key = ""
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            name, _, value = line.strip().partition("=")
            if name.strip() == "GOOGLE_API_KEY":
                key = value.strip().strip("'\"")
    except OSError:
        pass
    if not key:
        sys.exit("cannot run: the scouting configuration is missing")
    return key


AUTH = {"mode": "key", "project": "", "stdin_token": ""}


def bearer_token() -> str:
    if AUTH["mode"] == "stdin":
        if not AUTH["stdin_token"]:
            AUTH["stdin_token"] = sys.stdin.readline().strip()
        token = AUTH["stdin_token"]
    else:  # a fresh token for each request: it lives an hour, a run can be longer
        try:
            token = subprocess.run(
                ["gcloud", "auth", "print-access-token"],
                capture_output=True, text=True, timeout=60, check=True,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            token = ""
    if not token:
        sys.exit("cannot run: no access token (is gcloud logged in?)")
    return token


def auth_headers() -> dict:
    if AUTH["mode"] == "key":
        return {"X-Goog-Api-Key": api_key()}
    headers = {"Authorization": f"Bearer {bearer_token()}"}
    if AUTH["project"]:
        headers["X-Goog-User-Project"] = AUTH["project"]
    return headers


def post(url: str, body: dict) -> dict:
    """POST JSON with the credentials in a header; retry rate limits and server errors."""
    data = json.dumps(body).encode("utf-8")
    for attempt in range(4):
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json", **auth_headers()},
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 503) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            try:
                error = json.load(exc).get("error", {})
            except ValueError:
                error = {}
            sys.exit(f"request failed: HTTP {exc.code} {error.get('status', '')}: {str(error.get('message', ''))[:300]}")
        except OSError as exc:  # connection reset, timeout, DNS: retried like a 429 or a 5xx
            if attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            sys.exit(f"request failed: {type(reason).__name__}")
    sys.exit("request failed after retries")


def english_text(number: int) -> tuple[str, str]:
    article = json.loads((DATA / f"{number:02d}.json").read_text(encoding="utf-8"))
    title = article["title"]
    paragraphs = [p for p in article["paragraphs"] if p.strip() != title.strip()]
    kept, size = [], 0
    for paragraph in paragraphs:
        size += len(paragraph.encode("utf-8")) + 1
        if kept and size > ARTICLES[number]:
            break
        kept.append(paragraph)
    return title, "\n".join(kept)


def italian_path(number: int) -> Path:
    return OUT_DIR / "text" / f"{number:02d}.it.txt"


def translate_articles() -> None:
    (OUT_DIR / "text").mkdir(parents=True, exist_ok=True)
    for number in ARTICLES:
        path = italian_path(number)
        if path.exists():
            continue
        title, text = english_text(number)
        pieces = [title] + chunk_text(text, TRANSLATE_CHUNK_BYTES)
        translated = []
        for piece in pieces:  # one request per piece, as the translation step does
            result = post(TRANSLATE_URL, {"q": piece, "target": "it", "format": "text"})
            translated.append(result["data"]["translations"][0]["translatedText"])
        path.write_text(translated[0] + "\n" + "\n".join(translated[1:]), encoding="utf-8")
        print(f"translated article {number}: {len(pieces)} requests")


def italian(number: int) -> str:
    """Title then text, as the audio step builds its input."""
    title, _, text = italian_path(number).read_text(encoding="utf-8").partition("\n")
    return f"{title.strip()}.\n{text}"


def request_body(text: str, model: str | None, prompt: str | None) -> dict:
    audio_config = {"audioEncoding": "MP3"}
    if model is None:
        voice = {"languageCode": "it-IT", "name": CHIRP_VOICE}
        return {"input": {"text": text}, "voice": voice, "audioConfig": audio_config}
    voice = {"languageCode": "it-IT", "name": GEMINI_VOICE, "modelName": model}
    return {"input": {"text": text, "prompt": prompt}, "voice": voice, "audioConfig": audio_config}


def synthesize(text: str, model: str | None, prompt: str | None) -> bytes:
    return base64.b64decode(post(TTS_URL, request_body(text, model, prompt))["audioContent"])


def jobs():
    for name, model, prompt_key, numbers in SAMPLES:
        for number in numbers:
            limit = CHIRP_CHUNK_BYTES if model is None else GEMINI_CHUNK_BYTES
            yield name, model, PROMPTS.get(prompt_key), number, limit


def plan() -> None:
    translated = all(italian_path(n).exists() for n in ARTICLES)
    total_requests = total_bytes = 0
    for name, model, prompt, number, limit in jobs():
        if not translated:
            print(f"{name:24} article {number:02d}: translate first to count chunks")
            continue
        chunks = chunk_text(italian(number), limit)
        total_requests += len(chunks)
        total_bytes += sum(len(c.encode()) for c in chunks)
        print(f"{name:24} article {number:02d}: {len(chunks)} requests, {sum(len(c.encode()) for c in chunks)} bytes")
    if translated:
        print(f"total: {total_requests} synthesis requests, {total_bytes} bytes of text")


def probe() -> None:
    """One short request per model (the first sentence of article 7), to see whether the key can use it."""
    translate_articles()
    sentence = italian(7).split(". ")[0][:200]
    for model in (None, "gemini-2.5-flash-tts", "gemini-2.5-pro-tts", "gemini-3.1-flash-tts-preview"):
        audio = synthesize(sentence, model, None if model is None else PROMPTS["plain"])
        print(f"{model or CHIRP_VOICE}: ok, {len(audio)} bytes")


def synth() -> None:
    (OUT_DIR / "chunks").mkdir(parents=True, exist_ok=True)
    for name, model, prompt, number, limit in jobs():
        target = OUT_DIR / f"{number:02d}-{name}.mp3"
        if target.exists():
            continue
        pieces = []
        for index, chunk in enumerate(chunk_text(italian(number), limit)):
            cached = OUT_DIR / "chunks" / f"{number:02d}-{name}-{index:02d}.mp3"
            if not cached.exists():
                cached.write_bytes(synthesize(chunk, model, prompt))
            pieces.append(cached.read_bytes())
        target.write_bytes(b"".join(pieces))  # plain concatenation, as the audio step does
        print(f"wrote {target} ({len(pieces)} chunks)")


COMMANDS = {"plan": plan, "probe": probe, "translate": translate_articles, "synth": synth}

if __name__ == "__main__":
    args = sys.argv[1:]
    usage = f"usage: samples.py {'|'.join(COMMANDS)} [--auth gcloud|stdin --project PROJECT_ID]"
    command = args.pop(0) if args and not args[0].startswith("--") else ""
    while args:
        flag = args.pop(0)
        if flag == "--auth" and args and args[0] in ("gcloud", "stdin"):
            AUTH["mode"] = args.pop(0)
        elif flag == "--project" and args:
            AUTH["project"] = args.pop(0)
        else:
            sys.exit(usage)
    if command not in COMMANDS:
        sys.exit(usage)
    COMMANDS[command]()
