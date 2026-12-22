// Small DOM helpers. Every piece of data goes in as text, never as HTML.

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on") && typeof value === "function") {
      el.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === "class") {
      el.className = value;
    } else if (key === "value") {
      el.value = value;
    } else if (value === true) {
      el.setAttribute(key, "");
    } else {
      el.setAttribute(key, String(value));
    }
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

export function svg(tag, attrs, ...children) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value !== null && value !== undefined) el.setAttribute(key, String(value));
  }
  append(el, children);
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

let toastTimer = null;
export function toast(message) {
  document.querySelectorAll(".toast").forEach((t) => t.remove());
  const el = h("div", { class: "toast", role: "status" }, message);
  document.body.appendChild(el);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), 4000);
}

export function notice(kind, message) {
  return h("div", { class: `notice ${kind}`, role: kind === "bad" ? "alert" : "status" }, message);
}

const nf = new Intl.NumberFormat("en-NG", { maximumFractionDigits: 2 });
export function fmt(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return nf.format(value);
  return String(value);
}

export function when(epochSeconds) {
  if (!epochSeconds) return "";
  return new Date(epochSeconds * 1000).toLocaleString("en-GB", {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function logo() {
  return h("div", { class: "brand" },
    h("span", { class: "brand-mark", "aria-hidden": "true" },
      svg("svg", { viewBox: "0 0 32 32" },
        svg("path", { d: "M16 6l8 3v6.5c0 5-3.4 8.9-8 10.5-4.6-1.6-8-5.5-8-10.5V9z", fill: "none", stroke: "currentColor", "stroke-width": 2.4, "stroke-linejoin": "round" }),
        svg("path", { d: "M12.4 15.8l2.6 2.6 4.8-5", fill: "none", stroke: "currentColor", "stroke-width": 2.4, "stroke-linecap": "round", "stroke-linejoin": "round" }),
      )),
    "Moniguard");
}

const naira = new Intl.NumberFormat("en-NG", { style: "currency", currency: "NGN", maximumFractionDigits: 0 });
export function ngn(value) {
  if (value === null || value === undefined) return "";
  return naira.format(value);
}

export function pct(value) {
  if (value === null || value === undefined) return "Not enough outcomes yet";
  return `${Math.round(value * 100)}%`;
}
