# Voice comparison

Reads one Italian text with every voice under evaluation, so that you can listen to them side by side and see what each would cost at your real volume. It came out of the scouting of [#166](https://github.com/nuccio/linkcast/issues/166) (Gemini-TTS against the Chirp 3 HD voice of the pipeline); that investigation's own branch, `scouting/166-gemini-tts`, is kept as the archive and is not merged.

| Script | What it does |
| --- | --- |
| `samples.py` | `plan` counts the requests of a run and calls nothing; `synth` writes one audio file per model |
| `costs.py` | monthly cost of each model from the samples and from two bucket listings; prints a Markdown table |
| `page.py` | builds `compare.html`: one self-contained page with the samples, a volume selector, the monthly costs and the limits of each model |

Models: Chirp 3 HD (`it-IT-Chirp3-HD-Sadachbia`, the voice of the pipeline), Gemini-TTS 2.5 Flash, 2.5 Pro and 3.1 Flash on Cloud Text-to-Speech, Gemini 3.8 Flash and Flash-Lite on the Agent Platform (Gemini platform) API, and ElevenLabs v3, Multilingual v2, Flash v2.5 and v4.

## The text

`sample-text.txt` is the opening of *I promessi sposi* (Manzoni, public domain), the first sentence of the 1840 text as Wikisource has it, 629 characters. It is a placeholder: replace it with a text of your own, or pass `--text FILE`. `prompt-it.txt` is the Italian style prompt sent to the Gemini models (`--prompt FILE`); Chirp and ElevenLabs take no prompt. A longer text is cut at sentence ends by the chunking of the pipeline (`src/linkcast/pipeline/text.py`) and the pieces are joined, except for Gemini 3.8, which answers WAV and takes one piece.

## Prerequisites

- Python 3 (standard library only) and `gcloud`, logged in with your own account: `gcloud auth login`. The scripts run with your credentials and spend your money; a session never runs them.
- A project with the Text-to-Speech API enabled and Vertex AI access for Gemini 3.8, as `$PROJECT_ID` of `infra/setup.md`.
- For ElevenLabs, an API key, which does not exist in this project today: create one restricted to text to speech and with a credit limit, then save it as `ELEVENLABS_API_KEY=...` in `~/.config/linkcast/elevenlabs.env` and run `chmod 600` on the file. It is a file and not an environment variable on purpose: a variable exported in the shell would be inherited by every Claude session started from it, while `.claude/settings.json` denies sessions the folder `~/.config/linkcast/`. The key is sent only in the `xi-api-key` header, never printed or written anywhere. Without the file the ElevenLabs models are skipped. Voice Library voices such as the default MarcoTrox (`W71zT1VwIFFx3mMGH2uZ`) cannot be used through the API on the Free plan.

## Commands

Run from the repository root, with `$PROJECT_ID`, `$BUCKET_NAME` and `$PIPELINE_BUCKET` set from your local `config/dev/gcp.env`, as the runbook does.

See what a run sends, without calling anything:

```bash
python3 -I scouting/voice-compare/samples.py plan
```

Google models, with your own login:

```bash
python3 -I scouting/voice-compare/samples.py synth --providers google --auth gcloud --project "$PROJECT_ID"
```

ElevenLabs models:

```bash
python3 -I scouting/voice-compare/samples.py synth --providers elevenlabs
```

Every file already written is skipped and so is every chunk already synthesized, so a rerun after a failure never pays twice. Requests are retried on 429, on 5xx and on network errors. A model that refuses is skipped and named, and the others go on.

The monthly cost needs two listings of the bucket of your dev environment, made by you; they hold link ids, so they stay in `results/usage/`:

```bash
mkdir -p scouting/voice-compare/results/usage
gcloud storage ls -l "gs://$BUCKET_NAME/dev/*.mp3" > scouting/voice-compare/results/usage/episodes.txt
gcloud storage ls -l "gs://$PIPELINE_BUCKET/dev/translation/*" > scouting/voice-compare/results/usage/translations.txt
```

Then the table and the page:

```bash
python3 -I scouting/voice-compare/costs.py
python3 -I scouting/voice-compare/page.py
open scouting/voice-compare/results/compare.html
```

Without the listings the page still works: it shows the samples and the limits, and no costs. It does need the Chirp 3 HD sample (`chirp3hd.mp3`), whose seconds per character stand in for models with no sample.

The tests of these scripts do not run in CI. Run them by hand, from the repository root: `python3 -m pytest scouting/voice-compare`.

## What a run costs

For the 629-character placeholder, one request per model: 10 in all (4 Google on Cloud Text-to-Speech, 2 Gemini 3.8, 4 ElevenLabs), a few cents at the prices below. The Chirp request falls inside the free 1,000,000 characters a month. Four ElevenLabs requests of 629 characters are 2,516 characters, within the 10,000 of the Free API plan, or a few cents on a paid one. A longer text costs in proportion: use `plan` first.

## Where the files go

Everything the scripts write is in `scouting/voice-compare/results/` (override with `--out DIR` for `samples.py` and the `VOICE_COMPARE_DIR` environment variable for the other two): the audio (`chirp3hd.mp3`, `gemini25flash.mp3`, ..., `gemini38flash.wav`, `el-v3.mp3`, ...), `chunks/`, `usage/`, `costs.json`, `costs.html` and `compare.html`. The folder is ignored by git (`.gitignore`, checked by `tests/test_gitignore.py`): audio, listings and the page are never committed. `samples.py` refuses an output folder inside the repository other than `results/`.

### How the ElevenLabs samples of #166 were made

No ElevenLabs key was created for #166. The four ElevenLabs samples were made through the ElevenLabs connector (an MCP server) of the maintainer's account, with the same text, the voice MarcoTrox (`W71zT1VwIFFx3mMGH2uZ`) and the models `eleven_v3`, `eleven_multilingual_v2`, `eleven_flash_v2_5` and `eleven_v4`, one take each, 615 credits each on the free plan. `samples.py` did not make them; to run its ElevenLabs part, create a key as described in the prerequisites.

### Moving the files of the scouting

The files made during the scouting of #166 are in `~/linkcast-scouting/166-gemini-tts/`, where the brief samples are named `brief06-<model>.mp3` (`.wav` for Gemini 3.8) and the listings are in `usage/`. After this change is merged and `main` is pulled, one command copies the samples and the listings under the new names, and moves nothing:

```bash
cd scouting/voice-compare && mkdir -p results/usage && for f in ~/linkcast-scouting/166-gemini-tts/brief06-*; do b=${f##*/}; cp -n "$f" "results/${b#brief06-}"; done && cp -n ~/linkcast-scouting/166-gemini-tts/usage/*.txt results/usage/
```

Note that those samples read the brief 6 of the digest (615 characters), not the placeholder: costs per character come out the same, but the text of the page is the one in `sample-text.txt`.

## Prices

Read on 2026-12-19 from the official pages; the prices in force from 2027-01-01 are the ones used (Gemini 3.8 doubles on that date).

| Model | Price | Free tier |
| --- | --- | --- |
| Chirp 3 HD | 30 USD per million characters | 1,000,000 characters a month per billing account |
| Gemini 2.5 Flash (and Flash-Lite) | 0.50 USD per million text tokens, 10 USD per million audio tokens | none |
| Gemini 2.5 Pro, 3.1 Flash | 1.00 and 20 USD | none |
| Gemini 3.8 Flash | 1.00 and 18 USD (0.50 and 9 through 2026-12-31) | none |
| Gemini 3.8 Flash-Lite | 1.00 and 12 USD (0.50 and 6 through 2026-12-31) | none |
| ElevenLabs v4, v3, Multilingual v2 | 0.08 USD per 1,000 characters | Free API plan: 10,000 characters |
| ElevenLabs Flash, Turbo | 0.04 USD per 1,000 characters | Free API plan: 20,000 characters |

Audio is 25 tokens a second. ElevenLabs API plans (monthly billing; annual billing gives two months free), USD a month and characters included for the v4 class (Turbo class in brackets): Free 0, 10,000 (20,000); Starter 6, 75,000 (150,000); Creator 22, 275,000 (550,000); Pro 99, 1,238,000 (2,475,000); Scale 299, 3,738,000 (7,475,000); Business 990, 12,375,000 (24,750,000). Extra characters are bought at the model's price, and the scripts show the cheaper of a plan that covers the volume and a smaller plan plus extra characters. The Free plan is non-commercial only and cannot use Voice Library voices, so it counts only when it covers the whole volume. Sources: https://cloud.google.com/text-to-speech/pricing and https://elevenlabs.io/pricing/api.

The costs are estimates from a mean episode: 5 and 2 episodes a day, projected from the dev episodes that are not longer than 20 minutes. The longer ones are counted and shown but left out of the mean; they are paid for all the same.
