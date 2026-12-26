# Runbook: the website

The website of #291 is one static page, served by Firebase Hosting in the `prod` project. Its files, and how to deploy them, are in the repository [`linkcast-website`](https://github.com/nuccio/linkcast-website). This runbook creates the site and its domains. [`website.tf`](terraform/prod/website.tf) describes two APIs, Firebase, the Hosting site and its domains: one domain shows the page, the others redirect to it. The site id and the domains are in `config/prod/gcp.env`, in no tracked file.

**Only the maintainer runs it**, from their own terminal, at the root of the checkout. Use a new window, and close it at the end: the variables of `prod` stay in it. Paste one block at a time.

- **Cost:** Hosting has a free quota, then $0.15 per GB sent. The budget of `prod` warns and stops nothing.
- **Public:** the site id and everything the site serves, its copy of the welcome episode included. The feed bucket stays private.

## Set up once

### 1. Accept the terms of Firebase

Open the [Firebase console](https://console.firebase.google.com) with the account that owns `prod`, and accept the terms if it asks. Create no project there.

### 2. Load the values

The website needs three lines in `config/prod/gcp.env`, as in its template `config/prod/gcp.example.env`:

- `WEBSITE_SITE_ID`: the id of the Hosting site, the same as in `firebase.json` of `linkcast-website`. It is not the default one, which is the project id.
- `WEBSITE_DOMAIN`: the domain that shows the page.
- `WEBSITE_REDIRECT_DOMAINS`: the domains that redirect to it, separated by commas, with no spaces.

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
printf '%s\n' "$PROJECT_ID" "$WEBSITE_SITE_ID" "$WEBSITE_DOMAIN" "$WEBSITE_REDIRECT_DOMAINS"
```

Expected: the id of `prod`, then the three values. If a line is empty, stop.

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

Expected: `Plan: 8 to add, 0 to change, 0 to destroy.` when the foundations exist; `53 to add` on a new project. If anything is to change or destroy, stop. If Terraform asks for a value, a line of step 2 is missing: press Ctrl+C. Go back: `rm prod.tfplan`.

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
| The site id is taken or reserved | Change `WEBSITE_SITE_ID`, and the id in the `firebase.json` of `linkcast-website`. Then steps 4 and 5 again |

### 6. Deploy the page

Deploy now, from [`linkcast-website`](https://github.com/nuccio/linkcast-website): the page is ready when the domains start to work.

### 7. Set the DNS records

In the Firebase console, open the project of `prod`, then Hosting. The setup of each domain shows the records to add. Terraform prints them too:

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
cd ~/Dev/LinkCast
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
curl -sS -o /dev/null -w '%{http_code} %{url_effective}\n' "https://${WEBSITE_DOMAIN}/"
echo "$WEBSITE_REDIRECT_DOMAINS" | tr ',' '\n' | while read -r name; do curl -sS -o /dev/null -w "%{http_code} ${name} -> %{redirect_url}\n" "https://${name}/"; done
```

Expected: `200` for the first line, and `301` to that address for the others. A certificate error means that it is not ready yet.

## Everything else

Preview, deploy, status, taking the site offline and returning to an earlier version are in the `README.md` of [`linkcast-website`](https://github.com/nuccio/linkcast-website). The files of the page and their history before the move are in the git history of this repository, under `website/`.
