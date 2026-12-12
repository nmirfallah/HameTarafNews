# HameTarafNews

HameTarafNews watches what is trending in the news and on social media, then answers a harder
question: **do different groups talk about it differently, and who is saying what?**

Once a day it finds the topics people are talking about (or takes a subject you choose),
collects articles and posts about each one, uses an AI model to work out the competing
framings, checks that the split is real and not imagined, and labels the news outlets and
accounts by how they frame the topic. The result is a Markdown report committed to this repo.

> **Keep this repository private.** It stores per-outlet and per-account labels in `data/`.
> It is built as a personal research tool.

## Which command do I run?

| Command | What it does |
|---|---|
| `python run.py --open` | **The main program.** Checks every trend source, picks the trending subjects, collects coverage, and writes the report (then opens it in your browser). |
| `python run.py --subject "Iran" --open` | Same, but for one subject you choose instead of discovered ones. |
| `python run.py --open-latest` | Reopens the newest report without running anything. |
| `python run.py --why "Iran"` | Explains what happened to a story in the latest run: whether any source returned it, which topic it landed in, and why that topic was or was not analysed. |
| `python run.py -j irna.ir --open` | **Focus on one source.** The normal analysis, plus that source's own articles (translated) added to every topic, with a "What IRNA reported" section showing original and English. |
| `python run.py -j irna.ir --only --open` | Analyse **only** that source: its own headlines decide the topics, and no other source is used. |
| `python run.py -j irna.ir --translation-only` | Skip the news analysis and just show the source's items next to their translations, with quality checks. |
| `python kb.py show "Tasnim News Agency"` | Look things up in the **knowledge base** (who is connected to whom, with sources): see "Knowledge base" below. |
| `python check_sources.py` | Diagnostic only: tests whether each website responds. It makes no report. |

## Contents
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Run it daily with GitHub Actions](#run-it-daily-with-github-actions)
- [Configuration](#configuration)
- [Using a different AI model](#using-a-different-ai-model)
- [Adding a data source](#adding-a-data-source)
- [What you get](#what-you-get)
- [Project layout](#project-layout)
- [Reading the labels responsibly](#reading-the-labels-responsibly)
- [Known limits](#known-limits)
- [Plans and specs](#plans-and-specs)

## How it works

1. **Discover.** Trend signals come from Google Trends, Wikipedia, Hacker News, Mastodon, Bluesky,
   your news feeds and Google News top stories as seen from several countries. The AI groups them into
   topics, and every topic gets a **trend score** that rewards both breadth (how many platforms) and volume
   (how many *different news outlets* cover it). A topic qualifies by trending on `min_platforms` platforms
   or by being covered by `min_news_outlets` outlets, so a big story with no spike on search or social media
   is not dropped. All qualifying topics are ranked by score. The top `topics_per_day` get the full analysis
   and the rest are listed under "Also trending" with their headlines, so nothing is hidden (set
   `topics_per_day: 0` to analyse all of them). Topics on your `watchlist` are always analysed.
   Every run saves what it saw to `data/discovery/<date>.json`; `python run.py --why "Iran"` reads it.
   Skip this step with `--subject "..."`.
2. **Collect.** Articles come from Google News RSS plus your own feed list. Posts come from
   Bluesky, Mastodon and Hacker News comments.
3. **Find framings.** The AI proposes up to five ways different groups talk about the topic,
   describing what a post *does*, not who the author is. It may answer "no distinct framings".
   Framings are saved per topic and frozen so labels stay comparable from day to day.
   Edit the saved file and your version is kept.
4. **Test the divide.** Every item is labelled by two independent passes (different item order
   and framing order). An item keeps a label only if both passes agree. The agreement score
   (Cohen's kappa) and the share of items with a clear framing produce a verdict:

   | Verdict | Meaning |
   |---|---|
   | `strong` | Two or more framings are well represented and the labelling is reliable |
   | `one-sided` | One framing dominates |
   | `weak` | Most items are neutral or unlabelled |
   | `unreliable` | The two passes disagree too much; any split may be imagined |
   | `no distinct framings` | The sample showed one shared reaction |
   | `insufficient data` | Too few items were found |

5. **Profile sources.** Per-outlet and per-account counts accumulate across days. A label
   appears only after enough items (default 10 per outlet, 15 per account), and always shows
   its sample size, a confidence level and quoted evidence.
6. **Report.** The main story, how each side differs, points of disagreement, and the numbers behind it in
   a collapsible "Analysis details" section.

**The report shows, for each trending topic (ranked by how much it is trending):**

```
#1  Hamas attack on Israel          (trending on 5 platforms)

  The main story        what most outlets report, stated once
  How each side differs only what each group adds, stresses or words differently
     Israeli media (right-leaning):  ...
     Iranian media (left-leaning):   ...
     Reported much the same as the main story: US independent media
  Points of disagreement  specific facts or numbers that groups contradict each other on
```
Nothing is said twice: the shared facts appear once in the main story, each side's block holds only its
own extra details, emphasis, wording and omissions, and groups with nothing distinct are listed in one line.
Groups are the country and ownership type of an outlet (for articles) or the platform (for posts), split
by the outlet's political leaning where it is known, for example
`United States independent media (right-leaning)` or `Russia state-linked media`.
Open it as a web page with `python run.py --open`, or `python run.py --open-latest`
to reopen the newest one without running anything.

The AI does the judgment work (grouping, framing, labelling, writing). Plain code does the
counting, thresholds and history, so the numbers are exact and cheap.

## Quick start (Windows PowerShell)

Requires [Python 3.10+](https://www.python.org/downloads/windows/) (tick "Add python.exe to PATH"
in the installer) and [Git for Windows](https://git-scm.com/download/win).

```powershell
git clone https://github.com/YOUR_USERNAME/HameTarafNews.git
cd HameTarafNews

python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt

$env:ANTHROPIC_API_KEY = "your_key_here"      # lasts for this PowerShell window only

python run.py --subject "AI regulation"       # analyse one subject you choose
python run.py                                 # auto-discover today's trending topics
python run.py --topics 5                      # auto-discover, analyse 5 topics
python run.py --open                          # run, then open the HTML report in your browser
python run.py --open-latest                   # just reopen the newest report
```

Notes for Windows:
- If `Activate.ps1` is blocked, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`
  once in that window and activate again.
- If `python` is not found, use `py` instead (for example `py -m venv .venv`).
- To keep the API key permanently: `setx ANTHROPIC_API_KEY "your_key_here"`, then open a new window.
- Git may print "LF will be replaced by CRLF" warnings. They are harmless.

On macOS or Linux, use `python3`, `source .venv/bin/activate` and `export ANTHROPIC_API_KEY=...`.

Run the tests (offline: no network and no API key needed):

```powershell
python -m unittest discover -s tests            # everything (about 900 tests, a minute or two)
python -m unittest discover -s tests -v         # list each test
python -m unittest tests.test_stance            # one file (run from the project folder)
```

**Before your first real run,** check every source with `python check_sources.py`
(add `--llm` to also test your API key and model names).

**First run:** read the log. Every data source fails softly with a warning, so one broken
feed or endpoint never stops a run. Remove or fix any source that keeps warning.

## Run it daily with GitHub Actions

1. Push this project to a **private** repository.
2. Go to *Settings, Secrets and variables, Actions, Repository secrets* and add (names must match exactly):
   - `ANTHROPIC_API_KEY` (required; the key must belong to an Anthropic account that has credit)
   - `BSKY_HANDLE` and `BSKY_APP_PASSWORD` (optional; Bluesky search needs an app password)
   - `SMTP_USERNAME` and `SMTP_PASSWORD` (to email the report; see "Email the report" below)
3. `.github/workflows/morning-news.yml` runs every day at 10:00 New York time. Each run: installs the dependencies, checks the
   secret exists (failing with a clear message if not), runs `python run.py`, shows the report in the job
   summary, keeps the HTML report as a downloadable artifact for 14 days, commits the new files in `data/`, and finally
   emails the report to the website's confirmed subscribers (see "Website and email sign-up" below).
4. **Test it once by hand:** *Actions* tab, **Morning News**, **Run workflow**. You can enter a subject, or
   a number of topics to analyse in depth (for a cheaper first run, try 2). Open the run and check that
   "Run analysis" ends with `report written` and that "Commit results" made a commit.

What a healthy run looks like: the log shows the trend sources returning signals, then one block of requests per
analysed topic, then `report written: data/reports/<date>.md`. A full run of 8 topics can take 20-40 minutes,
so the job has a 60 minute limit; two runs never overlap.

If a run fails:

| Symptom | Cause and fix |
|---|---|
| `The ANTHROPIC_API_KEY secret is missing or empty` | The secret is not a *repository* secret with exactly that name (check spelling, and that it is not only an Environment or Dependabot secret). |
| `Your Anthropic API credit balance is too low` | Add credit at console.anthropic.com > Plans & Billing, in the organization that owns the key. |
| `The API key was rejected` | The key was revoked or mistyped. Create a new one and update the secret. |
| `git push` is rejected | Branch protection blocks the bot. Allow GitHub Actions to push to the branch, or push reports to a separate branch. |
| Many source warnings, few articles | Some sites (Google News especially) rate-limit GitHub's servers. The run still completes with less data; lower `agencies.search` or `topics_per_day`, or retry later. |

Cost: GitHub Actions minutes are free for this (a private repo has 2,000 a month; a 30 minute daily run uses about
900). The Anthropic API usage is billed separately and grows with `discovery.topics_per_day`.

## Email the report

**Who gets it:** the people who signed up on the website and confirmed (see "Website and email sign-up" below), plus anyone
in the optional `EMAIL_RECIPIENTS` repository secret (addresses separated by commas, semicolons or spaces) or an optional
`emails.yaml` file. Each address gets its own message, so nobody sees anyone else's address. Keep addresses out of the
repository, which is public: use the sign-up service or the secret, never a committed file.

The email contains the main story, how each side differs and the points of disagreement for every analysed topic, plus the
"Also trending" headlines, with the full report attached as a PDF. The subject reads `HameTarafNews 2026-11-10: <top topics>`.

`emails.yaml` is optional. Without it the defaults apply (attach the PDF, subject prefix `HameTarafNews`, three topics in the
subject). To change them, create it next to `config.yaml`:

```yaml
enabled: true                 # false pauses emails without touching the workflow
subject_prefix: HameTarafNews
topics_in_subject: 3
attach: [pdf]                 # pdf, html = the full readable report, markdown = plain text; [] = none
```

**One-time setup with Gmail** (any SMTP provider works; change `SMTP_HOST` and `SMTP_PORT`):
1. In the Google Account that will *send* the mail, turn on 2-Step Verification, then create an **app password**
   (Google Account > Security > 2-Step Verification > App passwords). It is 16 characters. Your normal password
   will not work, and nobody else should ever see this password.
2. Add repository secrets (*Settings > Secrets and variables > Actions*):
   - `SMTP_USERNAME`: the full Gmail address that sends the mail (it may be the same one that receives it)
   - `SMTP_PASSWORD`: the app password
   - optional: `SMTP_HOST` (default `smtp.gmail.com`), `SMTP_PORT` (default `587`, STARTTLS; `465` uses SSL),
     `MAIL_FROM` (default: the username)
3. Run the workflow by hand once (*Actions > Morning News > Run workflow*) and check "Email the report".
   Untick "Email the report" in that dialog to skip emailing on a manual run.

**Test it from your PC first** (PowerShell, in the project folder, after at least one `python run.py`):
```powershell
python send_report.py --dry-run          # no credentials needed: builds the email, saves data\email-preview.html
$env:SMTP_USERNAME = "you@gmail.com"
$env:SMTP_PASSWORD = "xxxx xxxx xxxx xxxx"       # the app password; this lasts for the current window only
python send_report.py --to you@example.com   # send only to this address
python send_report.py                    # send to everyone (needs SIGNUP_URL and SIGNUP_ADMIN_TOKEN to include website subscribers)
python run.py --email                    # run the analysis, then email it
```

Troubleshooting (run `python send_report.py --diagnose` first: it checks the connection to the mail server port by
port, sends nothing and needs no password, and tells you what to do):

| Message | Meaning and fix |
|---|---|
| `failed while connecting: SMTPServerDisconnected: Connection unexpectedly closed: timed out` (also `The read operation timed out`) | The connection was made but the server's greeting never arrived, on every try: something is silently stalling mail traffic. It is almost always local: antivirus email scanning (turn off its mail/e-mail scanning, often called Mail Shield, Mail Anti-Virus or Email protection, or add python.exe as an exception), a VPN or proxy, a broken IPv6 route, or a network that filters SMTP. `--diagnose` tests IPv4 and IPv6 separately; the sender already retries over IPv4 only and then on port 465. Test another network such as a phone hotspot, and in PowerShell `Test-NetConnection smtp.gmail.com -Port 587`. GitHub Actions sends from GitHub's network, so the daily email can work even when your PC cannot send. |
| `failed while connecting: SMTPServerDisconnected: Connection unexpectedly closed` (no "timed out") | The connection opened and was closed at once: the same causes, most often antivirus email scanning or a proxy. |
| `failed while connecting: ... TimeoutError / ConnectionRefusedError` | A firewall, VPN, ISP or corporate network is blocking the mail ports. Same remedies as above. |
| `rejected the login` | The app password is wrong or 2-Step Verification is off (Google Workspace admins can also disable app passwords). Use the full Gmail address and the 16-character app password. |
| `Missing SMTP_USERNAME` | The secret or environment variable is empty or misnamed. |
| `failed while logging in` / `failed while sending` | The connection worked but the server then dropped it or refused a recipient. These are never retried, so nobody receives two copies. |

If you set `SMTP_PORT` yourself, that port is used exactly; otherwise the order is 587, then 587 over IPv4 only, then 465, then 465
over IPv4 only, and the success message says which port worked. A failure after the connection is made is never retried. A personal Gmail account can send about 500 messages a day, far more than needed
here. The email step runs last, so a mail problem never stops the results from being saved.

## Configuration

Everything is in `config.yaml`. Anything you leave out falls back to the defaults in
`trendwatch/config.py`.

| Setting | Purpose |
|---|---|
| `llm.provider`, `llm.models` | Which AI provider and which models (`fast` for bulk labelling, `smart` for clustering and writing) |
| `discovery.enabled_sources` | Which trend sources to use |
| `discovery.topics_per_day` | How many topics to analyse each day |
| `discovery.min_platforms` | Platforms a topic must trend on |
| `collection.sources` | Which sources to collect articles and posts from |
| `analysis.min_items_outlet` / `min_items_account` | Sample size before a source gets a label |
| `analysis.min_kappa` | Minimum agreement between the two labelling passes |
| `news_feeds` | The RSS feeds to read; add outlets with different perspectives for a fuller picture |

## Using a different AI model

The whole app talks to the AI through one small interface, `trendwatch/llm/base.py`.

- **Other models from the same provider:** change `llm.models` in `config.yaml`.
- **OpenAI, Ollama, vLLM, LM Studio, OpenRouter or any OpenAI-style server:**
  ```yaml
  llm:
    provider: openai_compat
    models: {fast: llama3.1, smart: llama3.1}
    options: {base_url: "http://localhost:11434/v1"}
  ```
  Also `pip install openai`.
- **A different SDK:** subclass `LLM`, implement `complete()`, and add one line to `PROVIDERS`
  in `trendwatch/llm/__init__.py`. No other file changes.

## Adding a data source

Each source is a small module in `trendwatch/sources/`:

- A discovery source exposes `signals(cfg)` and returns a list of `Signal`.
- A content source exposes `search(topic, cfg)` and returns a list of `Item`
  (`kind="article"` for outlets, `kind="post"` for individual accounts).

Register it in `trendwatch/sources/__init__.py`, then enable it in `config.yaml`.

## Why am I not seeing labels?

There are two kinds of output, and they fill in at different speeds:

- **"What each side says"** works from the first run. It needs at least `narratives.min_group_items`
  items from a source group. Outlets whose country the AI could not identify are left out.
- **Per-outlet and per-account labels** (in "Analysis details") need history: 10 articles per outlet
  and 15 posts per account on the same topic (`analysis.min_items_outlet` / `min_items_account`).
  Until then the table shows progress such as `building (3/10 items needed)`. They are also skipped
  when the verdict is `no distinct framings` or `insufficient data`.
  For testing, lower both numbers in `config.yaml`.
- No accounts at all? Bluesky search needs the app-password login (see Quick start).

## Getting more perspectives

Coverage is only as varied as your sources. Add more `google_news_editions` (country codes), and add
RSS feeds for outlets from the countries or camps you want represented, with an optional `group`
in `config.yaml`. Outlets not written in English are not covered unless they publish an English feed.
Outlet-to-country assignments are made by the AI and saved to `data/outlet_groups.json`; fix any
mistakes there and your edits are kept.

## Choosing which outlets are in which group

Settings in `config.yaml` (defaults live in `trendwatch/config.py`) control this:

- `news_feeds`: outlets read through their own RSS feed (BBC, Guardian, NPR, Al Jazeera, Fox, DW,
  France 24 and RT by default).
- `news_sites`: outlets searched through Google News with a `site:` filter (Tasnim, Fars and The Grayzone
  by default). Use it for outlets whose RSS address you do not have.
- `agencies`: about 60 national news agencies listed in `trendwatch/agencies.py`, each tagged with its
  country and ownership type. They are searched through Google News (several domains per query) and
  grouped as `<Country> state-linked media`, `<Country> public media` or `<Country> independent media`.
  Set `agencies.enabled: false` to turn this off, or `agencies.search: false` to keep the grouping
  but skip the extra searches. Edit the list to add or fix agencies.
- `outlet_groups`: forces outlets into a named group, overriding the AI and the agency list. The group
  name is exactly what appears in the report ("According to Qatar state-linked media, ...").

Grouping order for each article: its website domain, then its outlet name, then the AI's guess
(cached in `data/outlet_groups.json`, which you can edit).

Al Jazeera, RT, Tasnim and Fars are placed in their country's `state-linked` group (Qatar, Russia,
Iran). The Grayzone is its own group rather than being filed under a funder, because its funding is
disputed: the outlet says it takes no government money, while critics point to ties between its staff
and RT/Sputnik. Move it in `outlet_groups` if you disagree.

Limits: the agency names and domains were written from memory and not verified one by one. Many agencies
publish mainly in other languages and will only show up when they publish English content. Reported
as closed or unreachable: Argentina's Telam (reported closed in 2024) and KCNA (no searchable domain).
Run `python check_sources.py` to see which agencies actually return results.

## Cheaper AI calls (batch and caching)

Set in `config.yaml` under `llm.options`:

- `batch: true` sends the two labelling passes of each topic through Anthropic's Message Batches API, which costs half.
  The answers take minutes instead of seconds. A request the batch cannot answer (or a batch that is late, after
  `batch_timeout_minutes`, default 20) is asked the normal way, so a batch problem costs time, not results. Batch usage
  appears in the "AI usage of this run" footer as `<model> (batch)` at half the configured price.
- `cache: true` marks the system prompt for prompt caching. The models only cache prefixes of 512 tokens or more, and our
  prompts are short and different on every call, so it is off: it would save nothing today.

To see what it saves, compare the cost in the footer of a run before and after (a run on 2026-12-07 cost $0.80 with
no batching: $0.28 on Haiku, $0.53 on Sonnet).

## Scoring the AI against your own labels (eval.py)

The two labelling passes agree with each other (Cohen's kappa), but that does not show they are right. `eval.py` checks
the AI against labels you write yourself, so a change of model or prompt can be judged by a number.

1. `python eval.py make --task leanings` writes `eval/labels/leanings.csv`: a random sample of outlets the pipeline has met,
   with an empty `expected` column. (`--task groups` does the same for the country group.) The model's own answer is
   deliberately not filled in, so you are not anchored by it.
2. Fill in `expected` for the ones you know (leave the rest empty; they are skipped). Leanings: left, center-left, center,
   center-right, right, or unknown. Aim for 50-100.
3. `python eval.py run --task leanings` asks the model exactly as the pipeline does, then prints accuracy, how many it got
   wrong vs. answered "unknown", kappa with your labels, the cost, the cost per accuracy point, and its mistakes.
   `--model smart` (or a model id) compares another model; `--note "text"` labels the run.
4. `python eval.py history` lists every saved run (`eval/runs.jsonl`) side by side.

A run costs a few cents and is never part of the daily job. To compare a new prompt wording, add it as `v2` next to `v1` in
`TASKS` in `trendwatch/evaluation.py` and run with `--prompt v2`.

## Citation check on the narratives

Every sentence of "The main story", "How each side differs" and "Points of disagreement" is checked against the
articles the writer model saw. A second, cheaper model (Haiku) says which article states each sentence and quotes the
words that show it; the code then confirms that quote is really in that article, so the checker cannot simply assert
support. In the report each sentence is followed by its source link(s); a sentence no article backs up is marked
"not supported" and one backed only in part is marked "only partly supported". Each topic ends with a line like
"Citation check: 11 of 14 sentences are backed by the articles cited; 3 flagged".

It costs one extra Haiku call per topic. Switch it off with `narratives: {check_citations: false}` in `config.yaml`.
If the check itself fails, sentences show no marks and the line says how many "could not be checked".

## Ask an AI about your data (MCP server)

`kb_mcp.py` serves the knowledge base and the daily reports to an AI assistant over MCP (Model Context Protocol), so it
can answer questions like "which outlets covering Iran are tied to its government, and how do they frame this story?"
by calling tools over your data instead of guessing. It is read-only: nothing it does can change the knowledge base or a report.

    pip install -r requirements-mcp.txt
    claude mcp add hametarafnews -- python C:/path/to/HameTarafNews/kb_mcp.py      # Claude Code
    python kb_mcp.py --list-tools                                                  # see what it offers

For Claude Desktop, add `{"hametarafnews": {"command": "python", "args": ["C:/path/to/HameTarafNews/kb_mcp.py"]}}`
under `mcpServers` in `claude_desktop_config.json`.

Tools: `list_topics` and `get_topic` (a day's topics: framings, main story, how each source group differs, and the outlets
covering it, each with the ties the knowledge base records for it); `search_entities`, `entity_profile`, `claims_about`,
`connections`, `tied_to` (everything with a chain of ownership/funding/state links to a target), `disputed_claims`,
`kb_stats`, and `sql` (a read-only SELECT). Every claim keeps its status (documented ... alleged, denied) and source link,
so the assistant can say how firm a tie is. The daily job does not use or need the `mcp` package.

## Other languages

HameTarafNews reads sources in any language the AI model understands.

1. **Detect.** Each article or post gets a language code. The source's own metadata is trusted first (Bluesky
   and Mastodon posts carry a language, RSS feeds can declare one, and Google News editions have one). Only
   items with no metadata are guessed from their script and common words (Persian vs Arabic vs Urdu,
   Russian vs Ukrainian, Spanish, French, German and so on). Plain ASCII text with no clue is taken as English.
2. **Translate.** Non-English items are translated into English by the fast model, in batches. The translation
   is faithful (names, numbers and loaded terms are kept as written). The original text is always kept, and
   translations are cached in `data/translations.json` so the same article is never paid for twice.
3. **Analyse in English.** Framing labels, group summaries and evidence quotes all use the English text, so
   an Arabic outlet and a Russian outlet are compared on equal terms. The report lists which languages
   were translated for each group, and quotes taken from translated items are translations.
4. **Search in other languages.** For each topic the model writes search terms in the languages you configure
   (cached in `data/keyword_translations.json`), and they are searched through Google News editions
   such as Egypt in Arabic or Israel in Hebrew. Named outlets can list `langs`, so Tasnim and Fars are also
   searched with Persian terms.

Change the languages under `languages:` in `config.yaml`. Turn translation off with `translate: false`
and native-language searching with `search_native: false`.

### Focusing on one source (`-j`)

`-j` (or `--journal`) takes a domain, an outlet name from the agency list, or a feed URL:

```powershell
python run.py -j irna.ir --open                   # normal analysis + what irna.ir reported on each topic
python run.py -j irna.ir --only --open            # only irna.ir: what is it covering, and how does it frame it
python run.py -j "Tasnim News Agency" --open      # an outlet name
python run.py -j https://www.tasnimnews.ir/fa/rss --open   # a feed URL
python run.py -j irna.ir --subject Iran --open    # one subject, with irna.ir included
python run.py -j irna.ir --lang fa -n 60          # ask Google News for Persian pages, fetch 60 items
python run.py -j irna.ir --no-cache               # ignore saved translations and translate again
```

How the source is found, in order: a feed you configured, the URL itself if it is a feed, a feed discovered on the
site (the links its homepage advertises, then the usual `/rss` and `/feed` paths), then Google News restricted
to the site. The report says which one worked.

What happens with the source's items (default 40, change with `-n`):
1. They are translated to English (cached) and their headlines join the day's trend signals, so topics the
   source covers rise in the ranking.
2. For each topic, the items that belong to it (members of the topic's cluster plus English keyword matches)
   are added to the collected articles, are never cut by the article cap, and get their own group
   (for example `Iran state-linked media`), so "How each side differs" shows what this source says
   that others do not.
3. Each topic gets a **"What <source> reported"** section listing those items, original and English, with the
   automatic translation checks. A topic it did not cover says so. The top of the report has a
   **Focus source** summary: how it was found, languages, flagged translations, and how many topics it appears in.

With `--only`, the source's own headlines decide the topics and no other source is used, so there is one
group and the report shows what that source reports and how it frames it, with its framing breakdown.
Use `--translation-only` for the quick per-source translation test described next.

#### Translation test only (`--translation-only`)
```powershell
python run.py -j irna.ir --translation-only --open   # side-by-side page of 10 items
python run.py -j irna.ir --translation-only --verify # also have a stronger model grade each translation
```
It writes `data/journal/<source>-<date>.html` (plus `.md` and `.json`) with, for each item, the detected
language and how it was found (source metadata, script/word guess, assumed English, or corrected by the model),
the original and the English.

**Automatic checks** flag a row when: no translation came back; it is identical to the original; the English
still contains non-Latin script; its length looks wrong; or the source's own language tag disagrees with the
model's. Flags are prompts to look, not verdicts. With `--verify`, a stronger model also grades each translation
as good, minor (small slips or lost nuance) or wrong. That is an independent opinion from the same family of
models, not ground truth, so for anything important compare against a person who reads the language.

Limits: Google News does not offer every country and language pair (for example there is no Iran
edition), so some pairs return nothing; the script-based guess is a fallback and can be wrong for short
text; translations are machine translations and can lose nuance, so open the linked original for anything
important; and translating adds model calls (cheap headlines, but more of them).

## Political leaning of outlets

Each article outlet gets a leaning on the scale left, center-left, center, center-right, right, or none.
Where it comes from, in order of priority:

1. **Your own ratings** in `config.yaml`, which always win:
   ```yaml
   outlet_leanings:
     "Fox News": right
     "The Guardian": center-left
   ```
2. **`data/outlet_leanings.json`**, which you can edit by hand (a plain `"Outlet": "right"` entry is fine).
3. **An AI estimate** of the outlet's usual editorial line, made once per outlet and saved to that file.
   It is always shown as `(AI estimate)` in the report, and the AI is told to answer `unknown` rather than
   guess, or when a left/right scale does not really apply (for example outlets that follow a government
   line rather than a domestic political camp). Unknown outlets stay in their plain group.

The report splits each group into left-leaning, centrist and right-leaning parts (only where a part has at
least `narratives.min_group_items` items) and lists each outlet's leaning and source under its summary.
Turn the splitting off with `leanings: {split_groups: false}` or all of it with `leanings: {enabled: false}`.
Posts and individual accounts get no leaning.

If you use ratings from AllSides, Media Bias/Fact Check or Ad Fontes, check each organisation's licence
first, and enter them as your own ratings.

## Browsing the knowledge base in Obsidian

Open the `vault/` folder as an Obsidian vault. It has two parts, each with one writer, so git never conflicts:

| Folder | Written by | What it is |
|---|---|---|
| `vault/generated/` | the pipeline (GitHub Actions) | One note per outlet, state and other entity, with its claims grouped by status, links in both directions, disputes, and a summary of what it was observed saying. Rebuilt every run: **do not edit**. |
| `vault/inbox/` | you | `claims.md` is where you add sourced claims by hand. |

**What it shows, and the colors.** The vault is narrowed by the `obsidian:` section of `config.yaml`: the `focus`
countries (Iran, United States, Canada, Russia, China), everything connected to them by claims within `hops` links, and
the outlets you list for each country under `outlets`. Everything else stays in the knowledge base but gets no note.
Every note is tagged with the countries it connects to (for example `country/iran`), and the export writes one
graph color per country into `vault/.obsidian/graph.json`, so a country and its connected news share a color.
An empty `focus` shows everything. To follow another country, add it to `focus` and list its outlets.

Add a claim as one bullet in `vault/inbox/claims.md`, fields separated by ` | `:

```
- Iran International | funded_by | Saudi Arabia | reported | The Guardian | source=https://example.com/a | published=2018-10-31
- Iran International | funded_by | Saudi Arabia | denied | Iran International | source=https://example.com/statement
- entity | outlet | The Grayzone | country=US | alias=Grayzone
```

After you push, the **Sync Obsidian vault** workflow validates each line and imports it into `data/kb/claims.jsonl`
(the daily run does the same). Lines it cannot import are listed in `generated/_import-report`, with the reason.
Importing a line twice does nothing; deleting a line does not delete the claim (`python kb.py remove-claim <id>`).
Run `git pull --rebase` before you push, because the pipeline commits to the same branch.
You can run the same step on your machine with `python kb.py sync-obsidian`; `import-obsidian` and
`export-obsidian` do each half alone. The JSONL files remain the source of truth, and the notes are a view of them.

### Claims proposed by the AI (you approve them)

With `extraction: enabled: true` in `config.yaml`, the daily run reads the collected articles and **proposes** claims
such as "X is owned by Y". Each proposal carries the exact words of the article that state it. Code checks that those
words really occur in the article and that both parties are named in them; anything else is dropped. A proposal is
never `documented`: it is `reported`, `alleged` or `denied`, with the article's outlet as "asserted by".

It looks only for ties behind a party (owned_by, funded_by, publicly_funded_by, state_linked, affiliated_with, part_of)
where at least one side is an outlet, account, state, government body, movement, party or institution; "Nvidia employs its
CEO" is ignored. Change the list with `extraction: predicates:`. The same relation stated by several outlets is one
proposal that lists the others ("also stated by ...").

News about a trending topic rarely says who owns or funds the outlet reporting it, so by hand you can also look the
outlets up:

```
python kb.py research --dry-run            # show which outlets would be read and the first words of each Wikipedia intro
python kb.py research                      # propose ties from those intros (costs a few cents); then: python kb.py proposals
python kb.py research --outlet "Press TV"  # just this one
```

It reads the opening of the outlet's own Wikipedia article (for the outlets you named in `config.yaml`, then the most covered
ones in your reports, skipping any that already have a tie), and the same agent proposes ties with an exact quote that code
checks. The proposal names Wikipedia as the one asserting it, with the link: judge it, and follow it to its references,
before you approve. Outlets are not looked up again for 90 days. This is not part of the daily job.

Proposals wait in `data/kb/proposals.jsonl` and are listed, with their quotes, in `vault/generated/_proposed-claims.md`.
**Nothing enters the knowledge base until you approve it:**

```
python kb.py proposals                 # list what is waiting
python kb.py approve <id> [<id> ...]   # or --all; adds the claim, with the quote in its note
python kb.py reject <id>               # never proposed again
```

You can also paste the lines shown under a proposal into `vault/inbox/claims.md`; the proposal then counts as approved.
The model can still misread a sentence, so read the quote before approving.

## What you get

```
data/
  reports/2026-11-03.html    the daily report to read in a browser (plus .md and .json versions)
  discovery/2026-11-03.json  every signal and topic that day's discovery saw, and what happened to each
  outlet_groups.json         which country group each outlet belongs to (editable)
  outlet_leanings.json       each outlet's leaning and where it came from (editable)
  translations.json          cached English translations of non-English items
  keyword_translations.json  cached search terms per topic and language
  topics/<topic>.json        frozen framings and divide history for each topic
  profiles/outlets.json      running per-outlet counts and evidence
  profiles/accounts.json     running per-account counts and evidence
  known_ratings.json         optional: your own reference ratings to show beside AI labels
```

`known_ratings.json` is a simple map such as `{"BBC News": "AllSides: Center"}`. If you use
ratings from AllSides, Media Bias/Fact Check or Ad Fontes, check each organization's licence first.

## Project layout

```
run.py                      command-line entry point
check_sources.py            smoke-tests every source and the AI model
config.yaml                 your settings
trendwatch/
  discovery.py              find, score and rank trending topics (plus explain.py for --why)
  collect.py                gather articles and posts
  stance.py                 framings, two-pass labelling, divide verdict
  profiles.py               running outlet and account profiles
  languages.py              language detection and translation
  groups.py, leanings.py    source groups and outlet political leaning
  narratives.py             the "According to X..." summaries
  report.py, pipeline.py    report rendering (Markdown, HTML, email) and the daily flow
  emailer.py + send_report.py   emailing the report to the subscribers and the optional lists
  kb/ and kb.py             the knowledge base (entities, claims, observations), its command and the Obsidian export/import
  prompts.py                every prompt in one place
  llm/                      model-independent AI layer and providers
  sources/                  one module per data source
tests/                      unit tests per module plus end-to-end tests (fake AI, fake data)
specs/                      planning documents, one file per subject
.github/workflows/morning-news.yml scheduled job
```

## Reading the labels responsibly

- A label describes how coverage of **one topic** is framed. It is not a verdict on a
  source in general. "Leans X on this topic" is a finding; "this outlet is X" is not.
- Labels come from an AI reading headlines and short snippets, so they can be wrong.
  Always check the quoted evidence and the sample size.
- A source reporting a claim is not endorsing it. The prompts try to separate the two,
  but sarcasm and missing context still cause errors.
- The AI has its own blind spots about what is neutral. Compare against a few outlets
  whose positions are well known, and edit the saved framings if they look off.
- Posts sampled from Bluesky, Mastodon and Hacker News are not the general public.
- Text collected from the web is treated as untrusted data and never as instructions to the AI.

## Troubleshooting warnings

| Message | Meaning and fix |
|---|---|
| `Bluesky login failed (HTTP 401)` | Bluesky rejected the login. `BSKY_HANDLE` must look like `name.bsky.social` (no `@`), and `BSKY_APP_PASSWORD` must be an **app password** (Settings > Privacy and security > App passwords), not your account password. In PowerShell: `$env:BSKY_HANDLE = "name.bsky.social"` and `$env:BSKY_APP_PASSWORD = "xxxx-xxxx-xxxx-xxxx"`, then run again. |
| `Bluesky search needs a login, so Bluesky is skipped for this run` | Anonymous Bluesky search is refused. Without a working login the run simply has no Bluesky posts; everything else continues. |
| `labelling skipped one item` | The model's reply for one item could not be read even after splitting the batch. The item is left unlabelled. A few of these are normal. Many means the model or prompt needs attention. |
| `Your Anthropic API credit balance is too low` | Add credit at console.anthropic.com > Plans & Billing. |

Replies with broken JSON (usually a quote inside a quoted phrase) are repaired where possible, and an
unreadable batch is split in half and retried, so one bad item no longer costs its whole batch.

## Known limits

- The code was tested offline with a fake AI and fake data. Live endpoints, feed URLs and
  the default model names should be confirmed on a first run.
- Google Trends access is an unofficial public feed and may change.
- Bluesky search may require the app-password login.
- Instagram and X/Twitter are not supported. X's API is paid and Instagram has no public trends API.
- Articles are judged from headlines and snippets, not full text.

## Testing

`python -m unittest discover -s tests` runs the whole suite with no network, no API key and no extra
packages. A GitHub Actions workflow (`.github/workflows/tests.yml`) runs it on every push.
The sign-up Worker is JavaScript with its own tests (`node --test signup/worker.test.js`, Node 20 or newer, nothing to install);
the same workflow runs them in a second job. They use a fake in-memory database, so the real SQL is checked only against Cloudflare.

- **Fakes, not mocks of internals:** `tests/helpers.py` has a scriptable fake AI (`ScriptedLLM`) that returns
  queued answers or answers by task, so tests exercise the real prompts, parsing and pipeline code.
- **Network is always patched:** source tests feed canned feeds and JSON into each adapter, so they check
  parsing, filtering and request building, not whether a website is up. Use `check_sources.py` for that.
- **Provider code is tested without the SDKs:** the Anthropic and OpenAI-compatible providers run against
  small fake `anthropic` and `openai` modules.
- **What is covered:** every module, including score thresholds, the two-pass labelling, de-duplication across
  days, outlet grouping order, narrative building, report rendering and HTML escaping, and the command line.
- **What is not covered:** real model quality and live websites. Those need the first real runs and the
  evaluation set listed in `specs/analysis.md`.

New code should come with tests. Tests that guard a behaviour you rely on (for example "an item is never
counted twice") should fail loudly if that behaviour changes.

## Website and email sign-up

**The website** is plain static files, built by `python build_site.py` into `site/` (open `site/index.html` to look at it):
the latest report, an archive of past ones, an About page, an RSS feed, a sign-up box and an Unsubscribe page. GitHub Pages
hosts it for free at `https://nmirfallah.github.io/HameTarafNews/`.
- **Daily:** the *Morning News* workflow rebuilds and publishes it after each report (its `pages` job).
- **On demand:** the *Publish website* workflow (Actions tab > Run workflow) rebuilds it from the saved reports with no AI
  calls and no email. Use it after changing site text or `config.yaml`.
- **One-time setting:** repo Settings > Pages > Source: GitHub Actions.
- **Settings** (`site:` in `config.yaml`): `url`, `subscribe_url` (where the sign-up form posts to; empty hides the form),
  `since` (publish only reports from this date on).

**Email sign-up** is a small free Cloudflare Worker with a D1 database (`signup/`). Setup is a copy-and-paste in the Cloudflare
dashboard, see [`signup/README.md`](signup/README.md).
1. Someone enters their address on the site. The Worker stores it as *pending* and starts the *Send sign-up confirmations*
   workflow, which emails a "confirm" link through your Gmail (the same `SMTP_*` secrets).
2. They press the link, then the button on the page that opens. Only then are they *confirmed*.
3. The daily email goes to the confirmed subscribers, plus anyone in the optional `EMAIL_RECIPIENTS` secret or `emails.yaml`
   (each address once). If the sign-up service is down, those fixed lists still get the report.

**Unsubscribing:** every email to a subscriber has an unsubscribe link at the bottom and the `List-Unsubscribe` headers (the
Unsubscribe button of Gmail and Apple Mail). The site's Unsubscribe page emails a link to a typed address; typing an address
never unsubscribes anyone by itself. Pressing the final button deletes the row, so nothing is kept about someone who leaves.
Anyone in the optional `EMAIL_RECIPIENTS` secret or `emails.yaml` is removed by editing them.

**Privacy:** addresses live only in the Cloudflare database. They never enter the repository, and this repository's Actions logs
are public, so every program prints counts, never addresses (`subscribers.mask` exists for any message that needs one).

**Secrets:** GitHub `SIGNUP_URL` (the Worker address) and `SIGNUP_ADMIN_TOKEN` (same value as the Worker's `ADMIN_TOKEN`); in
Cloudflare `ADMIN_TOKEN` and `GITHUB_TOKEN` (a token limited to Actions: read and write on this repository).

## Plans and specs

Planned work and design decisions live in [`specs/`](specs/README.md), one file per subject:
the knowledge base of outlet and account connections, news sources, analysis quality, and operations.
