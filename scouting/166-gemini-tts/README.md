# Scouting #166: Gemini-TTS for a more natural Italian reading

Question of [#166](https://github.com/nuccio/linkcast/issues/166): does Gemini-TTS give an Italian reading close to Gemini Live, at an acceptable cost per episode, and what would the audio step have to change? This branch is never merged into `main`.

## Paid calls (agreed before the first run)

`samples.py` (Python standard library, run with `python3 -I`) makes only these calls, all with the scouting key of [`scouting/README.md`](../README.md) in the `X-Goog-Api-Key` header:

| Step | API | Calls |
| --- | --- | --- |
| `translate` | Cloud Translation v2 `translate` (the NMT model that `translation.py` also uses), chunks of 5,000 bytes as in the pipeline | about 9 requests, about 25,000 characters |
| `probe` | Cloud Text-to-Speech `text:synthesize`, a one-sentence request per model | 4 requests |
| `synth` | Cloud Text-to-Speech `text:synthesize` | about 35 requests, about 120,000 characters of Italian text in all |

The `synth` calls are 4 voices or models (Chirp 3 HD `it-IT-Chirp3-HD-Sadachbia` as the baseline, `gemini-2.5-flash-tts`, `gemini-2.5-pro-tts`, `gemini-3.1-flash-tts-preview`, the Gemini ones with the voice `Sadachbia` and the style prompt `host`) on 3 articles, plus 2 extra prompts (`journalist`, `plain`) on `gemini-2.5-pro-tts` for 2 articles. The estimated cost is under 3 USD (see [Prices](#prices)). Finished requests are cached in the output folder, so a second run does not pay twice. A larger run is agreed with the maintainer first.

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
