"use strict";
const $ = (id) => document.getElementById(id);
let S = null, editing = null;

const num = (v, d = 1) => v == null ? "–" : new Intl.NumberFormat(S.locale, { minimumFractionDigits: d, maximumFractionDigits: d }).format(v);
const eur = (v, d = 2) => v == null ? "–" : new Intl.NumberFormat(S.locale, { style: "currency", currency: S.currency, minimumFractionDigits: d, maximumFractionDigits: d }).format(v);
const date = (ts, time = true) => new Intl.DateTimeFormat(S.locale, { timeZone: S.tz, dateStyle: "medium", ...(time ? { timeStyle: "short" } : {}) }).format(ts * 1000);
const inputTime = (ts) => new Intl.DateTimeFormat("sv-SE", { timeZone: S.tz, dateStyle: "short", timeStyle: "short" }).format(ts * 1000).replace(" ", "T");
const duration = (s) => s < 60 ? "" : `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, "0")} h`;

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text != null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

// cols: [heading, value(row), class]; value may return a node
function table(id, cols, rows, empty) {
  const t = $(id);
  if (!rows.length) return t.replaceChildren(el("caption", empty, "muted"));
  const head = el("tr");
  cols.forEach(([h, , c]) => head.append(Object.assign(el("th", h, c), { scope: "col" })));
  t.replaceChildren(head, ...rows.map((r) => {
    const tr = el("tr");
    cols.forEach(([, f, c]) => { const v = f(r), td = el("td", null, c); td.append(v instanceof Node ? v : String(v)); td.classList.toggle("none", v === "–"); tr.append(td); });
    return tr;
  }));
}

const edit = (kind) => ["", (r) => { const b = el("button", "Edit"); b.onclick = () => openForm(kind, r); return b; }, "n"];

const span = (r) => new Intl.DateTimeFormat(S.locale, { timeZone: "UTC", day: "numeric", month: "short" }).formatRange(new Date(r.from), new Date(r.to));
const pct = (v) => v == null ? "" : `${num(v, 0)} %`;
const battery = (r) => r.soc_start == null && r.soc_end == null ? "–" : r.soc_end == null ? pct(r.soc_start) : `${pct(r.soc_start) || "?"} → ${pct(r.soc_end)}`;

function render() {
  const t = S.total, live = S.live, lv = live && !S.ha_error;
  const status = { charging: "Charging", plugged_in: "Plugged in", charged: "Charged", paused: "Paused", waiting: "Waiting", fault: "Charger fault", idle: "Not charging", sleep: "Not charging" };
  $("status").textContent = (S.ha_error ? `Charger not updating: ${S.ha_error}` : !lv ? "No charger data yet"
    : (status[live.status] || live.status) + (live.status === "charging" ? ` at ${num(live.p)} kW, ${num(live.e)} kWh so far` : ""))
    + ` · ${S.tariff} ${eur(S.price, 3)}/kWh`;
  $("status").className = "muted " + (S.ha_error || live?.status === "fault" ? "bad" : live?.status === "charging" ? "on" : ["plugged_in", "charged", "paused", "waiting"].includes(live?.status) ? "ready" : "");
  const car = S.car, at = Math.max(car.km?.ts ?? 0, car.soc?.ts ?? 0);
  $("car").textContent = at ? `Car: ${[car.soc && `battery ${num(car.soc.value, 0)} %`, car.km && `${num(car.km.value, 0)} km`].filter(Boolean).join(", ")} · ${date(at)}` : "";
  const tiles = [[t.cost_100 == null ? "– €" : eur(t.cost_100), "charging cost per 100 km", "cost main", t.cost_100 == null ? "Appears after about 50 km of driving with battery readings" : ""],
    [t.cost_100 == null ? "– €" : eur(t.cost_100 / 100, 3), "charging cost per km", "cost"],
    [num(t.kwh_100), "kWh per 100 km", "energy"], [num(t.km, 0), "km measured", "km"], [num(t.kwh), "kWh charged", "energy"], [eur(t.cost), "electricity cost", "cost"]];
  if (t.other > 0) tiles.push([eur(t.all_cost_100), "all costs per 100 km", "other"], [eur(t.other), "other costs", "other"]);
  const tile = ([v, l, hue, note]) => { const d = el("div", null, `tile ${hue}${v.startsWith("–") ? " none" : ""}`); d.append(el("b", v), el("span", l)); if (note) d.append(el("small", note)); return d; };
  const wk = S.weeks[0] || {}, mo = S.months[0] || {};
  tiles.push([num(wk.km, 0), "km this week", "km"], [eur(wk.drive_cost), "cost of km this week", "cost"],
    [num(mo.km, 0), "km this month", "km"], [eur(mo.drive_cost), "cost of km this month", "cost"]);
  $("tiles").style.setProperty("--cols", Math.ceil(tiles.length / 2));   // two rows on a wide screen
  $("tiles").replaceChildren(...tiles.map(tile));
  $("hint").textContent = t.battery
    ? `Costs per km include the change in battery level: 1 % ≈ ${num(S.kwh_per_pct, 2)} kWh at the charger, ${S.kwh_per_pct_from
      ? `measured over ${S.kwh_per_pct_from} home charge${S.kwh_per_pct_from > 1 ? "s" : ""}` : "estimated until a home charge measures it"}.`
    : t.cost_100 == null
    ? "Costs per km appear once the car has reported its battery level at two times at least 50 km apart, or when there are two odometer readings with a charge between them."
    : "Costs per km cover the time between the first and last odometer reading. There are no battery levels for this time, so they get more accurate with every charge.";
  $("hint").textContent += " Cost of km = km driven × the electricity cost per km, so a week without a charge still shows what its driving cost.";

  const period = (first) => [first, ["kWh", (r) => num(r.kwh), "n energy"], ["Electricity", (r) => eur(r.cost), "n cost"], ["km", (r) => num(r.km, 0), "n km"],
    ["Cost of km", (r) => eur(r.drive_cost), "n cost"], ["€/100 km", (r) => eur(r.cost_100), "n cost"], ["kWh/100 km", (r) => num(r.kwh_100), "n energy"], ["Charges", (r) => r.charges, "n"], ["Other costs", (r) => eur(r.other), "n other"]];
  table("weeks", period(["Week", span]), S.weeks.slice(0, 12), "Nothing yet");
  drawKm();
  table("months", period(["Month", (r) => r.month]), S.months, "Nothing yet");
  table("years", period(["Year", (r) => r.year]), S.years, "Nothing yet");
  table("charges", [["Start", (r) => date(r.start)], ["kWh", (r) => num(r.kwh), "n energy"], ["Cost", (r) => eur(r.cost), "n cost"],
    ["Where", (r) => r.kind === "home" ? el("span", "Home", "badge") : el("span", r.place || "Away", "badge away")], ["Battery", battery, "n"],
    ["Odometer", (r) => num(r.odometer, 0), "n km"], ["km since last", (r) => num(r.km_since, 0), "n km"], ["Time", (r) => r.charging ? "charging" : duration(r.end - r.start)],
    ["€/kWh", (r) => eur(r.kwh ? r.cost / r.kwh : null, 3), "n"], ["Note", (r) => r.note, "wrap"], edit("charge")], S.charges, "No charges yet");
  table("odometer", [["Date", (r) => date(r.ts)], ["km", (r) => num(r.km, 0), "n km"],
    ["Note", (r) => r.source === "car" ? "From the car" : r.ignored ? `Not used, doesn't match the car. ${r.note}` : r.note, "wrap"],
    ["", (r) => r.source === "car" ? "" : edit("odometer")[1](r), "n"]],
    S.odometer.filter((r) => r.source !== "car" || r.ts > Date.now() / 1000 - 31 * 86400), "Add the current reading to start measuring");
  table("expenses", [["Date", (r) => date(r.ts, false)], ["Type", (r) => r.category], ["Amount", (r) => eur(r.amount), "n other"], ["Note", (r) => r.note, "wrap"], edit("expense")],
    S.expenses, "Insurance, servicing, tyres… Kept apart from the electricity cost");
}

// Km driven per week, month or year: one series, so one colour and no legend; the tables below hold the same numbers.
let kmSpan = "weeks";
const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attrs, text) {
  const e = document.createElementNS(SVG, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text != null) e.textContent = text;
  return e;
}
function axis(v) {   // gridline step of 1, 2 or 5 × a power of ten, at most 5 steps
  if (!(v > 0)) return { step: 5, n: 2 };
  const raw = v / 4, p = 10 ** Math.floor(Math.log10(raw)), f = raw / p;
  const step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
  return { step, n: Math.ceil(v / step) };
}
function drawKm() {
  const box = $("kmchart"), tip = $("tip");
  const fmtDay = (iso) => new Intl.DateTimeFormat(S.locale, { timeZone: "UTC", day: "numeric", month: "numeric" }).format(new Date(iso));
  const fmtMonth = (ym, long) => new Intl.DateTimeFormat(S.locale, { timeZone: "UTC", month: long ? "long" : "short", ...(long ? { year: "numeric" } : {}) }).format(new Date(ym + "-01"));
  const rows = { weeks: S.weeks.slice(0, 12), months: S.months.slice(0, 12), years: S.years }[kmSpan].slice().reverse();
  const label = { weeks: (r) => fmtDay(r.from), months: (r) => fmtMonth(r.month), years: (r) => String(r.year) }[kmSpan];
  const title = { weeks: (r) => span(r), months: (r) => fmtMonth(r.month, true), years: (r) => String(r.year) }[kmSpan];
  tip.hidden = true;
  if (!rows.length) return box.replaceChildren(el("p", "Nothing yet", "muted"));
  const W = Math.max(280, box.clientWidth), H = 220, L = 40, R = 8, T = 18, B = 24, ph = H - T - B;
  const { step, n } = axis(Math.max(...rows.map((r) => r.km || 0))), max = step * n;
  const slot = (W - L - R) / Math.max(rows.length, 6), bw = Math.min(24, slot * 0.6);
  const y = (v) => T + ph - v / max * ph;
  const g = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Km driven per ${kmSpan.slice(0, -1)}` });
  for (let i = 0; i <= n; i++) {
    const v = step * i;
    g.append(svg("line", { class: "grid", x1: L, x2: W - R, y1: y(v), y2: y(v) }), svg("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end" }, num(v, 0)));
  }
  const every = Math.ceil(rows.length / Math.floor((W - L - R) / 44));
  rows.forEach((r, i) => {
    const cx = L + slot * (i + 0.5), km = r.km || 0, h = km / max * ph, top = T + ph - h;
    const grp = svg("g", {});
    const hit = svg("rect", { class: "hit", x: cx - slot / 2, y: T, width: slot, height: ph + B, tabindex: 0,
      "aria-label": `${title(r)}: ${r.km == null ? "no reading" : num(r.km, 0) + " km"}` });
    const rad = Math.min(4, h, bw / 2);
    const bar = svg("path", { class: "bar", d: h <= 0 ? "" : `M${cx - bw / 2},${T + ph}V${top + rad}q0,-${rad} ${rad},-${rad}H${cx + bw / 2 - rad}q${rad},0 ${rad},${rad}V${T + ph}Z` });
    grp.append(hit, bar);
    if (i % every === (rows.length - 1) % every) grp.append(svg("text", { class: "lbl", x: cx, y: H - 6, "text-anchor": "middle" }, label(r)));
    if (i === rows.length - 1 && r.km != null) grp.append(svg("text", { class: "val", x: cx, y: top - 6, "text-anchor": "middle" }, num(r.km, 0)));
    const show = () => {
      const line = el("div");
      tip.replaceChildren(el("div", title(r)), line);
      line.append(el("b", r.km == null ? "no reading" : `${num(r.km, 0)} km`), r.drive_cost == null ? "" : ` · ${eur(r.drive_cost)}`);
      tip.hidden = false;
      const bx = box.getBoundingClientRect(), sec = box.parentElement.getBoundingClientRect(), sx = bx.width / W;
      const left = bx.left - sec.left + cx * sx, tw = tip.offsetWidth;
      tip.style.left = `${Math.min(Math.max(left - tw / 2, 4), sec.width - tw - 4)}px`;
      tip.style.top = `${Math.max(bx.top - sec.top, bx.top - sec.top + (top - 8) * (bx.height / H) - tip.offsetHeight)}px`;   // never over the heading
    };
    hit.addEventListener("pointerenter", show); hit.addEventListener("focus", show);
    hit.addEventListener("pointerleave", () => { tip.hidden = true; }); hit.addEventListener("blur", () => { tip.hidden = true; });
    g.append(grp);
  });
  box.replaceChildren(g);
}
document.querySelectorAll("[data-span]").forEach((b) => {
  b.onclick = () => {
    kmSpan = b.dataset.span;
    document.querySelectorAll("[data-span]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    if (S) drawKm();
  };
});
let resizeTimer;
window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => S && drawKm(), 150); });

// [name, label, type or options]
const FORMS = {
  odometer: ["odometer reading", [["ts", "Date and time", "datetime-local"], ["km", "Odometer (km)", "decimal"], ["note", "Note (optional)", "text"]]],
  charge: ["charge", [["kind", "Where", [["away", "Away from home"], ["home", "At home (not recorded by the charger)"]]], ["ts", "Start", "datetime-local"],
    ["kwh", "Energy (kWh)", "decimal"], ["cost", "Price paid in total (€)", "decimal"], ["place", "Place (optional)", "text"], ["note", "Note (optional)", "text"]]],
  expense: ["other cost", [["ts", "Date and time", "datetime-local"], ["category", "Type", ["Insurance", "Service", "Tyres", "Parking", "Other"].map((x) => [x, x])],
    ["amount", "Amount (€)", "decimal"], ["note", "Note (optional)", "text"]]],
};

function openForm(kind, row) {
  editing = { kind, id: row?.id };
  let [title, fields] = FORMS[kind];
  if (row?.source === "charger") fields = fields.filter(([n]) => n === "cost" || n === "note");
  $("dtitle").textContent = (row ? "Edit " : "Add ") + title;
  $("fields").replaceChildren(...fields.map(([name, label, type]) => {
    const l = el("label"), i = el(Array.isArray(type) ? "select" : "input"), caption = el("span", label);
    i.name = name;
    if (Array.isArray(type)) i.append(...type.map(([v, t]) => Object.assign(el("option", t), { value: v })));
    else if (type === "decimal") { i.type = "text"; i.inputMode = "decimal"; i.autocomplete = "off"; }
    else i.type = type;
    if (name === "ts") i.value = inputTime(row ? row.ts ?? row.start : Date.now() / 1000);
    else if (row) i.value = typeof row[name] === "number" ? Math.round(row[name] * 100) / 100 : row[name];
    if (name === "kind") i.onchange = () => homeHint();
    l.append(caption, i);
    return l;
  }));
  homeHint();
  $("del").hidden = !row;
  $("ferror").hidden = true;
  $("dialog").showModal();
}

function homeHint() {
  const f = $("form").elements;
  if (f.kind) f.cost.previousSibling.textContent = f.kind.value === "home" ? "Cost in total (€), empty = your home price" : "Price paid in total (€)";
}

async function post(action, body) {
  $("ferror").hidden = true;
  try {
    const r = await fetch(`api/${editing.kind}/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error);
    $("dialog").close();
    await load();
  } catch (e) { $("ferror").textContent = e.message; $("ferror").hidden = false; }
}

async function load() {
  try {
    const r = await fetch("api/state", { cache: "no-store" });
    if (!r.ok) throw new Error(`error ${r.status}`);
    const first = !S;
    S = await r.json();
    $("error").hidden = true;
    render();
    if (first && location.hash.length > 1) document.getElementById(location.hash.slice(1))?.scrollIntoView();   // the tiles above load late
  } catch (e) { $("error").textContent = `Can't load the report (${e.message})`; $("error").hidden = false; }
}

document.querySelectorAll("[data-form]").forEach((b) => { b.onclick = () => S && openForm(b.dataset.form); });
$("cancel").onclick = () => $("dialog").close();
$("del").onclick = () => { if (confirm("Delete this entry?")) post("delete", { id: editing.id }); };
$("form").onsubmit = (e) => { e.preventDefault(); post("save", { ...Object.fromEntries(new FormData(e.target)), ...(editing.id ? { id: editing.id } : {}) }); };
load();
setInterval(() => { if (!document.hidden && !$("dialog").open) load(); }, 60000);
