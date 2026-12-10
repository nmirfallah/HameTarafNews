# Omissions and emphasis: what one side reported and another left out

**Status:** design only, nothing built.

## Goal
For each topic, show which specific points one source group reported and another did not, and which points
each group stresses more or less than the others, across languages (Persian, Hebrew, Arabic, English, ...).
Every flagged point shows who reported it (links), and how much coverage was searched in the group that did not,
so a reader can check it. The tool describes; it never says a group "hid" or "spun" anything.

## What exists today
- Items are collected per topic, grouped by country/leaning, and non-English items are translated to English.
- The group narratives already ask the model to say "what it leaves out". That is prose, written from a sample of
  8 items per group, and cannot be checked: the citation check verifies what a sentence *says*, not what is *absent*.

## Why this is hard
- "Absent" only means absent from the items we collected: headlines and snippets, a sample per group.
  A flagged omission must therefore carry its denominator ("0 of 14 Iranian items") and be worded as
  "not found in the coverage we read", never "left out".
- Wire copy (AP, Reuters) is republished by many outlets and would count as many independent voices.
- Cross-language matching can fail on translation drift, names spelled differently, and loose similarity thresholds.
- Groups are small (often 2 to 15 items), so "emphasis" differences are noisy unless counts are tested.

## Approach (hybrid: the model names the points, code does the counting, a checker verifies)
1. **Keep the items.** Save each topic's collected items per day (id, outlet, group, language, original text,
   English text, url) to `data/items/<day>/<slug>.jsonl`. Today only evidence quotes survive, so nothing
   can be re-analysed or evaluated without this.
2. **Collapse duplicates.** Merge near-identical items (same wire story) and count outlets, not items.
3. **Extract points.** Haiku turns each item into 1 to 3 short, neutral, English statements of what it reports
   ("Talks ended after two days", "Iran blamed the US"), each tied to its item id. Batched, like labelling.
4. **Embed and cluster.** Embed the points and cluster across all groups (agglomerative, similarity threshold).
   Each cluster is a "point of the story" with a per-group count of outlets and items.
5. **Find candidates.** A cluster is a candidate omission for group G when at least 2 outlets from another group
   report it, G has at least 8 items (so absence means something), and G has none in the cluster.
   A candidate *emphasis difference* needs counts large enough for a test (Fisher exact, p < 0.05) on the share of
   each group's items that make the point.
6. **Verify.** A second model gets the candidate point and every item of G, and answers "does any of these state
   it?" with a quote; the code confirms the quote is in the item (same pattern as the citation check). Only
   points still absent after this are shown. This step is what keeps false omissions down.
7. **Report.** A "Not found in the coverage we read" block per topic: the point, who reported it (links),
   the groups where nothing was found and how many items were searched. Emphasis differences get one line each
   with both shares.

## Embeddings: decision deferred to a spike
Anthropic has no embedding model. Options to compare on the same labelled pairs:
(a) a multilingual embedding model on the originals (for example Voyage multilingual, Cohere embed-multilingual,
or a local multilingual-e5 / bge-m3), (b) a plain English embedding on the existing translations, which avoids a
second multilingual dependency, (c) no embeddings: let the model match points to items directly.
Local models add a large install (torch) to the GitHub Action; an API adds a key and cost. Pick by measured
agreement with human labels, then by cost and install weight.

## Evaluation (uses eval.py)
- Build about 30 labelled topic cases by hand: for a pair of groups, which points are present and absent.
- Metric that matters: precision of flagged omissions (how many are really absent). Recall is secondary.
- Cross-language check for the embedder: known same-event pairs in two languages should land in one cluster.
- Run each variant (a, b, c) and report accuracy and cost per run, as for the other tasks.

## Cost estimate (to be measured)
One Haiku call per about 10 items for points, one per candidate for verification, embeddings cheap.
Roughly $0.05 to $0.15 per daily run, less with the Batch API. Behind a config switch, default off until measured.

## Decisions
- 2026-12-09: wording is "not found in the coverage we read", with counts, never "omitted" or "hid".
- 2026-12-09: candidates are never shown unverified; the verification step is mandatory.
- 2026-12-09: items are persisted per day; without them nothing here can be tested.

## Open questions
- Which embedding option (spike decides). Is a local model acceptable in the Action?
- Minimum group size and minimum outlets for a point to count (starting values: 8 items, 2 outlets).
- Should posts (Mastodon, Bluesky, HN) count as groups? They are noisy and can drown the news groups.
- How to treat a group whose items are mostly translated: report translation share next to every flag?
- Storage growth of `data/items/` (prune after 30 days?).

## Tasks
1. Persist items per topic per day (small, useful on its own). 
2. Spike: points extraction + the three matching options on 10 saved topics; compare by hand.
3. Build the chosen pipeline behind `omissions.enabled`, with verification.
4. Labelled cases and an `omissions` task in `eval.py`.
5. Report section and MCP tool `get_omissions`.
