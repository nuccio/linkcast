# Scouting #16: progress reported by Translation and Long Audio Synthesis

Technology scouting for issue #16. This branch is never merged into `main`.

Question: do Cloud Translation and Text-to-Speech Long Audio Synthesis report a progress value, or only "running" and "done"? The answer decides whether the UI can show a percentage (PA14).

## Method

- Read the API definitions, the protos in [googleapis/googleapis](https://github.com/googleapis/googleapis) at commit `fc38bc195c0db21fbf363f2b6d824b191e7496d1` (2026-11-29), which are the source of the REST reference and the client libraries:
  - `google/cloud/translate/v3/translation_service.proto`
  - `google/cloud/texttospeech/v1/cloud_tts_lrs.proto` (same message in `v1beta1`)
- Read the REST reference of `translateText`, `batchTranslateText`, `batchTranslateDocument`, `synthesizeLongAudio` and the Long Audio Synthesis guide on docs.cloud.google.com. The reference pages of the two metadata messages returned 404, so the field lists below come from the protos.
- The first reading called no API. A later run with the restricted scouting key is below.

## Cloud Translation (v3)

| Method | Call | Progress |
| --- | --- | --- |
| `translateText` | Synchronous, returns the translation directly | None: there is no operation to poll |
| `batchTranslateText` | Long-running operation, metadata `BatchTranslateMetadata` | `state`, `translated_characters`, `failed_characters`, `total_characters`, `submit_time` |
| `batchTranslateDocument` | Long-running operation, metadata `BatchTranslateDocumentMetadata` | `state`, pages and characters translated, failed and total, `submit_time` |

- `state` of both batch methods: `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLING`, `CANCELLED`.
- In `BatchTranslateMetadata`, `total_characters` is the input codepoints times the number of target languages and, per the proto, "appears here shortly after the call is submitted". A percentage is therefore computable as `(translated_characters + failed_characters) / total_characters`, once `total_characters` is not zero.
- `translateText` limits: the reference recommends less than 30,000 codepoints in total per request and at most 1024 strings in `contents`. Most articles fit in one call; a longer article can be split into several calls, and the service then knows how many of its own calls are done.
- `batchTranslateText` needs the input in Cloud Storage (`.txt`, `.html` or `.tsv`), writes the output to Cloud Storage, and does not accept the `global` location. Using it for one article adds two Cloud Storage objects per article and a regional location, and the translation itself is short.

## Text-to-Speech Long Audio Synthesis (v1)

`synthesizeLongAudio` returns a long-running operation, polled with `operations.get` on `projects/*/locations/*/operations/*`. Its metadata, `SynthesizeLongAudioMetadata`:

| Field | Type | Meaning |
| --- | --- | --- |
| `start_time` | Timestamp | Time when the request was received |
| `last_update_time` | Timestamp | Deprecated, not to be used |
| `progress_percentage` | double | Progress of the most recent processing update, for example 70.0 |

- The output goes to an existing Cloud Storage object given in `output_gcs_uri`; the guide's example writes LINEAR16 (WAV). Input up to about 1 MB of text.
- The guide marks the feature as Preview (pre-GA terms).
- Neither the proto nor the guide says how often `progress_percentage` is updated. The guide's examples show only 0 and 100. Whether it moves through intermediate values, and in what steps, is not documented.

## Run with the scouting API key (2026-11-29)

`probe.py` (standard library only) uses the restricted key described under "API key for scouting" in `scouting/README.md`. It translates an original English sample of 4,098 characters into Italian, then asks Long Audio Synthesis to write the Italian text, with the voice `it-IT-Neural2-A`, to `scouting/16-progress/` in the bucket (outside the `test/` prefix the feed serves, and not an MP3).

| Step | Result |
| --- | --- |
| `voices.list` for `it-IT` | Works with the key; Italian voices include Neural2 (A, E, F) and Chirp3 HD |
| Translation v2 | Works with the key: 4,098 characters in, 4,564 out, 0.5 s |
| `synthesizeLongAudio` | HTTP 403 `PERMISSION_DENIED`: an "anonymous caller" lacks `storage.objects.get` on the output object |

So Long Audio Synthesis needs an identity: the service accesses the output object as the caller, and a caller with only an API key is anonymous. Same project or not, the key alone cannot write to the bucket. Opening the bucket to anonymous writes is not an option.

`probe.py --gcloud-login` runs the synthesis and the polling with the maintainer's gcloud login instead (translation still uses the key). Only the maintainer runs that mode:

```bash
cd ~/Dev/LinkCast && source setup.sh && gcloud auth login && gcloud config set project "$PROJECT_ID"
```

```bash
git fetch origin scouting/16-progress && git show FETCH_HEAD:scouting/16-progress/probe.py | python3 -I - --gcloud-login
```

```bash
gcloud auth revoke --all
```

The output, with the elapsed time and every new `progress_percentage`, answers the granularity question. It prints no key, token, project id or bucket name. Expected cost of one run, from list prices not checked here: well under one dollar.

## Maintainer run (2026-11-29)

`probe.py --gcloud-login --voice it-IT-Chirp3-HD-Sadachbia`, LINEAR16, polled every 2 s:

| Elapsed | `progress_percentage` |
| --- | --- |
| 2.0 s | 0 |
| 40.9 s | 33.33 |
| 48.0 s | 100 |

- The 4,564 Italian characters were synthesized in 48 s, and Long Audio Synthesis accepts the Chirp3 HD voice chosen in #11.
- The percentage moves in coarse steps: one intermediate value (a third) in 48 s. The step of a third suggests that the text is processed in a few pieces and the percentage counts finished pieces; a longer article probably gives more steps, but this was one run of one length.
- `--encoding MP3` (second maintainer run, same day) fails with HTTP 400 `INVALID_ARGUMENT`: the API says that, temporarily, only LINEAR16 is supported for Long Audio Synthesis. The WAV has to be converted to MP3 for the feed, which serves only `.mp3` objects.

## Answer

- **Text-to-Speech Long Audio Synthesis reports a percentage** (`progress_percentage`), not only running and done, but in coarse steps: 0, 33.33, 100 for a text of 4,564 characters synthesized in 48 s.
- **Cloud Translation reports a countable progress only in the batch methods** (characters or pages done out of the total). The synchronous `translateText`, which suits one article, reports nothing: the call is in progress until it returns.

## Recommendation for the UI

The maintainer confirmed on 2026-11-29 that the UI shows progress by stage only, never the detail inside a stage.

- Show the **stage** always (for example extracting, translating, synthesizing, done, failed). This works whatever the APIs report.
- **Translation: stage only.** Use `translateText`; it is short, and a batch job only to get a percentage costs two Cloud Storage objects and a regional location per article. If an article is split into several `translateText` calls, the service can show "part k of n" from its own count.
- **Synthesis: stage only.** The service polls the operation to know when the stage ends (`done`), and does not show `progress_percentage`. A synthesis of a typical article takes under a minute.

## Open

- [x] Observe `progress_percentage` during a real Long Audio Synthesis: done in the maintainer run above.
- [x] Long Audio Synthesis accepts `it-IT-Chirp3-HD-Sadachbia`.
- [x] Try `--encoding MP3`: not supported, only LINEAR16.
- [ ] The feed service needs an identity for Long Audio (its service account with write access to the bucket): an IAM change, for a normal issue.
- [ ] Turn the UI decision into a normal issue.
