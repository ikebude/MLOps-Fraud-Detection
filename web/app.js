// Moniguard web app: one page, hash routes, no framework.
// Every value from the server goes into the page as text (see dom.js), never as HTML.

import { h, clear, toast, notice, fmt, when, logo, ngn, pct } from "./dom.js";
import { api, download, session, ApiError } from "./api.js";

const root = document.getElementById("root");
const state = { me: null, workspaces: [], openReviews: 0, thresholds: null };

const CATEGORIES = ["Electronics", "Fashion", "Home & Kitchen", "Groceries", "Beauty", "Sports", "Books"];
const PAYMENT_METHODS = ["Bank Transfer", "USSD", "Card - Mastercard", "Card - Verve", "Card - Visa",
  "Wallet - Paystack", "Wallet - Flutterwave"];

// ---- small view helpers --------------------------------------------------------------------

const DECISIONS = {
  approve: ["ok", "Ship it"],
  review: ["warn", "Check first"],
  block: ["bad", "Don't ship"],
};

function decisionBadge(decision) {
  const [kind, text] = DECISIONS[decision] || ["", decision || "Imported"];
  return h("span", { class: `badge ${kind}` }, text);
}

function reviewBadge(status) {
  if (status === "open") return h("span", { class: "badge warn" }, "Waiting for review");
  if (status === "approved") return h("span", { class: "badge ok" }, "Approved by reviewer");
  if (status === "rejected") return h("span", { class: "badge bad" }, "Rejected by reviewer");
  return null;
}

function outcomeBadge(outcome) {
  if (outcome === "fraud") return h("span", { class: "badge bad" }, "Fraud");
  if (outcome === "legit") return h("span", { class: "badge ok" }, "Paid");
  return h("span", { class: "muted small" }, "Not marked");
}

function step5(n) {
  return Math.max(0, Math.min(100, Math.round(n / 5) * 5));
}

function scoreScale(score, thresholds) {
  const t = thresholds || { review: 300, block: 700 };
  const kind = score >= t.block ? "block" : score >= t.review ? "review" : "";
  const tick = (value, text) => (value <= 1000
    ? h("div", { class: `tick l-${step5(value / 10)}`, title: text }, h("span", {}, String(value)))
    : null);
  return h("div", {},
    h("div", { class: "scale", role: "img", "aria-label": `Score ${score} of 1000. Review line ${t.review}, block line ${t.block}.` },
      h("div", { class: `fill ${kind} w-${step5(score / 10)}` }),
      tick(t.review, "Review line"),
      tick(t.block, "Block line")));
}

function reasonList(reasons) {
  if (!reasons || !reasons.length) return h("p", { class: "muted" }, "No reasons recorded.");
  return h("ul", { class: "reasons" }, reasons.map((r) => h("li", {}, r.label || String(r.feature || "").replaceAll("_", " "))));
}

function errorText(err) {
  return err instanceof ApiError ? err.message : "Something went wrong. Try again.";
}

function ws() {
  return session.workspace;
}

function currentWorkspace() {
  return state.workspaces.find((w) => w.id === ws()) || null;
}

function isOwner() {
  const w = currentWorkspace();
  return Boolean(w && w.role === "owner");
}

function field(labelText, input, hint) {
  const id = input.id || `f-${Math.random().toString(36).slice(2, 9)}`;
  input.id = id;
  return h("div", {}, h("label", { for: id }, labelText), input, hint ? h("div", { class: "hint" }, hint) : null);
}

function busy(button, fn) {
  return async (event) => {
    if (event) event.preventDefault();
    button.disabled = true;
    try { await fn(); } finally { button.disabled = false; }
  };
}

// ---- sign in and sign up --------------------------------------------------------------------

function authPage(title, pitch, form, footer) {
  clear(root).appendChild(
    h("main", { class: "auth" },
      h("div", { class: "auth-card" },
        logo(),
        h("h1", {}, title),
        h("p", { class: "pitch" }, pitch),
        h("div", { class: "card" }, form),
        h("p", { class: "small muted mt-12" }, footer),
        h("p", { class: "small muted" }, h("a", { href: "/legal/terms" }, "Terms"), " · ",
          h("a", { href: "/legal/privacy" }, "Privacy"), " · ", h("a", { href: "/legal/refunds" }, "Refunds")))));
}

function signinPage() {
  const email = h("input", { type: "email", autocomplete: "username", required: true });
  const password = h("input", { type: "password", autocomplete: "current-password", required: true });
  const msg = h("div");
  const submit = h("button", { class: "primary mt-16", type: "submit" }, "Sign in");
  const form = h("form", {}, field("Email", email), field("Password", password), msg, submit);
  form.addEventListener("submit", busy(submit, async () => {
    clear(msg);
    try {
      const out = await api("POST", "/v1/auth/login", { json: { email: email.value, password: password.value } });
      session.token = out.token;
      session.workspace = (out.workspaces[0] || {}).id || "";
      state.me = null;
      location.hash = "#/overview";
      render();
    } catch (err) {
      msg.appendChild(notice("bad", errorText(err)));
    }
  }));
  authPage("Sign in", "Check pay-on-delivery orders before you ship them.", form,
    h("span", {}, h("a", { href: "#/forgot" }, "Forgot your password?"), " · New here? ", h("a", { href: "#/signup" }, "Create an account")));
}

function signupPage() {
  const business = h("input", { autocomplete: "organization", required: true, maxlength: 80 });
  const email = h("input", { type: "email", autocomplete: "username", required: true });
  const password = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: 10 });
  const msg = h("div");
  const submit = h("button", { class: "primary mt-16", type: "submit" }, "Create account");
  const form = h("form", {},
    field("Business name", business),
    field("Email", email),
    field("Password", password, "At least 10 characters."),
    msg, submit);
  form.addEventListener("submit", busy(submit, async () => {
    clear(msg);
    try {
      const out = await api("POST", "/v1/auth/signup", {
        json: { email: email.value, password: password.value, workspace_name: business.value },
      });
      session.token = out.token;
      session.workspace = out.workspace.id;
      state.me = null;
      location.hash = "#/overview";
      render();
    } catch (err) {
      msg.appendChild(notice("bad", errorText(err)));
    }
  }));
  authPage("Create your account", "One account per business. Add your team after you sign up.", form,
    h("span", {}, "Already have an account? ", h("a", { href: "#/signin" }, "Sign in")));
}

// ---- links from emails ----------------------------------------------------------------------
// Links in emails look like /app/#reset=TOKEN. The token is moved out of the address bar
// (and browser history) into this tab's storage before the page is drawn.
const LINK_KEY = "mg.link";

function takeEmailLink() {
  const m = (location.hash || "").match(/^#(reset|verify|invite)=([A-Za-z0-9_-]{10,200})$/);
  if (!m) return;
  sessionStorage.setItem(LINK_KEY, JSON.stringify({ kind: m[1], token: m[2] }));
  history.replaceState(null, "", `${location.pathname}#/${m[1]}`);
}

function linkToken(kind) {
  try {
    const link = JSON.parse(sessionStorage.getItem(LINK_KEY) || "null");
    return link && link.kind === kind ? link.token : null;
  } catch { return null; }
}

const forgetLink = () => sessionStorage.removeItem(LINK_KEY);
const backToSignIn = () => h("span", {}, h("a", { href: "#/signin" }, "Back to sign in"));

function simpleForm(fields, buttonText, onSubmit) {
  const msg = h("div");
  const submit = h("button", { class: "primary mt-16", type: "submit" }, buttonText);
  const form = h("form", {}, fields, msg, submit);
  form.addEventListener("submit", busy(submit, async () => {
    clear(msg);
    try { await onSubmit(msg); } catch (err) { msg.append(notice("bad", errorText(err))); }
  }));
  return form;
}

function forgotPage() {
  const email = h("input", { type: "email", autocomplete: "username", required: true });
  const form = simpleForm([field("Email", email)], "Send reset link", async (msg) => {
    const res = await api("POST", "/v1/auth/password-reset", { json: { email: email.value } });
    msg.append(notice("ok", res.detail));
  });
  authPage("Reset your password", "We'll email you a link to choose a new one.", form, backToSignIn());
}

function resetPage() {
  const token = linkToken("reset");
  if (!token) {
    authPage("Reset your password", "", notice("warn", "Open the link from your email to choose a new password."), backToSignIn());
    return;
  }
  const password = h("input", { type: "password", autocomplete: "new-password", minlength: 10, required: true });
  const form = simpleForm([field("New password", password, "At least 10 characters.")], "Save new password", async (msg) => {
    const res = await api("POST", "/v1/auth/password-reset/confirm", { json: { token, password: password.value } });
    forgetLink();
    msg.append(notice("ok", res.detail));
  });
  authPage("Choose a new password", "", form, backToSignIn());
}

function verifyPage() {
  const token = linkToken("verify");
  const out = h("div", {}, token ? h("p", { class: "muted" }, "Confirming…") : notice("warn", "Open the link from your email to confirm it."));
  if (token) {
    api("POST", "/v1/auth/verify-email/confirm", { json: { token } })
      .then((res) => { forgetLink(); if (state.me) state.me.email_verified = true; clear(out).append(notice("ok", res.detail)); })
      .catch((err) => clear(out).append(notice("bad", errorText(err))));
  }
  authPage("Confirm your email", "", out, h("span", {}, h("a", { href: "#/overview" }, "Go to Moniguard")));
}

function invitePage() {
  const token = linkToken("invite");
  if (!token) {
    authPage("Join a business", "", notice("warn", "Open the invitation link from your email."), backToSignIn());
    return;
  }
  const password = h("input", { type: "password", autocomplete: "new-password", minlength: 10 });
  const form = simpleForm([
    h("p", { class: "muted small" }, "New to Moniguard? Choose a password to create your account. Already have one? Leave it blank."),
    field("Password", password, "At least 10 characters."),
  ], "Join", async (msg) => {
    const res = await api("POST", "/v1/invites/accept", { json: { token, password: password.value || null } });
    forgetLink();
    if (res.token) {
      session.token = res.token;
      session.workspace = res.workspace.id;
      state.me = null;
      location.hash = "#/overview";
      return;
    }
    msg.append(notice("ok", res.detail));
  });
  authPage("Join a business", "You've been invited to review orders on Moniguard.", form, backToSignIn());
}

const PUBLIC_PAGES = { signin: signinPage, signup: signupPage, forgot: forgotPage, reset: resetPage, verify: verifyPage, invite: invitePage };

// ---- the signed-in shell --------------------------------------------------------------------

async function loadMe() {
  const out = await api("GET", "/v1/me");
  state.me = out.user;
  state.workspaces = out.workspaces;
  if (!state.workspaces.some((w) => w.id === ws())) session.workspace = (state.workspaces[0] || {}).id || "";
}

async function refreshCounts() {
  if (!ws()) return;
  try {
    const s = await api("GET", "/v1/stats?days=30", { workspace: ws() });
    state.openReviews = s.open_reviews;
    state.thresholds = s.thresholds;
  } catch {
    state.openReviews = 0;
  }
}

const NAV = [
  ["overview", "Overview"],
  ["review", "Review queue"],
  ["orders", "Orders"],
  ["check", "Check an order"],
  ["keys", "API keys"],
  ["team", "Team"],
  ["settings", "Settings"],
  ["billing", "Plan and billing"],
  ["activity", "Activity"],
];

function shell(active, content) {
  const navItems = NAV.map(([key, text]) => h("a", {
    href: `#/${key}`, class: active === key ? "active" : null, "aria-current": active === key ? "page" : null,
  }, h("span", {}, text), key === "review" && state.openReviews ? h("span", { class: "count" }, String(state.openReviews)) : null));
  if (state.me && state.me.is_admin) {
    navItems.push(h("a", { href: "#/admin", class: active === "admin" ? "active" : null }, h("span", {}, "Admin")));
  }
  let picker = null;
  if (state.workspaces.length > 1) {
    picker = h("select", { "aria-label": "Business", onchange: (e) => { session.workspace = e.target.value; render(); } },
      state.workspaces.map((w) => h("option", { value: w.id, selected: w.id === ws() }, w.name)));
  } else if (currentWorkspace()) {
    picker = h("div", { class: "small muted" }, currentWorkspace().name);
  }
  const signOut = h("button", { class: "link", onclick: async () => {
    try { await api("POST", "/v1/auth/logout"); } catch { /* signed out anyway */ }
    session.clear();
    state.me = null;
    location.hash = "#/signin";
    render();
  } }, "Sign out");
  clear(root).appendChild(
    h("div", { class: "layout" },
      h("aside", { class: "sidebar" }, logo(), picker, h("nav", { "aria-label": "Main" }, navItems),
        h("div", { class: "foot" }, h("div", {}, h("a", { href: "#/account" }, state.me ? state.me.email : "")), signOut,
          h("div", { class: "small muted mt-12" }, h("a", { href: "/legal/terms" }, "Terms"), " · ",
            h("a", { href: "/legal/privacy" }, "Privacy"), " · ", h("a", { href: "/legal/refunds" }, "Refunds")))),
      h("main", { class: "main", id: "main" }, content)));
}

function pageHead(title, sub, actions) {
  return h("div", { class: "page-head" },
    h("div", {}, h("h1", {}, title), sub ? h("p", { class: "muted" }, sub) : null),
    actions || null);
}

function suspendedNotice() {
  const w = currentWorkspace();
  return w && w.suspended ? notice("bad", "This business is suspended. Orders can't be scored until it's restored.") : null;
}

// ---- pages ----------------------------------------------------------------------------------

async function overviewPage() {
  const s = await api("GET", "/v1/stats?days=30", { workspace: ws() });
  const d = s.by_decision || {};
  const count = (k) => (d[k] ? d[k].orders : 0);
  const amount = (k) => (d[k] ? d[k].amount : 0);
  const total = count("approve") + count("review") + count("block");
  const lab = s.labelled || {};
  const kpi = (k, v, sub) => h("div", { class: "kpi" }, h("div", { class: "k" }, k), h("div", { class: "v" }, v), sub ? h("div", { class: "s" }, sub) : null);

  const parts = [pageHead("Overview", "The last 30 days."), suspendedNotice()];
  // Things that need someone today, before the numbers.
  if (s.flagged_spike) {
    parts.push(notice("warn", `Today ${pct(s.flagged_share_last_day)} of orders were sent to review or blocked, against ${pct(s.flagged_share_usual)} on a usual day. Check for a fraud wave, or a busy season pushing bigger baskets over your lines, before you change anything.`));
  }
  if (s.oldest_review_waiting_seconds && s.oldest_review_waiting_seconds > 4 * 3600) {
    parts.push(notice("warn", `The oldest order in the review queue has waited ${Math.round(s.oldest_review_waiting_seconds / 3600)} hours.`));
  }
  if (s.awaiting_money_check) {
    parts.push(h("p", {}, h("a", { href: "#/orders?awaiting_money=true" }, `${s.awaiting_money_check} bank-transfer order${s.awaiting_money_check === 1 ? "" : "s"} waiting for someone to check the money arrived`)));
  }
  if (total === 0) {
    parts.push(h("div", { class: "card" },
      h("h2", {}, "Get started"),
      h("p", { class: "muted" }, "Moniguard scores each order from 0 to 1000 before you ship it. It remembers your own orders: the more you send (or import from Settings), the more it knows about repeat customers, shared phones, shared addresses and failed deliveries."),
      h("ol", {},
        h("li", {}, isOwner() ? h("a", { href: "#/keys" }, "Create an API key") : "Ask the owner for an API key", " and send orders from your store or app."),
        h("li", {}, "Or ", h("a", { href: "#/check" }, "check an order by hand"), " if you take orders on WhatsApp or Instagram."),
        h("li", {}, "When you know how an order ended, mark it as paid or fraud. That's how you'll see how well it's working."))));
  }
  parts.push(h("div", { class: "kpis" },
    kpi("Orders checked", fmt(total)),
    kpi("Ship it", fmt(count("approve")), ngn(amount("approve"))),
    kpi("Check first", fmt(count("review")), `${fmt(s.open_reviews)} still waiting`),
    kpi("Don't ship", fmt(count("block")), ngn(amount("block")))));
  const steps = s.by_next_step || {};
  const stepTotal = Object.values(steps).reduce((a, b) => a + b, 0);
  if (stepTotal) {
    parts.push(h("div", { class: "card" }, h("h2", {}, "Next steps given"),
      h("dl", { class: "facts mt-12" }, Object.entries(STEP_LABELS).filter(([k]) => steps[k])
        .map(([k, text]) => [h("dt", {}, text), h("dd", {}, fmt(steps[k]))]))));
  }
  const labelled = (lab.flagged_and_fraud || 0) + (lab.flagged_but_legit || 0) + (lab.passed_but_fraud || 0) + (lab.passed_and_legit || 0);
  parts.push(h("div", { class: "grid-2" },
    h("div", { class: "card" },
      h("h2", {}, "How well it's catching fraud"),
      labelled
        ? h("dl", { class: "facts mt-12" },
          h("dt", {}, "Fraud it flagged"), h("dd", {}, pct(lab.share_of_fraud_caught)),
          h("dt", {}, "Flags that were fraud"), h("dd", {}, pct(lab.share_of_flags_that_were_fraud)),
          h("dt", {}, "Orders marked"), h("dd", {}, fmt(labelled)))
        : h("p", { class: "muted mt-8" }, "Mark orders as paid or fraud once you know, and this fills in.")),
    h("div", { class: "card" },
      h("h2", {}, "Your lines"),
      h("p", { class: "muted mt-8" }, `Orders scoring ${s.thresholds.review} or more go to the review queue. Orders scoring ${s.thresholds.block} or more are marked don't ship.`),
      isOwner() ? h("a", { href: "#/settings" }, "Change the lines") : null)));
  return parts;
}

function orderTable(orders, emptyText) {
  if (!orders.length) return h("div", { class: "empty" }, emptyText);
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {},
      h("th", {}, "Order"), h("th", {}, "Customer"), h("th", { class: "num" }, "Amount"),
      h("th", { class: "num" }, "Score"), h("th", {}, "Decision"), h("th", {}, "Next step"), h("th", {}, "Outcome"), h("th", {}, "Received"))),
    h("tbody", {}, orders.map((o) => {
      const go = () => { location.hash = `#/orders/${encodeURIComponent(o.transaction_id)}`; };
      return h("tr", { class: "clickable", tabindex: 0, onclick: go, onkeydown: (e) => { if (e.key === "Enter") go(); } },
        h("td", { class: "mono" }, o.transaction_id),
        h("td", {}, o.user_id),
        h("td", { class: "num" }, ngn(o.amount)),
        h("td", { class: "num" }, fmt(o.score)),
        h("td", {}, decisionBadge(o.decision), " ", reviewBadge(o.review_status)),
        h("td", { class: "small" }, o.next_step ? STEP_LABELS[o.next_step] : "",
          o.money_check && !o.payment_confirmed_at && o.decision !== "block" ? h("span", { class: "badge warn" }, "Check money") : null),
        h("td", {}, outcomeBadge(o.outcome)),
        h("td", { class: "small muted" }, when(o.received_at)));
    }))));
}

async function reviewPage() {
  const out = await api("GET", "/v1/review-queue?limit=100", { workspace: ws() });
  return [
    pageHead("Review queue", "Orders that scored above your review line. Open one to approve or reject it."),
    orderTable(out.orders, "Nothing waiting. New orders that need a second look will show here."),
  ];
}

async function ordersPage(query) {
  const params = new URLSearchParams(query || "");
  const decision = h("select", { "aria-label": "Decision" },
    h("option", { value: "" }, "All decisions"),
    Object.entries(DECISIONS).map(([k, [, text]]) => h("option", { value: k, selected: params.get("decision") === k }, text)));
  const outcome = h("select", { "aria-label": "Outcome" },
    h("option", { value: "" }, "Any outcome"),
    h("option", { value: "none", selected: params.get("outcome") === "none" }, "Not marked"),
    h("option", { value: "legit", selected: params.get("outcome") === "legit" }, "Paid"),
    h("option", { value: "fraud", selected: params.get("outcome") === "fraud" }, "Fraud"));
  const apply = () => {
    const q = new URLSearchParams();
    if (decision.value) q.set("decision", decision.value);
    if (outcome.value) q.set("outcome", outcome.value);
    location.hash = `#/orders${q.toString() ? `?${q}` : ""}`;
  };
  decision.addEventListener("change", apply);
  outcome.addEventListener("change", apply);

  const list = h("div");
  const more = h("button", { class: "mt-12" }, "Load more");
  let before = null;
  const rows = [];
  async function load() {
    const q = new URLSearchParams(params);
    q.set("limit", "50");
    if (before) q.set("before_id", String(before));
    const out = await api("GET", `/v1/orders?${q}`, { workspace: ws() });
    rows.push(...out.orders);
    before = out.next_before_id;
    clear(list).appendChild(orderTable(rows, "No orders match."));
    more.hidden = !before;
  }
  more.addEventListener("click", busy(more, load));
  await load();
  return [
    pageHead("Orders", "Every order Moniguard has scored for this business."),
    h("div", { class: "row mb-12" }, h("div", { class: "grow" }, decision), h("div", { class: "grow" }, outcome)),
    list, more,
  ];
}

const STEP_LABELS = {
  approve: "Approve and ship",
  confirm: "Confirm on WhatsApp before dispatch",
  delivery_fee: "Ask for the delivery fee first",
  deposit: "Ask for a deposit first",
  prepay: "Payment before dispatch",
  block: "Don't ship",
};
const DELIVERY_LABELS = {
  delivered: "Delivered and paid",
  refused: "Refused at the door",
  no_answer: "No answer",
  rescheduled: "Rescheduled",
  returned: "Returned",
};

const FACT_LABELS = [
  ["user_id", "Customer"],
  ["phone_number", "Phone"],
  ["delivery_address", "Delivery address"],
  ["category", "Category"],
  ["quantity", "Quantity"],
  ["payment_method", "Payment method"],
  ["device_type", "Device"],
  ["ip_address", "Internet address"],
  ["location", "Location"],
];

async function orderPage(id) {
  const o = await api("GET", `/v1/orders/${encodeURIComponent(id)}`, { workspace: ws() });
  const thresholds = state.thresholds || (await api("GET", "/v1/stats?days=1", { workspace: ws() })).thresholds;
  const order = o.order || {};
  const facts = h("dl", { class: "facts" },
    h("dt", {}, "Amount"), h("dd", {}, ngn(o.amount)),
    h("dt", {}, "Placed"), h("dd", {}, order.timestamp ? new Date(order.timestamp).toLocaleString("en-GB") : ""),
    FACT_LABELS.filter(([k]) => order[k] !== null && order[k] !== undefined && order[k] !== "unknown" && order[k] !== "")
      .map(([k, text]) => [h("dt", {}, text), h("dd", {}, String(order[k]))]),
    h("dt", {}, "Earlier orders used"), h("dd", {}, o.history_used ? "Yes, this customer's earlier orders were checked" : "None found"));

  const reviewBox = h("div");
  if (o.review_status === "open") {
    const note = h("textarea", { maxlength: 500, placeholder: "Optional: what you checked, e.g. called the customer" });
    const approve = h("button", { class: "good" }, "Approve, ship it");
    const reject = h("button", { class: "danger" }, "Reject, don't ship");
    const send = (action, btn) => busy(btn, async () => {
      try {
        await api("POST", `/v1/orders/${encodeURIComponent(id)}/review`, { workspace: ws(), json: { action, note: note.value || null } });
        toast(action === "approve" ? "Approved" : "Rejected");
        render();
      } catch (err) {
        reviewBox.appendChild(notice("bad", errorText(err)));
      }
    });
    approve.addEventListener("click", send("approve", approve));
    reject.addEventListener("click", send("reject", reject));
    reviewBox.append(h("div", { class: "card" }, h("h2", {}, "Your call"), field("Note", note), h("div", { class: "row mt-12" }, approve, reject)));
  } else if (o.review_status === "approved" || o.review_status === "rejected") {
    reviewBox.append(h("div", { class: "card" }, h("h2", {}, "Review"), reviewBadge(o.review_status),
      o.review_note ? h("p", { class: "mt-8" }, o.review_note) : null,
      h("p", { class: "small muted mt-8" }, when(o.reviewed_at))));
  }

  const outcomeBox = h("div", { class: "card" }, h("h2", {}, "How did it end?"),
    h("p", { class: "muted mt-8" }, "Tell Moniguard once you know. Outcomes show how well your lines are set on the Overview and in the what-if check on Settings. They are kept for a future retrained model; nothing retrains by itself yet."));
  const paid = h("button", {}, "Customer paid");
  const fraud = h("button", { class: "danger" }, "It was fraud");
  const mark = (outcome, btn) => busy(btn, async () => {
    try {
      await api("POST", `/v1/orders/${encodeURIComponent(id)}/outcome`, { workspace: ws(), json: { outcome } });
      toast("Saved");
      render();
    } catch (err) {
      outcomeBox.appendChild(notice("bad", errorText(err)));
    }
  });
  paid.addEventListener("click", mark("legit", paid));
  fraud.addEventListener("click", mark("fraud", fraud));
  outcomeBox.append(h("div", { class: "row" }, outcomeBadge(o.outcome), paid, fraud));

  // The next step, in plain words, with the message ready to send from the shop's own WhatsApp.
  const stepBox = h("div", { class: "card" }, h("h2", {}, "Next step"));
  if (o.next_step) {
    stepBox.append(h("p", { class: "strong mt-8" }, STEP_LABELS[o.next_step] || o.next_step));
    if (o.next_step_why) stepBox.append(h("p", { class: "small muted" }, o.next_step_why));
    if (o.confirm_message) {
      stepBox.append(h("pre", { class: "message mt-8" }, o.confirm_message),
        h("div", { class: "row mt-8" },
          h("a", { class: "btn", href: `https://wa.me/?text=${encodeURIComponent(o.confirm_message)}`, target: "_blank", rel: "noopener noreferrer" }, "Open in WhatsApp"),
          h("button", { onclick: async () => { await navigator.clipboard.writeText(o.confirm_message); toast("Copied"); } }, "Copy message")));
    }
  } else {
    stepBox.append(h("p", { class: "small muted mt-8" }, o.imported ? "Imported from your past orders, not scored." : "Scored before next steps were added."));
  }
  if (o.money_check) {
    if (o.payment_confirmed_at) {
      stepBox.append(h("p", { class: "mt-12" }, h("span", { class: "badge ok" }, "Money checked"), " ", when(o.payment_confirmed_at)));
    } else {
      const btn = h("button", { class: "good" }, "The money is in our account");
      btn.addEventListener("click", busy(btn, async () => {
        try { await api("POST", `/v1/orders/${encodeURIComponent(id)}/money-arrived`, { workspace: ws() }); toast("Saved"); render(); }
        catch (err) { stepBox.appendChild(notice("bad", errorText(err))); }
      }));
      stepBox.append(h("div", { class: "mt-12" },
        notice("warn", "Bank transfer: check your bank app or statement before you ship. A screenshot, receipt or SMS alert is not proof; fake ones are common."),
        h("div", { class: "row mt-8" }, btn)));
    }
  }

  const deliveryBox = h("div", { class: "card" }, h("h2", {}, "Delivery"),
    h("p", { class: "muted mt-8" }, "Two delivered orders make a known good customer; three failed ones on a phone mean payment before dispatch next time."));
  const deliveryRow = h("div", { class: "row" },
    o.delivery_status ? h("span", { class: `badge ${o.delivery_status === "delivered" ? "ok" : "warn"}` }, DELIVERY_LABELS[o.delivery_status] || o.delivery_status) : null);
  for (const [status, text] of Object.entries(DELIVERY_LABELS)) {
    const b = h("button", {}, text);
    b.addEventListener("click", busy(b, async () => {
      try { await api("POST", `/v1/orders/${encodeURIComponent(id)}/delivery`, { workspace: ws(), json: { status } }); toast("Saved"); render(); }
      catch (err) { deliveryBox.appendChild(notice("bad", errorText(err))); }
    }));
    deliveryRow.append(b);
  }
  deliveryBox.append(deliveryRow);

  return [
    h("p", { class: "small" }, h("a", { href: "#/orders" }, "All orders")),
    pageHead(`Order ${o.transaction_id}`, `Scored ${when(o.received_at)}`, decisionBadge(o.decision)),
    h("div", { class: "mt-16" }, stepBox),
    h("div", { class: "grid-2" },
      h("div", { class: "card" },
        h("div", { class: "score" }, h("span", { class: "n" }, fmt(o.score)), h("span", { class: "muted" }, "out of 1000")),
        scoreScale(o.score, thresholds),
        h("h3", {}, "Why"), reasonList(o.reasons)),
      h("div", { class: "card" }, h("h2", { class: "mb-12" }, "Order"), facts)),
    h("div", { class: "mt-16" }, reviewBox),
    h("div", { class: "mt-16" }, deliveryBox),
    h("div", { class: "mt-16" }, outcomeBox),
  ];
}

async function checkPage() {
  const ref = h("input", { required: true, maxlength: 64, value: `WA-${new Date().toISOString().slice(0, 10).replaceAll("-", "")}-${Math.floor(Math.random() * 9000 + 1000)}` });
  const customer = h("input", { required: true, maxlength: 64, placeholder: "Your customer number, or their phone" });
  const phone = h("input", { type: "tel", maxlength: 30, autocomplete: "off" });
  const address = h("textarea", { maxlength: 400, autocomplete: "off" });
  const amount = h("input", { type: "number", min: 0, step: "any", required: true, inputmode: "decimal" });
  const quantity = h("input", { type: "number", min: 1, value: 1, required: true });
  const category = h("select", {}, h("option", { value: "" }, "Choose"), CATEGORIES.map((c) => h("option", { value: c }, c)));
  const payment = h("select", {}, h("option", { value: "" }, "Choose"), PAYMENT_METHODS.map((p) => h("option", { value: p }, p)));
  const joined = h("input", { type: "date" });
  const result = h("div", { class: "mt-16" });
  const submit = h("button", { class: "primary mt-16", type: "submit" }, "Score this order");
  const form = h("form", { class: "card" },
    h("div", { class: "form-grid" },
      field("Order reference", ref, "Must be new. Sending the same reference again shows the first result."),
      field("Customer", customer),
      field("Phone", phone, "Kept only as a scrambled code, used to spot the same phone on other orders."),
      field("Amount (₦)", amount),
      field("Quantity", quantity),
      field("Category", category),
      field("Payment method", payment),
      field("Customer since", joined, "Leave empty if you don't know.")),
    field("Delivery address", address, "Kept only as a scrambled code, like the phone."),
    submit);
  form.addEventListener("submit", busy(submit, async () => {
    clear(result);
    const body = {
      transaction_id: ref.value.trim(),
      timestamp: new Date().toISOString(),
      user_id: customer.value.trim(),
      amount: Number(amount.value),
      quantity: Number(quantity.value || 1),
    };
    if (phone.value.trim()) body.phone_number = phone.value.trim();
    if (address.value.trim()) body.delivery_address = address.value.trim();
    if (category.value) body.category = category.value;
    if (payment.value) body.payment_method = payment.value;
    if (joined.value) body.registration_date = new Date(`${joined.value}T00:00:00Z`).toISOString();
    try {
      const out = await api("POST", "/v1/orders/score", { workspace: ws(), json: body });
      await refreshCounts();
      result.append(h("div", { class: "card" },
        h("div", { class: "row" }, h("div", { class: "score" }, h("span", { class: "n" }, fmt(out.score)), h("span", { class: "muted" }, "out of 1000")), decisionBadge(out.decision)),
        scoreScale(out.score, state.thresholds),
        out.duplicate ? notice("warn", "You've sent this reference before, so this is the first result.") : null,
        h("h3", {}, "Why"), reasonList(out.reasons),
        h("p", { class: "mt-12" }, h("a", { href: `#/orders/${encodeURIComponent(out.transaction_id)}` }, "Open the order"))));
    } catch (err) {
      result.append(notice("bad", errorText(err)));
    }
  }));
  return [
    pageHead("Check an order", "For orders that come in by chat or phone. Fill in what you have; more detail gives a better score."),
    suspendedNotice(), form, result,
  ];
}

async function keysPage() {
  const out = await api("GET", `/v1/workspaces/${ws()}/api-keys`);
  const reveal = h("div");
  const parts = [pageHead("API keys", "For your store or app to send orders. Each key works only for this business.")];
  if (isOwner()) {
    const name = h("input", { maxlength: 80, placeholder: "For example: Website checkout", required: true });
    const create = h("button", { class: "primary", type: "submit" }, "Create key");
    const form = h("form", { class: "row" }, h("div", { class: "grow" }, name), create);
    form.addEventListener("submit", busy(create, async () => {
      try {
        const k = await api("POST", `/v1/workspaces/${ws()}/api-keys`, { json: { name: name.value } });
        clear(reveal).append(h("div", { class: "notice ok" },
          h("p", {}, "Copy this key now. It won't be shown again."),
          h("p", { class: "mono key-reveal" }, k.key),
          h("button", { onclick: async () => { await navigator.clipboard.writeText(k.key); toast("Copied"); } }, "Copy")));
        name.value = "";
        const fresh = await api("GET", `/v1/workspaces/${ws()}/api-keys`);
        clear(table).append(keyTable(fresh.api_keys));
      } catch (err) {
        reveal.append(notice("bad", errorText(err)));
      }
    }));
    parts.push(h("div", { class: "card" }, form, reveal));
  } else {
    parts.push(notice("warn", "Only an owner can create or revoke keys."));
  }
  function keyTable(keys) {
    if (!keys.length) return h("div", { class: "empty" }, "No keys yet.");
    return h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", {}, "Starts with"), h("th", {}, "Created"), h("th", {}, "Status"), h("th", {}, ""))),
      h("tbody", {}, keys.map((k) => h("tr", {},
        h("td", {}, k.name), h("td", { class: "mono" }, `${k.prefix}…`), h("td", { class: "small muted" }, when(k.created_at)),
        h("td", {}, k.revoked_at ? h("span", { class: "badge" }, "Revoked") : h("span", { class: "badge ok" }, "Active")),
        h("td", {}, !k.revoked_at && isOwner() ? h("button", { class: "danger", onclick: async () => {
          if (!window.confirm(`Revoke "${k.name}"? Anything using it stops working at once.`)) return;
          try {
            await api("DELETE", `/v1/workspaces/${ws()}/api-keys/${k.id}`);
            toast("Revoked");
            render();
          } catch (err) { toast(errorText(err)); }
        } }, "Revoke") : null))))));
  }
  const table = h("div", { class: "mt-16" }, keyTable(out.api_keys));
  parts.push(table);
  const sample = `curl -X POST ${location.origin}/v1/orders/score \\
  -H "X-API-Key: YOUR_KEY" -H "Content-Type: application/json" \\
  -d '{"transaction_id": "ORD-1001", "timestamp": "${new Date().toISOString().slice(0, 19)}Z",
       "user_id": "CUST-77", "amount": 45000, "phone_number": "08031234567",
       "delivery_address": "12 Allen Avenue, Ikeja", "category": "Electronics"}'`;
  parts.push(h("div", { class: "card mt-16" },
    h("h2", {}, "Sending orders"),
    h("p", { class: "muted mt-8" }, "Send each order as it's placed. The answer comes back with a score, a decision and the reasons. The full list of fields is in the API reference at /docs."),
    h("pre", {}, sample)));
  return parts;
}

async function teamPage() {
  const out = await api("GET", `/v1/workspaces/${ws()}/members`);
  const parts = [pageHead("Team", "Owners manage keys, team and lines. Analysts review orders and mark outcomes.")];
  if (isOwner()) {
    const email = h("input", { type: "email", required: true, placeholder: "Their email" });
    const role = h("select", { "aria-label": "Role" }, h("option", { value: "analyst" }, "Analyst"), h("option", { value: "owner" }, "Owner"));
    const add = h("button", { class: "primary", type: "submit" }, "Add");
    const msg = h("div");
    const form = h("form", { class: "card" }, h("div", { class: "row" }, h("div", { class: "grow" }, email), role, add),
      h("p", { class: "hint" }, "If they don't have a Moniguard account yet, they get an email invitation."), msg);
    form.addEventListener("submit", busy(add, async () => {
      clear(msg);
      try {
        const out = await api("POST", `/v1/workspaces/${ws()}/members`, { json: { email: email.value, role: role.value } });
        toast(out.status === "invited" ? `Invitation sent to ${out.email}` : "Added");
        render();
      } catch (err) { msg.append(notice("bad", errorText(err))); }
    }));
    parts.push(form);
    const invites = (await api("GET", `/v1/workspaces/${ws()}/invites`)).invites;
    if (invites.length) {
      parts.push(h("div", { class: "card mt-16" }, h("h2", { class: "mb-12" }, "Invitations waiting"),
        h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "Email"), h("th", {}, "Role"), h("th", {}, "Sent"), h("th", {}, ""))),
          h("tbody", {}, invites.map((i) => h("tr", {},
            h("td", {}, i.email), h("td", {}, i.role === "owner" ? "Owner" : "Analyst"), h("td", { class: "small muted" }, when(i.created_at)),
            h("td", {}, h("button", { class: "danger", onclick: async () => {
              try { await api("DELETE", `/v1/workspaces/${ws()}/invites/${i.id}`); toast("Cancelled"); render(); } catch (err) { toast(errorText(err)); }
            } }, "Cancel")))))))));
    }
  }
  parts.push(h("div", { class: "table-wrap mt-16" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Email"), h("th", {}, "Role"), h("th", {}, "Added"), h("th", {}, ""))),
    h("tbody", {}, out.members.map((m) => h("tr", {},
      h("td", {}, m.email), h("td", {}, m.role === "owner" ? "Owner" : "Analyst"), h("td", { class: "small muted" }, when(m.created_at)),
      h("td", {}, isOwner() && m.id !== state.me.id ? h("button", { class: "danger", onclick: async () => {
        if (!window.confirm(`Remove ${m.email} from this business?`)) return;
        try { await api("DELETE", `/v1/workspaces/${ws()}/members/${m.id}`); toast("Removed"); render(); } catch (err) { toast(errorText(err)); }
      } }, "Remove") : null)))))));
  return parts;
}

async function settingsPage() {
  const out = await api("GET", `/v1/workspaces/${ws()}/settings`);
  const t = out.thresholds;
  const review = h("input", { type: "number", min: 0, max: 1000, value: t.review, required: true });
  const block = h("input", { type: "number", min: 1, max: 1001, value: t.block, required: true });
  const steps = out.steps || { delivery_fee: 450, deposit: 580 };
  const fee = h("input", { type: "number", min: 0, max: 1001, value: steps.delivery_fee, required: true });
  const deposit = h("input", { type: "number", min: 0, max: 1001, value: steps.deposit, required: true });
  const msg = h("div");
  // Before saving: how the last 30 days would have looked with these lines.
  const whatIf = h("div", { class: "mt-12" });
  const tryIt = h("button", { type: "button" }, "Check against the last 30 days");
  tryIt.addEventListener("click", busy(tryIt, async () => {
    clear(whatIf);
    try {
      const w = await api("GET", `/v1/workspaces/${ws()}/what-if?review=${Number(review.value)}&block=${Number(block.value)}&days=30`);
      if (!w.orders) { whatIf.append(notice("warn", w.note)); return; }
      const row = (label, a, b) => h("tr", {}, h("td", {}, label), h("td", { class: "num" }, fmt(a)), h("td", { class: "num" }, fmt(b)));
      whatIf.append(h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, `${fmt(w.orders)} orders`), h("th", { class: "num" }, "Now"), h("th", { class: "num" }, "With these lines"))),
        h("tbody", {},
          row("Ship it", w.current.approve, w.proposed.approve),
          row("To review (your team's work)", w.current.review, w.proposed.review),
          row("Don't ship", w.current.block, w.proposed.block),
          row("Known frauds caught", w.current.fraud_flagged, w.proposed.fraud_flagged),
          row("Known frauds let through", w.current.fraud_passed, w.proposed.fraud_passed),
          row("Good customers stopped or checked", w.current.legit_flagged, w.proposed.legit_flagged)))),
        h("p", { class: "small muted" }, `${fmt(w.orders_with_outcome)} of these orders have an outcome. ${w.note}`));
    } catch (err) { whatIf.append(notice("bad", errorText(err))); }
  }));
  const save = h("button", { class: "primary mt-16", type: "submit", disabled: !isOwner() }, "Save lines");
  const form = h("form", { class: "card" },
    h("h2", {}, "Decision lines"),
    h("p", { class: "muted mt-8" }, "Scores run from 0 to 1000. A lower review line sends more orders to your team; a lower block line stops more orders outright."),
    h("div", { class: "form-grid" },
      field("Review from", review, "Orders at or above this wait for a person."),
      field("Don't ship from", block, "Orders at or above this are marked don't ship. 1001 turns blocking off.")),
    h("h3", { class: "mt-16" }, "Pay-on-delivery steps"),
    h("p", { class: "muted mt-8" }, "Between the two lines, a pay-on-delivery order is first confirmed on WhatsApp, then asked for the delivery fee, then a deposit. A known good customer (two delivered orders, none failed) is shipped; a phone with three failed deliveries pays before dispatch. Bank transfers always wait for someone to check the money arrived."),
    h("div", { class: "form-grid" },
      field("Delivery fee first from", fee, "Must be between the two lines."),
      field("Deposit first from", deposit, "Must be between the delivery fee step and the don't ship line.")),
    whatIf, h("div", { class: "row" }, tryIt),
    isOwner() ? null : h("p", { class: "hint" }, "Only an owner can change these."),
    msg, save);
  form.addEventListener("submit", busy(save, async () => {
    clear(msg);
    try {
      await api("PUT", `/v1/workspaces/${ws()}/settings`, { json: { review: Number(review.value), block: Number(block.value),
        steps: { delivery_fee: Number(fee.value), deposit: Number(deposit.value) } } });
      msg.append(notice("ok", "Saved. New orders use these lines."));
      await refreshCounts();
    } catch (err) { msg.append(notice("bad", errorText(err))); }
  }));

  const name = h("input", { maxlength: 80, required: true, placeholder: "Business name" });
  const create = h("button", { type: "submit" }, "Add business");
  const newWs = h("form", { class: "card" }, h("h2", {}, "Another business"),
    h("p", { class: "muted mt-8" }, "Each business has its own orders, keys and team. Nothing is shared between them."),
    h("div", { class: "row" }, h("div", { class: "grow" }, name), create));
  newWs.addEventListener("submit", busy(create, async () => {
    try {
      const w = await api("POST", "/v1/workspaces", { json: { name: name.value } });
      session.workspace = w.id;
      state.me = null;
      location.hash = "#/overview";
      render();
    } catch (err) { toast(errorText(err)); }
  }));
  const extra = [];
  if (isOwner()) {
    // Past orders, so known good customers and failed deliveries count from the first day.
    const file = h("input", { type: "file", accept: ".csv,text/csv" });
    const upload = h("button", { type: "button" }, "Import past orders");
    const upMsg = h("div");
    upload.addEventListener("click", busy(upload, async () => {
      clear(upMsg);
      if (!file.files.length) { upMsg.append(notice("warn", "Choose a CSV file first.")); return; }
      try {
        const res = await api("POST", "/v1/orders/import", { workspace: ws(), body: file.files[0], headers: { "Content-Type": "text/csv" } });
        upMsg.append(notice(res.problems.length ? "warn" : "ok",
          `${fmt(res.added)} orders added, ${fmt(res.skipped_existing)} already here${res.rows_with_problems ? `, ${fmt(res.rows_with_problems)} not read` : ""}.`));
        for (const p of res.problems) upMsg.append(h("p", { class: "small muted" }, p));
      } catch (err) { upMsg.append(notice("bad", errorText(err))); }
    }));
    extra.push(h("div", { class: "card" }, h("h2", {}, "Bring your past orders"),
      h("p", { class: "muted mt-8" }, "A CSV with order id, date, customer and amount, and if you have them phone, address, payment method, outcome (fraud or legit) and delivery status (delivered, refused, no answer, rescheduled, returned). Past orders are not scored and don't count towards your plan; they let Moniguard know your good customers and failed deliveries from the first day."),
      h("div", { class: "row mt-8" }, file, upload), upMsg));

    const nameIn = h("input", { type: "text", autocomplete: "off", placeholder: currentWorkspace().name });
    const close = h("button", { class: "danger" }, "Close this business");
    const closeMsg = h("div");
    close.addEventListener("click", busy(close, async () => {
      clear(closeMsg);
      try {
        await api("POST", `/v1/workspaces/${ws()}/close`, { json: { confirm_name: nameIn.value } });
        toast("Closed"); session.workspace = null; state.me = null; location.hash = "#/overview"; render();
      } catch (err) { closeMsg.append(notice("bad", errorText(err))); }
    }));
    extra.push(h("div", { class: "card" }, h("h2", {}, "This business's data"),
      h("p", { class: "muted mt-8" }, "Download everything: every order with its score, decision, next step, review, delivery and outcome, plus your settings, team and activity log."),
      h("button", { onclick: () => download(`/v1/workspaces/${ws()}/export`, `moniguard-${ws()}.zip`).catch((err) => toast(errorText(err))) }, "Download everything"),
      h("h3", { class: "mt-16" }, "Close this business"),
      h("p", { class: "muted mt-8" }, "Closing deletes the business, its orders, its keys and its team's access. It can't be undone."),
      field(`Type ${currentWorkspace().name} to confirm`, nameIn), closeMsg, h("div", { class: "row mt-12" }, close)));
  }
  return [pageHead("Settings"), form, ...extra, newWs];
}

const ACTIONS = {
  "order.review_approve": "Approved an order",
  "order.review_reject": "Rejected an order",
  "settings.thresholds": "Changed the decision lines",
  "api_key.create": "Created an API key",
  "api_key.revoke": "Revoked an API key",
  "member.invite": "Invited a team member",
  "member.invite_cancel": "Cancelled an invitation",
  "member.join": "Joined the business",
  "user.signup": "Signed up",
  "billing.checkout": "Started a payment",
  "billing.paid": "Paid for a plan",
  "billing.admin_set_plan": "Plan set by Moniguard",
  "user.password_change": "Changed their password",
  "member.add": "Added a team member",
  "member.remove": "Removed a team member",
  "workspace.create": "Created the business",
  "workspace.suspend": "Suspended the business",
  "workspace.unsuspend": "Restored the business",
};

async function activityPage() {
  if (!isOwner()) return [pageHead("Activity"), notice("warn", "Only an owner can see the activity log.")];
  const [audit, members] = await Promise.all([
    api("GET", `/v1/workspaces/${ws()}/audit`),
    api("GET", `/v1/workspaces/${ws()}/members`),
  ]);
  const who = Object.fromEntries(members.members.map((m) => [m.id, m.email]));
  const rows = audit.entries;
  return [
    pageHead("Activity", "Who did what in this business, and from where.",
      h("button", { onclick: () => download(`/v1/workspaces/${ws()}/audit.csv`, `activity-${ws()}.csv`).catch((err) => toast(errorText(err))) }, "Download as CSV")),
    rows.length ? h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "When"), h("th", {}, "Who"), h("th", {}, "What"), h("th", {}, "Detail"), h("th", {}, "From"))),
      h("tbody", {}, rows.map((r) => h("tr", {},
        h("td", { class: "small muted" }, when(r.at)), h("td", {}, who[r.actor_user_id] || "Former member"),
        h("td", {}, ACTIONS[r.action] || r.action), h("td", { class: "small" }, r.detail || ""),
        h("td", { class: "small muted", title: r.user_agent || "" }, r.ip || "")))))) : h("div", { class: "empty" }, "Nothing yet."),
  ];
}

async function adminPage() {
  if (!state.me.is_admin) return [notice("bad", "This page is for Moniguard admins.")];
  const [wsOut, users, emails] = await Promise.all([
    api("GET", "/v1/admin/workspaces"), api("GET", "/v1/admin/users"), api("GET", "/v1/admin/emails"),
  ]);
  const planCell = (w) => {
    const plan = h("select", { "aria-label": `Plan for ${w.name}` },
      ["free", "growth", "scale"].map((p) => h("option", { value: p, selected: w.plan === p }, p[0].toUpperCase() + p.slice(1))));
    const days = h("input", { type: "number", min: 0, max: 3660, value: 30, "aria-label": "Days", class: "days" });
    const save = h("button", {}, "Give");
    save.addEventListener("click", busy(save, async () => {
      try { await api("POST", `/v1/admin/workspaces/${w.id}/plan`, { json: { plan: plan.value, days: Number(days.value) } }); toast("Plan set"); render(); } catch (err) { toast(errorText(err)); }
    }));
    return h("div", { class: "row" }, plan, days, save);
  };
  return [
    pageHead("Admin", "Every business and user on this server."),
    h("h2", { class: "mb-12" }, "Businesses"),
    h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", { class: "num" }, "Members"), h("th", { class: "num" }, "Keys"),
        h("th", { class: "num" }, "Orders this month"), h("th", {}, "Plan"), h("th", {}, "Status"), h("th", {}, ""))),
      h("tbody", {}, wsOut.workspaces.map((w) => h("tr", {},
        h("td", {}, w.name), h("td", { class: "num" }, fmt(w.members)), h("td", { class: "num" }, fmt(w.active_keys)),
        h("td", { class: "num" }, fmt(w.orders_this_month)),
        h("td", {}, planCell(w), w.plan !== "free" && w.plan_ends ? h("div", { class: "hint" }, `Until ${when(w.plan_ends)}`) : null),
        h("td", {}, w.suspended ? h("span", { class: "badge bad" }, "Suspended") : h("span", { class: "badge ok" }, "Active")),
        h("td", {}, h("button", { class: w.suspended ? "" : "danger", onclick: async () => {
          if (!window.confirm(w.suspended ? `Restore ${w.name}?` : `Suspend ${w.name}? Its keys stop working at once.`)) return;
          try { await api("POST", `/v1/admin/workspaces/${w.id}/suspend`, { json: { suspended: !w.suspended } }); render(); } catch (err) { toast(errorText(err)); }
        } }, w.suspended ? "Restore" : "Suspend"))))))),
    h("h2", { class: "mt-20 mb-12" }, "Users"),
    h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Email"), h("th", { class: "num" }, "Businesses"), h("th", {}, "Joined"), h("th", {}, ""))),
      h("tbody", {}, users.users.map((u) => h("tr", {},
        h("td", {}, u.email), h("td", { class: "num" }, fmt(u.workspaces)), h("td", { class: "small muted" }, when(u.created_at)),
        h("td", {}, u.is_admin ? h("span", { class: "badge" }, "Admin") : null)))))),
    h("h2", { class: "mt-20 mb-12" }, "Emails"),
    emails.smtp_configured ? null : notice("warn", "No mail server is set, so emails wait on the server. See docs/GOING_LIVE.md."),
    emails.emails.length ? h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "To"), h("th", {}, "Subject"), h("th", {}, "Queued"), h("th", {}, "Status"))),
      h("tbody", {}, emails.emails.map((e) => h("tr", {},
        h("td", {}, e.to_email), h("td", {}, e.subject), h("td", { class: "small muted" }, when(e.created_at)),
        h("td", {}, e.sent_at ? h("span", { class: "badge ok" }, "Sent") : e.last_error ? h("span", { class: "badge bad", title: e.last_error }, `Failed ${e.attempts}x`) : h("span", { class: "badge" }, "Waiting"))))))) : h("div", { class: "empty" }, "No emails yet."),
  ];
}

// ---- your account, plan and billing ---------------------------------------------------------

async function accountPage() {
  const current = h("input", { type: "password", autocomplete: "current-password", required: true });
  const next = h("input", { type: "password", autocomplete: "new-password", minlength: 10, required: true });
  const pwForm = simpleForm([field("Current password", current), field("New password", next, "At least 10 characters.")],
    "Change password", async (msg) => {
      const res = await api("POST", "/v1/me/password", { json: { current_password: current.value, new_password: next.value } });
      current.value = ""; next.value = "";
      msg.append(notice("ok", res.detail));
    });
  const resend = h("button", {}, "Send confirmation link");
  resend.addEventListener("click", busy(resend, async () => {
    try { toast((await api("POST", "/v1/auth/verify-email")).detail); } catch (err) { toast(errorText(err)); }
  }));
  // Where you're signed in, so a lost phone or a shared computer can be signed out from here.
  const { sessions } = await api("GET", "/v1/me/sessions");
  const endOne = (s) => {
    const b = h("button", { class: "link" }, "Sign out");
    b.addEventListener("click", busy(b, async () => { await api("DELETE", `/v1/me/sessions/${s.id}`); render(); }));
    return b;
  };
  const others = h("button", {}, "Sign out everywhere else");
  others.addEventListener("click", busy(others, async () => {
    const res = await api("POST", "/v1/me/sessions/end-others"); toast(`Signed out of ${res.ended} other place${res.ended === 1 ? "" : "s"}`); render();
  }));
  const signins = h("div", { class: "card" }, h("h2", {}, "Where you're signed in"),
    h("p", { class: "small muted" }, "A sign-in ends after 30 minutes without use, or 7 days at most."),
    h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Browser"), h("th", {}, "Address"), h("th", {}, "Last used"), h("th", {}, ""))),
      h("tbody", {}, sessions.map((s) => h("tr", {},
        h("td", { class: "small" }, s.user_agent || "Unknown"), h("td", { class: "mono small" }, s.ip || ""),
        h("td", { class: "small muted" }, when(s.last_seen_at || s.created_at)),
        h("td", {}, s.current ? h("span", { class: "badge ok" }, "This one") : endOne(s))))))),
    sessions.length > 1 ? h("div", { class: "row mt-12" }, others) : null);

  const pw = h("input", { type: "password", autocomplete: "current-password" });
  const confirmIn = h("input", { type: "text", autocomplete: "off", placeholder: "DELETE" });
  const del = h("button", { class: "danger" }, "Delete my account");
  const delMsg = h("div");
  del.addEventListener("click", busy(del, async () => {
    clear(delMsg);
    try {
      await api("POST", "/v1/me/delete", { json: { password: pw.value, confirm: confirmIn.value } });
      session.clear(); state.me = null; location.hash = "#/signin"; toast("Your account is deleted."); render();
    } catch (err) { delMsg.append(notice("bad", errorText(err))); }
  }));
  const deleteCard = h("div", { class: "card" }, h("h2", {}, "Delete your account"),
    h("p", { class: "small muted" }, "This deletes your account and every business where you are the only person, with its orders. Businesses you share stay with the others; if you are their only owner, make someone else an owner first. It can't be undone, so download anything you want to keep first."),
    field("Your password", pw), field("Type DELETE to confirm", confirmIn), delMsg, h("div", { class: "row mt-12" }, del));

  return [
    pageHead("Your account"),
    h("div", { class: "card" }, h("h2", {}, "Email"), h("p", {}, state.me.email),
      state.me.email_verified ? h("span", { class: "badge ok" }, "Confirmed")
        : h("div", {}, h("p", { class: "muted small" }, "Not confirmed yet. You need a confirmed email to pay for a plan, and to trust password reset links."), resend)),
    reminderCard(),
    h("div", { class: "card" }, h("h2", {}, "Password"), pwForm),
    signins,
    deleteCard,
  ];
}

function reminderCard() {
  const box = h("input", { type: "checkbox", id: "reminders", class: "check", checked: state.me.review_reminders !== false });
  box.addEventListener("change", async () => {
    try {
      await api("PUT", "/v1/me/preferences", { json: { review_reminders: box.checked } });
      state.me.review_reminders = box.checked;
      toast(box.checked ? "You'll get a daily email when orders are waiting." : "Review reminders are off.");
    } catch (err) { box.checked = !box.checked; toast(errorText(err)); }
  });
  return h("div", { class: "card" }, h("h2", {}, "Emails"),
    h("div", { class: "row" }, box, h("label", { for: "reminders", class: "inline" }, "Email me once a day when orders are waiting for review")));
}

const naira = (n) => (n ? ngn(n) : "Free");

function meter(label, used, limit) {
  const share = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  return h("div", { class: "mt-12" },
    h("div", { class: "row" }, h("div", { class: "grow small" }, label), h("div", { class: "small muted" }, `${fmt(used)} of ${fmt(limit)}`)),
    h("div", { class: "meter", role: "progressbar", "aria-label": label, "aria-valuenow": used, "aria-valuemax": limit },
      h("div", { class: `meter-fill w-${step5(share)}${share >= 100 ? " full" : ""}` })));
}

async function checkout(plan, months = 1) {
  const res = await api("POST", `/v1/workspaces/${ws()}/billing/checkout`, { json: { plan, months } });
  const url = new URL(res.authorization_url);
  // The server only returns Paystack addresses; check again before leaving the app.
  if (url.protocol !== "https:" || !url.hostname.endsWith(".paystack.com")) throw new ApiError(502, "Unexpected payment page.");
  location.assign(url.href);
}

async function billingPage(query) {
  const owner = isOwner();
  const params = new URLSearchParams(query || "");
  const ref = owner ? (params.get("reference") || params.get("trxref")) : null;
  const parts = [];
  let b = null;
  if (ref) {
    // Back from Paystack: ask it directly, in case its webhook hasn't arrived yet.
    history.replaceState(null, "", `${location.pathname}#/billing`);
    try {
      b = await api("POST", `/v1/workspaces/${ws()}/billing/verify`, { json: { reference: ref } });
      parts.push(notice("ok", `Thanks. ${currentWorkspace().name} is on the ${b.plan.name} plan.`));
    } catch (err) {
      parts.push(notice("warn", `${errorText(err)} If you paid, the plan updates as soon as Paystack confirms it.`));
    }
  }
  b = b || await api("GET", `/v1/workspaces/${ws()}/billing`);
  const plan = b.plan;
  const ends = b.current_period_end && plan.code !== "free" ? `Paid until ${when(b.current_period_end)}.` : "";
  parts.unshift(pageHead("Plan and billing", `${currentWorkspace().name} is on the ${plan.name} plan.`));
  if (b.lapsed) parts.push(notice("warn", "The paid plan ended, so this business is back on Free. Pay again to restore it."));
  parts.push(h("div", { class: "card" }, h("h2", {}, `This month (${b.usage.month})`),
    meter("Orders scored", b.usage.orders, plan.orders_per_month),
    meter("People, invitations included", b.usage.members, plan.members),
    h("p", { class: "small muted mt-12" }, ends, b.enforced ? "" : " Limits are shown but not enforced on this server.")));
  // How long to pay for: 1, 3 or 12 months (a year costs ten).
  let months = 1;
  const terms = b.terms || [];
  if (owner && b.payments_enabled && terms.length > 1) {
    parts.push(h("div", { class: "row mt-16" }, h("label", { for: "term" }, "Pay for"),
      h("select", { id: "term", onchange: (e) => { months = Number(e.target.value); } },
        terms.map((t) => h("option", { value: String(t.months) },
          t.months === 1 ? "1 month" : t.pay_for_months < t.months ? `${t.months} months (${t.months - t.pay_for_months} free)` : `${t.months} months`))),
      h("span", { class: "small muted" }, "Plans don't renew by themselves. Owners get an email 7, 3 and 1 days before the end.")));
  }
  const pay = (code, text, cls) => {
    const btn = h("button", { class: cls }, text);
    btn.addEventListener("click", busy(btn, async () => { try { await checkout(code, months); } catch (err) { toast(errorText(err)); } }));
    return btn;
  };
  parts.push(h("div", { class: "grid-3 mt-16" }, b.plans.map((p) => h("div", { class: `card plan${p.code === plan.code ? " current" : ""}` },
    h("h2", {}, p.name),
    h("div", { class: "price" }, naira(p.price_ngn), p.price_ngn ? h("span", { class: "small muted" }, " a month") : null),
    h("ul", {}, h("li", {}, `${fmt(p.orders_per_month)} orders a month`), h("li", {}, `${p.members} people`)),
    p.code === plan.code && p.code !== "free" && owner && b.payments_enabled ? pay(p.code, "Pay to extend", "")
      : p.code === plan.code ? h("span", { class: "badge" }, "Current plan")
      : p.price_ngn && owner && b.payments_enabled ? pay(p.code, `Choose ${p.name}`, "primary")
      : null))));
  if (owner && !b.payments_enabled) parts.push(notice("warn", "Online payments aren't set up on this server yet."));
  if (owner && !state.me.email_verified && b.payments_enabled) parts.push(notice("warn", "Confirm your email on Your account before paying, so receipts reach you."));
  if (!owner) parts.push(h("p", { class: "small muted" }, "Only an owner can change the plan."));
  if (owner && b.payments && b.payments.length) {
    parts.push(h("div", { class: "card mt-16" }, h("h2", { class: "mb-12" }, "Payments"), h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Started"), h("th", {}, "Plan"), h("th", { class: "num" }, "Amount"), h("th", {}, "Status"), h("th", {}, "Reference"))),
      h("tbody", {}, b.payments.map((p) => h("tr", {},
        h("td", { class: "small muted" }, when(p.created_at)), h("td", {}, p.plan), h("td", { class: "num" }, naira(p.amount_kobo / 100)),
        h("td", {}, h("span", { class: `badge ${p.status === "paid" ? "ok" : p.status === "failed" ? "bad" : ""}` }, p.status)),
        h("td", { class: "mono small" }, p.reference))))))));
  }
  return parts;
}

// ---- router ---------------------------------------------------------------------------------

async function render() {
  takeEmailLink();
  const hash = location.hash || "#/overview";
  const [path, query] = hash.slice(1).split("?");
  const parts = path.split("/").filter(Boolean);
  const publicPage = PUBLIC_PAGES[parts[0]];
  if (publicPage && (!session.token || ["reset", "verify", "invite"].includes(parts[0]))) {
    publicPage();
    return;
  }
  if (!session.token) {
    signinPage();
    return;
  }
  try {
    if (!state.me) await loadMe();
    if (parts[0] === "signin" || parts[0] === "signup" || parts[0] === "forgot" || !parts.length) {
      location.hash = "#/overview";
      return;
    }
    if (parts[0] === "account") {
      shell("account", await accountPage());
      return;
    }
    if (!ws() && parts[0] !== "admin") {
      shell("", [pageHead("No business yet"), notice("warn", "You aren't part of a business. Ask an owner to add you, or add one in Settings.")]);
      return;
    }
    await refreshCounts();
    const page = parts[0];
    let content;
    if (page === "overview") content = await overviewPage();
    else if (page === "review") content = await reviewPage();
    else if (page === "orders" && parts[1]) content = await orderPage(decodeURIComponent(parts[1]));
    else if (page === "orders") content = await ordersPage(query);
    else if (page === "check") content = await checkPage();
    else if (page === "keys") content = await keysPage();
    else if (page === "team") content = await teamPage();
    else if (page === "settings") content = await settingsPage();
    else if (page === "activity") content = await activityPage();
    else if (page === "billing") content = await billingPage(query);
    else if (page === "admin") content = await adminPage();
    else content = [pageHead("Not found"), h("p", {}, h("a", { href: "#/overview" }, "Go to the overview"))];
    shell(page === "orders" && parts[1] ? "orders" : page, content);
    const heading = document.querySelector("#main h1");
    if (heading) { heading.setAttribute("tabindex", "-1"); heading.focus({ preventScroll: true }); }
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return;
    shell("", [pageHead("Something went wrong"), notice("bad", errorText(err))]);
  }
}

window.addEventListener("hashchange", render);
render();
