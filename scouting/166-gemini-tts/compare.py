"""Build compare.html: one row per model, with its cost, its limit and an audio player.

Standard library only: python3 -I scouting/166-gemini-tts/compare.py

Reads the audio files that are already on disk, in OUT_DIR (default
~/linkcast-scouting/166-gemini-tts, override with SAMPLES_DIR):

- public/google/ and public/elevenlabs/: demos that the providers publish on their own pages
  without an account (the sources are in README.md); downloaded by hand, never run.
- <article>-<sample>.mp3: our own synthesis of the same Italian article text (samples.py synth).

and writes OUT_DIR/compare.html, which refers to them with relative paths. Nothing is uploaded
and the page is outside the repository. Prices: official lists of 2026-12-19 (Google) and
2026-12-19 (ElevenLabs), a 10-minute episode is about 9,000 characters.
"""

import html
import os
from pathlib import Path

OUT_DIR = Path(os.environ.get("SAMPLES_DIR", Path.home() / "linkcast-scouting" / "166-gemini-tts"))

# model key -> (provider, model, cost of a 10-minute episode in USD, request limit)
MODELS = {
    "chirp3hd": ("Google", "Chirp 3 HD", "0.27", "5,000 bytes of text"),
    "gemini25flash": ("Google", "gemini-2.5-flash-tts", "0.15", "4,000 bytes text + 4,000 prompt; about 655 s of audio"),
    "gemini25pro": ("Google", "gemini-2.5-pro-tts", "0.30", "4,000 bytes text + 4,000 prompt; about 655 s of audio"),
    "gemini31flash": ("Google", "gemini-3.1-flash-tts-preview", "0.30", "8,192 input tokens, 16,384 output tokens"),
    "gemini-flash-lite": ("Google", "Gemini 2.5 Flash-Lite TTS (preview)", "0.15", "see the Gemini-TTS page"),
    "el-v4": ("ElevenLabs", "Eleven v4", "0.72", "100,000 characters"),
    "el-v4turbo": ("ElevenLabs", "Eleven v4 Turbo", "0.36", "not stated on the models page"),
    "el-v3": ("ElevenLabs", "Eleven v3", "0.72", "5,000 characters"),
    "el-multilingual2": ("ElevenLabs", "Eleven Multilingual v2", "0.72", "10,000 characters"),
    "el-flash25": ("ElevenLabs", "Eleven Flash v2.5", "0.36", "40,000 characters"),
    "el-unknown": ("ElevenLabs", "not stated (voice library preview)", "0.36 to 0.72, depends on the model", "depends on the model"),
}

# file path (relative to OUT_DIR) -> (model key, voice, language, source)
PUBLIC = {
    "public/google/chirp3-hd-sadachbia.wav": ("chirp3hd", "Sadachbia", "not stated", "Google docs demo (chirp3-hd page)"),
    "public/google/gemini-3p1-flash-callirrhoe.wav": ("gemini31flash", "Callirrhoe", "not stated", "Google docs demo (gemini-tts page)"),
    "public/google/gemini-tts-flash-kore-fast.wav": ("gemini25flash", "Kore, fast", "not stated", "Google docs demo (gemini-tts page)"),
    "public/google/gemini-tts-flash-lite-aoede-elated.wav": ("gemini-flash-lite", "Aoede, elated", "not stated", "Google docs demo (gemini-tts page)"),
    "public/google/gemini-tts-pro-callirhoe-amused.wav": ("gemini25pro", "Callirrhoe, amused", "not stated", "Google docs demo (gemini-tts page)"),
    "public/elevenlabs/marcotrox.mp3": ("el-unknown", "MarcoTrox", "Italian", "ElevenLabs Italian page, voice preview"),
    "public/elevenlabs/marco.mp3": ("el-unknown", "Marco", "Italian", "ElevenLabs Italian page, voice preview"),
    "public/elevenlabs/carmelo-la-rosa.mp3": ("el-unknown", "Carmelo La Rosa", "Italian", "ElevenLabs Italian page, voice preview"),
    "public/elevenlabs/antonio-farina.mp3": ("el-unknown", "Antonio Farina", "Italian", "ElevenLabs Italian page, voice preview"),
    "public/elevenlabs/chris-basetta.mp3": ("el-unknown", "Chris Basetta", "Italian", "ElevenLabs Italian page, voice preview"),
}

# models with no public sample at all, listed so that the page says so
NO_SAMPLE = ["el-v4", "el-v4turbo", "el-v3", "el-multilingual2", "el-flash25"]

BRIEF_KEYS = {
    "chirp3hd": "chirp3hd", "gemini25flash": "gemini25flash", "gemini25pro": "gemini25pro",
    "gemini31flash": "gemini31flash", "el-v3": "el-v3", "el-multilingual2": "el-multilingual2",
    "el-flash25": "el-flash25", "el-v4": "el-v4",
}

OWN_PREFIX = {
    "chirp3hd": "chirp3hd", "gemini25flash-host": "gemini25flash", "gemini25pro-host": "gemini25pro",
    "gemini31flash-host": "gemini31flash", "gemini25pro-journalist": "gemini25pro", "gemini25pro-plain": "gemini25pro",
}


SPEEDS = (1, 1.25, 1.5, 1.75, 2)
SPEED_SELECT = (
    '<select class="{cls}" title="speed">'
    + "".join(f'<option value="{v}">{v}&times;</option>' for v in SPEEDS)
    + "</select>"
)
# Inline script, nothing from the network. The top selector sets every player and every row
# selector; a row selector sets its own player; a player that starts takes its row's speed.
# preservesPitch stays at its default (true), so the voice does not change pitch.
SCRIPT = """<script>
const rows = [...document.querySelectorAll('tr')].filter(r => r.querySelector('audio'));
function setSpeed(row, v) { const a = row.querySelector('audio'); row.querySelector('select').value = v; a.defaultPlaybackRate = a.playbackRate = Number(v); }
document.getElementById('all').addEventListener('change', e => rows.forEach(r => setSpeed(r, e.target.value)));
rows.forEach(r => {
  r.querySelector('select').addEventListener('change', e => setSpeed(r, e.target.value));
  r.querySelector('audio').addEventListener('play', () => setSpeed(r, r.querySelector('select').value));
});
</script>"""


def row(provider, model, voice, language, source, cost, limit, audio):
    cells = [provider, model, voice, language, source, f"{cost} USD" if cost[0].isdigit() else cost, limit]
    player = (
        f'<audio controls preload="none" src="{html.escape(audio)}"></audio> {SPEED_SELECT.format(cls="row")}'
        if audio
        else "<em>no public sample</em>"
    )
    own = " class=own" if source.startswith("our ") else ""
    return f"<tr{own}>" + "".join(f"<td>{html.escape(c)}</td>" for c in cells) + f"<td>{player}</td></tr>"


def main() -> None:
    rows = []
    for path, (key, voice, language, source) in PUBLIC.items():
        if (OUT_DIR / path).exists():
            provider, model, cost, limit = MODELS[key]
            rows.append(row(provider, model, voice, language, source, cost, limit, path))
    for key in NO_SAMPLE:
        provider, model, cost, limit = MODELS[key]
        rows.append(row(provider, model, "-", "Italian supported", "no public demo found", cost, limit, ""))
    for mp3 in sorted(OUT_DIR.glob("brief*.mp3")):
        key = BRIEF_KEYS.get(mp3.stem.partition("-")[2])
        if key:
            provider, model, cost, limit = MODELS[key]
            voice = "MarcoTrox (library)" if provider == "ElevenLabs" else "Sadachbia"
            rows.insert(0, row(provider, model, voice, "Italian", "our text, brief 6 of the digest", cost, limit, mp3.name))
    for mp3 in sorted(OUT_DIR.glob("[0-9][0-9]-*.mp3")):
        number, _, sample = mp3.stem.partition("-")
        key = OWN_PREFIX.get(sample)
        if key:
            provider, model, cost, limit = MODELS[key]
            voice = "Sadachbia" + ("" if sample == "chirp3hd" else f", prompt {sample.rsplit('-', 1)[-1]}")
            rows.insert(0, row(provider, model, voice, "Italian", f"our article text, article {number}", cost, limit, mp3.name))
    costs_file = OUT_DIR / "costs.html"  # made by costs.py once the usage listings are there
    costs = costs_file.read_text(encoding="utf-8") if costs_file.exists() else ""
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Gemini-TTS and ElevenLabs: samples</title>
<style>body{{font:14px system-ui;margin:1.5em}}table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:4px 8px;vertical-align:top}}
tr.own{{background:#eef7ee}}th{{background:#eee}}</style>
<h1>Gemini-TTS and ElevenLabs: cost, limit and sample</h1>
<p>Green rows: our own Italian article text, the same text for every model, so they compare like for like. The other rows are demos
that the providers publish on their own pages: different texts, voices and (for Google) a language that is not stated, so they
show the voice, not the model on our text. Cost: a 10-minute episode, about 9,000 characters, from the official price lists of 2026-12-19.</p>
{costs}
<p><label>Speed of all players: {SPEED_SELECT.format(cls="top").replace('class="top"','id="all"')}</label></p>
<table><tr><th>Provider<th>Model<th>Voice<th>Language<th>Source of the sample<th>Cost, 10 min<th>Limit per request<th>Audio</tr>
{chr(10).join(rows)}</table>
{SCRIPT}</html>"""
    (OUT_DIR / "compare.html").write_text(page, encoding="utf-8")
    print(f"wrote {OUT_DIR / 'compare.html'} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
