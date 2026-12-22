# Security policy

## Reporting a vulnerability

Do not open a public issue. Use **Security → Report a vulnerability** on GitHub, which reaches the maintainer privately. This includes any way to add links without the API secret, to read the feed or the files of the feed (the MP3 files and the cover) without the token, to open the web page or call its backend without being the maintainer, or to get past the daily episode limit.

## Supported versions

Fixes go to `main`. Older commits are not patched.

## What the service holds

LinkCast runs on a personal GCP project. The feed service already serves a private bucket behind the feed token. It holds:

- the links and briefs sent by the digest, the texts of the articles, extracted and processed, and the MP3 files, in Firestore and Cloud Storage;
- the title and the source of each article, in Firestore with its link (#15);
- a dedicated API secret that only allows adding links and retrying failed ones, and the token in the feed URL that gives access to the feed and the files of the feed.

Anyone with the API secret can add and retry links, and so spend money up to the daily episode limit. Anyone with the feed token can listen to the feed. Both are revocable and never committed. The paid APIs are limited by the daily episode limit enforced by the server; the GCP budget only sends alerts.

## The web page

The page (#15) lists, adds, retries, plays and deletes links. Identity-Aware Proxy on the frontend admits one Google account; the service accepts only IAP's own agent, so with IAP off it is closed, not public. The backend is private: only the account of the frontend may call it. It reads the API secret. Add, retry and delete are accepted only from the page itself (`Sec-Fetch-Site: same-origin`). Neither service logs a URL, a title or a text.

## The feed token

- The token is made by the maintainer in Cloud Shell and kept in Secret Manager. Cloud Run passes it to the service as an environment variable; it is never in the repository, in the logs, in an issue or in a pull request. The runbook and the docs use placeholders only.
- The service refuses to start with a token shorter than 32 characters, compares it in constant time, and answers a wrong token, a missing token and an unknown address with the same 404.
- The Cloud Run service allows unauthenticated calls (`roles/run.invoker` for `allUsers` on that service only) because a podcast app cannot log in. The token is the protection, and the bucket stays private.
- To regenerate it, add a new version of the secret, deploy a new revision of the service, and subscribe again in the podcast app. The old address stops working.

## Logs

- Cloud Run's automatic request log records the full address, so the token. The runbook adds a Logging exclusion for that log of the service **before the first deploy**. If the exclusion was missed, regenerate the token.
- Accepted risk, Cloud Trace is enabled: Cloud Scheduler (the daily digest reader, #151) depends on it, and the API cannot be disabled while the scheduler is on. Cloud Run trace spans may carry the request URL, and so the feed token. Spans are readable only by principals with access to the project (today only the owner, who can read the feed token secret anyway) and are deleted after 30 days. If a principal is ever added to the project, rotate the feed token. Decided by the maintainer on 2026-12-11 (#169).
- The service writes its own log: route name, status, size and user agent, never the path or the token. The error logs of the application never contain the path (only the route name and the exception type), the error log of gunicorn has the segment after `/feed/` replaced, and the container runs without an access log.
- Tests check that the token does not reach the logs.

## Threat model of the agent sessions

The project defends against a Claude session doing something the maintainer did not ask for without a prompt: using a lasting login (GitHub as the owner, Google Cloud), reaching a secret (the API secret, the feed token, a key), deploying or changing the GCP project, merging to `main`, or changing its own rules. The controls are the role tokens, the rulesets, the `deny` entries, the absence of a lasting Google Cloud login and the maintainer's approval of every PR to `main`. Worker sessions have scoped access to the current GCP project, which holds only `dev`, through the service account `AGENT_SA`: what they can do at worst is listed in `docs/maintainer-agent-workflow.md` ("GCP access of the sessions"): deploy code that runs as a runtime account and so reaches the API secret, the feed token and the paid APIs; start executions outside the daily limit; change or delete Cloud Run services and the workflow; delete or rewrite Firestore documents (both environments), the BigQuery table and the objects under `dev/`; read all logs. They cannot change IAM, enable an API, create a bucket, an account or a key, read or write a secret directly, or touch billing. They never get access to the `prod` project, and one command (disabling `AGENT_SA`) stops it all. Out of scope: hostile processes of the maintainer's own macOS user (another process writing files, git config, hooks or the environment). If those exist, the Mac is compromised and LinkCast is not the first concern. Findings that rely on them are not blocking. A restricted API key for scouting (restricted to the APIs listed in `scouting/README.md`, low project quotas) is on the maintainer's Mac outside the repository, as `scouting/README.md` describes; a session that misuses it is limited by the restriction and the quotas.

## What protects the repository

| Control | What it covers |
|---|---|
| `.gitignore` for `.env`, `client_secret*.json`, `credentials.json`, service account keys, and the local `gcp.env` (the real values of the runbook variables) and the old `setup.sh` it replaced | accidental commits of credentials |
| Dependabot with a 7-day cooldown | outdated dependencies, grouped in few pull requests |
| Actions pinned to commit SHAs | the workflows that test the code |
| Branch rules on `main` (see `docs/maintainer-agent-workflow.md`) | unreviewed or unsigned changes |
| No lasting Google Cloud login of the owner in reach of a session: the owner's login lives in `~/.config/gcloud-owner`, set only where `AGENT_ROLE` is empty; worker sessions use `~/.config/gcloud-agents`, logged in as an account that can only impersonate `AGENT_SA`; the default configuration has no login (see `docs/maintainer-agent-workflow.md`) | deploys, resources and spending beyond the agents' roles |
