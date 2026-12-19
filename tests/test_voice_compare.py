"""Checks of scouting/voice-compare: chunking, the ElevenLabs plan choice, the cost maths, the key handling.

No network, no gcloud, no real credentials: the scripts are loaded from their files and fed fake data.
"""

import importlib.util
import json
import urllib.error
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FOLDER = REPO_ROOT / "scouting" / "voice-compare"


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"voice_compare_{name}", FOLDER / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


samples = load("samples")
costs = load("costs")


def fake_mp3(seconds: float) -> bytes:
    """MPEG-2 layer III frames of 32 kbit/s at 22.05 kHz: 104 bytes and 576 samples a frame."""
    frames = round(seconds * 22050 / 576)
    return (bytes([0xFF, 0xF3, 0x40, 0x00]) + bytes(100)) * frames


# --- chunking ---------------------------------------------------------------------------------


def test_sample_text_is_one_chunk_under_every_limit():
    text = (FOLDER / "sample-text.txt").read_text(encoding="utf-8").strip()
    assert 500 < len(text) < 700
    assert text.endswith(".")
    for limit in (samples.CHIRP_CHUNK_BYTES, samples.GEMINI_CHUNK_BYTES, samples.ELEVENLABS_CHUNK_BYTES):
        assert samples.chunks_of(text, limit) == [text]


def test_long_text_is_cut_at_sentences_within_the_byte_limit():
    sentence = "This is a sentence that is long enough to fill the buffer a little. "
    text = (sentence * 200).strip()
    pieces = samples.chunks_of(text, samples.GEMINI_CHUNK_BYTES)
    assert len(pieces) > 1
    assert all(len(p.encode("utf-8")) <= samples.GEMINI_CHUNK_BYTES for p in pieces)
    assert all(p.endswith(".") for p in pieces)
    assert " ".join(pieces).split() == text.split()


def test_multibyte_text_stays_within_the_byte_limit():
    text = ("Perch\u00e9 \u00e8 cos\u00ec pi\u00f9 \u00e8 l\u00e0. " * 400).strip()  # accented letters take two bytes
    assert all(len(p.encode("utf-8")) <= 3900 for p in samples.chunks_of(text, 3900))


# --- the ElevenLabs API plans --------------------------------------------------------------------


def test_free_plan_only_when_it_covers_the_volume():
    assert costs.eleven_cost(8_000, 0.08, 2)[:2] == (0.0, "Free")
    cost, label, _ = costs.eleven_cost(11_000, 0.08, 2)  # Free holds 10,000: Starter, 6 USD
    assert (cost, label) == (6.0, "Starter")


def test_the_cheaper_of_a_covering_plan_and_a_smaller_plan_plus_extra():
    # 1,238,000 characters: Pro covers them for 99 USD; Starter + 1,163,000 extra would be 99.04 USD
    cost, label, extra = costs.eleven_cost(1_238_000, 0.08, 2)
    assert (cost, label, extra) == (99.0, "Pro", 0.0)
    # 270,000 characters: Starter + 195,000 extra (21.60 USD) is cheaper than Creator (22 USD)
    cost, label, _ = costs.eleven_cost(270_000, 0.08, 2)
    assert cost == pytest.approx(21.6) and label.startswith("Starter")


def test_300k_characters_cost_24_usd_on_either_plan():
    # Creator includes 275,000 characters, so 300,000 is not covered: 22 + 25 x 0.08 = 24 USD, as Starter + 225,000 extra
    assert costs.eleven_cost(300_000, 0.08, 2)[0] == pytest.approx(24.0)
    assert costs.eleven_cost(275_000, 0.08, 2)[0] == pytest.approx(22.0)  # 22 USD only up to what Creator includes


@pytest.mark.parametrize("col, per_1k", [(2, 0.08), (3, 0.04)])
def test_the_choice_is_the_lowest_total_over_every_plan(col, per_1k):
    for chars in (1, 9_999, 10_001, 80_000, 270_000, 300_000, 700_000, 1_204_906, 2_000_000, 5_000_000, 20_000_000):
        expected = min(
            plan[1] + max(0, chars - plan[col]) / 1000 * per_1k
            for plan in costs.ELEVEN_PLANS if not (plan[0] == "Free" and chars > plan[col])
        )
        assert costs.eleven_cost(chars, per_1k, col)[0] == pytest.approx(expected)


def test_a_smaller_plan_plus_extra_beats_the_bigger_plan():
    # 1,204,906 characters: Starter + 1,129,906 extra at 0.08 per 1,000 is 96.39 USD, Pro is 99 USD
    cost, label, extra = costs.eleven_cost(1_204_906, 0.08, 2)
    assert label == "Starter + 1,129,906 extra characters"
    assert extra == pytest.approx(1_129_906)
    assert cost == pytest.approx(6 + 1_129.906 * 0.08)
    assert cost < 99


def test_turbo_class_includes_twice_the_characters_at_half_the_price():
    v4 = costs.eleven_cost(150_000, 0.08, 2)[0]
    turbo = costs.eleven_cost(150_000, 0.04, 3)
    assert turbo[:2] == (6.0, "Starter")  # 150,000 are included in Starter for the Turbo class
    assert v4 > turbo[0]
    assert costs.ELEVEN_PLANS[0][3] == 2 * costs.ELEVEN_PLANS[0][2]


# --- the cost maths with the free tiers ------------------------------------------------------------


@pytest.fixture
def usage_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(costs, "OUT_DIR", tmp_path)
    monkeypatch.setattr(costs, "USAGE", tmp_path / "usage")
    (tmp_path / "usage").mkdir()
    (tmp_path / "chirp3hd.mp3").write_bytes(fake_mp3(40))  # 32 kbit/s: 4,000 bytes a second
    # one 10-minute episode and one 25-minute outlier, matched with translations of 8,000 and 9,000 bytes
    size = lambda minutes: int(minutes * 60 * 32000 / 8)  # noqa: E731
    (tmp_path / "usage" / "episodes.txt").write_text(
        f"{size(10)}  2026-12-01T10:00:00Z  gs://bucket/dev/aaa.mp3\n{size(25)}  2026-12-01T11:00:00Z  gs://bucket/dev/bbb.mp3\n"
        "TOTAL: 2 objects\n",
        encoding="utf-8",
    )
    (tmp_path / "usage" / "translations.txt").write_text(
        "8000  2026-12-01T10:00:00Z  gs://pipe/dev/translation/aaa\n9000  2026-12-01T11:00:00Z  gs://pipe/dev/translation/bbb\n",
        encoding="utf-8",
    )
    return tmp_path


def test_usage_inputs_drop_the_outlier_and_count_it(usage_folder):
    inputs = costs.usage_inputs()
    assert inputs["episodes"] == 2 and inputs["outliers"] == 1 and inputs["matched"] == 1
    assert inputs["mean_minutes"] == pytest.approx(10)
    assert inputs["mean_chars"] == 8000 + costs.BRIEF_CHARS_EXTRA
    assert inputs["outlier_minutes_share"] == pytest.approx(25 / 35)


def test_usage_is_none_without_the_listings(tmp_path, monkeypatch):
    monkeypatch.setattr(costs, "USAGE", tmp_path / "usage")
    assert costs.usage_inputs() is None


def test_chirp_free_tier_and_gemini_without_one(usage_folder):
    result = costs.compute()
    mean = result["inputs"]["mean_chars"]
    five = result["models"]["chirp3hd"]["scenarios"]["5 a day (150 a month)"]
    assert five["chars"] == pytest.approx(150 * mean)
    assert five["cost"] == pytest.approx((150 * mean - costs.CHIRP_FREE_CHARS) * costs.CHIRP_PER_CHAR)
    two = result["models"]["chirp3hd"]["scenarios"]["2 a day (60 a month)"]
    assert 60 * mean < costs.CHIRP_FREE_CHARS and two["cost"] == 0  # the free tier covers it
    flash = result["models"]["gemini25flash"]["scenarios"]["2 a day (60 a month)"]
    assert flash["cost"] > 0  # Gemini-TTS has no free tier
    assert result["models"]["gemini25flash"]["free_tier"] == 0
    assert result["models"]["chirp3hd"]["free_tier"] == costs.CHIRP_FREE_CHARS


def test_gemini_cost_follows_the_token_prices(usage_folder):
    result = costs.compute()
    row = result["models"]["gemini31flash"]["scenarios"]["5 a day (150 a month)"]
    text_price, audio_price = costs.GEMINI["gemini31flash"]
    expected = (row["chars"] / costs.TEXT_CHARS_PER_TOKEN / 1e6 * text_price
                + row["minutes"] * 60 * costs.AUDIO_TOKENS_PER_SECOND / 1e6 * audio_price)
    assert row["cost"] == pytest.approx(expected)
    assert "no sample" in result["models"]["gemini31flash"]["ratio_source"]  # only Chirp has a sample here


def test_prices_carry_their_dates():
    assert costs.PRICES_FROM == "2027-01-01" and costs.PRICE_READ == "2026-12-19"
    catalog_text = json.dumps(costs.catalog.__doc__ or "")
    assert catalog_text is not None
    assert costs.GEMINI["gemini38flash"] == (1.00, 18.0)  # the price from 1 January 2027


# --- credentials: the key is never printed -----------------------------------------------------------


def test_missing_elevenlabs_key_stops_without_printing_anything_about_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(samples, "ELEVENLABS_ENV", tmp_path / "missing.env")
    with pytest.raises(SystemExit) as stop:
        samples.elevenlabs_headers()
    assert "configuration is missing" in str(stop.value)
    assert "xi-api-key" not in str(stop.value) and "ELEVENLABS_API_KEY" not in str(stop.value)
    assert capsys.readouterr().out == ""


def test_a_failed_request_never_shows_the_key(tmp_path, monkeypatch, capsys):
    env = tmp_path / "elevenlabs.env"
    env.write_text("ELEVENLABS_API_KEY=sk_secret_value_123\n", encoding="utf-8")
    monkeypatch.setattr(samples, "ELEVENLABS_ENV", env)
    monkeypatch.setattr(samples.time, "sleep", lambda s: None)
    sent = {}

    def fake_urlopen(request, timeout=0):
        sent["headers"] = dict(request.header_items())
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(samples.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(SystemExit) as stop:
        samples.post("https://api.elevenlabs.io/v1/x", {"text": "x"}, headers=samples.elevenlabs_headers, raw=True)
    assert "sk_secret_value_123" not in str(stop.value)
    assert "sk_secret_value_123" not in capsys.readouterr().out
    assert sent["headers"]["Xi-api-key"] == "sk_secret_value_123"  # the key goes in the header only
    assert "sk_secret_value_123" not in samples.TTS_URL + samples.ELEVENLABS_URL


def test_google_needs_gcloud_login_and_a_project(monkeypatch):
    monkeypatch.setitem(samples.AUTH, "mode", "")
    monkeypatch.setitem(samples.AUTH, "project", "")
    with pytest.raises(SystemExit):
        samples.google_headers()


def test_bearer_token_goes_in_the_authorization_header(monkeypatch):
    monkeypatch.setitem(samples.AUTH, "mode", "gcloud")
    monkeypatch.setitem(samples.AUTH, "project", "my-project")
    monkeypatch.setattr(samples, "bearer_token", lambda: "fake-token")
    assert samples.google_headers() == {"Authorization": "Bearer fake-token", "X-Goog-User-Project": "my-project"}


# --- retries, skipped files, the output folder -----------------------------------------------------------


class FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


@pytest.mark.parametrize("failure", [
    urllib.error.HTTPError("u", 429, "Too Many", {}, None),
    urllib.error.HTTPError("u", 503, "Unavailable", {}, None),
    ConnectionResetError(),
])
def test_post_retries_rate_limits_server_errors_and_network_errors(monkeypatch, failure):
    monkeypatch.setattr(samples.time, "sleep", lambda s: None)
    calls = []

    def fake_urlopen(request, timeout=0):
        calls.append(1)
        if len(calls) < 3:
            raise failure
        return FakeResponse(b'{"ok": true}')

    monkeypatch.setattr(samples.urllib.request, "urlopen", fake_urlopen)
    assert samples.post("https://example.test", {}, headers=lambda: {}) == {"ok": True}
    assert len(calls) == 3


def test_post_does_not_retry_a_client_error(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout=0):
        calls.append(1)
        raise urllib.error.HTTPError("u", 403, "Forbidden", {}, None)

    monkeypatch.setattr(samples.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(SystemExit):
        samples.post("https://example.test", {}, headers=lambda: {})
    assert len(calls) == 1


def test_synth_skips_done_files_and_cached_chunks(tmp_path, monkeypatch):
    (tmp_path / "chirp3hd.mp3").write_bytes(b"already done")
    calls = []

    def fake_jobs(providers, prompt, voice_id):
        for name in ("chirp3hd", "gemini25flash"):
            yield name, "mp3", 4500, lambda t, n=name: calls.append(n) or b"audio-" + n.encode()

    monkeypatch.setattr(samples, "jobs", fake_jobs)
    samples.synth("google", "Una frase.", "prompt", "voice", tmp_path)
    assert calls == ["gemini25flash"]
    assert (tmp_path / "chirp3hd.mp3").read_bytes() == b"already done"
    assert (tmp_path / "gemini25flash.mp3").read_bytes() == b"audio-gemini25flash"
    (tmp_path / "gemini25flash.mp3").unlink()  # the chunk is cached: no second request
    samples.synth("google", "Una frase.", "prompt", "voice", tmp_path)
    assert calls == ["gemini25flash"]


def test_output_folder_cannot_be_inside_the_repository(tmp_path):
    with pytest.raises(SystemExit):
        samples.check_out_dir(REPO_ROOT / "scouting" / "voice-compare" / "out")
    with pytest.raises(SystemExit):
        samples.check_out_dir(REPO_ROOT)
    assert samples.check_out_dir(tmp_path) == tmp_path.resolve()
    assert samples.DEFAULT_OUT_DIR == FOLDER / "results"  # git-ignored, see tests/test_gitignore.py
    assert samples.check_out_dir(samples.DEFAULT_OUT_DIR) == (FOLDER / "results").resolve()


def test_requests_have_the_expected_shape():
    chirp = samples.request_body("Ciao.", None, None)
    assert "prompt" not in chirp["input"] and chirp["voice"]["name"] == samples.CHIRP_VOICE
    gemini = samples.request_body("Ciao.", "gemini-2.5-pro-tts", "style")
    assert gemini["input"]["prompt"] == "style" and gemini["voice"]["modelName"] == "gemini-2.5-pro-tts"
    names = {name for name, *_ in samples.jobs("all", "style", "voice")}
    assert names == {"chirp3hd", "gemini25flash", "gemini25pro", "gemini31flash", "gemini38flash", "gemini38flashlite",
                     "el-v3", "el-multilingual2", "el-flash25", "el-v4"}
    assert {name for name, *_ in samples.jobs("elevenlabs", "style", "voice")} == {"el-v3", "el-multilingual2", "el-flash25", "el-v4"}


def test_page_is_built_from_fake_data_and_has_no_network_reference(usage_folder, monkeypatch):
    monkeypatch.setenv("VOICE_COMPARE_DIR", str(usage_folder))  # page.py and costs.py read it when loaded
    page = load("page")
    page.main()
    html = (usage_folder / "compare.html").read_text(encoding="utf-8")
    assert "<script" in html and "http://" not in html.replace("http://www.w3.org", "")
    assert "src=\"http" not in html and "href=\"http" not in html
