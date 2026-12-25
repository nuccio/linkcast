# Runbook: the website linkcast.it

The website of #291 is one static page in [`website/`](../website/template.html), served by Firebase Hosting in the `prod` project. [`website.tf`](terraform/prod/website.tf) describes two APIs, Firebase, the site `linkcast-it` and four domains: `linkcast.it` shows the page; `www.linkcast.it`, `linkcast.online` and `linkcast.org` redirect to it.

**Only the maintainer runs it**, from their own terminal, at the root of the checkout. Use a new window, and close it at the end: the variables of `prod` stay in it. Paste one block at a time.

- **Cost:** Hosting has a free quota, then $0.15 per GB sent. The budget of `prod` warns and stops nothing.
- **Public:** the site id and everything in `website/static/`, the MP3 included. The feed bucket stays private.

## Set up once

### 1. Accept the terms of Firebase

Open the [Firebase console](https://console.firebase.google.com) with the account that owns `prod`, and accept the terms if it asks. Create no project there.

### 2. Load the values

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
echo "$PROJECT_ID"
```

Expected: the id of `prod`. If it is empty, stop.

### 3. Enable the two APIs

Free. Done first, so that the `apply` does not meet an API that is still starting.

```bash
gcloud services enable firebase.googleapis.com firebasehosting.googleapis.com --project "$PROJECT_ID"
```

Expected: `finished successfully`. Go back: not needed.

### 4. Read the plan

`init` downloads the second provider, `google-beta`. Nothing changes in the project.

```bash
cd ~/Dev/LinkCast/infra/terraform/prod
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/prod/gcp.env -out=prod.tfplan
```

Expected: `Plan: 8 to add, 0 to change, 0 to destroy.` when the foundations exist; `53 to add` on a new project. If anything is to change or destroy, stop. Go back: `rm prod.tfplan`.

### 5. Apply that plan

**Firebase cannot be removed from a project afterwards.** The site and the domains can, with a PR that takes them out of `website.tf` and another `apply`.

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform apply prod.tfplan
rm -f prod.tfplan
```

Expected: `Apply complete! Resources: 8 added, 0 changed, 0 destroyed.`

| Message | What to do |
|---|---|
| `403` on the Firebase project | Step 1 is missing. Then steps 4 and 5 again |
| `SERVICE_DISABLED` | Wait 5 minutes, then steps 4 and 5 again |
| The site id is taken or reserved | Open an issue: the id changes in `website.tf` and in `website/firebase.json` |

### 6. Deploy the page

[Deploy](#deploy) now: the page is ready when the domains start to work.

### 7. Set the DNS records

In the Firebase console, open the project of `prod`, then Hosting. The setup of each of the four domains shows the records to add. Terraform prints them too:

```bash
cd ~/Dev/LinkCast/infra/terraform/prod
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform apply -refresh-only -var-file=../../../config/prod/gcp.env
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform output website_dns
cd ~/Dev/LinkCast
```

Answer `yes` to the first command: it only updates the state. Then, where each domain is registered:

- [ ] Add every record under `desired`.
- [ ] Remove the `A`, `AAAA` and `CNAME` records of the same name that the registrar put there, such as a parking page.
- [ ] Leave the records for email (`MX`, and the `TXT` of SPF).
- [ ] Keep the `TXT` record of Firebase for good: it proves the ownership. Without it for 30 days, Firebase removes the domain.

Go back: remove the same records. The certificate comes by itself once the records are visible. It can take some hours.

### 8. Check the addresses

```bash
curl -sS -o /dev/null -w '%{http_code} %{url_effective}\n' https://linkcast.it/
for name in www.linkcast.it linkcast.online linkcast.org; do curl -sS -o /dev/null -w "%{http_code} ${name} -> %{redirect_url}\n" "https://${name}/"; done
```

Expected: `200` for `linkcast.it`, and `301` to `https://linkcast.it/` for the others. A certificate error means that it is not ready yet.

## Deploy

The first time on a computer, install the Firebase CLI (`brew install firebase-cli`) and log in. The browser opens: choose the account that owns `prod`.

```bash
firebase login
```

Then, for every deploy, [`website-deploy.sh`](../website-deploy.sh) (#295). First the dry run, which checks and builds and publishes nothing:

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
./website-deploy.sh --dry-run
```

Expected: `Written: website/dist`, then `Dry run: nothing was published.` Then publish:

```bash
cd ~/Dev/LinkCast
./website-deploy.sh
```

Expected: `Published commit:` with the commit, then `https://linkcast.it/ answers 200`. The page is also at once on `https://linkcast-it.web.app`, which stays public. A browser can keep the old files for one hour.

The script takes the project id from `config/prod/gcp.env`, never prints it, and never logs in or out. It refuses to run in a Claude session.

| Message | What to do |
|---|---|
| `not on main`, `not clean`, `not the same commit as origin/main` | Bring the checkout to a clean `main`, equal to `origin/main` |
| `missing tool`, `no working Firebase login` | Install the CLI or log in, as above |
| `the build or the deploy failed` | Read the log named in the message: it may hold the project id. Then delete its folder |
| `the site is published, but` | The deploy is done. Open the page, and repeat step 8 |

To look at the page before a deploy, with no login:

```bash
cd ~/Dev/LinkCast
python3 website/build.py
python3 -m http.server 8000 --bind 127.0.0.1 --directory website/dist
```

Open `http://localhost:8000`. Stop it with Ctrl+C.

## Take the site offline

[`website-ctl.sh`](../website-ctl.sh) stops the site without deleting it, and starts it again. The domains are one Hosting site, so they stop and start together. The app, the feed and the entry are not touched. To see what each domain answers, with no login:

```bash
cd ~/Dev/LinkCast
./website-ctl.sh status
```

Expected, when it is online: `linkcast.it: online`, and `redirects to linkcast.it` for the others. To stop it, type `stop` when asked:

```bash
cd ~/Dev/LinkCast
./website-ctl.sh stop
```

Expected: `linkcast.it: offline`. The other domains say `offline` or still redirect there. If it still says `online`, wait a minute and run `status` again. A browser can show the old files for one hour. Leave the DNS as it is.

To start it, from a clean `main`:

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
./website-ctl.sh start
```

It runs `website-deploy.sh`, so it publishes the current `main`, which can be newer than what was online. Expected: the lines of a deploy, then the status with `online`.

## Return to an earlier version

In the Firebase console, Hosting, "Release history": open the menu of the version, then "Roll back".

From the terminal: run this line, then paste the id of the version from that table and press Enter.

```bash
read -r "VERSION?Version id: "
```

Then, in the same window:

```bash
cd ~/Dev/LinkCast
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
firebase hosting:clone "linkcast-it@${VERSION}" linkcast-it:live --project "$PROJECT_ID"
```

Expected: the confirmation of the copy to `live`. The next deploy publishes `main` again, so correct `main` too.

## Change a text, or add a language

The texts are in `website/languages/en.json`. A new language is a new file with the same keys, for example `it.json`: the build writes it under `/it/`. An Italian file also needs a line in `tests/test_repository_language.py`.
