# Scouting #16: progress reported by Translation and Long Audio Synthesis

Technology scouting for issue #16. This branch is never merged into `main`.

Question: do Cloud Translation and Text-to-Speech Long Audio Synthesis report a progress value, or only "running" and "done"? The answer decides whether the UI can show a percentage (PA14).

## Method

- Read the API definitions, the protos in [googleapis/googleapis](https://github.com/googleapis/googleapis) at commit `fc38bc195c0db21fbf363f2b6d824b191e7496d1` (2026-11-29), which are the source of the REST reference and the client libraries:
  - `google/cloud/translate/v3/translation_service.proto`
  - `google/cloud/texttospeech/v1/cloud_tts_lrs.proto` (same message in `v1beta1`)
- Read the REST reference of `translateText`, `batchTranslateText`, `batchTranslateDocument`, `synthesizeLongAudio` and the Long Audio Synthesis guide on docs.cloud.google.com. The reference pages of the two metadata messages returned 404, so the field lists below come from the protos.
- No API was called. A real call has a cost and needs credentials and the GCP project, which sessions do not use.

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

## Answer

- **Text-to-Speech Long Audio Synthesis reports a percentage** (`progress_percentage`), not only running and done. Its granularity is undocumented and has to be observed in a real run.
- **Cloud Translation reports a countable progress only in the batch methods** (characters or pages done out of the total). The synchronous `translateText`, which suits one article, reports nothing: the call is in progress until it returns.

## Recommendation for the UI

- Show the **stage** always (for example extracting, translating, synthesizing, done, failed). This works whatever the APIs report.
- **Translation: stage only.** Use `translateText`; it is short, and a batch job only to get a percentage costs two Cloud Storage objects and a regional location per article. If an article is split into several `translateText` calls, the service can show "part k of n" from its own count.
- **Synthesis: stage plus percentage**, from `progress_percentage`, only if a real run shows intermediate values. If it jumps from 0 to 100, show the stage only, as PA14 says.

## Open

- [ ] Observe `progress_percentage` during a real Long Audio Synthesis of an article of typical length: values seen, how often they change, total duration. This is a maintainer run on the GCP project, with its cost.
- [ ] Check that Long Audio Synthesis is available for the chosen Italian voice and location (not covered here).
- [ ] Turn the UI decision into a normal issue once the run above is done.
