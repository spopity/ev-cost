"""LAN web server: the page, a JSON API for it and CSV export."""
import csv
import io
import json
import logging
import math
import os
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import report, storage

log = logging.getLogger("evcost.web")
STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/app.css": ("app.css", "text/css")}
TABLES = {"charge": "charges", "odometer": "odometer", "expense": "expenses"}
MAX_BODY = 20000


class Bad(Exception):
    """A problem with the request, shown to the user."""


def number(d, key, label, lo=0.0, hi=1e6, optional=False):
    v = d.get(key)
    if v is None or str(v).strip() == "":
        if optional:
            return None
        raise Bad(f"{label} is missing")
    try:
        v = float(str(v).replace(",", ".").replace(" ", "").replace("\u00a0", ""))
    except ValueError:
        raise Bad(f"{label} is not a number")
    if not math.isfinite(v) or not lo <= v <= hi:
        raise Bad(f"{label} must be between {lo:g} and {hi:g}")
    return v


def when(d, tz, key="ts", label="Date"):
    try:
        ts = datetime.fromisoformat(str(d.get(key, ""))).replace(tzinfo=tz).timestamp()
    except ValueError:
        raise Bad(f"{label} is missing or invalid")
    if not 946684800 <= ts <= time.time() + 300:
        raise Bad(f"{label} can't be in the future" if ts > time.time() else f"{label} is too far back")
    return ts


def text(d, key):
    return str(d.get(key) or "").strip()[:200]


def save(c, cfg, kind, d):
    """Insert, or update when an id is given."""
    rid = d.get("id")
    old = None
    if rid is not None:
        old = c.execute(f"SELECT * FROM {TABLES[kind]} WHERE id=? AND deleted=0", (int(rid),)).fetchone()
        if not old:
            raise Bad("This entry no longer exists")
    if kind == "charge":
        if old and old["source"] == "charger":   # times and kWh come from the charger
            v = {"cost": number(d, "cost", "Cost", hi=10000), "note": text(d, "note")}
        else:
            place = text(d, "kind")
            if place not in ("home", "away"):
                raise Bad("Choose home or away")
            ts, kwh = when(d, cfg.tz), number(d, "kwh", "kWh", lo=0.1, hi=200)
            cost = number(d, "cost", "Cost", hi=10000, optional=place == "home")
            v = {"source": "manual", "kind": place, "start": ts, "end": ts, "kwh": kwh,
                 "cost": kwh * cfg.price_at(ts) if cost is None else cost,
                 "place": text(d, "place"), "note": text(d, "note")}
    elif kind == "odometer":
        v = {"ts": when(d, cfg.tz), "km": number(d, "km", "Odometer"), "note": text(d, "note")}
        skip = old["id"] if old else -1
        q = "SELECT km FROM odometer WHERE deleted=0 AND id<>? AND ts"
        lo = c.execute(q + "<=? ORDER BY ts DESC LIMIT 1", (skip, v["ts"])).fetchone()
        hi = c.execute(q + ">? ORDER BY ts LIMIT 1", (skip, v["ts"])).fetchone()
        if lo and v["km"] < lo["km"]:
            raise Bad(f"Odometer is lower than the earlier reading ({lo['km']:g} km)")
        if hi and v["km"] > hi["km"]:
            raise Bad(f"Odometer is higher than the later reading ({hi['km']:g} km)")
        q = "SELECT value FROM car WHERE kind='km' AND "
        lo = c.execute(q + "ts<=? ORDER BY id DESC LIMIT 1", (v["ts"],)).fetchone()
        hi = c.execute(q + "last_ts>=? ORDER BY id LIMIT 1", (v["ts"],)).fetchone()
        if lo and v["km"] < lo["value"] - 1:
            raise Bad(f"Odometer is lower than the car reported by then ({lo['value']:g} km)")
        if hi and v["km"] > hi["value"] + report.SLACK_KM:
            raise Bad(f"Odometer is higher than the car reported later ({hi['value']:g} km)")
    else:
        v = {"ts": when(d, cfg.tz), "category": text(d, "category") or "Other",
             "amount": number(d, "amount", "Amount", hi=100000), "note": text(d, "note")}
    if old:
        c.execute(f"UPDATE {TABLES[kind]} SET {','.join(k + '=?' for k in v)} WHERE id=?", (*v.values(), old["id"]))
        return old["id"]
    return c.execute(f"INSERT INTO {TABLES[kind]}({','.join(v)}) VALUES({','.join('?' * len(v))})",
                     tuple(v.values())).lastrowid


def export(data, kind, tz):
    local = lambda ts: datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    r = lambda v, n=2: "" if v is None else round(v, n)  # noqa: E731
    safe = lambda s: "'" + s if s[:1] in ("=", "+", "-", "@") else s  # noqa: E731  (no formulas in Excel)
    if kind == "charges":
        return (["start", "end", "where", "place", "kwh", "cost", "note", "battery_start", "battery_end", "odometer",
                 "km_since_last_charge"],
                [[local(x["start"]), local(x["end"]), x["kind"], safe(x["place"]), r(x["kwh"]), r(x["cost"]),
                  safe(x["note"]), r(x["soc_start"], 0), r(x["soc_end"], 0), r(x["odometer"], 0), r(x["km_since"], 0)]
                 for x in data["charges"]])
    if kind == "odometer":
        return ["date", "km", "note", "source"], [[local(x["ts"]), x["km"], safe(x["note"]), x["source"]] for x in data["odometer"]]
    if kind == "expenses":
        return (["date", "category", "amount", "note"],
                [[local(x["ts"]), safe(x["category"]), r(x["amount"]), safe(x["note"])] for x in data["expenses"]])
    if kind in ("months", "weeks"):
        first = kind[:-1]
        return ([first, "charges", "kwh", "electricity", "other_costs", "km", "kwh_per_100km", "electricity_per_100km",
                 "km_cost"],
                [[x[first], x["charges"], r(x["kwh"]), r(x["cost"]), r(x["other"]), r(x["km"], 0), r(x["kwh_100"]),
                  r(x["cost_100"]), r(x["drive_cost"])] for x in data[kind]])
    raise Bad("unknown export")


def make_server(cfg, collector):
    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "ev-cost", ""
        timeout = 30

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def send(self, code, body, ctype="application/json", extra=()):
            body = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            for k, v in (("Content-Type", ctype + "; charset=utf-8"), ("Content-Length", len(body)),
                         ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("X-Frame-Options", "SAMEORIGIN"), ("Referrer-Policy", "no-referrer"),
                         ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:"), *extra):
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(body)

        def guarded(self, fn):
            try:
                fn()
            except Bad as e:
                self.send(400, json.dumps({"error": str(e)}))
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            except Exception:
                log.exception("error serving %s", self.path)
                self.send(500, json.dumps({"error": "internal error"}))

        def do_GET(self):
            self.guarded(self.get)

        def do_POST(self):
            self.guarded(self.post)

        def get(self):
            url = urlparse(self.path)
            if url.path in FILES:
                name, ctype = FILES[url.path]
                with open(os.path.join(STATIC, name), "rb") as f:
                    return self.send(200, f.read(), ctype)
            if url.path == "/healthz":
                return self.send(200, json.dumps({"ok": True, "home_assistant": collector.error or "connected"}))
            if url.path not in ("/api/state", "/export.csv"):
                return self.send(404, json.dumps({"error": "not found"}))
            now = time.time()
            with storage.connect(cfg.db_path) as c:
                data = report.build(c, cfg.tz, now, cfg.price_at(now), cfg.battery_kwh, cfg.efficiency)
                live = json.loads(storage.get(c, "live", "null"))
            if url.path == "/export.csv":
                kind = parse_qs(url.query).get("kind", ["charges"])[-1]
                head, body = export(data, kind, cfg.tz)
                buf = io.StringIO()
                csv.writer(buf).writerows([head, *body])
                return self.send(200, buf.getvalue(), "text/csv",
                                 [("Content-Disposition", f'attachment; filename="ev-{kind}.csv"')])
            data.update(live=live, ha_error=collector.error, price=cfg.price_at(now), tariff=cfg.tariff_name,
                        currency=cfg.currency, locale=cfg.locale, tz=cfg.tz.key)
            self.send(200, json.dumps(data))

        def post(self):
            # A web page elsewhere can't send this content type here without permission, which is never given.
            if self.headers.get_content_type() != "application/json":
                return self.send(415, json.dumps({"error": "JSON only"}))
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_BODY:
                raise Bad("bad request size")
            try:
                d = json.loads(self.rfile.read(size))
                assert isinstance(d, dict)
            except (ValueError, AssertionError):
                raise Bad("bad JSON")
            _, _, rest = self.path.partition("/api/")
            kind, _, action = rest.partition("/")
            if kind not in TABLES or action not in ("save", "delete"):
                return self.send(404, json.dumps({"error": "not found"}))
            with storage.connect(cfg.db_path) as c:
                if action == "save":
                    rid = save(c, cfg, kind, d)
                else:
                    rid = int(d.get("id", 0))
                    if not c.execute(f"UPDATE {TABLES[kind]} SET deleted=1 WHERE id=? AND deleted=0", (rid,)).rowcount:
                        raise Bad("This entry no longer exists")
            self.send(200, json.dumps({"ok": True, "id": rid}))

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    return Server((cfg.host, cfg.port), Handler)
