# Scouting #166: Gemini-TTS for a more natural Italian reading

Question of [#166](https://github.com/nuccio/linkcast/issues/166): does Gemini-TTS give an Italian reading close to Gemini Live, at an acceptable cost per episode, and what would the audio step have to change? This branch is never merged into `main`.

## Paid calls (agreed before the first run)

`samples.py` (Python standard library, run with `python3 -I`) makes only these calls, all with the scouting key of [`scouting/README.md`](../README.md) in the `X-Goog-Api-Key` header:

| Step | API | Calls |
| --- | --- | --- |
| `translate` | Cloud Translation v2 `translate` (the NMT model that `translation.py` also uses), chunks of 5,000 bytes as in the pipeline | about 9 requests, about 25,000 characters |
| `probe` | Cloud Text-to-Speech `text:synthesize`, a one-sentence request per model | 4 requests |
| `synth` | Cloud Text-to-Speech `text:synthesize` | 43 requests, about 144,000 bytes of Italian text in all |

The `synth` calls are 4 voices or models (Chirp 3 HD `it-IT-Chirp3-HD-Sadachbia` as the baseline, `gemini-2.5-flash-tts`, `gemini-2.5-pro-tts`, `gemini-3.1-flash-tts-preview`, the Gemini ones with the voice `Sadachbia` and the style prompt `host`) on 3 articles, plus 2 extra prompts (`journalist`, `plain`) on `gemini-2.5-pro-tts` for 2 articles. The estimated cost is about 4 USD, about 3 USD if the Chirp 3 HD part falls in the free monthly quota (see [Prices](#prices)). Finished requests are cached in the output folder, so a second run does not pay twice. A larger run is agreed with the maintainer first.

Articles (titles and links in [`scouting/articles.md`](../articles.md)), cut at a paragraph so that one is short, one medium and one long:

| Article | English text kept | Chunks of 3,900 bytes (about) |
| --- | --- | --- |
| 7, llama.cpp benchmark dashboard | up to 4,000 bytes | 1 |
| 6, Mass Spec Skills for Antigravity | up to 7,500 bytes | 2 |
| 2, Migrating our Messages API to Rust | up to 15,000 bytes | 4 to 5 |

Nothing is committed but the script and this README: the article text, the Italian text and the MP3 files are written to `~/linkcast-scouting/166-gemini-tts/` (override with `SAMPLES_DIR`), outside the repository.

## Method

1. `uv run` is not needed for the script, but the articles come from `scouting/test-pages/` (`uv run make_data.py`, local data ignored by git).
2. `translate` turns the title and the text into Italian, one request per 5,000-byte chunk made by `chunk_text` of `src/linkcast/pipeline/text.py` (loaded from the file, not copied).
3. `synth` builds the input as the audio step does (`<title>.` then the text), splits it with the same `chunk_text`, synthesizes each chunk and concatenates the MP3 pieces into one file per sample. Gemini-TTS chunks are 3,900 bytes, under the 4,000-byte limit of the text field.
4. The maintainer listens to the samples in the output folder and writes the choice in a comment on #166.

Style prompts (in English, the voice is asked for Italian by `languageCode: it-IT`):

- `host`: calm, engaging podcast host, natural Italian intonation, short pauses between ideas.
- `journalist`: radio journalist reading a feature, clear steady pace, stress on key terms.
- `plain`: "Read the following text aloud in Italian, naturally."

## Result so far: stopped, the key is refused for Gemini-TTS

Run on 2026-12-12. The Translation calls (10 requests, the three articles) and the Chirp 3 HD probe worked. The first Gemini-TTS probe, `gemini-2.5-flash-tts` with the scouting key, returned `HTTP 403 PERMISSION_DENIED`: the permission `aiplatform.endpoints.predict` is denied on `publishers/google/models/gemini-2.5-flash-tts`. The Gemini-TTS documentation says the same: "To be able to use Gemini-TTS, `aiplatform.endpoints.predict` permission is required for the model endpoint" (role `roles/aiplatform.user`). So the models go through Vertex AI (the Vertex AI API, `aiplatform.googleapis.com`), which the key is not restricted to and which is not Cloud Text-to-Speech alone. This is a new API: no workaround was tried (the full synthesis was not run, nothing else was called). The maintainer decides whether to add the Vertex AI API to the key's restrictions (or use their own login for a short run, as `scouting/README.md` allows for calls that need an identity).

## Limits (official documentation, checked 2026-12-12)

| Limit | Gemini-TTS (2.5 Flash, 2.5 Pro) | Chirp 3 HD (pipeline today) |
| --- | --- | --- |
| Text field | 4,000 bytes | 5,000 bytes (`TTS_CHUNK_BYTES` 4,500) |
| Style prompt | 4,000 bytes; text plus prompt at most 8,000 bytes | none |
| Output | about 655 seconds per request, then truncated | none |
| 3.1 Flash (preview) | limits in tokens: 8,192 in, 16,384 out | |

Changes that `text.py` and `audio.py` would need: a second constant `GEMINI_TTS_CHUNK_BYTES` of about 3,900, the prompt sent with every chunk (the same prompt keeps the style stable across chunks), the voice as `name` `Sadachbia` plus `model_name`, the pipeline's `google-cloud-texttospeech` at least 2.29, and `roles/aiplatform.user` for the audio step's service account (an IAM change, so an issue agreed with the maintainer). Chunks of 3,900 bytes are about 4 minutes of audio, so one request never reaches the 655-second cut.

## Prices

From the [official price list](https://cloud.google.com/text-to-speech/pricing), 2026-12-12. Audio tokens are 25 per second of audio. A 10-minute episode is about 9,000 characters of Italian text (about 3,000 text tokens) and 15,000 audio tokens.

| Model | Input | Output | 10-minute episode |
| --- | --- | --- | --- |
| Chirp 3 HD | 30 USD per million characters | | about 0.27 USD (the first million characters a month are free) |
| `gemini-2.5-flash-tts` | 0.50 USD per million text tokens | 10 USD per million audio tokens | about 0.15 USD |
| `gemini-2.5-pro-tts` | 1 USD per million text tokens | 20 USD per million audio tokens | about 0.30 USD |
| `gemini-3.1-flash-tts-preview` | 1 USD per million text tokens | 20 USD per million audio tokens | about 0.30 USD |

No free quota for Gemini-TTS. The prompt adds a few hundred tokens per request, negligible. Gemini 3.8 Flash TTS is not on the Cloud Text-to-Speech API (only on the Agent Platform API).

## Recommendation (provisional, nothing heard yet)

Cost is not the obstacle: 2.5 Flash is about half of Chirp 3 HD per episode and 2.5 Pro or 3.1 Flash about the same. The obstacle is access: Gemini-TTS needs Vertex AI permissions, so the key must be extended (or a login used) before anyone can listen. Once access is granted, `python3 -I scouting/166-gemini-tts/samples.py synth` produces the 16 samples (43 requests, about 4 USD) and the maintainer chooses by listening.

## Run with the maintainer's own login (decided 2026-12-12)

The scouting key cannot call Gemini-TTS, so the maintainer runs the synthesis with their own Google login, as for Long Audio in [`scouting/README.md`](../README.md). The script has `--auth gcloud`: it asks `gcloud auth print-access-token` for a token before each request, sends it only in the `Authorization: Bearer` header (with `X-Goog-User-Project` set to `--project`), and uses no API key, no service account key and no ADC file. It never prints the token, puts it in a URL or writes it to a file. `--auth stdin` reads the token from standard input instead. Sessions never run this command and never call `gcloud`.

What the account needs:

- The permission `aiplatform.endpoints.predict` on the project; a project owner already has it (otherwise `roles/aiplatform.user`).
- `serviceusage.services.use` on the project, for `--project` (an owner has it too).
- Possibly the Vertex AI API (`aiplatform.googleapis.com`) enabled in the project. The 403 above names a resource of `aiplatform.googleapis.com`, so the models probably need it. Whether it is enabled is not known to this branch. To check, with a read-only command: `gcloud services list --enabled --project "$PROJECT_ID" | grep aiplatform`. **If it is not listed, enabling it is the maintainer's choice (a new API on the project), and the steps stop there.**

Steps, in the maintainer's own terminal, from the repository root (`$PROJECT_ID` is the variable of `setup.sh`):

```bash
gcloud auth login
```

```bash
python3 -I scouting/166-gemini-tts/samples.py probe --auth gcloud --project "$PROJECT_ID"
```

```bash
python3 -I scouting/166-gemini-tts/samples.py synth --auth gcloud --project "$PROJECT_ID"
```

```bash
gcloud auth revoke
```

`probe` makes 4 short requests (one per model) and shows whether the account can use each. `synth` makes 43 synthesis requests (the translation is already done and cached) and costs about 4 USD; it writes the MP3 files to `~/linkcast-scouting/166-gemini-tts/`, named `<article>-<sample>.mp3` (for example `02-gemini25pro-host.mp3`). Finished requests are cached under `chunks/`, so a rerun after an error pays only for what is missing.

## Phase 1 of the ElevenLabs extension: models, prices, public samples (2026-12-19)

Scope extension of [#166](https://github.com/nuccio/linkcast/issues/166#issuecomment-7867913164): compare ElevenLabs and Google on samples that are already published. No account, no key and no paid call were used; nothing from ElevenLabs is synthesized on our text (that would be Phase 2, the maintainer's decision).

### ElevenLabs models with Italian

From the [models page](https://elevenlabs.io/docs/overview/models) and the [API price list](https://elevenlabs.io/pricing/api), both read on 2026-12-19. A 10-minute episode is about 9,000 characters.

| Model ID | Italian | Limit per request | Price per 1,000 characters | 10-minute episode | Notes |
| --- | --- | --- | --- | --- | --- |
| `eleven_v4` | yes (90+ languages) | 100,000 characters | 0.08 USD | 0.72 USD | newest, most emotive; audio tags |
| `eleven_v4_turbo` | yes (90+ languages) | not stated | 0.04 USD | 0.36 USD | real time, about 100 ms |
| `eleven_v3` | yes (70+ languages) | 5,000 characters | 0.08 USD | 0.72 USD | expressive, dramatic |
| `eleven_multilingual_v2` | yes (29 languages) | 10,000 characters | 0.08 USD | 0.72 USD | most stable on long form |
| `eleven_flash_v2_5` | yes (32 languages) | 40,000 characters | 0.04 USD ("Flash / Turbo") | 0.36 USD | fastest, cheapest |

These are the API prices per character, before any plan (subscriptions include credits; not compared here). Against Google, for a 10-minute episode: Chirp 3 HD 0.27 USD, `gemini-2.5-flash-tts` 0.15 USD, `gemini-2.5-pro-tts` and `gemini-3.1-flash-tts-preview` 0.30 USD. ElevenLabs costs 1.3 to 5 times more than Google for the same episode; only Flash v2.5 and v4 Turbo come within 0.36 USD, and they are the real-time models.

### Public samples (no account)

Downloaded by hand with `curl` into `~/linkcast-scouting/166-gemini-tts/public/`, one folder per provider, audio files only, never run or opened by a script. Only the links are committed here.

- ElevenLabs, the [Italian page](https://elevenlabs.io/text-to-speech/italian) ("Most popular voices"): 5 Italian voice previews (MarcoTrox, Marco, Carmelo La Rosa, Antonio Farina, Chris Basetta), served from `storage.googleapis.com/eleven-public-prod/...` and `api.us.elevenlabs.io/.../previews/audio`. They are voice-library previews: **the page does not say which model made them**, and the text is not ours. The `/v3` page lists only English voices; no per-model demo (v4, v4 Turbo, v3, Multilingual v2, Flash v2.5) in Italian was found without an account.
- Google, the [Gemini-TTS page](https://docs.cloud.google.com/text-to-speech/docs/gemini-tts): demos `gemini-3p1-flash-callirrhoe.wav` (3.1 Flash), `gemini-tts-flash-kore-fast.wav` (2.5 Flash), `gemini-tts-pro-callirhoe-amused.wav` (2.5 Pro) and `gemini-tts-flash-lite-aoede-elated.wav` (Flash-Lite), under `docs.cloud.google.com/static/text-to-speech/docs/audio/`. The page does not state the language of the demos, and none uses Sadachbia.
- Google, the [Chirp 3 HD page](https://docs.cloud.google.com/text-to-speech/docs/chirp3-hd): `chirp3-hd-sadachbia.wav`, our current voice; language not stated.

**Without a public Italian sample:** `gemini-2.5-flash-tts`, `gemini-2.5-pro-tts`, `gemini-3.1-flash-tts-preview` and Flash-Lite (their demos are not stated as Italian and use other voices), and, for ElevenLabs, every model by name (only voice previews with an unstated model exist). Only our own synthesis (`samples.py synth`) gives the same Italian text for every model.

### The comparison page

```bash
python3 -I scouting/166-gemini-tts/compare.py
open ~/linkcast-scouting/166-gemini-tts/compare.html
```

`compare.py` writes `compare.html` next to the audio, outside the repository, with one row per sample: provider, model, voice, language, source of the sample, cost of a 10-minute episode, limit per request and a player. Green rows are our own article text (they appear after `synth`), the others are the providers' demos; models with no sample get a row that says so. Run it again after `synth`.

### Retry

`samples.py` now retries a request three times, with a growing pause, on `OSError` (connection reset, timeout, DNS) as it does on 429 and 5xx, so a rerun of `synth` does not stop on a `ConnectionResetError`.

## Phase 2: the same Italian text on every model (decided 2026-12-19)

The maintainer's decision, in chat on 2026-12-19: synthesize one brief with some ElevenLabs models too, and make every sample, Gemini included, in Italian, so that voices are compared and not texts.

**Text.** Brief 6 of `scripts/digests/2026-12-07.md`, "Ticketing system come livello di comunicazione tra persone e agenti": it has quotes and English terms inside Italian, which is a good test. It is already Italian, so there is no translation. The script reads the title and the line of the brief from the digest file at run time (title first, then the text, as the audio step builds its input; no link) and the text is never copied into the repository. It is 615 characters.

**Google** (4 requests, 615 characters each, about 0.1 USD in all): Chirp 3 HD `it-IT-Chirp3-HD-Sadachbia`, and `gemini-2.5-flash-tts`, `gemini-2.5-pro-tts`, `gemini-3.1-flash-tts-preview` with the voice `Sadachbia`. Every request has `languageCode: it-IT`, and the Gemini ones a style prompt written in Italian that asks for a reading in Italian ([`prompts_it.txt`](prompts_it.txt), kept in its own file because it is Italian text; it is an exception in `tests/test_repository_language.py`). Run with `--auth gcloud`, as above.

**ElevenLabs** (4 requests, 615 characters each, 2,460 characters in all, within the free plan): `eleven_v3`, `eleven_multilingual_v2` and `eleven_flash_v2_5` through `POST /v1/text-to-speech/{voice_id}`, and `eleven_v4` through `POST /v1/text-to-dialogue` with one input (the docs say v4 is served by the Text to Dialogue API). `language_code` is `it`, except for Multilingual v2, which does not accept it. `eleven_v4_turbo` is only on a WebSocket, so it is not in the run. The voice is the same for every model: MarcoTrox, an Italian narration voice of the public library found in Phase 1 (`--voice-id` changes it). A library voice may have to be added to the account's "My voices" before the API accepts it, and a free plan may refuse library voices through the API: that is the maintainer's choice to make in their own account. A model that the account or the key refuses is skipped with its error and the others go on.

**The key.** The maintainer creates it in their ElevenLabs account and saves it as `ELEVENLABS_API_KEY=...` in `~/.config/linkcast/elevenlabs.env`, outside the repository. Same rules as the scouting key of [`scouting/README.md`](../README.md): the script loads the file itself, sends the key only in the `xi-api-key` header, and fails without printing anything about it when it is missing; a session never opens, reads or prints the file, and never runs the ElevenLabs part. Recommended: create the key in the account's API keys page with only the Text to Speech permission, and set a credit limit on it, a few thousand credits, enough for this run.

**Run**, in the maintainer's terminal (the Google part needs `gcloud auth login` first and `gcloud auth revoke` after):

```bash
cd /Users/nuccio/Dev/LinkCast/.claude/worktrees/friendly-lewin-28e990 && python3 -I scouting/166-gemini-tts/samples.py brief --providers elevenlabs
```

```bash
cd /Users/nuccio/Dev/LinkCast && source setup.sh && cd /Users/nuccio/Dev/LinkCast/.claude/worktrees/friendly-lewin-28e990 && python3 -I scouting/166-gemini-tts/samples.py brief --providers google --auth gcloud --project "$PROJECT_ID"
```

`--providers all` does both. The MP3s are written next to the others, as `~/linkcast-scouting/166-gemini-tts/brief06-<model>.mp3`; a file that exists is not made again. `compare.py` puts them in `compare.html` as rows with the source "our text, brief 6 of the digest".

## Monthly cost at LinkCast's real volume (free tiers included)

`costs.py` (standard library, `python3 -I scouting/166-gemini-tts/costs.py`) replaces the per-episode cost with a monthly cost that counts the free tiers. It reads two read-only listings that the maintainer makes with their own login (this script never calls `gcloud`), and **they are never committed, because they hold link ids**; only the aggregated results below go in the repository.

```bash
mkdir -p ~/linkcast-scouting/166-gemini-tts/usage
gcloud storage ls -l "gs://$BUCKET_NAME/dev/*.mp3" > ~/linkcast-scouting/166-gemini-tts/usage/episodes.txt
gcloud storage ls -l "gs://$PIPELINE_BUCKET/dev/translation/*" > ~/linkcast-scouting/166-gemini-tts/usage/translations.txt
python3 -I scouting/166-gemini-tts/costs.py && python3 -I scouting/166-gemini-tts/compare.py
```

The dev episodes are the real ones (in prod the steps are mocks); each is the brief read aloud, then the article.

**Method**
1. Duration of an episode: MP3 size × 8 ÷ bitrate, with the bitrate read from the frame header of `07-chirp3hd.mp3` (32 kbit/s, MPEG-2 layer III).
2. Episodes over 20 minutes are outliers: left out of the mean, counted, and reported with their share of the total minutes (the pipeline does not cut long articles, so they would still be paid for).
3. Less than a month of episodes exists, so no monthly volume is measured: two scenarios projected from the mean episode, **5 a day** (`DIGEST_MAX_ITEMS=5`, 150 a month) and **2 a day** (60 a month).
4. Characters per episode: the size in bytes of its Italian translation, matched to the episode by link id (the file name), plus 615 characters for the brief; bytes are close to characters in Italian, so the figure is approximate. The mean leaves out the outliers.
5. Minutes to characters: seconds of audio per character, measured on the brief 6 samples (the same 615 characters) of every model that has one (the four ElevenLabs ones, and the Google ones when they exist); a model without a brief sample uses the Chirp 3 HD ratio of article 7, and the table says which.

**Billing and free tiers** (official lists, read on 2026-12-19)
- **Chirp 3 HD**: [30 USD per million characters](https://cloud.google.com/text-to-speech/pricing), the first 1,000,000 characters a month free. The free tier is **per billing account**, so dev, prod and scouting share it.
- **Gemini-TTS** (same page): text tokens in, audio tokens out at 25 a second; 2.5 Flash 0.50 and 10 USD per million, 2.5 Pro and 3.1 Flash 1 and 20 USD. **No free tier** ("Not available" in the free usage column). Text tokens are estimated at 4 characters each; they cost almost nothing.
- **ElevenLabs** ([plans](https://elevenlabs.io/pricing)): credits a month, 1 credit per character in practice (615 for the 615-character brief on v3, Multilingual v2, Flash v2.5 and v4): Free 10,000 credits, 0 USD; Starter 30,000, 6 USD; Creator 121,000, 22 USD; Pro 600,000, 99 USD; Scale 1.8 million, 299 USD; Business 6 million, 990 USD. The table gives the cheapest plan that covers each scenario. **Free plan terms**: its Free Users may use the Services only for non-commercial purposes ([Terms of Service](https://elevenlabs.io/terms-of-use), 2026-10-09); commercial use starts with Starter. No attribution clause was found in the Terms; check the plan page before relying on that.

**Results** (2026-12-19, 44 dev episodes listed, 31 matched to a translation after the outliers; prices in force from 1 January 2027). Inputs: 9 episodes over 20 minutes (outliers), **55% of all the minutes**; mean of the others 7.5 minutes and about 8,033 characters (translation bytes + 615 for the brief); mean with the outliers 13.2 minutes; MP3 32 kbit/s. Scenarios, projected from the mean episode: 5 a day (150 a month) and 2 a day (60 a month). Seconds per character measured on the brief 6 samples of every model except Gemini 2.5 Flash-Lite (Chirp 3 HD ratio, no sample).

| Model | Minutes a month (5 / 2 a day) | Monthly cost (5 / 2 a day) | Free tier stops at |
| --- | --- | --- | --- |
| Chirp 3 HD | 1390 / 556 | 6.15 / 0.00 USD | about 4.1 episodes a day (1,000,000 free characters, shared by dev, prod and scouting) |
| gemini-2.5-flash-lite-tts (preview) | 1390 / 556 | 21.00 / 8.40 USD | no free tier |
| gemini-3.8-flash-lite-tts | 1395 / 558 | 25.41 / 10.16 USD | no free tier |
| gemini-2.5-flash-tts | 1878 / 751 | 28.32 / 11.33 USD | no free tier |
| gemini-3.8-flash-tts | 1304 / 521 | 35.50 / 14.20 USD | no free tier |
| gemini-3.1-flash-tts-preview | 1426 / 570 | 43.07 / 17.23 USD | no free tier |
| gemini-2.5-pro-tts | 1452 / 581 | 43.87 / 17.55 USD | no free tier |
| ElevenLabs Flash v2.5 (Turbo class, 0.04 USD per 1,000 characters) | 1919 / 768 | 48.20 (Creator + extra) / 19.28 (Starter + extra) USD | Free API plan, 20,000 characters, non-commercial only: about 2.5 episodes a month |
| ElevenLabs v3, Multilingual v2, v4 (0.08 USD per 1,000 characters) | 1366 to 1787 / 546 to 715 | 96.39 (Starter + extra) / 38.56 (Starter + extra) USD | Free API plan, 10,000 characters, non-commercial only: about 1.2 episodes a month |

ElevenLabs is priced with the **API plans** of https://elevenlabs.io/pricing/api (read 2026-12-19, monthly billing; annual billing gives two months free): Free 0, Starter 6, Creator 22, Pro 99, Scale 299, Business 990 USD a month, with 10,000 / 75,000 / 275,000 / 1,238,000 / 3,738,000 / 12,375,000 characters of the v4 class (20,000 / 150,000 / 550,000 / 2,475,000 / 7,475,000 / 24,750,000 of the Turbo class), and extra characters at the model's price. Each cell is the cheaper of a plan that covers the volume and a smaller plan plus extra characters. Voice Library voices (MarcoTrox) cannot be used through the API on the Free plan. The website plans (ElevenCreative) used by an earlier version of this table are not what the pipeline would call.

**Caveat.** The outliers are left out of the mean but are paid for: with the mean of 13.2 minutes, about 1.76 times the characters, the 5-a-day scenario would be roughly 2.1 million characters, so about 34 USD for Chirp 3 HD (the 2-a-day scenario, about 0.85 million, still fits the free tier), and the other models cost proportionally more.

## The interactive page, Gemini 3.8, and price dates (2026-12-19)

**Prices from 1 January 2027.** Every figure of `costs.py` and of the page is the price in force from 1 January 2027, and the page says so. The [Google price list](https://cloud.google.com/text-to-speech/pricing), read 2026-12-19, announces a change only for the two Gemini 3.8 TTS models, both in preview (USD per million text / audio tokens): 3.8 Flash 0.50 / 9 through 31 December 2026 and 1.00 / 18 from 1 January 2027; 3.8 Flash-Lite 0.50 / 6 and then 1.00 / 12. Chirp 3 HD, the Gemini 2.5 models and 3.1 Flash have no announced change. **ElevenLabs**, checked 2026-12-19 on the [plans page](https://elevenlabs.io/pricing), the [API price list](https://elevenlabs.io/pricing/api), the [Terms of Service](https://elevenlabs.io/terms-of-use) (last updated 2026-10-09) and the [docs changelog](https://elevenlabs.io/docs/changelog) (latest entry 2026-12-14): **no change of the text-to-speech prices or plans is announced**. The only thing on the plans page is a promotion (first month of Starter 1 USD and of Creator 11 USD, until 29 December), which does not change the list prices (Starter 6, Creator 22 USD a month).

**Gemini 3.8 models, found in the [official docs](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/text-to-speech/overview)**: `gemini-3.8-flash-tts` and `gemini-3.8-flash-lite-tts`, served by the Gemini platform API, `aiplatform.googleapis.com`, not by Cloud Text-to-Speech: `POST https://aiplatform.googleapis.com/v1/projects/PROJECT_ID/locations/global/publishers/google/models/MODEL:generateContent`, with the text in `parts[].text`, the style prompt in `parts[].speechMetadata.style`, the voice in `generationConfig.speechConfig.voiceConfig.voice` (a prebuilt name such as `Sadachbia`) and `responseModalities: ["AUDIO"]`. The answer is a WAV file (24 kHz, 16-bit, mono) in base64. The page documents no language field in the request: the language is the Italian text and the Italian style prompt (the console has a Language setting or auto-detect), and no per-request limit is stated. `samples.py probe` and `brief` now include both models, only with `--auth gcloud --project` (the scouting key does not reach this API); `brief` writes `brief06-gemini38flash.wav` and `brief06-gemini38flashlite.wav`.

**The page** is one self-contained file, `~/linkcast-scouting/166-gemini-tts/compare.html`, made by `compare.py` from the samples on disk and `costs.catalog()`: all CSS and JavaScript inline, nothing from the network, audio by relative paths, readable on a narrow window. At the top, the cheapest model at the chosen volume (episodes a day: presets 2 and 5, or a slider), whether the free tier covers it and its monthly cost, recomputed live; then a compact table (provider, model, monthly cost, free tier, a play button for the brief 6 sample) with a provider filter; a click on a row opens the price basis and its date, the limits, the free tier and its terms, the notes (preview, the January price change, a missing brief sample) and every sample of the model, marked "our text" or "vendor demo", each with a speed control; at the bottom a collapsible block with the inputs and the price lists with their links and dates. Without the two usage listings the page shows "No usage data yet" and no costs. Nothing of it (page, audio, listings, cost data) is committed or leaves the Mac.

To make the Gemini 3.8 samples, the maintainer runs, with `--auth gcloud`:

```bash
cd /Users/nuccio/Dev/LinkCast && source setup.sh && cd .claude/worktrees/friendly-lewin-28e990 && python3 -I scouting/166-gemini-tts/samples.py probe --auth gcloud --project "$PROJECT_ID"
```

```bash
cd /Users/nuccio/Dev/LinkCast && source setup.sh && cd .claude/worktrees/friendly-lewin-28e990 && python3 -I scouting/166-gemini-tts/samples.py brief --providers google --auth gcloud --project "$PROJECT_ID"
```

then `python3 -I scouting/166-gemini-tts/compare.py` to rebuild the page. `brief --providers google` also makes the Chirp 3 HD and the three other Gemini brief samples that do not exist yet.
