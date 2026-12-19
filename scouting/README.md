# Scouting

Technology scouting is the work of an issue with the `investigation` label: trying a library, an API or an approach before it becomes a normal issue. The rules are under "Scouting" in [the workflow document](../docs/maintainer-agent-workflow.md).

## Where the scouting work lives

Each investigation lives on its own branch `scouting/<N>-<topic>`, created from `main`, in the folder `scouting/<N>-<topic>/`, with a `README.md` that holds the method, the results and the recommendation. These branches are pushed and never merged into `main`, so their folders are not here.

## What is on `main`

Material shared by several investigations, so that every new scouting branch starts with it. A scouting may also publish a reusable tool through one PR on its own issue, without merging its branch, as #166 does with `voice-compare/` (decision of the maintainer, 2026-12-19, in [the comment on #166](https://github.com/nuccio/linkcast/issues/166#issuecomment-7875177653)); the branch stays as the archive.

| File | Content |
| --- | --- |
| [`articles.md`](articles.md) | Real article pages to try (title, kind, link), for extraction, translation and speech |
| [`test-pages/`](test-pages/README.md) | Local pages that load the articles of `articles.md` with JavaScript, and the articles as JSON; the data is generated locally and never committed |
| [`voice-compare/`](voice-compare/README.md) | Scripts that read one Italian sample text with Chirp 3 HD, Gemini-TTS and ElevenLabs, compute the monthly cost at the real volume and build a page to listen and compare; the audio, listings and page are generated locally and never committed |

Only titles and links are stored: the text of an article is never kept in the repository. A file added here is in English, like the rest of the repository, and gets a row in the table above. The exceptions are the public-domain sample text of `voice-compare/` (the opening of the Manzoni novel) and its Italian style prompt, listed as exceptions in `tests/test_repository_language.py`. Generated files (audio, listings, pages) are never committed: `test-pages/data/` and `voice-compare/results/` are ignored by git.

## API key for scouting

Decided by the maintainer on 2026-11-29. This is an exception, for scouting only, to the rule that sessions use no credentials. A scouting script may call Cloud Translation and Text-to-Speech with an API key under these conditions:

- The maintainer creates the key, restricted to the Cloud Translation API and the Cloud Text-to-Speech API, and sets low quotas on those APIs in the project (this also limits the feed service), with a budget alert.
- The key is in `~/.config/linkcast/scouting.env`, outside the repository, as `GOOGLE_API_KEY=...`. No file with a key is ever inside the repository.
- A session never opens, reads or prints that file or the variable. Only the scripts load it, and `.claude/settings.json` denies reading `~/.config/linkcast/`.
- Scripts send the key only in the `X-Goog-Api-Key` header, never in the URL, and never print the environment, the request headers or the key. A script fails without printing anything about the key when the key is missing.
- The key is never pasted into the chat, an issue, a PR or a file in the repository. A session that sees the key stops and asks the maintainer to replace it.
- The key is for scouting branches only; the feed service and the code on `main` never use it.
- Paid calls are agreed with the maintainer: the README of the investigation folder (`scouting/<N>-<topic>/README.md`) states which calls a script makes, and a session asks before a run larger than that.
- Calls that need an identity with access to a bucket, such as Long Audio Synthesis, are not covered: they would need a service account, which is an IAM change. The maintainer runs those scripts with their own Google Cloud login, revoked right after, as for `gcp-deploy.sh`.
- If the key leaks, the maintainer deletes it in the console and creates a new one.

## Other credentials of `voice-compare`

`voice-compare` does not use the scouting key above, which stays for scouting branches only. It adds two ways in, both run by the maintainer by hand:

- The maintainer's own `gcloud` login (`--auth gcloud`) for the Google models, revoked right after the run, as for `gcp-deploy.sh`. No token is printed, put in a URL or written to a file.
- An ElevenLabs key, which does not exist today (the ElevenLabs samples of #166 were made through the connector). If one is created, the maintainer restricts it to text to speech with a credit limit and saves it in `~/.config/linkcast/elevenlabs.env`, as `ELEVENLABS_API_KEY=...`, outside the repository, with `chmod 600`; it is not an environment variable, which every Claude session started from that shell would inherit. The script sends it only in the `xi-api-key` header. A session never opens, reads or prints that file, and the key is never pasted into the chat, an issue, a PR or a file. If it leaks, the maintainer deletes it on ElevenLabs and creates a new one.
