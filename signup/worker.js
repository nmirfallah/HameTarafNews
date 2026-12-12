// HameTarafNews sign-up service: a Cloudflare Worker with a D1 database. No dependencies.
//
//   POST /unsubscribe-request the "Unsubscribe" form on the website: emails that address a link to unsubscribe (typing an
//                            address never unsubscribes anyone by itself, so nobody can remove other people).
//   POST /subscribe          the form on the website. Stores the address as "pending" and asks GitHub to send the
//                            confirmation email.
//   GET|POST /confirm?t=     the link in the confirmation email. GET shows a button, POST confirms (so mail scanners
//                            that open links cannot confirm for someone).
//   GET|POST /unsubscribe?t= the link in every newsletter. POST (also the one-click button of mail apps) deletes the row.
//   GET  /admin/pending      }  (people waiting for an email: a confirmation, or an unsubscribe link) used only by the daily job, with "Authorization: Bearer <ADMIN_TOKEN>"
//   POST /admin/sent         }  (never called from a browser)
//   GET  /admin/subscribers  }
//
// Settings (Cloudflare dashboard > the Worker > Settings):
//   binding   DB            the D1 database
//   variable  SITE_URL      https://nmirfallah.github.io/HameTarafNews/   (with the trailing slash)
//   variable  GITHUB_REPO   nmirfallah/HameTarafNews
//   secret    ADMIN_TOKEN   a long random string; the same value is the SIGNUP_ADMIN_TOKEN GitHub secret
//   secret    GITHUB_TOKEN  fine-grained token for that repo with only "Actions: read and write"
//   variable  MAX_PENDING_PER_DAY   optional, default 100: sign-ups accepted per day, a brake on abuse

const HOUR = 3600 * 1000;
const DAY = 24 * HOUR;
const EMAIL = /^[^@\s,;<>()[\]"']+@[^@\s,;<>()[\]"']+\.[^@\s,;<>()[\]"']{2,}$/;

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    try {
      if (url.pathname === "/subscribe" && request.method === "POST") return await subscribe(request, env, ctx);
      if (url.pathname === "/unsubscribe-request" && request.method === "POST") return await unsubscribeRequest(request, env, ctx);
      if (url.pathname === "/confirm") return await tokenAction(request, env, url, "confirm");
      if (url.pathname === "/unsubscribe") return await tokenAction(request, env, url, "unsubscribe");
      if (url.pathname.startsWith("/admin/")) return await admin(request, env, url);
      if (url.pathname === "/") return page("HameTarafNews sign-up", "<p>This is the sign-up service of HameTarafNews.</p>", env);
      return new Response("Not found", { status: 404 });
    } catch (err) {
      console.error("error", err && err.message);
      return page("Something went wrong", "<p>Please try again in a little while.</p>", env, 500);
    }
  },
};

// ------------------------------------------------------------------ sign-up
async function subscribe(request, env, ctx) {
  const early = await checkForm(request, env, "check-email.html");
  if (early.response) return early.response;
  const { email } = early;

  const now = Date.now();
  await env.DB.prepare("DELETE FROM subscribers WHERE status = 'pending' AND requested_at < ?").bind(now - 7 * DAY).run();
  const busy = await tooBusy(env, now);
  if (busy) return busy;

  const row = await env.DB.prepare("SELECT status, requested_at FROM subscribers WHERE email = ?").bind(email).first();
  if (row && row.status === "confirmed") return early.done;                    // already subscribed: say nothing different
  if (row && now - row.requested_at < HOUR) return early.done;                 // asked within the last hour: do not send another

  const token = randomToken();
  await env.DB.prepare(
    `INSERT INTO subscribers (email, token, status, requested_at, confirm_sent) VALUES (?, ?, 'pending', ?, 0)
     ON CONFLICT(email) DO UPDATE SET token = excluded.token, status = 'pending', requested_at = excluded.requested_at, confirm_sent = 0`
  ).bind(email, token, now).run();

  ctx.waitUntil(startConfirmationJob(env));
  return early.done;
}

// "Send me a link to unsubscribe": flags the row so the next mail job sends that address its own unsubscribe link.
async function unsubscribeRequest(request, env, ctx) {
  const early = await checkForm(request, env, "unsubscribe-sent.html");
  if (early.response) return early.response;

  const now = Date.now();
  const busy = await tooBusy(env, now);
  if (busy) return busy;
  const row = await env.DB.prepare("SELECT requested_at FROM subscribers WHERE email = ?").bind(early.email).first();
  if (!row || now - row.requested_at < HOUR) return early.done;                // unknown address or asked recently: same answer

  await env.DB.prepare("UPDATE subscribers SET confirm_sent = 0, requested_at = ? WHERE email = ?").bind(now, early.email).run();
  ctx.waitUntil(startConfirmationJob(env));
  return early.done;
}

// The checks both forms share. Returns {response} to send straight back, or {email, done}: done is the answer to give
// whatever happens next (it never says whether an address is known).
async function checkForm(request, env, thanksPage) {
  const origin = request.headers.get("Origin");
  const allowed = siteOrigin(env);
  if (origin && origin !== "null" && allowed && origin !== allowed) return { response: new Response("Forbidden", { status: 403 }) };

  const form = await request.formData();
  const done = Response.redirect(env.SITE_URL + thanksPage, 303);
  if (String(form.get("website") || "").trim() !== "") return { response: done };    // the hidden field only a bot fills in

  const email = String(form.get("email") || "").trim().toLowerCase();
  if (email.length > 254 || !EMAIL.test(email)) {
    return { response: page("That does not look like an email address", `<p>Please go back and check it.</p>${back(env)}`, env, 400) };
  }
  return { email, done };
}

async function tooBusy(env, now) {
  const today = await env.DB.prepare("SELECT COUNT(*) AS n FROM subscribers WHERE requested_at > ?").bind(now - DAY).first();
  const limit = Number(env.MAX_PENDING_PER_DAY || 100);
  if (today && today.n >= limit) {
    return page("Busy right now", `<p>Many requests came in today. Please try again tomorrow.</p>${back(env)}`, env, 429);
  }
  return null;
}

// Asks GitHub to run the workflow that emails the confirmations. It passes no address: the repository is public.
async function startConfirmationJob(env) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return;
  const res = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/send-confirmations.yml/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "hametarafnews-signup",
    },
    body: JSON.stringify({ ref: "main" }),
  });
  if (!res.ok) console.error("could not start the confirmation job", res.status);
}

// ------------------------------------------------------------------ confirm / unsubscribe
async function tokenAction(request, env, url, kind) {
  const token = (url.searchParams.get("t") || "").trim();
  const row = token ? await env.DB.prepare("SELECT email, status FROM subscribers WHERE token = ?").bind(token).first() : null;

  if (request.method === "GET") {
    if (!row) return page("This link is no longer valid", "<p>It may have been used already, or have expired.</p>" + home(env), env, 404);
    const label = kind === "confirm" ? "Confirm my subscription" : "Unsubscribe";
    const intro = kind === "confirm" ? "Press the button to start receiving the HameTarafNews daily report." : "Press the button to stop the HameTarafNews daily report.";
    return page(label, `<p>${intro}</p><form method="post"><button>${label}</button></form>`, env);
  }
  if (request.method !== "POST") return new Response("Method not allowed", { status: 405 });

  if (kind === "confirm") {
    if (!row) return page("This link is no longer valid", "<p>Please sign up again on the website.</p>" + home(env), env, 404);
    await env.DB.prepare("UPDATE subscribers SET status = 'confirmed', confirmed_at = ? WHERE token = ?").bind(Date.now(), token).run();
    return page("You are subscribed", "<p>Thank you. The next report will arrive in your inbox. You can unsubscribe from any email.</p>" + home(env), env);
  }
  if (row) await env.DB.prepare("DELETE FROM subscribers WHERE token = ?").bind(token).run();
  return page("You are unsubscribed", "<p>Your address has been deleted and you will get no more emails.</p>" + home(env), env);
}

// ------------------------------------------------------------------ for the daily job
async function admin(request, env, url) {
  const given = (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!env.ADMIN_TOKEN || !sameText(given, env.ADMIN_TOKEN)) return new Response("Unauthorized", { status: 401 });

  if (url.pathname === "/admin/pending" && request.method === "GET") {
    const rows = await env.DB.prepare(
      "SELECT email, token, status FROM subscribers WHERE confirm_sent = 0 AND requested_at > ? ORDER BY requested_at LIMIT 50"
    ).bind(Date.now() - DAY).all();
    return json({ pending: rows.results || [] });
  }
  if (url.pathname === "/admin/sent" && request.method === "POST") {
    const body = await request.json();
    const emails = Array.isArray(body.emails) ? body.emails.slice(0, 200).map((e) => String(e).toLowerCase()) : [];
    if (emails.length) await env.DB.batch(emails.map((e) => env.DB.prepare("UPDATE subscribers SET confirm_sent = 1 WHERE email = ?").bind(e)));
    return json({ ok: true, marked: emails.length });
  }
  if (url.pathname === "/admin/subscribers" && request.method === "GET") {
    const rows = await env.DB.prepare("SELECT email, token FROM subscribers WHERE status = 'confirmed' ORDER BY confirmed_at").all();
    return json({ subscribers: rows.results || [] });
  }
  return new Response("Not found", { status: 404 });
}

// ------------------------------------------------------------------ helpers
function randomToken() {
  const bytes = new Uint8Array(24);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function sameText(a, b) {                       // compares every character, so the time taken does not reveal how much matched
  let diff = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return diff === 0;
}

function siteOrigin(env) {
  try { return new URL(env.SITE_URL).origin; } catch (e) { return ""; }
}

function json(data) {
  return new Response(JSON.stringify(data), { headers: { "content-type": "application/json", "cache-control": "no-store" } });
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function home(env) { return `<p><a href="${escapeHtml(env.SITE_URL)}">Back to HameTarafNews</a></p>`; }
function back(env) { return `<p><a href="${escapeHtml(env.SITE_URL)}#subscribe">Back to the sign-up form</a></p>`; }

function page(title, body, env, status = 200) {
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>${escapeHtml(title)}</title><style>
body{margin:0;background:#0a0a0a;color:#f2f2f2;font:17px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:520px;margin:12vh auto;padding:0 20px}h1{font:700 28px Georgia,serif}a{color:#ff5468}
button{padding:12px 20px;border:0;border-radius:8px;background:#c8102e;color:#fff;font:600 1em system-ui;cursor:pointer}
button:hover{background:#e0213f}</style></head><body><main><h1>${escapeHtml(title)}</h1>${body}</main></body></html>`;
  return new Response(html, { status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } });
}
