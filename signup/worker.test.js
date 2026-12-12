// Tests for the sign-up Worker. Run with Node 20 or newer, nothing to install:   node --test signup/worker.test.js
// GitHub runs them on every push (.github/workflows/tests.yml). D1 is replaced by a small in-memory fake that understands
// only the statements worker.js uses, so a new or changed SQL statement fails here until the fake is taught about it.
import test from "node:test";
import assert from "node:assert/strict";
import worker from "./worker.js";

const HOUR = 3600 * 1000;
const DAY = 24 * HOUR;
const SITE = "https://nmirfallah.github.io/HameTarafNews/";

// ------------------------------------------------------------------ a fake D1
class FakeDB {
  constructor() { this.rows = new Map(); }

  prepare(sql) {
    const db = this;
    const text = sql.replace(/\s+/g, " ").trim();
    const statement = {
      args: [],
      bind(...args) { this.args = args; return this; },
      async first() { return db.run(text, this.args, "first"); },
      async all() { return { results: db.run(text, this.args, "all") }; },
      async run() { db.run(text, this.args, "run"); return { success: true }; },
    };
    return statement;
  }

  async batch(statements) { for (const s of statements) await s.run(); return []; }

  run(sql, a, mode) {
    const rows = [...this.rows.values()];
    let m;
    if (sql === "DELETE FROM subscribers WHERE status = 'pending' AND requested_at < ?") {
      for (const r of rows) if (r.status === "pending" && r.requested_at < a[0]) this.rows.delete(r.email);
      return null;
    }
    if (sql === "SELECT COUNT(*) AS n FROM subscribers WHERE requested_at > ?") {
      return { n: rows.filter((r) => r.requested_at > a[0]).length };
    }
    if (sql === "SELECT status, requested_at FROM subscribers WHERE email = ?") {
      const r = this.rows.get(a[0]);
      return r ? { status: r.status, requested_at: r.requested_at } : null;
    }
    if (sql === "SELECT requested_at FROM subscribers WHERE email = ?") {
      const r = this.rows.get(a[0]);
      return r ? { requested_at: r.requested_at } : null;
    }
    if (sql.startsWith("INSERT INTO subscribers (email, token, status, requested_at, confirm_sent) VALUES (?, ?, 'pending', ?, 0) ON CONFLICT(email)")) {
      const [email, token, now] = a;
      this.rows.set(email, { email, token, status: "pending", requested_at: now, confirmed_at: null, confirm_sent: 0 });
      return null;
    }
    if (sql === "UPDATE subscribers SET confirm_sent = 0, requested_at = ? WHERE email = ?") {
      const r = this.rows.get(a[1]);
      if (r) { r.confirm_sent = 0; r.requested_at = a[0]; }
      return null;
    }
    if (sql === "SELECT email, status FROM subscribers WHERE token = ?") {
      const r = rows.find((x) => x.token === a[0]);
      return r ? { email: r.email, status: r.status } : null;
    }
    if (sql === "UPDATE subscribers SET status = 'confirmed', confirmed_at = ? WHERE token = ?") {
      const r = rows.find((x) => x.token === a[1]);
      if (r) { r.status = "confirmed"; r.confirmed_at = a[0]; }
      return null;
    }
    if (sql === "DELETE FROM subscribers WHERE token = ?") {
      for (const r of rows) if (r.token === a[0]) this.rows.delete(r.email);
      return null;
    }
    if ((m = sql.match(/^SELECT email, token, status FROM subscribers WHERE confirm_sent = 0 AND requested_at > \? ORDER BY requested_at LIMIT 50$/))) {
      return rows.filter((r) => r.confirm_sent === 0 && r.requested_at > a[0])
        .sort((x, y) => x.requested_at - y.requested_at).slice(0, 50)
        .map((r) => ({ email: r.email, token: r.token, status: r.status }));
    }
    if (sql === "UPDATE subscribers SET confirm_sent = 1 WHERE email = ?") {
      const r = this.rows.get(a[0]);
      if (r) r.confirm_sent = 1;
      return null;
    }
    if (sql === "SELECT email, token FROM subscribers WHERE status = 'confirmed' ORDER BY confirmed_at") {
      return rows.filter((r) => r.status === "confirmed").map((r) => ({ email: r.email, token: r.token }));
    }
    throw new Error("the fake database does not know this statement: " + sql);
  }

  add(email, fields = {}) {
    const row = { email, token: "tok-" + email, status: "pending", requested_at: Date.now(), confirmed_at: null, confirm_sent: 0, ...fields };
    this.rows.set(email, row);
    return row;
  }
}

// ------------------------------------------------------------------ a way to call the Worker
function setup(extra = {}) {
  const env = { DB: new FakeDB(), SITE_URL: SITE, GITHUB_REPO: "me/repo", GITHUB_TOKEN: "gh-secret", ADMIN_TOKEN: "admin-secret", ...extra };
  const dispatches = [];
  const background = [];
  globalThis.fetch = async (url, init) => { dispatches.push({ url, init }); return new Response(null, { status: 204 }); };
  const ctx = { waitUntil: (p) => background.push(p) };
  // A request-shaped object instead of a real Request: Node's Request would silently drop the Origin header of a browser.
  const call = async (path, { method = "GET", form, body, headers = {} } = {}) => {
    const request = {
      url: "https://signup.example.org" + path,
      method,
      headers: new Headers(headers),
      formData: async () => { const fd = new FormData(); for (const [k, v] of Object.entries(form || {})) fd.append(k, v); return fd; },
      json: async () => JSON.parse(body),
    };
    const res = await worker.fetch(request, env, ctx);
    await Promise.all(background);
    return res;
  };
  return { env, db: env.DB, call, dispatches };
}

const FROM_SITE = { Origin: "https://nmirfallah.github.io" };
const admin = (token = "admin-secret") => ({ Authorization: `Bearer ${token}` });
const location = (res) => res.headers.get("location");

// ------------------------------------------------------------------ sign-up
test("a valid sign-up is stored as pending and the confirmation job is started without any address", async () => {
  const { db, call, dispatches } = setup();
  const res = await call("/subscribe", { method: "POST", form: { email: "  Jane@Example.COM " }, headers: FROM_SITE });
  assert.equal(res.status, 303);
  assert.equal(location(res), SITE + "check-email.html");
  const row = db.rows.get("jane@example.com");
  assert.equal(row.status, "pending");
  assert.equal(row.confirm_sent, 0);
  assert.match(row.token, /^[0-9a-f]{48}$/);
  assert.equal(dispatches.length, 1);
  assert.equal(dispatches[0].url, "https://api.github.com/repos/me/repo/actions/workflows/send-confirmations.yml/dispatches");
  assert.equal(dispatches[0].init.headers.Authorization, "Bearer gh-secret");
  assert.equal(dispatches[0].init.body, JSON.stringify({ ref: "main" }));
  assert.ok(!dispatches[0].init.body.includes("jane"), "the repository is public: no address may be sent to GitHub");
});

test("a bot that fills the hidden field is thanked but nothing is stored or started", async () => {
  const { db, call, dispatches } = setup();
  const res = await call("/subscribe", { method: "POST", form: { email: "bot@example.com", website: "http://spam" }, headers: FROM_SITE });
  assert.equal(res.status, 303);
  assert.equal(db.rows.size, 0);
  assert.equal(dispatches.length, 0);
});

test("an address that does not look like one is refused and nothing is stored", async () => {
  const { db, call } = setup();
  for (const email of ["", "no-at-sign", "a@b", "two@@example.com", "x".repeat(250) + "@example.com"]) {
    const res = await call("/subscribe", { method: "POST", form: { email }, headers: FROM_SITE });
    assert.equal(res.status, 400, email.slice(0, 20));
  }
  assert.equal(db.rows.size, 0);
});

test("a form posted from another website is refused", async () => {
  const { db, call } = setup();
  const res = await call("/subscribe", { method: "POST", form: { email: "a@example.com" }, headers: { Origin: "https://evil.example" } });
  assert.equal(res.status, 403);
  assert.equal(db.rows.size, 0);
});

test("someone already subscribed gets the same answer and nothing changes", async () => {
  const { db, call, dispatches } = setup();
  db.add("a@example.com", { status: "confirmed", requested_at: Date.now() - 3 * DAY, confirm_sent: 1 });
  const res = await call("/subscribe", { method: "POST", form: { email: "a@example.com" }, headers: FROM_SITE });
  assert.equal(location(res), SITE + "check-email.html");
  assert.equal(db.rows.get("a@example.com").status, "confirmed");
  assert.equal(dispatches.length, 0);
});

test("asking again within an hour does not send another confirmation, asking later does with a new token", async () => {
  const { db, call, dispatches } = setup();
  const form = { email: "a@example.com" };
  await call("/subscribe", { method: "POST", form, headers: FROM_SITE });
  const first = db.rows.get("a@example.com").token;
  await call("/subscribe", { method: "POST", form, headers: FROM_SITE });
  assert.equal(db.rows.get("a@example.com").token, first);
  assert.equal(dispatches.length, 1);
  db.rows.get("a@example.com").requested_at = Date.now() - 2 * HOUR;
  await call("/subscribe", { method: "POST", form, headers: FROM_SITE });
  assert.notEqual(db.rows.get("a@example.com").token, first);
  assert.equal(dispatches.length, 2);
});

test("too many requests in a day get a polite refusal", async () => {
  const { db, call } = setup({ MAX_PENDING_PER_DAY: "2" });
  for (const e of ["a@example.com", "b@example.com"]) {
    await call("/subscribe", { method: "POST", form: { email: e }, headers: FROM_SITE });
  }
  const res = await call("/subscribe", { method: "POST", form: { email: "c@example.com" }, headers: FROM_SITE });
  assert.equal(res.status, 429);
  assert.equal(db.rows.size, 2);
});

test("unconfirmed sign-ups older than a week are removed, confirmed ones are kept", async () => {
  const { db, call } = setup();
  db.add("old@example.com", { requested_at: Date.now() - 8 * DAY });
  db.add("member@example.com", { status: "confirmed", requested_at: Date.now() - 30 * DAY, confirm_sent: 1 });
  await call("/subscribe", { method: "POST", form: { email: "new@example.com" }, headers: FROM_SITE });
  assert.equal(db.rows.has("old@example.com"), false);
  assert.equal(db.rows.has("member@example.com"), true);
});

test("without a GitHub token the sign-up still works and nothing is sent to GitHub", async () => {
  const { db, call, dispatches } = setup({ GITHUB_TOKEN: undefined });
  const res = await call("/subscribe", { method: "POST", form: { email: "a@example.com" }, headers: FROM_SITE });
  assert.equal(res.status, 303);
  assert.equal(db.rows.size, 1);
  assert.equal(dispatches.length, 0);
});

// ------------------------------------------------------------------ confirm
test("opening the confirm link only shows a button; pressing it confirms", async () => {
  const { db, call } = setup();
  db.add("a@example.com", { token: "t1" });
  const shown = await call("/confirm?t=t1");
  assert.equal(shown.status, 200);
  assert.match(await shown.text(), /<form method="post"><button>Confirm my subscription/);
  assert.equal(db.rows.get("a@example.com").status, "pending");           // a mail scanner opening the link changes nothing
  const done = await call("/confirm?t=t1", { method: "POST" });
  assert.equal(done.status, 200);
  assert.equal(db.rows.get("a@example.com").status, "confirmed");
  assert.ok(db.rows.get("a@example.com").confirmed_at > 0);
});

test("a confirm link with an unknown token is refused", async () => {
  const { db, call } = setup();
  db.add("a@example.com", { token: "t1" });
  assert.equal((await call("/confirm?t=nope")).status, 404);
  assert.equal((await call("/confirm?t=nope", { method: "POST" })).status, 404);
  assert.equal((await call("/confirm")).status, 404);
  assert.equal(db.rows.get("a@example.com").status, "pending");
});

// ------------------------------------------------------------------ unsubscribe
test("opening the unsubscribe link deletes nothing; pressing the button deletes that person only", async () => {
  const { db, call } = setup();
  db.add("a@example.com", { token: "t1", status: "confirmed" });
  db.add("b@example.com", { token: "t2", status: "confirmed" });
  const shown = await call("/unsubscribe?t=t1");
  assert.equal(shown.status, 200);
  assert.match(await shown.text(), /<button>Unsubscribe/);
  assert.equal(db.rows.size, 2);
  const done = await call("/unsubscribe?t=t1", { method: "POST" });
  assert.equal(done.status, 200);
  assert.deepEqual([...db.rows.keys()], ["b@example.com"]);
});

test("the one-click unsubscribe of mail apps works with a bare POST", async () => {
  const { db, call } = setup();
  db.add("a@example.com", { token: "t1", status: "confirmed" });
  const res = await call("/unsubscribe?t=t1", {
    method: "POST", body: "List-Unsubscribe=One-Click", headers: { "content-type": "application/x-www-form-urlencoded" },
  });
  assert.equal(res.status, 200);
  assert.equal(db.rows.size, 0);
});

test("unsubscribing twice, or with a wrong token, harms nobody", async () => {
  const { db, call } = setup();
  db.add("a@example.com", { token: "t1", status: "confirmed" });
  assert.equal((await call("/unsubscribe?t=wrong", { method: "POST" })).status, 200);
  assert.equal(db.rows.size, 1);
  await call("/unsubscribe?t=t1", { method: "POST" });
  assert.equal((await call("/unsubscribe?t=t1", { method: "POST" })).status, 200);
  assert.equal(db.rows.size, 0);
  assert.equal((await call("/unsubscribe?t=t1")).status, 404);
});

// ------------------------------------------------------------------ "send me an unsubscribe link"
test("asking for an unsubscribe link flags that subscriber and starts the mail job, deleting nothing", async () => {
  const { db, call, dispatches } = setup();
  db.add("a@example.com", { token: "t1", status: "confirmed", confirm_sent: 1, requested_at: Date.now() - 5 * DAY });
  const res = await call("/unsubscribe-request", { method: "POST", form: { email: "A@example.com" }, headers: FROM_SITE });
  assert.equal(location(res), SITE + "unsubscribe-sent.html");
  const row = db.rows.get("a@example.com");
  assert.equal(row.status, "confirmed");
  assert.equal(row.confirm_sent, 0);
  assert.equal(dispatches.length, 1);
});

test("an unknown address gets the same answer and starts nothing, so nobody can probe the list", async () => {
  const { db, call, dispatches } = setup();
  const res = await call("/unsubscribe-request", { method: "POST", form: { email: "nobody@example.com" }, headers: FROM_SITE });
  assert.equal(location(res), SITE + "unsubscribe-sent.html");
  assert.equal(db.rows.size, 0);
  assert.equal(dispatches.length, 0);
});

test("asking for an unsubscribe link twice within an hour sends only one", async () => {
  const { db, call, dispatches } = setup();
  db.add("a@example.com", { token: "t1", status: "confirmed", confirm_sent: 1, requested_at: Date.now() - 5 * DAY });
  await call("/unsubscribe-request", { method: "POST", form: { email: "a@example.com" }, headers: FROM_SITE });
  db.rows.get("a@example.com").confirm_sent = 1;                            // the mail job sent it
  await call("/unsubscribe-request", { method: "POST", form: { email: "a@example.com" }, headers: FROM_SITE });
  assert.equal(db.rows.get("a@example.com").confirm_sent, 1);
  assert.equal(dispatches.length, 1);
});

test("the unsubscribe form has the same bot trap, address check and origin check", async () => {
  const { db, call, dispatches } = setup();
  db.add("a@example.com", { token: "t1", status: "confirmed", confirm_sent: 1, requested_at: Date.now() - 5 * DAY });
  const trapped = await call("/unsubscribe-request", { method: "POST", form: { email: "a@example.com", website: "x" }, headers: FROM_SITE });
  assert.equal(trapped.status, 303);
  assert.equal((await call("/unsubscribe-request", { method: "POST", form: { email: "bad" }, headers: FROM_SITE })).status, 400);
  assert.equal((await call("/unsubscribe-request", { method: "POST", form: { email: "a@example.com" }, headers: { Origin: "https://evil.example" } })).status, 403);
  assert.equal(db.rows.get("a@example.com").confirm_sent, 1);
  assert.equal(dispatches.length, 0);
});

// ------------------------------------------------------------------ the daily job's endpoints
test("the admin endpoints refuse a missing, wrong or unset token", async () => {
  const { call } = setup();
  for (const path of ["/admin/pending", "/admin/subscribers"]) {
    assert.equal((await call(path)).status, 401);
    assert.equal((await call(path, { headers: admin("wrong") })).status, 401);
  }
  assert.equal((await call("/admin/sent", { method: "POST", body: "{}", headers: admin("wrong") })).status, 401);
  const unset = setup({ ADMIN_TOKEN: undefined });
  assert.equal((await unset.call("/admin/subscribers", { headers: admin("") })).status, 401);
});

test("pending lists everyone waiting for an email, with what kind of email they need, and sent marks them done", async () => {
  const { db, call } = setup();
  db.add("new@example.com", { token: "t1", status: "pending", confirm_sent: 0 });
  db.add("leaving@example.com", { token: "t2", status: "confirmed", confirm_sent: 0 });
  db.add("done@example.com", { token: "t3", status: "confirmed", confirm_sent: 1 });
  db.add("stale@example.com", { token: "t4", status: "pending", confirm_sent: 0, requested_at: Date.now() - 2 * DAY });
  const body = await (await call("/admin/pending", { headers: admin() })).json();
  assert.deepEqual(body.pending.map((p) => [p.email, p.status]).sort(), [["leaving@example.com", "confirmed"], ["new@example.com", "pending"]]);
  assert.ok(body.pending.every((p) => p.token));

  const sent = await call("/admin/sent", { method: "POST", body: JSON.stringify({ emails: ["New@example.com", "leaving@example.com"] }), headers: admin() });
  assert.equal(sent.status, 200);
  const after = await (await call("/admin/pending", { headers: admin() })).json();
  assert.deepEqual(after.pending, []);
});

test("subscribers lists only confirmed people, each with their own token", async () => {
  const { db, call } = setup();
  db.add("a@example.com", { token: "t1", status: "confirmed", confirmed_at: 1 });
  db.add("b@example.com", { token: "t2", status: "pending" });
  const body = await (await call("/admin/subscribers", { headers: admin() })).json();
  assert.deepEqual(body.subscribers, [{ email: "a@example.com", token: "t1" }]);
});

// ------------------------------------------------------------------ everything else
test("the home page answers and unknown paths are 404", async () => {
  const { call } = setup();
  assert.equal((await call("/")).status, 200);
  assert.equal((await call("/nothing-here")).status, 404);
  assert.equal((await call("/subscribe")).status, 404);                       // the form is POST only
});

test("a database failure gives a friendly error page, not a stack trace", async () => {
  const { env, call } = setup();
  env.DB.prepare = () => { throw new Error("D1 is down: secret internals"); };
  const res = await call("/subscribe", { method: "POST", form: { email: "a@example.com" }, headers: FROM_SITE });
  assert.equal(res.status, 500);
  assert.ok(!(await res.text()).includes("secret internals"));
});
