"""Monthly cost of each model at LinkCast's real volume, with the free tiers.

Standard library only: python3 -I scouting/166-gemini-tts/costs.py

Inputs, two read-only listings that the maintainer makes with their own login (this script never
calls gcloud, and the files are never committed because they hold link ids):

- OUT_DIR/usage/episodes.txt: `gcloud storage ls -l "gs://$BUCKET_NAME/dev/*.mp3"`
- OUT_DIR/usage/translations.txt: `gcloud storage ls -l "gs://$PIPELINE_BUCKET/dev/translation/*"`

Method (the maintainer's rules):
1. Duration of an episode = MP3 size x 8 / bitrate. The bitrate is read from the frame header of
   a Chirp 3 HD MP3 already on disk (07-chirp3hd.mp3).
2. Episodes over 20 minutes are outliers: dropped from the mean, but counted, with their share of
   the total minutes (the pipeline does not cut long articles, so they are paid for).
3. No monthly volume is measured (less than a month of data): two scenarios are projected from the
   mean episode, 5 a day (DIGEST_MAX_ITEMS=5, 150 a month) and 2 a day (60 a month).
4. Characters per episode = the size in bytes of its Italian translation (matched by link id, the
   file name; bytes are close to characters in Italian, so approximate) + the brief, 615 characters.
5. Seconds per character of each model are measured on the brief 6 samples (the same 615
   characters); a model with no brief sample uses the Chirp 3 HD ratio, and the table says so.

Prices are the ones in force from 1 January 2027 (the Gemini 3.8 models are cheaper through 31
December 2026 and double after; nothing else has an announced change).

Writes OUT_DIR/costs.json and OUT_DIR/costs.html (used by compare.py), prints a Markdown table.
"""

import html
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = Path(os.environ.get("SAMPLES_DIR", Path.home() / "linkcast-scouting" / "166-gemini-tts"))
USAGE = OUT_DIR / "usage"
OUTLIER_MINUTES = 20
BRIEF_CHARS_EXTRA = 615  # the brief read before the article
SCENARIOS = {"5 a day (150 a month)": 150, "2 a day (60 a month)": 60}

# Official price lists, read on 2026-12-19.
CHIRP_PER_CHAR = 30 / 1_000_000  # https://cloud.google.com/text-to-speech/pricing
CHIRP_FREE_CHARS = 1_000_000  # per month, per billing account (dev, prod and scouting share it)
TEXT_CHARS_PER_TOKEN = 4  # rough; the text tokens cost almost nothing
AUDIO_TOKENS_PER_SECOND = 25
# name -> (USD per million text tokens, USD per million audio tokens); Gemini-TTS has no free tier
GEMINI = {
    "gemini25flash": (0.50, 10.0),
    "gemini25pro": (1.00, 20.0),
    "gemini25flashlite": (0.50, 10.0),  # same line of the price list as 2.5 Flash
    "gemini31flash": (1.00, 20.0),
    # from 1 January 2027 (through 31 December 2026: 0.50 and 9, and 0.50 and 6)
    "gemini38flash": (1.00, 18.0),
    "gemini38flashlite": (1.00, 12.0),
}
# https://elevenlabs.io/pricing/api (read 2026-12-19), monthly billing: plan, USD a month, characters included
# for the v4 class (v4, v3, Multilingual v2: 0.08 USD per 1,000 characters) and for the Turbo class (Flash, Turbo,
# v4 Turbo: 0.04 USD per 1,000 characters, half a credit per character). Extra characters are bought at the model's price.
ELEVEN_PLANS = [("Free", 0, 10_000, 20_000), ("Starter", 6, 75_000, 150_000), ("Creator", 22, 275_000, 550_000),
                ("Pro", 99, 1_238_000, 2_475_000), ("Scale", 299, 3_738_000, 7_475_000), ("Business", 990, 12_375_000, 24_750_000)]
# 1,000-character price and plan column of each ElevenLabs model of the comparison
ELEVEN_MODELS = {"el-v3": (0.08, 2), "el-multilingual2": (0.08, 2), "el-v4": (0.08, 2), "el-flash25": (0.04, 3)}
# The website plans (ElevenCreative: 30,000 / 121,000 / 600,000 / 1.8M / 6M credits) are not what the pipeline would use.
MODEL_NAMES = {
    "chirp3hd": "Chirp 3 HD", "gemini25flash": "gemini-2.5-flash-tts", "gemini25flashlite": "gemini-2.5-flash-lite-tts (preview)", "gemini25pro": "gemini-2.5-pro-tts",
    "gemini31flash": "gemini-3.1-flash-tts-preview", "gemini38flash": "gemini-3.8-flash-tts",
    "gemini38flashlite": "gemini-3.8-flash-lite-tts", "el-v3": "Eleven v3",
    "el-multilingual2": "Eleven Multilingual v2", "el-flash25": "Eleven Flash v2.5", "el-v4": "Eleven v4",
}

# Layer III tables: MPEG-1 (44.1/48/32 kHz, 1152 samples a frame) and MPEG-2 or 2.5 (half the rate, 576 samples)
_BITRATES = {
    3: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def mp3_info(path: Path) -> tuple[int, float]:
    """(bitrate of the first frame in bit/s, duration in seconds) of an MPEG layer III file."""
    data = path.read_bytes()
    pos = 0
    if data[:3] == b"ID3":
        pos = 10 + ((data[6] << 21) | (data[7] << 14) | (data[8] << 7) | data[9])
    first_bitrate, seconds = 0, 0.0
    while pos + 4 <= len(data):
        b = data[pos : pos + 4]
        if b[0] != 0xFF or (b[1] & 0xE0) != 0xE0:
            pos += 1
            continue
        version, layer = (b[1] >> 3) & 3, (b[1] >> 1) & 3
        bitrate_index, rate_index = b[2] >> 4, (b[2] >> 2) & 3
        if version == 1 or layer != 1 or bitrate_index in (0, 15) or rate_index == 3:
            pos += 1  # not a layer III frame
            continue
        mpeg1 = version == 3
        bitrate = _BITRATES[3 if mpeg1 else 2][bitrate_index] * 1000
        sample_rate = _RATES[version][rate_index]
        samples = 1152 if mpeg1 else 576
        first_bitrate = first_bitrate or bitrate
        pos += samples // 8 * bitrate // sample_rate + ((b[2] >> 1) & 1)
        seconds += samples / sample_rate
    if not first_bitrate:
        sys.exit(f"no MPEG audio frame in {path.name}")
    return first_bitrate, seconds


def audio_seconds(path: Path) -> float:
    """Duration of an MP3 (frame walk) or of a 16-bit mono WAV file (RIFF header)."""
    if path.suffix == ".wav":
        data = path.read_bytes()
        rate = int.from_bytes(data[24:28], "little")
        channels = int.from_bytes(data[22:24], "little")
        data_at = data.find(b"data")
        size = int.from_bytes(data[data_at + 4 : data_at + 8], "little")
        return min(size, len(data) - data_at - 8) / (rate * 2 * channels)
    return mp3_info(path)[1]


_LINE = re.compile(r"^\s*(\d+)\s+\S+\s+gs://\S+/([^/\s]+)\s*$")


def listing(path: Path) -> dict[str, int]:
    """link id (file name without extension) -> size in bytes, from `gcloud storage ls -l`."""
    sizes = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _LINE.match(line)
        if match:
            sizes[match[2].rsplit(".", 1)[0]] = int(match[1])
    return sizes


def load_samples():
    spec = importlib.util.spec_from_file_location("samples", HERE / "samples.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seconds_per_char(samples) -> tuple[dict[str, float], dict[str, str], int]:
    """Seconds of audio per character, per model, and where each ratio comes from."""
    chars = len(samples.brief_text())
    ratios, source = {}, {}
    for key in MODEL_NAMES:
        for extension in ("mp3", "wav"):
            path = OUT_DIR / f"brief06-{key}.{extension}"
            if path.exists():
                ratios[key], source[key] = audio_seconds(path) / chars, "brief 6 sample"
    chirp = OUT_DIR / "07-chirp3hd.mp3"
    if "chirp3hd" not in ratios:
        if not chirp.exists() or not (OUT_DIR / "text" / "07.it.txt").exists():
            sys.exit("need brief06-chirp3hd.mp3, or 07-chirp3hd.mp3 with text/07.it.txt")
        ratios["chirp3hd"] = mp3_info(chirp)[1] / len(samples.italian(7))
        source["chirp3hd"] = "article 7 Chirp 3 HD sample (no brief sample)"
    for key in MODEL_NAMES:
        if key not in ratios:
            ratios[key], source[key] = ratios["chirp3hd"], "Chirp 3 HD ratio (no brief sample)"
    return ratios, source, chars


def eleven_cost(chars: float, per_1k: float, col: int):
    """Cheapest way to buy chars a month: a plan that covers them, or a smaller plan plus extra characters at per_1k.
    Free is only an option when it covers the volume (non-commercial, and library voices are not usable on it).
    Returns (USD, label, extra characters billed)."""
    best = None
    for plan in ELEVEN_PLANS:
        name, usd_month, included = plan[0], plan[1], plan[col]
        if name == "Free" and chars > included:
            continue
        extra = max(0.0, chars - included)
        cost = usd_month + extra / 1000 * per_1k
        if best is None or cost < best[0]:
            best = (cost, name + (f" + {extra:,.0f} extra characters" if extra else ""), extra)
    return best


def usage_inputs() -> dict | None:
    """The averages of the real dev episodes, or None while the two listings are not there."""
    episodes_file, translations_file = USAGE / "episodes.txt", USAGE / "translations.txt"
    if not (episodes_file.exists() and translations_file.exists()):
        return None
    bitrate, _ = mp3_info(OUT_DIR / "07-chirp3hd.mp3")
    episodes, translations = listing(episodes_file), listing(translations_file)
    minutes = {i: size * 8 / bitrate / 60 for i, size in episodes.items()}
    kept = {i: m for i, m in minutes.items() if m <= OUTLIER_MINUTES}
    outliers = {i: m for i, m in minutes.items() if m > OUTLIER_MINUTES}
    matched = [i for i in kept if i in translations]
    if not kept or not matched:
        sys.exit("no episode left after the outliers, or no episode matches a translation by link id")
    return {
        "episodes": len(episodes), "outliers": len(outliers), "bitrate_kbps": bitrate // 1000,
        "outlier_minutes_share": sum(outliers.values()) / sum(minutes.values()),
        "mean_minutes": sum(kept.values()) / len(kept),
        "mean_chars": sum(translations[i] + BRIEF_CHARS_EXTRA for i in matched) / len(matched),
        "matched": len(matched), "mean_minutes_all": sum(minutes.values()) / len(minutes),
        "brief_chars": len(load_samples().brief_text()),
    }


def compute() -> dict:
    inputs = usage_inputs()
    if inputs is None:
        sys.exit(f"missing listings in {USAGE}: episodes.txt and translations.txt (see the docstring)")
    mean_chars = inputs["mean_chars"]
    ratios, source, _ = seconds_per_char(load_samples())
    models = {}
    for key, name in MODEL_NAMES.items():
        spc = ratios[key]
        row = {"name": name, "ratio_source": source[key], "seconds_per_char": spc, "scenarios": {}}
        for label, n in SCENARIOS.items():
            chars = n * mean_chars
            seconds = chars * spc
            if key == "chirp3hd":
                billed = max(0, chars - CHIRP_FREE_CHARS) * CHIRP_PER_CHAR
                cost, plan = billed, ""
            elif key in GEMINI:
                text_price, audio_price = GEMINI[key]
                billed = (chars / TEXT_CHARS_PER_TOKEN / 1e6 * text_price
                          + seconds * AUDIO_TOKENS_PER_SECOND / 1e6 * audio_price)
                cost, plan = billed, ""
            else:
                per_1k, col = ELEVEN_MODELS[key]
                cost, plan, billed = eleven_cost(chars, per_1k, col)
            row["scenarios"][label] = {"minutes": seconds / 60, "chars": chars, "billed": billed, "cost": cost, "plan": plan}
        free = CHIRP_FREE_CHARS if key == "chirp3hd" else 0 if key in GEMINI else ELEVEN_PLANS[0][ELEVEN_MODELS[key][1]]
        row["free_tier"] = free
        row["free_stop_episodes"] = free / mean_chars
        models[key] = row
    return {"inputs": inputs, "models": models}


PRICE_READ = "2026-12-19"  # date the price lists were read
PRICES_FROM = "2027-01-01"  # the prices of the page are the ones in force from this date
GOOGLE_PRICES = "https://cloud.google.com/text-to-speech/pricing"
ELEVEN_PRICES = "https://elevenlabs.io/pricing"  # website plans (ElevenCreative), not used by the pipeline
_GEMINI_FREE = "none: Gemini-TTS has no free tier"
_EL_FREE = "Free API plan: 10,000 characters of the v4 class (20,000 of the Turbo class) a month; non-commercial use only (Terms of Service of 2026-10-09); Voice Library voices, MarcoTrox included, cannot be used through the API on Free"
_EL_NOTE = ["Priced with the API plans of https://elevenlabs.io/pricing/api (monthly billing, read 2026-12-19); annual billing gives two months free. The cheaper of a plan that covers the volume and a smaller plan plus extra characters is shown. The website plans (ElevenCreative) are not used by the pipeline.",
            "The 615 credits charged for the brief come from the website or the connector, not from the API."]
# key -> provider, kind, limits per request, free tier terms, notes
DETAILS = {
    "chirp3hd": ("Google", "chirp", "5,000 bytes of text (the pipeline sends 4,500)", "1,000,000 characters a month per billing account; dev, prod and scouting share it", ["Today's voice of the pipeline."]),
    "gemini25flash": ("Google", "gemini", "4,000 bytes of text + 4,000 bytes of prompt; about 655 s of audio", _GEMINI_FREE, []),
    "gemini25pro": ("Google", "gemini", "4,000 bytes of text + 4,000 bytes of prompt; about 655 s of audio", _GEMINI_FREE, []),
    "gemini25flashlite": ("Google", "gemini", "see the Gemini-TTS page", _GEMINI_FREE, ["Preview. Only a Google demo exists, no sample of our text."]),
    "gemini31flash": ("Google", "gemini", "8,192 input tokens, 16,384 output tokens", _GEMINI_FREE, ["Preview."]),
    "gemini38flash": ("Google", "gemini", "not stated on the generate-speech page", _GEMINI_FREE,
                      ["Preview. Not on the Cloud Text-to-Speech API: it is on the Gemini platform API (aiplatform.googleapis.com).",
                       "Price change: 0.50 / 9 USD per million text / audio tokens through 31 December 2026, 1.00 / 18 USD from 1 January 2027 (the figure used here)."]),
    "gemini38flashlite": ("Google", "gemini", "not stated on the generate-speech page", _GEMINI_FREE,
                          ["Preview. Gemini platform API, like 3.8 Flash. Google suggests it as the replacement of 3.1 Flash.",
                           "Price change: 0.50 / 6 USD through 31 December 2026, 1.00 / 12 USD from 1 January 2027 (the figure used here)."]),
    "el-v3": ("ElevenLabs", "eleven", "5,000 characters", _EL_FREE, _EL_NOTE),
    "el-multilingual2": ("ElevenLabs", "eleven", "10,000 characters; no language_code", _EL_FREE, _EL_NOTE),
    "el-flash25": ("ElevenLabs", "eleven", "40,000 characters", _EL_FREE, _EL_NOTE + ["Turbo class through the API: 0.04 USD per 1,000 characters, half a credit per character, and the plans include twice the characters."]),
    "el-v4": ("ElevenLabs", "eleven", "100,000 characters; through the Text to Dialogue API", _EL_FREE, _EL_NOTE),
}


def catalog() -> dict:
    """Everything the comparison page needs: the usage averages (or None), the rate of each model, its limits and terms."""
    ratios, source, _ = seconds_per_char(load_samples())
    models = []
    for key, name in MODEL_NAMES.items():
        provider, kind, limits, free_terms, notes = DETAILS[key]
        model = {
            "key": key, "name": name, "provider": provider, "kind": kind, "limits": limits, "free_terms": free_terms,
            "notes": list(notes), "spc": ratios[key], "spc_source": source[key],
        }
        if kind == "chirp":
            model.update(per_char=CHIRP_PER_CHAR, free_chars=CHIRP_FREE_CHARS, basis=f"{CHIRP_PER_CHAR * 1e6:.0f} USD per million characters, from {PRICES_FROM}")
        elif kind == "gemini":
            text_price, audio_price = GEMINI[key]
            model.update(text_price=text_price, audio_price=audio_price, free_chars=0,
                         basis=f"{text_price:.2f} USD per million text tokens in, {audio_price:g} USD per million audio tokens out (25 a second), from {PRICES_FROM}")
        else:
            per_1k, col = ELEVEN_MODELS[key]
            model.update(free_chars=ELEVEN_PLANS[0][col], per_1k=per_1k, plan_col=col,
                         basis=f"API price {per_1k} USD per 1,000 characters; cheapest of a plan covering the volume and a smaller plan plus extra characters")
        if source[key].startswith("Chirp"):
            model["notes"].append("No brief 6 sample yet: the minutes use the Chirp 3 HD seconds per character.")
        models.append(model)
    models.append({
        "key": "el-previews", "name": "ElevenLabs library voice previews", "provider": "ElevenLabs", "kind": "none",
        "limits": "n/a", "free_terms": _EL_FREE, "spc": None, "spc_source": "n/a", "free_chars": 0,
        "basis": "n/a: the page does not say which model made these previews",
        "notes": ["Five Italian voice previews from the ElevenLabs Italian page; the model is not stated, so no cost is computed."],
    })
    return {
        "price_read": PRICE_READ, "prices_from": PRICES_FROM, "usage": usage_inputs(), "models": models,
        "eleven_plans": [{"name": n, "usd": u, "v4": a, "turbo": b} for n, u, a, b in ELEVEN_PLANS],
        "text_chars_per_token": TEXT_CHARS_PER_TOKEN, "audio_tokens_per_second": AUDIO_TOKENS_PER_SECOND,
        "links": {"Google Cloud Text-to-Speech prices": GOOGLE_PRICES, "ElevenLabs website plans (not used by the pipeline)": ELEVEN_PRICES,
                  "ElevenLabs API prices": "https://elevenlabs.io/pricing/api",
                  "ElevenLabs Terms of Service": "https://elevenlabs.io/terms-of-use"},
    }


def usd(v: float) -> str:
    return f"{v:.2f} USD"


FREE_TEXT = {
    "chirp3hd": "1,000,000 characters a month, per billing account (dev, prod and scouting share it)",
    "gemini": "none",
    "el": "Free API plan: 10,000 characters (20,000 for Flash), non-commercial only; library voices not usable",
}


def table_rows(result: dict) -> list[list[str]]:
    rows = []
    for key, m in result["models"].items():
        kind = "chirp3hd" if key == "chirp3hd" else "gemini" if key in GEMINI else "el"
        cells = [m["name"], m["ratio_source"]]
        scen = list(m["scenarios"].values())
        cells.append(" / ".join(f"{s['minutes']:.0f}" for s in scen))
        cells.append(" / ".join(f"{s['chars']:,.0f}" for s in scen))
        cells.append(FREE_TEXT[kind])
        if kind == "el":
            cells.append(" / ".join(f"{s['billed']:,.0f} extra characters" for s in scen))
            cells.append(" / ".join(f"{usd(s['cost'])} ({s['plan']})" for s in scen))
        else:
            cells.append(" / ".join(usd(s["billed"]) for s in scen))
            cells.append(" / ".join(usd(s["cost"]) for s in scen))
        stop = m["free_stop_episodes"]
        cells.append(f"{stop:.1f} episodes a month ({stop / 30:.1f} a day)" if m["free_tier"] else "no free tier")
        rows.append(cells)
    return rows


HEADERS = ["Model", "Seconds per character from", "Minutes a month", "Characters a month", "Free tier",
           "Billed above the free tier", "Monthly cost", "Free tier stops at"]


def render(result: dict) -> tuple[str, str]:
    i = result["inputs"]
    scenarios = " and ".join(SCENARIOS)
    lines = [
        f"{i['episodes']} dev episodes listed, {i['outliers']} over {OUTLIER_MINUTES} minutes (outliers: "
        f"{i['outlier_minutes_share']:.0%} of all minutes), MP3 bitrate {i['bitrate_kbps']} kbit/s.",
        f"Mean of the others: {i['mean_minutes']:.1f} minutes and about {i['mean_chars']:,.0f} characters per episode "
        f"(translation bytes of {i['matched']} matched episodes + {i['brief_chars']} for the brief; bytes are close to characters in Italian).",
        f"Mean with the outliers: {i['mean_minutes_all']:.1f} minutes. Scenarios, projected from the mean episode: {scenarios}. "
        "In each cell the first figure is 5 a day, the second 2 a day.",
    ]
    rows = table_rows(result)
    md = "\n".join(f"- {line}" for line in lines) + "\n\n| " + " | ".join(HEADERS) + " |\n| " + " | ".join("---" for _ in HEADERS) + " |\n"
    md += "\n".join("| " + " | ".join(r) + " |" for r in rows) + "\n"
    page = "<h2>Monthly cost at LinkCast's volume</h2><ul>" + "".join(f"<li>{html.escape(line)}</li>" for line in lines) + "</ul>"
    page += "<table><tr>" + "".join(f"<th>{html.escape(h)}" for h in HEADERS) + "</tr>"
    page += "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    return md, page


def main() -> None:
    result = compute()
    md, page = render(result)
    (OUT_DIR / "costs.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    (OUT_DIR / "costs.html").write_text(page, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
