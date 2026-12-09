"""The knowledge base and the daily reports as an MCP server, so an AI assistant can answer questions such as
"which outlets covering Iran are state-funded, and how do they frame this story?" by calling tools over your data.

The tools are read-only: they never change the knowledge base or the reports. `Tools` holds the logic (plain Python,
no MCP needed, easy to test); `build_server` registers it with the MCP SDK; kb_mcp.py runs it over stdio.
Every answer is plain JSON-able data. Claims keep their status (documented ... alleged, denied) and source URL, so the
assistant can tell a documented tie from an allegation.
"""
import functools
import glob
import json
import os

from .index import KBIndex
from .schema import KBError, STATUSES, TIE_PREDICATES
from .store import KBStore

MAX_ROWS = 60
INSTRUCTIONS = (
    "Tools over a news-framing knowledge base. Entities (outlets, states, companies, people) are linked by claims "
    "(owned_by, funded_by, state_linked, ...), each with a status: documented, self_described, reported, inferred, "
    "alleged or denied. Report what a claim's status says and never present an alleged or inferred tie as fact. "
    "The daily reports hold, per topic, the framings, the outlets covering it and what each outlet's items said. "
    "Typical use: list_topics, then get_topic (its outlets carry their KB ties), or tied_to(<state>) to find outlets "
    "linked to a state."
)


def _clip(rows, limit=MAX_ROWS):
    return {"rows": rows[:limit], "total": len(rows), "truncated": len(rows) > limit}


def _short_claim(c):
    return {k: c.get(k, "") for k in ("id", "subject", "predicate", "object", "status", "asserted_by", "source_url",
                                      "published", "valid_from", "valid_to", "note")}


class Tools:
    """Read-only queries over data/kb and data/reports. The data is read afresh on every call, so a tool always sees
    what the latest daily run saved."""

    def __init__(self, data_dir="data"):
        self.data_dir = data_dir

    # ------------------------------------------------------------ helpers
    def _index(self):
        return KBIndex(KBStore(self.data_dir))

    def _entity(self, idx, text, type_=None):
        try:
            return idx.kb.one(text, type_)
        except KBError as e:
            raise ValueError(str(e).split(" Add it with")[0] + " (try search_entities to find the right name).")

    def _reports(self):
        return sorted(glob.glob(os.path.join(self.data_dir, "reports", "????-??-??.json")))

    def _load_day(self, day=None):
        files = self._reports()
        if day:
            files = [f for f in files if os.path.basename(f) == f"{day}.json"]
        if not files:
            raise ValueError(f"No saved report for {day}." if day else "No saved reports yet.")
        with open(files[-1], encoding="utf-8") as f:
            return os.path.basename(files[-1])[:-5], json.load(f)

    # ------------------------------------------------------------ knowledge base
    def kb_stats(self):
        """How big the knowledge base is: entities by type, claims by status and predicate."""
        idx = self._index()
        return idx.stats()

    def search_entities(self, text, type=None):
        """Find entities (outlets, states, companies, people ...) whose name or alias contains `text`."""
        idx = self._index()
        found = idx.kb.resolve(text)
        if type:
            found = [e for e in found if e["type"] == type]
        return _clip([{"id": e["id"], "name": e["name"], "type": e["type"], "country": e.get("country", ""),
                       "aliases": e.get("aliases", [])} for e in found])

    def entity_profile(self, entity):
        """Everything known about one entity: its claims (as subject and as object), disputed claims, and how often
        and with which framings it appeared in the daily reports. `entity` is a name or an id."""
        idx = self._index()
        e = self._entity(idx, entity)
        p = idx.profile(e["id"])
        return {"entity": {k: e.get(k, "") for k in ("id", "name", "type", "country", "notes")},
                "claims_it_makes_or_has": [_short_claim(c) for c in p["out"]][:MAX_ROWS],
                "claims_about_it": [_short_claim(c) for c in p["in"]][:MAX_ROWS],
                "disputed": [{"subject": d["subject"], "predicate": d["predicate"], "object": d["object"],
                              "statuses": [c["status"] for c in d["claims"]]} for d in p["disputes"]],
                "seen_in_reports": p["observations"]}

    def claims_about(self, entity, direction="both"):
        """Claims where the entity is the subject ('out'), the object ('in') or either ('both')."""
        if direction not in ("both", "in", "out"):
            raise ValueError("direction must be both, in or out")
        idx = self._index()
        e = self._entity(idx, entity)
        return _clip([_short_claim(c) | {"direction": c["direction"]} for c in idx.claims_about(e["id"], direction)])

    def tied_to(self, target, hops=2, include=None):
        """Outlets and accounts with a chain of tie claims (owned_by, funded_by, state_linked, ...) leading to
        `target`, for example every outlet tied to Iran's government. Each result shows its path and the weakest
        status along it. `include` lists the claim statuses to follow (default: documented, self_described, reported)."""
        idx = self._index()
        e = self._entity(idx, target)
        kwargs = {}
        if include:
            bad = [s for s in include if s not in STATUSES or s == "denied"]
            if bad:
                raise ValueError(f"include may only contain {[s for s in STATUSES if s != 'denied']}, not {bad}")
            kwargs["include"] = tuple(include)
        found = idx.tied_to(e["id"], hops=max(1, min(int(hops), 4)), **kwargs)
        return _clip([{"name": r["name"], "type": r["type"], "hops": r["hops"], "weakest_status": r["weakest"],
                       "path": [f"{idx._name(s['subject'])} {s['predicate']} {idx._name(s['object'])} "
                                f"[{s['status']}]" for s in r["path"]]} for r in found])

    def connections(self, entity, hops=1, include=None):
        """Entities linked to `entity` within `hops` claims, in either direction."""
        idx = self._index()
        e = self._entity(idx, entity)
        kwargs = {"include": tuple(include)} if include else {}
        found = idx.connections(e["id"], hops=max(1, min(int(hops), 4)), **kwargs)
        return _clip([{"name": r["name"], "type": r["type"], "hops": r["hops"], "weakest_status": r["weakest"]}
                      for r in found])

    def disputed_claims(self):
        """Claims that someone has denied: the same relation both asserted and denied."""
        idx = self._index()
        return _clip([{"subject": idx._name(d["subject"]), "predicate": d["predicate"], "object": idx._name(d["object"]),
                       "claims": [_short_claim(c) for c in d["claims"]]} for d in idx.disputed()])

    def sql(self, query):
        """A read-only SELECT over the tables entities, aliases, claims, observations and the view v_claims
        (claims with subject_name, subject_type and object_name filled in). At most 200 rows."""
        idx = self._index()
        try:
            columns, rows = idx.sql(query)
        except KBError as e:
            raise ValueError(str(e))
        return {"columns": columns, "rows": rows}

    # ------------------------------------------------------------ reports
    def list_topics(self, day=None):
        """The topics of one daily report (the newest, or `day` as YYYY-MM-DD) with the verdict on how divided the
        coverage is."""
        d, topics = self._load_day(day)
        return {"day": d, "topics": [
            {"rank": t.get("rank"), "topic": t.get("topic"), "slug": t.get("slug"), "summary": t.get("summary", ""),
             "items": t.get("n_items"), "divide_verdict": (t.get("divide") or {}).get("verdict")} for t in topics]}

    def get_topic(self, topic, day=None):
        """One topic of a daily report (match by name or slug, partial names work): the main story, how each source
        group differs, framings and their shares, and the outlets covering it with what each one's items said. Each
        outlet also carries the knowledge-base ties it is known to have (owned_by, funded_by, state_linked ...)."""
        d, topics = self._load_day(day)
        want = str(topic).strip().lower()
        hits = [t for t in topics if want in (str(t.get("slug", "")).lower(), str(t.get("topic", "")).lower())] or \
               [t for t in topics if want and (want in str(t.get("topic", "")).lower() or want in str(t.get("slug", "")).lower())]
        if not hits:
            raise ValueError(f"No topic matching {topic!r} in the {d} report. Topics: "
                             + "; ".join(str(t.get("topic")) for t in topics))
        t = hits[0]
        idx = self._index()
        outlets = []
        for o in ((t.get("rows") or {}).get("outlets") or [])[:MAX_ROWS]:
            ties = []
            for e in idx.kb.find_exact(o.get("name", ""), "outlet")[:1]:
                ties = [_short_claim(c) for c in idx.kb.claims_of(e["id"], "out") if c["predicate"] in TIE_PREDICATES]
            outlets.append({"name": o.get("name"), "items": o.get("n"), "label": o.get("label"),
                            "leaning": o.get("reference"), "kb_ties": ties,
                            "evidence": [{"framing": ev.get("framing"), "quote": ev.get("quote")}
                                         for ev in (o.get("evidence") or [])[:3]]})
        fr = ((t.get("framings") or {}).get("framings")) or []
        nar = t.get("narratives") or {}
        return {"day": d, "topic": t.get("topic"), "slug": t.get("slug"), "summary": t.get("summary", ""),
                "divide": t.get("divide"),
                "framings": [{"id": f.get("id"), "label": f.get("label"), "description": f.get("description"),
                              "share": ((t.get("divide") or {}).get("shares") or {}).get(f.get("id"))} for f in fr],
                "main_story": nar.get("common", ""),
                "groups": [{"group": g.get("group"), "outlets": g.get("outlets"), "distinct": g.get("distinct")}
                           for g in nar.get("groups", [])],
                "conflicts": nar.get("conflicts", []),
                "citation_check": nar.get("citations"),
                "outlets": outlets}


TOOL_NAMES = ("kb_stats", "search_entities", "entity_profile", "claims_about", "tied_to", "connections",
              "disputed_claims", "sql", "list_topics", "get_topic")


def build_server(data_dir="data"):
    """An MCPServer exposing the Tools. Needs the `mcp` package (pip install mcp)."""
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError
        from mcp.types import ToolAnnotations
    except ImportError as e:
        raise RuntimeError("The MCP server needs the 'mcp' package: pip install -r requirements-mcp.txt") from e
    tools = Tools(data_dir)
    server = MCPServer("hametarafnews", instructions=INSTRUCTIONS)
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    def friendly(fn):
        """A problem the caller can fix (unknown entity, no such topic ...) reaches the assistant as a readable error
        instead of the SDK's generic 'Error executing tool'."""
        @functools.wraps(fn)
        def call(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except ValueError as e:
                raise ToolError(str(e)) from e
        return call

    for name in TOOL_NAMES:
        fn = getattr(tools, name)
        server.add_tool(friendly(fn), name=name, description=(fn.__doc__ or "").strip(), annotations=read_only)
    return server
