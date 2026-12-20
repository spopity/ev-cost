"""Turn the charger's Home Assistant history into charges.

Every poll asks HA for the history since the last sample seen, so charges are complete even if this service or the
hive was off for a while (HA keeps about 10 days). The charger counts energy (e, 0.1 kWh) and charging time
(d, 0.1 s) per charge; both stay put after a charge and restart at 0 with the next one.
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from . import storage

log = logging.getLogger("evcost.collector")


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def fetch(cfg, token, since, now):
    q = urlencode({"filter_entity_id": cfg.entity, "end_time": iso(now + 60), "significant_changes_only": "0"})
    req = urllib.request.Request(f"{cfg.ha_url}/api/history/period/{quote(iso(since))}?{q}",
                                 headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=20) as r:
        rows = json.load(r)
    out = []
    for x in rows[0] if rows else []:
        m = (x.get("attributes") or {}).get("metrics")
        s = {"ts": datetime.fromisoformat(x.get("last_updated") or x["last_changed"]).timestamp(), "status": x["state"]}
        if isinstance(m, dict) and x["state"] not in ("unavailable", "unknown"):
            s.update(e=float(m["e"]) / 10, d=float(m["d"]) / 10, p=float(m["p"]) / 10)
        out.append(s)
    return out


def process(c, cfg, s):
    """Apply one sample. `gap` remembers that the charger was out of sight since the previous one."""
    if "e" not in s:
        storage.put(c, "gap", 1)
        return
    gap = storage.get(c, "gap") == "1"
    storage.put(c, "gap", 0)
    storage.put(c, "live", json.dumps(s))
    ts, e, d, charging = s["ts"], s["e"], s["d"], int(s["status"] == "charging")
    cur = c.execute("SELECT * FROM charges WHERE source='charger' ORDER BY id DESC LIMIT 1").fetchone()
    live_id = storage.get(c, "session")
    if cur is None or str(cur["id"]) != live_id:
        cur = None
    # Counters went back, or after a gap this charge can only have begun after the old one ended: a new charge.
    base = float(storage.get(c, "session_e", 0))
    if cur and (e < base - 0.05 or d < cur["last_d"] - 1 or (gap and e > base and ts - d > cur["end"])):
        c.execute("UPDATE charges SET charging=0 WHERE id=?", (cur["id"],))
        cur = None
    if cur is None:
        storage.put(c, "session", "")
        if e <= 0:
            return
        start = ts - d
        rid = c.execute("INSERT INTO charges(source,kind,start,end,kwh,cost,charging,last_d) "
                        "VALUES('charger','home',?,?,?,?,?,?)",
                        (start, ts, e, e * cfg.price_at((start + ts) / 2), charging, d)).lastrowid
        storage.put(c, "session", rid)
    else:
        # Added to the stored cost, so a cost corrected by hand stays corrected.
        add = max(0.0, e - base)
        moved = add > 0 or d > cur["last_d"]
        c.execute("UPDATE charges SET kwh=kwh+?, cost=cost+?, end=?, charging=?, last_d=? WHERE id=?",
                  (add, add * cfg.price_at(ts), ts if moved else cur["end"], charging, d, cur["id"]))
    storage.put(c, "session_e", e)


def poll(cfg, now=None, fetcher=fetch):
    now = now or time.time()
    token = cfg.token()
    if not token:
        raise RuntimeError("no Home Assistant token yet")
    with storage.connect(cfg.db_path) as c:
        cursor = float(storage.get(c, "cursor", 0))
    samples = fetcher(cfg, token, cursor or now - cfg.first_days * 86400, now)
    with storage.connect(cfg.db_path) as c:
        for s in samples:
            if s["ts"] > cursor + 1e-4:
                process(c, cfg, s)
                cursor = s["ts"]
        storage.put(c, "cursor", repr(cursor))


class Collector(threading.Thread):
    def __init__(self, cfg):
        super().__init__(daemon=True, name="collector")
        self.cfg, self.ok_at, self.error = cfg, None, "starting"

    def run(self):
        while True:
            err = None
            try:
                poll(self.cfg)
                self.ok_at = time.time()
            except urllib.error.HTTPError as e:
                err = "Home Assistant rejected the token" if e.code in (401, 403) else f"Home Assistant error {e.code}"
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                err = "Home Assistant can't be reached"
            except RuntimeError as e:
                err = str(e)
            except Exception:
                log.exception("poll failed")
                err = "unexpected error, see the service log"
            if err != self.error:
                log.info("Home Assistant: %s", err or "connected")
            self.error = err
            try:
                day = datetime.now(self.cfg.tz).date().isoformat()
                storage.backup(self.cfg.db_path, self.cfg.backup_dir, day, self.cfg.backup_keep)
            except Exception:
                log.exception("backup failed")
            time.sleep(self.cfg.poll_s)
