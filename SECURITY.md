# Security policy

## Reporting a vulnerability

Do not open a public issue. Use **Security → Report a vulnerability** on GitHub, which reaches the maintainer privately. This includes any way to add links without the token of a user, to read a feed or its files (the MP3 files and the cover) without the token of its user, to read or retry the links of another user, to open the web page or call its backend with an account that was not admitted, to act as another user, or to get past a daily limit.

## Supported versions

Fixes go to `main`. Older commits are not patched.

## What the service holds

LinkCast runs on personal GCP projects, one for each environment. The feed service already serves a private bucket behind the feed token. It holds:

- the links and briefs sent by the digest, the texts of the articles, extracted and processed, and the MP3 files, in Firestore and Cloud Storage;
- the title and the source of each article, in Firestore with its link (#15);
- for each user, in Firestore `users` (#260): the address of their Google account, the state, their own daily limit if any, the mark `test_user` on the test user (#278), and the SHA-256 of each token. No token is stored in clear: a token is 256 random bits, so a hash cannot be turned back into it. Every link holds the address of its user;
- two secrets with the maintainer's service tokens, which reach only the maintainer's data. No service reads them.

Anyone with a sending token can add and retry the links of that user, and so spend money up to their daily limit. Anyone with a feed token can listen to that feed. A feed token never sends, a sending token never reads. Both are revocable and never committed. The paid APIs are limited by the daily limit of each user, enforced by the server: an environment can process at most the sum of the limits of its active users. Only the maintainer changes a limit, with `linkcast-ctl user limit`. The GCP budget only sends alerts.

Firestore roles cannot be limited to one collection: every account that reads Firestore (`FEED_SA`, `STEP_SA`, `ENTRY_SA`, `WORKFLOW_SA`, `UI_API_SA`, and `AGENT_SA` for `dev` work) can read the addresses and the hashes. The last four can also write them, so whoever controls one of them can add a token or change a limit. `prod` gets a project, and so a database, of its own ([infra/terraform.md](infra/terraform.md)).

## The Terraform state

Only the maintainer runs Terraform (#276). Each environment has two states, of the foundations and of the services, in a private bucket of its own project, with versioning. They hold no secret value: Terraform creates the secrets and no version of them. They do hold the project id, the billing account, the bucket names and the addresses of the accounts, as do a saved plan and the output of `plan` and `apply`: none of them goes on GitHub or into a session. The login is a token that lasts one hour and is written in no file.

## The release trigger

The maintainer releases the code with a Cloud Build trigger of each project (#356), which requires their approval. Its build runs as `RELEASE_SA`, clones the public repository and runs `deploy.sh` of `main`. It has no direct role on Firestore, the feed bucket, the secrets, IAM or the Terraform state, and it cannot approve a build. At worst it deploys code that runs as a runtime account and so reaches what that account reaches, starts executions of the workflow outside the daily limit, and changes or deletes the Cloud Run services, the workflow and the trigger. Worker sessions cannot run the trigger: `AGENT_SA` may not act as `RELEASE_SA`. In `dev` they could delete it or cancel its builds. GCP holds no GitHub token and no connection to the repository: with one, Cloud Build would send the project id to the public repository. The logs of the builds are private to the project; they can hold the project id and service addresses, never a token, and are never pasted on GitHub.

## The web page

The page (#15, #262) lists, adds, retries, plays and deletes the links of the user who signed in. Identity-Aware Proxy on the frontend admits the accounts the maintainer chooses, by hand or with `linkcast-ctl user add`, which admits only the address it is given (#267); the service accepts only IAP's own agent, so with IAP off it is closed, not public. The backend is private: only the account of the frontend may call it. It does not trust the frontend about who the user is: it verifies, at every request, the identity that IAP signs (signature, audience, issuer, expiry). The first sign-in of an admitted account creates its user with a `POST` that the script of "Connections" sends, never with a `GET`. With the user it creates one welcome episode: a copy of the template in `welcome/` of the feed bucket, which the backend can read and not write, and its link, owned by that user (#267). For add and retry the backend calls the entry with its own Google identity and the id of the user; the entry accepts that only from the account `BACKEND_ACCOUNT`. Add, retry, delete, the creation of the user, the regeneration of a token and the save and restore of a text are accepted only from the page itself (`Sec-Fetch-Site: same-origin`). Neither service logs a URL, a title or a text.

## The texts of a user

A user may change what each part of their episodes tells, in the page "Customize" (#305). Firestore `section_texts/<user id>-default` holds only the changed parts, as written. Only the user reads and changes them, through the backend, which takes the user from the identity of IAP. The rewrite step reads them and sends them with the article to the model that writes the episode. Each run also copies the texts used into `rewrite/<link id>.sections.json` of the pipeline bucket: the copies expire with that file, 30 days, then 7 of soft delete. No text of a user is written to a log, an error message or BigQuery.

## Removing a user

Only the maintainer removes a user, with `linkcast-ctl user remove` (#263); worker sessions are refused. One exception: `linkcast-ctl verify --env dev` (#278) creates a test user with the mark `test_user` and deletes that user, their links, files, counters and texts. It refuses a user without the mark. With `--env prod` only the maintainer runs it. Its tokens stay in memory. `--access-only` revokes the user, deletes their token hashes and takes the address out of the page's role in IAP, so page, feed and sending stop; `user reopen` gives the access back, and the old tokens stay dead. `--all` also deletes the episodes, links, run history, counters, texts of the sections and entry, which cannot be undone. It does not wait, and stops while a link is in progress. Accepted: IAP takes a few minutes, so a first sign-in in them creates a new user, which running `--all` again removes; and a link accepted just before the closing with no document yet, or a run that restarts after more than an hour, may leave something behind. The maintainer is never removed. Access through a group or a domain cannot be removed by the command: the user is revoked and nothing is deleted. The command prints no policy, other address, token or hash. Some copies stay in Google Cloud until they expire, the longest being the audit log of IAP, with the address, for 400 days: [docs/gcp-project.md](docs/gcp-project.md#what-stays-after-a-user-is-removed).

## The tokens

- The code makes every token from 256 random bits. The page shows a user's two tokens once, when the user is created and when they are regenerated ("Connections"), in the answer to that action only, never in the page itself. A regeneration stops the old token at once. `linkcast-ctl user add` also shows a new user's tokens once. Where there is a web page, they are in an invitation email that the command prints and copies to the clipboard, and that the maintainer sends from their own mail (#269): the two tokens travel in that email, and the maintainer can see them. The maintainer accepts this; a leaked token is regenerated in "Connections". The maintainer's two service tokens are also in Secret Manager, never in the repository, in the logs, in an issue or in a pull request. The runbooks use placeholders only.
- Every token is checked by its hash, at every request, so a revoked user is refused at once. The feed service gives the same `404` for a wrong token, a missing one, an unknown address and the files of another user. The entry answers `401` to a wrong or missing token. If Firestore cannot be read, the answer is `503`.
- The Cloud Run services of the feed and of the entry allow unauthenticated calls (`roles/run.invoker` for `allUsers`) because a podcast app cannot log in. The token is the protection, and the bucket stays private.
- A leaked token of a user is regenerated in "Connections", or removed by hand: [infra/users.md](infra/users.md), "A leaked token".

## Logs

- Cloud Run's automatic request log records the full address, so the token. Terraform creates a Logging exclusion for that log of the service **before the first deploy**. If the exclusion was missed, replace the tokens. A sending token travels in a header, which that log does not hold.
- The service writes its own log: route name, status, size and user agent, never the path or the token. The error logs of the application never contain the path (only the route name and the exception type), the error log of gunicorn has the segment after `/feed/` replaced, and the container runs without an access log.
- No service logs an address or a token. Tests check it.

## Threat model of the agent sessions

The project defends against a Claude session doing something the maintainer did not ask for without a prompt: using a lasting login (GitHub as the owner, Google Cloud), reaching a secret (the API secret, the feed token, a token of a user, a key), deploying or changing the GCP project, merging to `main`, or changing its own rules. The controls are the role tokens, the rulesets, the `deny` entries, the absence of a lasting Google Cloud login and the maintainer's approval of every PR to `main`. The approval of a design is the maintainer's yes in the chat, which the session records in a comment on the issue: a written rule that GitHub cannot verify (#277). Worker sessions have scoped access to the current GCP project, which holds only `dev`, through the service account `AGENT_SA`: what they can do at worst is listed in `docs/maintainer-agent-workflow.md` ("GCP access of the sessions"): deploy code that runs as a runtime account and so reaches what it reaches (the paid APIs, which cost money, and the tokens in the requests it receives; as the backend's account it can add links for any user within their limits, and replace their tokens); start executions outside the daily limit; send any audio to Speech-to-Text, which costs money; change or delete Cloud Run services and the workflow; delete the release trigger of `dev` or cancel its builds; delete or rewrite Firestore documents (the users and their tokens included), the BigQuery table and the objects under `dev/`; read all logs. Code that an agent reviewed and the maintainer has not yet approved runs in `dev` before the merge (#327), as a normal step of every issue (#277), with the runtime accounts: it reaches the paid APIs, the tokens in the requests and the data of the users of `dev`. `deploy.sh` gives `prod` only the code of `main`. They cannot change IAM, enable an API, create a bucket, an account or a key, read or write a secret directly, or touch billing. They never get access to the `prod` project, and one command (disabling `AGENT_SA`) stops it all. Out of scope: hostile processes of the maintainer's own macOS user (another process writing files, git config, hooks or the environment). If those exist, the Mac is compromised and LinkCast is not the first concern. Findings that rely on them are not blocking. A restricted API key for scouting (restricted to the APIs listed in `scouting/README.md`, low project quotas) is on the maintainer's Mac outside the repository, as `scouting/README.md` describes; a session that misuses it is limited by the restriction and the quotas.

## What protects the repository

| Control | What it covers |
|---|---|
| `.gitignore` for `.env`, `client_secret*.json`, `credentials.json`, service account keys, the local `gcp.env` files of `dev` and of `prod` (the real values of the runbook variables), the old `setup.sh`, and the files Terraform writes (`.terraform/`, state, saved plan) | accidental commits of credentials and identifiers |
| Terraform: only the maintainer runs `plan` and `apply`, with `terraform.sh`, which refuses a session; `apply`, `destroy`, `import` and `state` are under `deny`, and sessions have no login for `prod` and no access to the state | changes to the projects of `dev` and `prod` |
| Terraform, the provider (lock file) and the download in CI (SHA-256) pinned to one version, updated by hand | a changed tool or provider |
| Dependabot with a 7-day cooldown | outdated dependencies, grouped in few pull requests |
| Actions pinned to commit SHAs | the workflows that test the code |
| Base image of the four Dockerfiles and the step image of the release trigger pinned by version and digest, with no automatic base image updates | an operating system layer that changes without a merge and a deploy |
| Branch rules on `main` (see `docs/maintainer-agent-workflow.md`) | unreviewed or unsigned changes |
| No lasting Google Cloud login of the owner in reach of a session: the owner's login lives in `~/.config/gcloud-owner`, set only where `AGENT_ROLE` is empty; worker sessions use `~/.config/gcloud-agents`, logged in as an account that can only impersonate `AGENT_SA`; the default configuration has no login (see `docs/maintainer-agent-workflow.md`) | deploys, resources and spending beyond the agents' roles |
