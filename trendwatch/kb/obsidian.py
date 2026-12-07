"""Obsidian view of the knowledge base.

The JSONL files stay the source of truth. The vault folder has two parts with one writer each:

  vault/generated/   written by this module (CI); rebuilt on every export, never edit by hand
  vault/inbox/       written by you; claims typed there are validated and imported into the JSONL files

Keeping the writers apart is what avoids git conflicts: CI never touches inbox/, and you never touch generated/.
"""
import os
import re

from . import extract
from .index import KBIndex
from .schema import ENTITY_TYPES, PREDICATES, STATUSES, KBError, norm

GENERATED = "generated"
INBOX = "inbox"
REPORT_NAME = "_import-report"
_BAD_FILENAME = re.compile(r'[\\/:*?"<>|#^\[\]]+')
_OPTIONAL = {"source": "source_url", "published": "published", "from": "valid_from", "to": "valid_to",
             "note": "note"}
_ENTITY_OPTIONAL = ("country", "alias", "notes")


# ---------------------------------------------------------------------- import
def parse_lines(text):
    """Yield (line_number, raw_line) for every claim or entity line in an inbox note.

    Only bullet lines containing a pipe count, and anything inside a code fence is ignored, so notes can hold
    prose and examples. Fields are separated by ' | '."""
    fenced = False
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or not stripped.startswith(("- ", "* ")) or "|" not in stripped:
            continue
        yield n, stripped[2:].strip()


def _fields(raw):
    return [f.strip() for f in raw.split("|")]


def _split_options(parts, allowed):
    """Split fields into positional ones and trailing key=value options. Returns (positional, options)."""
    positional, options = [], {}
    for p in parts:
        m = re.match(r"^([A-Za-z_]+)\s*=\s*(.*)$", p)
        if m and m.group(1).lower() in allowed:
            options[m.group(1).lower()] = m.group(2).strip()
        elif options:
            raise KBError(f"{p!r} comes after an option; put key=value options last.")
        else:
            positional.append(p)
    return positional, options


def apply_line(kb, raw):
    """Apply one inbox line to the store. Returns a short description, or raises KBError."""
    parts = _fields(raw)
    if parts and parts[0].casefold() == "entity":
        positional, opts = _split_options(parts[1:], _ENTITY_OPTIONAL)
        if len(positional) != 2:
            raise KBError("An entity line looks like: entity | outlet | Iran International | country=GB")
        type_, name = positional
        if type_ not in ENTITY_TYPES:
            raise KBError(f"Unknown entity type {type_!r}. Use one of: {', '.join(ENTITY_TYPES)}.")
        aliases = [a.strip() for a in opts.get("alias", "").split(";") if a.strip()]
        entity, created = kb.upsert_entity(type_, name, aliases, opts.get("country", ""), opts.get("notes", ""))
        return f"{'added' if created else 'already had'} entity {entity['id']}"
    positional, opts = _split_options(parts, tuple(_OPTIONAL))
    if len(positional) != 5:
        raise KBError("A claim line looks like: subject | predicate | object | status | asserted by | source=https://...")
    subject, predicate, object_, status, asserted_by = positional
    if predicate not in PREDICATES:
        raise KBError(f"Unknown predicate {predicate!r}. Use one of: {', '.join(PREDICATES)}.")
    if status not in STATUSES:
        raise KBError(f"Unknown status {status!r}. Use one of: {', '.join(STATUSES)}.")
    subject_id = kb.one(subject)["id"]
    object_value = kb.one(object_)["id"] if PREDICATES[predicate] == "entity" else object_
    extra = {_OPTIONAL[k]: v for k, v in opts.items()}
    claim, created = kb.add_claim(subject_id, predicate, object_value, status=status, asserted_by=asserted_by,
                                  added_by="obsidian", **extra)
    return f"{'added' if created else 'already had'} claim {claim['id']}"


def import_inbox(kb, vault):
    """Validate and import every line in vault/inbox/*.md. Saves the store. Returns a summary dict.

    Re-importing is safe: an identical claim is recognised and not added twice. Deleting a line from the inbox
    does not delete the claim (use `python kb.py remove-claim`)."""
    inbox = os.path.join(vault, INBOX)
    summary = {"added": 0, "existing": 0, "errors": []}
    if not os.path.isdir(inbox):
        return summary
    for name in sorted(os.listdir(inbox)):
        if not name.endswith(".md"):
            continue
        with open(os.path.join(inbox, name), encoding="utf-8") as f:
            text = f.read()
        for n, raw in parse_lines(text):
            try:
                result = apply_line(kb, raw)
            except KBError as e:
                summary["errors"].append({"file": name, "line": n, "text": raw, "error": str(e)})
                continue
            summary["existing" if result.startswith("already") else "added"] += 1
    kb.save()
    return summary


# ---------------------------------------------------------------------- export
def _safe(name):
    return " ".join(_BAD_FILENAME.sub(" ", name).split()) or "unnamed"


def country_tag(name):
    return "country/" + (norm(name).replace(" ", "-") or "x")


def focus_entities(kb, countries, outlets=(), hops=2):
    """Which entities get a note when the vault is narrowed to some countries: a dict of entity id -> the list of
    focus countries it connects to (empty for an included entity that connects to none). None means no narrowing.

    For each country the notes are: the country itself, everything linked to it by claims within `hops` links (an
    outlet based in Iran, a company that owns it, the state that funds that company), and outlets whose country
    field names it, and the outlets you assigned to it in `outlets` (a list of country -> outlet names maps from
    config.yaml: the `outlets`, `covers` and `shown` lists).
    Also included, with no country unless one applies: everything you added by hand in the inbox."""
    countries = [c for c in (countries or []) if str(c).strip()]
    if not countries:
        return None
    adjacent, by_hand = {}, set()
    for c in kb.claims.values():
        if c.get("object_kind") == "entity":
            adjacent.setdefault(c["subject"], set()).add(c["object"])
            adjacent.setdefault(c["object"], set()).add(c["subject"])
        if c.get("added_by") == "obsidian":
            by_hand |= {c["subject"]} | ({c["object"]} if c.get("object_kind") == "entity" else set())
    result, nearest = {}, {}
    for country in countries:
        key = norm(country)
        keep = {e["id"] for e in kb.find_exact(country, "state")}
        keep |= {e["id"] for e in kb.entities.values() if norm(e.get("country", "")) == key}
        for group in outlets or ():
            for name in group.get(country) or ():
                keep |= {e["id"] for e in kb.find_exact(name, "outlet")}
        dist = {eid: 0 for eid in keep}
        frontier = set(keep)
        for step in range(1, max(0, int(hops)) + 1):
            frontier = {n for f in frontier for n in adjacent.get(f, ())} - keep
            keep |= frontier
            dist.update({eid: step for eid in frontier})
        for eid, d in dist.items():
            nearest.setdefault(eid, []).append((d, country))
    # Obsidian colors a note by the first matching group, so a note tagged with several countries always takes the
    # first one's color. Tag each note with only its closest countries (the country itself and its listed outlets
    # are at distance 0), which gives Israel and Saudi Arabia their own color instead of Iran's.
    for eid, found in nearest.items():
        best = min(d for d, _ in found)
        result[eid] = [c for d, c in found if d == best]
    for eid in by_hand:
        result.setdefault(eid, [])
    return result


# Distinct on dark and light themes; one per country, in the order the countries are listed.
PALETTE = (0xE5484D, 0x3E63DD, 0xE54666, 0x30A46C, 0xF5A524, 0x8E4EC6, 0x12A594, 0xF76B15)


def graph_color_groups(countries):
    return [{"query": f"tag:#{country_tag(c)}", "color": {"a": 1, "rgb": PALETTE[i % len(PALETTE)]}}
            for i, c in enumerate(countries)]


def write_graph_colors(vault, countries):
    """Set the graph's color groups (one per country) in vault/.obsidian/graph.json, keeping every other setting.
    A filter you set yourself is kept; otherwise the navigation notes are hidden from the graph."""
    import json
    path = os.path.join(vault, ".obsidian", "graph.json")
    try:
        with open(path, encoding="utf-8") as f:
            settings = json.load(f)
    except (FileNotFoundError, ValueError):
        settings = {}
    # Keep the color you already chose for a country (the group with the same query); only new countries get a
    # palette color. Groups for countries no longer in focus are dropped.
    kept = {g.get("query"): g for g in settings.get("colorGroups") or [] if isinstance(g, dict)}
    settings["colorGroups"] = [kept.get(g["query"], g) for g in graph_color_groups(countries)]
    if not settings.get("search"):        # hide the navigation notes, which link to everything and make a star
        settings["search"] = "-file:_index -file:_import-report -file:claims"
    text = json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
    return _write_if_changed(path, text)


def _paths(kb, only=None):
    """Entity id -> vault-relative note path (without .md), for every entity that gets a note."""
    has_claim = set()
    for c in kb.claims.values():
        has_claim.add(c["subject"])
        if c.get("object_kind") == "entity":
            has_claim.add(c["object"])
    chosen, used = {}, set()
    for e in sorted(kb.entities.values(), key=lambda e: e["id"]):
        if only is not None and e["id"] not in only:
            continue
        if e["type"] == "account" and e["id"] not in has_claim:
            continue        # most accounts only carry observations and would flood the vault
        path = f"{GENERATED}/{e['type']}/{_safe(e['name'])}"
        if path.casefold() in used:
            path += f" ({e['id'].split(':', 1)[1]})"
        used.add(path.casefold())
        chosen[e["id"]] = path
    return chosen


def _yaml(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _link(paths, kb, eid):
    e = kb.entities.get(eid)
    if e is None:
        return str(eid)
    if eid not in paths:
        return e["name"]
    return f"[[{paths[eid]}|{e['name']}]]"


def _claim_line(kb, paths, c, perspective):
    if c["subject"] == perspective:
        obj = _link(paths, kb, c["object"]) if c.get("object_kind") == "entity" else f"**{c['object']}**"
        head = f"{c['predicate']} {obj}"
    else:
        head = f"{_link(paths, kb, c['subject'])} {c['predicate']} this"
    bits = [f"said by {c['asserted_by']}"]
    if c.get("published"):
        bits.append(c["published"])
    if c.get("valid_from") or c.get("valid_to"):
        bits.append(f"valid {c.get('valid_from') or '...'} to {c.get('valid_to') or 'now'}")
    if c.get("source_url"):
        bits.append(f"[source]({c['source_url']})")
    if c.get("added_by") == "obsidian":
        bits.append("added by hand")
    line = f"- {head} ({'; '.join(bits)})"
    if c.get("note"):
        line += f" - {c['note']}"
    return line


def _group_by_status(kb, paths, claims, perspective):
    out = []
    for status in STATUSES:
        rows = [c for c in claims if c["status"] == status]
        if rows:
            out += [f"### {status}", ""] + [_claim_line(kb, paths, c, perspective) for c in rows] + [""]
    return out


def typed_links(kb, paths, claims):
    """Frontmatter lines that give each relationship its own property (funded_by, covers, ...), so a graph plugin
    can style edges by type. A denied claim is left out: it is not a link."""
    by_predicate = {}
    for c in claims:
        if c.get("object_kind") == "entity" and c["status"] != "denied" and c["object"] in paths:
            link = f"[[{paths[c['object']]}|{kb.entities[c['object']]['name']}]]"
            if link not in by_predicate.setdefault(c["predicate"], []):
                by_predicate[c["predicate"]].append(link)
    lines = []
    for predicate in sorted(by_predicate):
        lines.append(f"{predicate}:")
        lines += [f"  - {_yaml(link)}" for link in by_predicate[predicate]]
    return lines


def render_entity(kb, ix, paths, eid, countries=()):
    e = kb.entities[eid]
    p = ix.profile(eid)
    lines = ["---", f"id: {_yaml(eid)}", f"type: {e['type']}", f"country: {_yaml(e.get('country', ''))}"]
    if e["aliases"]:
        lines.append("aliases:")
        lines += [f"  - {_yaml(a)}" for a in e["aliases"]]
    lines += typed_links(kb, paths, p["out"])
    lines += ["tags:", f"  - {e['type']}"] + [f"  - {country_tag(c)}" for c in countries] + ["---", "", f"# {e['name']}", "",
              "> Generated from the knowledge base. Do not edit: changes are overwritten. "
              "Add claims in `inbox/claims.md` instead.", ""]
    if e.get("notes"):
        lines += [e["notes"], ""]
    if p["out"]:
        lines += ["## Claims about it", ""] + _group_by_status(kb, paths, p["out"], eid)
    if p["in"]:
        lines += ["## Claims pointing to it", ""] + _group_by_status(kb, paths, p["in"], eid)
    if p["disputes"]:
        lines += ["## Disputed", "",
                  "A denial sits next to another claim. Neither is treated as the truth.", ""]
        for d in p["disputes"]:
            lines.append(f"- {_link(paths, kb, d['subject'])} {d['predicate']} {_link(paths, kb, d['object'])}: "
                         + ", ".join(f"{c['status']} (by {c['asserted_by']})" for c in d["claims"]))
        lines.append("")
    o = p["observations"]
    if o["items"]:
        lines += ["## Observed", "",
                  f"{o['items']} labelled items on {o['topics']} topic(s) over {o['days']} day(s). Framings seen: "
                  + ", ".join(f"{k} ({v})" for k, v in o["framings"].items()), ""]
    return "\n".join(lines).rstrip() + "\n"


def render_index(kb, paths):
    by_type = {}
    for eid, path in paths.items():
        by_type.setdefault(kb.entities[eid]["type"], []).append(eid)
    lines = ["# Knowledge base", "",
             f"{len(paths)} of {len(kb.entities)} entities shown ({len(kb.claims)} claims in all). Generated; add claims in "
             "[[inbox/claims]].", ""]
    lines += ["See also [[generated/_import-report|the last import report]].", ""]
    for type_ in ENTITY_TYPES:
        ids = sorted(by_type.get(type_, ()), key=lambda i: kb.entities[i]["name"].casefold())
        if ids:
            lines += [f"## {type_} ({len(ids)})", ""] + [f"- {_link(paths, kb, i)}" for i in ids] + [""]
    return "\n".join(lines).rstrip() + "\n"


def render_report(summary):
    lines = ["# Last inbox import", "",
             f"{summary['added']} new line(s) imported, {summary['existing']} already known, "
             f"{len(summary['errors'])} with problems.", ""]
    if summary["errors"]:
        lines += ["## Lines to fix", "", "Fix these in the inbox note; they were not imported.", ""]
        for e in summary["errors"]:
            lines += [f"- `{e['file']}` line {e['line']}: {e['error']}", f"  - `{e['text']}`"]
        lines.append("")
    return "\n".join(lines)


def _write_if_changed(path, text):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            if f.read() == text:
                return False
    except FileNotFoundError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return True


def export_vault(kb, vault, summary=None, only=None, colors=(), proposals=None):
    """Rewrite vault/generated/ from the store: changed notes are rewritten, stale ones deleted. Never touches
    vault/inbox/. `only` (from focus_entities) limits the notes and tags them by country; `colors` lists the countries to give graph colors.
    `proposals` (rows from kb/extract.py) fills the "Proposed claims" note; None leaves an existing note alone. Returns the number written."""
    ix = KBIndex(kb)
    if colors:
        write_graph_colors(vault, colors)
    paths = _paths(kb, only)
    wanted = {}
    for eid, rel in paths.items():
        wanted[os.path.normpath(os.path.join(vault, rel + ".md"))] = render_entity(
            kb, ix, paths, eid, (only or {}).get(eid, ()))
    wanted[os.path.normpath(os.path.join(vault, GENERATED, "_index.md"))] = render_index(kb, paths)
    report = os.path.normpath(os.path.join(vault, GENERATED, REPORT_NAME + ".md"))
    if summary is not None or not os.path.exists(report):      # an export alone keeps the last import report
        wanted[report] = render_report(summary or {"added": 0, "existing": 0, "errors": []})
    else:
        wanted[report] = None
    note = os.path.normpath(os.path.join(vault, GENERATED, "_proposed-claims.md"))
    if proposals is not None:
        wanted[note] = extract.render_note(kb, proposals)
    else:
        wanted[note] = None if os.path.exists(note) else extract.render_note(kb, [])
    written = sum(_write_if_changed(path, text) for path, text in wanted.items() if text is not None)
    root = os.path.join(vault, GENERATED)
    for folder, _dirs, files in os.walk(root, topdown=False):
        for name in files:
            full = os.path.normpath(os.path.join(folder, name))
            if name.endswith(".md") and full not in wanted:
                os.remove(full)
        if folder != root and not os.listdir(folder):
            os.rmdir(folder)
    return written
