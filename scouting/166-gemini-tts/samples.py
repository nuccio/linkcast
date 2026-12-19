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


def post(url: str, body: dict, auth=None, raw: bool = False):
    """POST JSON with the credentials in a header; retry rate limits and server errors."""
    data = json.dumps(body).encode("utf-8")
    for attempt in range(4):
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json", **(auth or auth_headers)()},
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                return response.read() if raw else json.load(response)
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


ELEVENLABS_ENV = Path.home() / ".config" / "linkcast" / "elevenlabs.env"
ELEVENLABS_URL = "https://api.elevenlabs.io/v1"
DIGEST = REPO / "scripts" / "digests" / "2026-12-07.md"
BRIEF_NUMBER = 6
# A public Italian library voice of Phase 1 (MarcoTrox, narration); override with --voice-id.
ELEVENLABS_VOICE_ID = "W71zT1VwIFFx3mMGH2uZ"
# name, model_id, accepts language_code, endpoint kind (v4 is served by Text to Dialogue only)
ELEVENLABS_MODELS = [
    ("el-v3", "eleven_v3", True, "speech"),
    ("el-multilingual2", "eleven_multilingual_v2", False, "speech"),
    ("el-flash25", "eleven_flash_v2_5", True, "speech"),
    ("el-v4", "eleven_v4", True, "dialogue"),
]
PROMPTS_IT = HERE / "prompts_it.txt"  # the Italian style prompt, kept apart: Italian text


def elevenlabs_headers() -> dict:
    key = ""
    try:
        for line in ELEVENLABS_ENV.read_text(encoding="utf-8").splitlines():
            name, _, value = line.strip().partition("=")
            if name.strip() == "ELEVENLABS_API_KEY":
                key = value.strip().strip("'\"")
    except OSError:
        pass
    if not key:
        sys.exit("cannot run: the ElevenLabs configuration is missing")
    return {"xi-api-key": key}


def brief_text() -> str:
    """Title then text of one brief of the digest, as the audio step builds its input; no link."""
    lines = DIGEST.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{BRIEF_NUMBER}. "))
    title = lines[start].split("[**", 1)[1].split("**]", 1)[0]
    return f"{title}.\n{lines[start + 1].strip()}"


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


GEMINI38_MODELS = [("gemini38flash", "gemini-3.8-flash-tts"), ("gemini38flashlite", "gemini-3.8-flash-lite-tts")]
GEMINI38_URL = "https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/publishers/google/models/{model}:generateContent"


def synthesize_gemini38(text: str, model: str, style: str) -> bytes:
    """Gemini 3.8 TTS is not on the Cloud Text-to-Speech API: it is on the Gemini platform API
    (generateContent). The prompt goes in speechMetadata.style; the answer is a WAV file by default."""
    if AUTH["mode"] == "key" or not AUTH["project"]:
        sys.exit("Gemini 3.8 needs --auth gcloud --project PROJECT_ID (it does not take the scouting key)")
    body = {
        "contents": [{"role": "user", "parts": [{"text": text, "speechMetadata": {"style": style}}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"voice": GEMINI_VOICE}},
        },
    }
    answer = post(GEMINI38_URL.format(project=AUTH["project"], model=model), body)
    try:
        return base64.b64decode(answer["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
    except (KeyError, IndexError, TypeError):
        sys.exit("the answer has no audio")


def request_body(text: str, model: str | None, prompt: str | None) -> dict:
    audio_config = {"audioEncoding": "MP3"}
    if model is None:
        voice = {"languageCode": "it-IT", "name": CHIRP_VOICE}
        return {"input": {"text": text}, "voice": voice, "audioConfig": audio_config}
    voice = {"languageCode": "it-IT", "name": GEMINI_VOICE, "modelName": model}
    return {"input": {"text": text, "prompt": prompt}, "voice": voice, "audioConfig": audio_config}


def synthesize(text: str, model: str | None, prompt: str | None) -> bytes:
    return base64.b64decode(post(TTS_URL, request_body(text, model, prompt))["audioContent"])


FILTER = {"articles": None, "only": None}  # --articles 7,6 and --only host,chirp3hd (substrings of the sample name)


def jobs():
    for name, model, prompt_key, numbers in SAMPLES:
        if FILTER["only"] and not any(part in name for part in FILTER["only"]):
            continue
        for number in numbers:
            if FILTER["articles"] and number not in FILTER["articles"]:
                continue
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
    if AUTH["mode"] != "key":
        for _, model in GEMINI38_MODELS:
            try:
                print(f"{model}: ok, {len(synthesize_gemini38(sentence, model, PROMPTS['plain']))} bytes")
            except SystemExit as exc:
                print(f"{model}: {exc}")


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


def brief(providers: str, voice_id: str) -> None:
    """One Italian brief, the same text for every model, one MP3 per model: brief<N>-<name>.mp3."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    text = brief_text()
    prompt = PROMPTS_IT.read_text(encoding="utf-8").strip()
    print(f"brief {BRIEF_NUMBER}: {len(text)} characters, {len(text.encode())} bytes")
    jobs_ = []
    if providers in ("google", "all"):
        for name, model in (
            ("chirp3hd", None),
            ("gemini25flash", "gemini-2.5-flash-tts"),
            ("gemini25pro", "gemini-2.5-pro-tts"),
            ("gemini31flash", "gemini-3.1-flash-tts-preview"),
        ):
            jobs_.append((name, "mp3", lambda m=model: synthesize(text, m, prompt)))
        for name, model in GEMINI38_MODELS:
            jobs_.append((name, "wav", lambda m=model: synthesize_gemini38(text, m, prompt)))
    if providers in ("elevenlabs", "all"):
        for name, model_id, language, kind in ELEVENLABS_MODELS:
            jobs_.append((name, "mp3", lambda m=model_id, lang=language, k=kind: elevenlabs(text, voice_id, m, lang, k)))
    for name, extension, make in jobs_:
        target = OUT_DIR / f"brief{BRIEF_NUMBER:02d}-{name}.{extension}"
        if target.exists():
            continue
        try:
            target.write_bytes(make())
            print(f"wrote {target}")
        except SystemExit as exc:  # one model refused must not stop the others
            print(f"{name}: skipped, {exc}")


def elevenlabs(text: str, voice_id: str, model_id: str, language: bool, kind: str) -> bytes:
    query = "?output_format=mp3_44100_128"
    if kind == "dialogue":
        body = {"inputs": [{"text": text, "voice_id": voice_id}], "model_id": model_id}
        url = f"{ELEVENLABS_URL}/text-to-dialogue{query}"
    else:
        body = {"text": text, "model_id": model_id}
        url = f"{ELEVENLABS_URL}/text-to-speech/{voice_id}{query}"
    if language:
        body["language_code"] = "it"
    return post(url, body, auth=elevenlabs_headers, raw=True)


COMMANDS = {"plan": plan, "probe": probe, "translate": translate_articles, "synth": synth, "brief": brief}

if __name__ == "__main__":
    args = sys.argv[1:]
    usage = (
        f"usage: samples.py {'|'.join(COMMANDS)} [--auth gcloud|stdin --project PROJECT_ID]"
        " [--providers google|elevenlabs|all] [--voice-id ID] [--articles 7,6] [--only host,chirp3hd]"
    )
    command = args.pop(0) if args and not args[0].startswith("--") else ""
    providers, voice_id = "all", ELEVENLABS_VOICE_ID
    while args:
        flag = args.pop(0)
        if flag == "--auth" and args and args[0] in ("gcloud", "stdin"):
            AUTH["mode"] = args.pop(0)
        elif flag == "--project" and args:
            AUTH["project"] = args.pop(0)
        elif flag == "--providers" and args and args[0] in ("google", "elevenlabs", "all"):
            providers = args.pop(0)
        elif flag == "--voice-id" and args:
            voice_id = args.pop(0)
        elif flag == "--articles" and args:
            FILTER["articles"] = {int(n) for n in args.pop(0).split(",")}
        elif flag == "--only" and args:
            FILTER["only"] = args.pop(0).split(",")
        else:
            sys.exit(usage)
    if command == "brief":
        brief(providers, voice_id)
    elif command in COMMANDS:
        COMMANDS[command]()
    else:
        sys.exit(usage)
