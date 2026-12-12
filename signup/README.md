# Sign-up service

The small service behind the website's "Get the report by email" box. It runs for free on Cloudflare and keeps the
list of subscribers. Nothing here needs Node or a command line: you paste two things into the Cloudflare dashboard.

```
website form ──POST──> Worker (worker.js) ──stores──> D1 database
                          │ asks GitHub to run send-confirmations.yml
                          ▼
GitHub Action ──asks the Worker who is waiting──> sends "confirm" emails through your Gmail
                                                 └> after each daily report, also emails the confirmed subscribers
```

- A person signs up, gets an email, presses **Confirm**. Only then do they receive reports.
- Every newsletter has an unsubscribe link (and the Unsubscribe button of Gmail/Apple Mail). Unsubscribing deletes the address.
- The site's **Unsubscribe** page takes an address and emails it a link; typing an address never unsubscribes anyone by itself.
- Addresses live only in the Cloudflare database. They are never in the repository and never printed in the Actions logs.

## One-time setup (about 15 minutes)

You need a free account at [cloudflare.com](https://dash.cloudflare.com/sign-up). Menu names change now and then; the idea stays the same.

### 1. The database
1. Dashboard > **Storage & Databases** > **D1 SQL Database** > **Create database**. Name it `hametaraf-signup`.
2. Open it, go to the **Console** tab, paste the contents of [`schema.sql`](schema.sql), and run it.

### 2. The Worker
1. Dashboard > **Workers & Pages** > **Create** > **Create Worker**. Name it `hametaraf-signup` and press **Deploy**.
2. Press **Edit code**, delete the sample, paste the whole of [`worker.js`](worker.js), and press **Deploy**.
3. Copy the Worker's address from the top of its page. It looks like `https://hametaraf-signup.<your-name>.workers.dev`.

### 3. Connect the database and add the settings
In the Worker: **Settings**.
1. **Bindings** > **Add** > **D1 database**. Variable name `DB` (exactly), database `hametaraf-signup`.
2. **Variables and Secrets** > add these:

| Name | Type | Value |
|---|---|---|
| `SITE_URL` | Text | `https://nmirfallah.github.io/HameTarafNews/` (with the trailing slash) |
| `GITHUB_REPO` | Text | `nmirfallah/HameTarafNews` |
| `ADMIN_TOKEN` | Secret | a long random string, see below |
| `GITHUB_TOKEN` | Secret | a GitHub token, see below |

Make the `ADMIN_TOKEN` value in a terminal: `python -c "import secrets; print(secrets.token_urlsafe(32))"` and keep it for step 5.

**GitHub token:** GitHub > Settings > Developer settings > Personal access tokens > **Fine-grained tokens** > Generate.
Repository access: only `HameTarafNews`. Permission: **Actions: Read and write**, nothing else. (This lets the Worker start the
confirmation-email job. It cannot read or change your code.)

### 4. Point the website at the Worker
In `config.yaml`:
```yaml
site:
  subscribe_url: "https://hametaraf-signup.<your-name>.workers.dev/subscribe"
```
Commit and push. The site is rebuilt after the next daily run, or run the *Morning News* workflow once.

### 5. Give the daily job access
GitHub repo > Settings > Secrets and variables > Actions > **New repository secret**:

| Name | Value |
|---|---|
| `SIGNUP_URL` | the Worker address, **without** `/subscribe` and without a trailing slash |
| `SIGNUP_ADMIN_TOKEN` | the same string as the Worker's `ADMIN_TOKEN` |

(The `SMTP_*` secrets you already have are used for the emails.)

### 6. Turn on GitHub Pages
Repo > Settings > **Pages** > Source: **GitHub Actions**.

## Option: deploy the Worker from GitHub instead of pasting

If you installed the Cloudflare GitHub app, Cloudflare can build the Worker from this folder on every push.

1. Do step 1 (the database) above, then copy the database's **ID** into `database_id` in [`wrangler.toml`](wrangler.toml) and push.
2. Dashboard > **Workers & Pages** > **Create** > **Import a repository** > pick `HameTarafNews`.
   Project name `hametaraf-signup`, **Root directory** `signup`, build command empty, deploy command `npx wrangler deploy`.
3. After the first deploy, add the two secrets (step 3, second table). `SITE_URL`, `GITHUB_REPO` and the `DB` binding
   come from `wrangler.toml`, so do not add those by hand.
4. Continue with steps 4 to 6 above. From now on, a push that changes `signup/` redeploys the Worker; to undo a bad one,
   open the Worker's **Deployments** tab and roll back.

## Test it
1. Open the site, sign up with your own address. You land on "Check your email".
2. Within a minute or two the **Send sign-up confirmations** workflow runs (Actions tab) and the email arrives. Check spam the first time.
3. Press the button in the email, then **Confirm my subscription**.
4. Run *Morning News* with `email_only` checked to send the newest report; you are in the list now.
5. Use the unsubscribe link in that email and check you stop receiving it.

## Limits and safeguards
- At most `MAX_PENDING_PER_DAY` sign-ups a day (default 100), one confirmation per address per hour, unconfirmed ones deleted after 7 days.
- A hidden form field catches simple bots. If sign-ups get abused, add Cloudflare Turnstile to the form.
- Gmail allows about 500 emails a day, counting confirmations. Past a few hundred subscribers move to a sending service
  (change only the `SMTP_*` secrets; the code stays the same).
- Export or inspect the list any time in the D1 console: `SELECT email, status FROM subscribers;`
