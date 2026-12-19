"""Synthesize one Italian sample text with every model: Chirp 3 HD, Gemini-TTS, ElevenLabs.

Standard library only. Run from the repository root:

    python3 -I scouting/voice-compare/samples.py plan
    python3 -I scouting/voice-compare/samples.py synth --auth gcloud --project "$PROJECT_ID"
    python3 -I scouting/voice-compare/samples.py synth --providers elevenlabs

The text is `sample-text.txt` next to this script (a placeholder: replace it with your own) or the
file named by `--text`; the Gemini style prompt is `prompt-it.txt` or `--prompt`. One MP3 (WAV for
Gemini 3.8) per model is written to the output folder: by default
scouting/voice-compare/results (git-ignored), or `--out`. A file that already exists is skipped, and so is a chunk
already synthesized, so a second run never pays twice.

Credentials:
- Google: only the login of whoever runs the script, `--auth gcloud`. A fresh bearer token from
  `gcloud auth print-access-token` goes in the Authorization header of each request; `--project`
  is the quota project. No key, no token is printed, put in a URL or written to a file.
- ElevenLabs: no key exists in this project today. If one is created, it is saved in
  ~/.config/linkcast/elevenlabs.env (`ELEVENLABS_API_KEY=...`), read by this script only and sent in
  the xi-api-key header only. Without the file the ElevenLabs models are skipped.
"""

import base64
import importlib.util
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEFAULT_OUT_DIR = HERE / "results"  # ignored by git: generated audio, page and usage listings are never committed
ELEVENLABS_ENV = Path.home() / ".config" / "linkcast" / "elevenlabs.env"

TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
GEMINI38_URL = "https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/publishers/google/models/{model}:generateContent"
ELEVENLABS_URL = "https://api.elevenlabs.io/v1"

CHIRP_VOICE = "it-IT-Chirp3-HD-Sadachbia"
GEMINI_VOICE = "Sadachbia"
# A public Italian library voice (MarcoTrox, narration); override with --voice-id.
ELEVENLABS_VOICE_ID = "W71zT1VwIFFx3mMGH2uZ"
GEMINI_CHUNK_BYTES = 3900  # the limit is 4,000 bytes for the text field
CHIRP_CHUNK_BYTES = 4500  # TTS_CHUNK_BYTES of the pipeline
ELEVENLABS_CHUNK_BYTES = 4500  # under the 5,000 characters of v3, the smallest limit

# name, model (None = Chirp 3 HD), file extension
GOOGLE_MODELS = [
    ("chirp3hd", None, "mp3"),
    ("gemini25flash", "gemini-2.5-flash-tts", "mp3"),
    ("gemini25pro", "gemini-2.5-pro-tts", "mp3"),
    ("gemini31flash", "gemini-3.1-flash-tts-preview", "mp3"),
]
# Gemini 3.8 is not on the Cloud Text-to-Speech API: it is on the Gemini platform API (generateContent).
GEMINI38_MODELS = [("gemini38flash", "gemini-3.8-flash-tts"), ("gemini38flashlite", "gemini-3.8-flash-lite-tts")]
# name, model_id, accepts language_code, endpoint kind (v4 is served by Text to Dialogue only)
ELEVENLABS_MODELS = [
    ("el-v3", "eleven_v3", True, "speech"),
    ("el-multilingual2", "eleven_multilingual_v2", False, "speech"),
    ("el-flash25", "eleven_flash_v2_5", True, "speech"),
    ("el-v4", "eleven_v4", True, "dialogue"),
]


def load_chunker():
    spec = importlib.util.spec_from_file_location("linkcast_text", REPO / "src/linkcast/pipeline/text.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.chunk_text


chunk_text = load_chunker()


def chunks_of(text: str, limit: int) -> list[str]:
    """The pieces the text is sent in, as the audio step cuts them (at a sentence, within limit bytes)."""
    return chunk_text(text, limit)


AUTH = {"mode": "", "project": ""}


def bearer_token() -> str:
    """A fresh token for each request: it lives an hour, a run can be longer."""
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


def google_headers() -> dict:
    if AUTH["mode"] != "gcloud" or not AUTH["project"]:
        sys.exit("Google models need --auth gcloud --project PROJECT_ID")
    return {"Authorization": f"Bearer {bearer_token()}", "X-Goog-User-Project": AUTH["project"]}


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


def post(url: str, body: dict, headers=google_headers, raw: bool = False):
    """POST JSON with the credentials in a header; retry rate limits (429), server errors (5xx) and network errors."""
    data = json.dumps(body).encode("utf-8")
    for attempt in range(4):
        request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers()})
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                return response.read() if raw else json.load(response)
        except urllib.error.HTTPError as exc:
            if (exc.code == 429 or exc.code >= 500) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            try:
                error = json.load(exc).get("error", {})
            except ValueError:
                error = {}
            if not isinstance(error, dict):
                error = {}
            sys.exit(f"request failed: HTTP {exc.code} {error.get('status', '')}: {str(error.get('message', ''))[:300]}")
        except OSError as exc:  # connection reset, timeout, DNS
            if attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            sys.exit(f"request failed: {type(reason).__name__}")
    sys.exit("request failed after retries")


def request_body(text: str, model: str | None, prompt: str | None) -> dict:
    audio_config = {"audioEncoding": "MP3"}
    if model is None:
        return {"input": {"text": text}, "voice": {"languageCode": "it-IT", "name": CHIRP_VOICE}, "audioConfig": audio_config}
    voice = {"languageCode": "it-IT", "name": GEMINI_VOICE, "modelName": model}
    return {"input": {"text": text, "prompt": prompt}, "voice": voice, "audioConfig": audio_config}


def synthesize_google(text: str, model: str | None, prompt: str | None) -> bytes:
    return base64.b64decode(post(TTS_URL, request_body(text, model, prompt))["audioContent"])


def synthesize_gemini38(text: str, model: str, style: str) -> bytes:
    """The prompt goes in speechMetadata.style; the answer is a WAV file (24 kHz, 16 bit, mono)."""
    body = {
        "contents": [{"role": "user", "parts": [{"text": text, "speechMetadata": {"style": style}}]}],
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"voice": GEMINI_VOICE}}},
    }
    answer = post(GEMINI38_URL.format(project=AUTH["project"], model=model), body)
    try:
        return base64.b64decode(answer["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
    except (KeyError, IndexError, TypeError):
        sys.exit("the answer has no audio")


def synthesize_elevenlabs(text: str, voice_id: str, model_id: str, language: bool, kind: str) -> bytes:
    query = "?output_format=mp3_44100_128"
    if kind == "dialogue":
        body = {"inputs": [{"text": text, "voice_id": voice_id}], "model_id": model_id}
        url = f"{ELEVENLABS_URL}/text-to-dialogue{query}"
    else:
        body = {"text": text, "model_id": model_id}
        url = f"{ELEVENLABS_URL}/text-to-speech/{voice_id}{query}"
    if language:
        body["language_code"] = "it"
    return post(url, body, headers=elevenlabs_headers, raw=True)


def check_out_dir(out: Path) -> Path:
    """Audio is never committed: the output folder is outside the repository, or the ignored results/ folder."""
    out = out.expanduser().resolve()
    inside = out == REPO or REPO in out.parents
    if inside and out != DEFAULT_OUT_DIR.resolve() and DEFAULT_OUT_DIR.resolve() not in out.parents:
        sys.exit("the output folder must be outside the repository, or scouting/voice-compare/results")
    return out


def jobs(providers: str, prompt: str, voice_id: str):
    """(name, extension, limit in bytes, function that synthesizes one chunk) of every model of the providers."""
    if providers in ("google", "all"):
        for name, model, ext in GOOGLE_MODELS:
            limit = CHIRP_CHUNK_BYTES if model is None else GEMINI_CHUNK_BYTES
            yield name, ext, limit, lambda t, m=model: synthesize_google(t, m, None if m is None else prompt)
        for name, model in GEMINI38_MODELS:
            yield name, "wav", GEMINI_CHUNK_BYTES, lambda t, m=model: synthesize_gemini38(t, m, prompt)
    if providers in ("elevenlabs", "all"):
        for name, model_id, language, kind in ELEVENLABS_MODELS:
            yield name, "mp3", ELEVENLABS_CHUNK_BYTES, lambda t, m=model_id, lang=language, k=kind: synthesize_elevenlabs(t, voice_id, m, lang, k)


def plan(providers: str, text: str, prompt: str, voice_id: str) -> None:
    """What a run would send: requests and characters per model. Calls nothing."""
    total_requests = total_chars = 0
    for name, _, limit, _ in jobs(providers, prompt, voice_id):
        pieces = chunks_of(text, limit)
        total_requests += len(pieces)
        total_chars += sum(len(p) for p in pieces)
        print(f"{name:18} {len(pieces)} request(s), {sum(len(p) for p in pieces)} characters")
    print(f"total: {total_requests} requests, {total_chars} characters")


def synth(providers: str, text: str, prompt: str, voice_id: str, out: Path) -> None:
    (out / "chunks").mkdir(parents=True, exist_ok=True)
    for name, ext, limit, make in jobs(providers, prompt, voice_id):
        target = out / f"{name}.{ext}"
        if target.exists():
            continue
        try:
            chunks = chunks_of(text, limit)
            if ext == "wav" and len(chunks) > 1:  # checked before paying for any piece
                sys.exit("a text of several chunks cannot be joined as WAV: shorten the text for Gemini 3.8")
            pieces = []
            for index, chunk in enumerate(chunks):
                cached = out / "chunks" / f"{name}-{index:02d}.{ext}"
                if not cached.exists():
                    cached.write_bytes(make(chunk))
                pieces.append(cached.read_bytes())
            target.write_bytes(b"".join(pieces))  # plain concatenation of MP3 frames, as the audio step does
            print(f"wrote {target}")
        except SystemExit as exc:  # one model refused must not stop the others
            print(f"{name}: skipped, {exc}")


USAGE = (
    "usage: samples.py plan|synth [--auth gcloud --project PROJECT_ID] [--providers google|elevenlabs|all] "
    "[--text FILE] [--prompt FILE] [--voice-id ID] [--out DIR]"
)


def main(argv: list[str]) -> None:
    command = argv.pop(0) if argv and not argv[0].startswith("--") else ""
    providers, voice_id, out = "all", ELEVENLABS_VOICE_ID, DEFAULT_OUT_DIR
    text_path, prompt_path = HERE / "sample-text.txt", HERE / "prompt-it.txt"
    while argv:
        flag = argv.pop(0)
        if flag == "--auth" and argv and argv[0] == "gcloud":
            AUTH["mode"] = argv.pop(0)
        elif flag == "--project" and argv:
            AUTH["project"] = argv.pop(0)
        elif flag == "--providers" and argv and argv[0] in ("google", "elevenlabs", "all"):
            providers = argv.pop(0)
        elif flag == "--voice-id" and argv:
            voice_id = argv.pop(0)
        elif flag == "--text" and argv:
            text_path = Path(argv.pop(0))
        elif flag == "--prompt" and argv:
            prompt_path = Path(argv.pop(0))
        elif flag == "--out" and argv:
            out = Path(argv.pop(0))
        else:
            sys.exit(USAGE)
    if command not in ("plan", "synth"):
        sys.exit(USAGE)
    text = text_path.read_text(encoding="utf-8").strip()
    prompt = prompt_path.read_text(encoding="utf-8").strip()
    if command == "plan":
        plan(providers, text, prompt, voice_id)
    else:
        synth(providers, text, prompt, voice_id, check_out_dir(out))


if __name__ == "__main__":
    main(sys.argv[1:])
