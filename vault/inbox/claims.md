# Add claims here

This is the only place you write. Everything under `generated/` is rebuilt by the pipeline and your edits
there would be lost. After you push, a GitHub Action validates each line and imports it into the knowledge
base. Lines that fail are listed in `generated/_import-report`. Importing the same line twice does nothing,
and deleting a line does not delete the claim (use `python kb.py remove-claim <id>`).

## Format

One bullet per claim. Fields are separated by ` | `:

```
- subject | predicate | object | status | asserted by | source=https://... | published=2026-03-02
```

- **subject, object**: an existing entity, by name or alias (the name must match exactly one entity).
  For the `leaning` predicate the object is a value: left, center-left, center, center-right, right.
- **predicate**: based_in, owned_by, funded_by, affiliated_with, part_of, state_linked, publicly_funded_by,
  employs, regulated_by, sanctioned_by, covers (what an outlet is about), narrative_aligned_with, leaning.
- **status**: documented, self_described, reported, inferred, alleged, denied.
- **asserted by**: who says it (an outlet, a government, `me`, ...). Required.
- **Options, last**: `source=`, `published=` (YYYY-MM-DD), `from=`, `to=` (validity dates), `note=`.

To add an entity that does not exist yet:

```
- entity | outlet | Iran International | country=GB | alias=Iran Intl; IranIntl
```

Disputes go side by side: add the report and the denial as two lines.

## Claims

<!-- Bullets below this line are imported. Examples inside code fences are ignored. -->

- Iran International | funded_by | Israel | reported | me | note=Added by the maintainer; source not recorded in this repo.
- Al Arabiya English | funded_by | Saudi Arabia | reported | me | note=Added by the maintainer; source not recorded in this repo.
- Asharq Al-Awsat | funded_by | Saudi Arabia | reported | me | note=Added by the maintainer; source not recorded in this repo.
- Al Jazeera | funded_by | Qatar | reported | me | note=Added by the maintainer; source not recorded in this repo.
