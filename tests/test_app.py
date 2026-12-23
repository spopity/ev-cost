import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from evcost import collector, report, storage
from evcost.config import Config
from evcost.web import make_server

T = 1_797_000_000.0


def cfg(tmp, **tariff):
    c = Config({"homeassistant": {"url": "http://x", "charger_entity": "s"}, "web": {"host": "127.0.0.1", "port": 0},
                "tariff": {"price_per_kwh": 0.2, **tariff}, "general": {"data_dir": tmp}})
    c.token = lambda: "t"
    storage.init(c.db_path)
    return c


def s(ts, status, e=None, d=0.0):
    return {"ts": T + ts, "status": status, **({} if e is None else {"e": e, "d": d, "p": 0})}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = cfg(self.tmp.name)

    def feed(self, *samples):
        collector.poll(self.cfg, T, lambda *a: list(samples))

    def charges(self):
        with storage.connect(self.cfg.db_path) as c:
            return [dict(r) for r in c.execute("SELECT * FROM charges ORDER BY id")]


class CollectorTest(Base):
    def test_charge_seen_late_then_finished(self):
        self.feed(s(0, "idle", 0), s(1, "unavailable"), s(1000, "charging", 0.3, 113), s(1060, "charging", 0.5, 173))
        self.assertEqual(self.charges()[0]["charging"], 1)
        self.feed(s(1060, "charging", 0.5, 173), s(1120, "plugged_in", 0.7, 230), s(5000, "plugged_in", 0.7, 230))
        (x,) = self.charges()
        self.assertEqual((x["start"], x["end"], x["charging"]), (T + 887, T + 1120, 0))
        self.assertAlmostEqual(x["kwh"], 0.7)
        self.assertAlmostEqual(x["cost"], 0.14)

    def test_next_charge_and_pause(self):
        self.feed(s(0, "charging", 5, 100), s(50, "paused", 5, 100), s(9000, "charging", 6, 200), s(9100, "idle", 0),
                  s(9200, "charging", 0.2, 60))
        self.assertEqual([round(x["kwh"], 3) for x in self.charges()], [6, 0.2])

    def test_new_charge_hidden_by_gap_with_higher_counters(self):
        self.feed(s(0, "plugged_in", 5, 100), s(50, "unavailable"), s(90000, "charging", 9, 2000))
        self.assertEqual([x["kwh"] for x in self.charges()], [5, 9])

    def test_same_charge_across_gap(self):
        self.feed(s(0, "charging", 5, 1000), s(50, "unavailable"), s(600, "charging", 6, 1600))
        self.assertEqual([x["kwh"] for x in self.charges()], [6])

    def test_corrected_cost_and_delete_survive(self):
        self.feed(s(0, "charging", 5, 100))
        with storage.connect(self.cfg.db_path) as c:
            c.execute("UPDATE charges SET cost=0, deleted=1")
        self.feed(s(60, "charging", 6, 160))
        (x,) = self.charges()
        self.assertAlmostEqual(x["cost"], 0.2)
        self.assertEqual(x["deleted"], 1)

    def test_night_rate(self):
        c = cfg(self.tmp.name, periods=[{"name": "NT", "price_per_kwh": 0.1, "start": "22:00", "end": "06:00"}])
        at = lambda h: c.price_at(datetime(2026, 12, 20, h, tzinfo=c.tz).timestamp())  # noqa: E731
        self.assertEqual([at(5), at(6), at(21), at(23)], [0.1, 0.2, 0.2, 0.1])


class ReportTest(unittest.TestCase):
    def test_cost_per_100(self):
        ch = [{"start": t, "kwh": 20, "cost": 4, "kind": "home"} for t in (5, 50, 150)]
        odo = [{"ts": 0, "km": 1000}, {"ts": 100, "km": 1200}]
        r = report.stats(ch, odo, [{"ts": 10, "amount": 10}], float("-inf"), float("inf"))
        self.assertEqual((r["kwh"], r["km"], r["kwh_100"], r["cost_100"], r["all_cost_100"]), (60, 200, 20, 4, 9))
        self.assertIsNone(report.stats(ch, odo[:1], [], 0, 100)["km"])
        self.assertEqual(report.stats(ch, odo, [], 50, 1000)["km"], 100)


class CarTest(Base):
    def car(self, *rows):
        self.cfg.car = {"km": "a", "soc": "b"}
        collector.poll_car(self.cfg, T + 1e6, lambda *a: [(k, T + at, T + at, v) for k, at, v in rows])

    def build(self):
        with storage.connect(self.cfg.db_path) as c:
            return report.build(c, self.cfg.tz, T + 1e6)

    def manual(self, ts, km):
        with storage.connect(self.cfg.db_path) as c:
            c.execute("INSERT INTO odometer(ts,km) VALUES(?,?)", (T + ts, km))

    def test_bad_and_repeated_readings(self):
        for _ in range(2):
            self.car(("km", 0, 1000), ("km", 600, 1000), ("km", 900, 990), ("km", 1000, 65535), ("km", 1200, 1010),
                     ("km", 300, 1005), ("km", 2e6, 1011), ("soc", 0, 101))
        with storage.connect(self.cfg.db_path) as c:
            rows = [tuple(r) for r in c.execute("SELECT kind,ts,last_ts,value FROM car")]
        self.assertEqual(rows, [("km", T, T + 600, 1000), ("km", T + 1200, T + 1200, 1010)])

    def test_fetch_uses_the_time_from_the_car(self):
        self.cfg.car = {"km": "a"}
        row = {"entity_id": "a", "state": "12", "last_updated": "2026-12-20T14:29:48+00:00",
               "attributes": {"data_captured_at": "2026-12-20T14:14:08+00:00"}}
        with mock.patch.object(collector, "history", return_value=[[row, {**row, "state": "unavailable"},
                                                                    {**row, "attributes": {}}]]):
            ((kind, seen, at, v),) = collector.fetch_car(self.cfg, "t", 0, 0)
        self.assertEqual((kind, seen - at, v), ("km", 940, 12))

    def test_odometer_merge(self):
        self.manual(-1000, 900)
        self.manual(-500, 5000)
        self.manual(700, 1003)
        self.car(("km", 0, 1000), ("km", 800, 1001), ("km", 4600, 1100))
        d = self.build()
        self.assertEqual(d["total"]["km"], 200)
        self.assertEqual([x["km"] for x in d["odometer"] if x.get("ignored")], [5000])
        self.assertEqual(d["car"]["km"], {"ts": T + 4600, "value": 1100})

    def test_battery_around_charge(self):
        self.car(("km", 0, 1000), ("soc", 0, 40), ("soc", 900, 41), ("soc", 2000, 70), ("soc", 3100, 80),
                 ("km", 3200, 1000), ("km", 9000, 1060), ("soc", 9000, 60))
        self.feed(s(3000, "charging", 20, 2000))
        x = self.build()["charges"][0]
        self.assertEqual((x["soc_start"], x["soc_end"]), (41, None))
        self.feed(s(3060, "plugged_in", 20, 2000))
        x = self.build()["charges"][0]
        self.assertEqual((x["soc_start"], x["soc_end"]), (41, 80))

    def test_cost_per_km_with_battery(self):
        self.car(("km", 0, 1000), ("soc", 0, 80), ("km", 3600, 1100), ("soc", 3600, 60), ("km", 7100, 1100),
                 ("soc", 7100, 90), ("km", 20000, 1150), ("soc", 20000, 80))
        self.feed(s(7000, "plugged_in", 20, 3000))
        with storage.connect(self.cfg.db_path) as c:
            d = report.build(c, self.cfg.tz, T + 1e6, 0.3)
        self.assertAlmostEqual(d["kwh_per_pct"], 20 / 30)
        self.assertEqual(d["kwh_per_pct_from"], 1)
        t = d["total"]
        self.assertTrue(t["battery"])
        self.assertAlmostEqual(t["kwh_100"], 20 / 150 * 100)
        self.assertAlmostEqual(t["cost_100"], 4 / 150 * 100)

    def test_odometer_per_charge(self):
        self.car(("km", 5000, 1000), ("km", 9000, 1040), ("km", 9900, 1040), ("km", 20000, 1100), ("km", 30500, 1100))
        with storage.connect(self.cfg.db_path) as c:
            for start, end in ((1000, 2000),       # before the car ever reported
                               (9600, 12000),      # a reading taken during the charge
                               (30000, 32000)):    # the last reading before it
                c.execute("INSERT INTO charges(source,kind,start,end,kwh,cost,charging,last_d) VALUES('charger','home',?,?,10,2,0,0)",
                          (T + start, T + end))
        old, mid, new = self.build()["charges"][::-1]
        self.assertEqual((old["odometer"], old["km_since"]), (None, None))
        self.assertEqual((mid["odometer"], mid["km_since"]), (1040, None))
        self.assertEqual((new["odometer"], new["km_since"]), (1100, 60))

    def test_weeks_and_cost_of_km(self):
        self.car(("km", 0, 1000), ("soc", 0, 80), ("km", 3600, 1100), ("soc", 3600, 60), ("km", 7100, 1100),
                 ("soc", 7100, 90), ("km", 9 * 86400, 1150), ("soc", 9 * 86400, 80))
        self.feed(s(7000, "plugged_in", 20, 3000))
        with storage.connect(self.cfg.db_path) as c:
            d = report.build(c, self.cfg.tz, T + 1e6, 0.3)
        weeks, t = d["weeks"], d["total"]
        self.assertGreaterEqual(len(weeks), 2)
        self.assertTrue(all(datetime.fromisoformat(w["from"]).weekday() == 0 for w in weeks))
        self.assertAlmostEqual(sum(w["km"] or 0 for w in weeks), t["km"])
        self.assertAlmostEqual(sum(m["km"] or 0 for m in d["months"]), t["km"])
        per_km = t["cost_100"] / 100
        for r in weeks + d["months"] + [t]:
            self.assertAlmostEqual(r["drive_cost"], r["km"] * per_km) if r["km"] is not None else self.assertIsNone(r["drive_cost"])

    def test_cost_per_km_before_a_measured_charge(self):
        self.car(("km", 0, 1000), ("soc", 0, 80), ("km", 9000, 1100), ("soc", 9000, 60), ("km", 9900, 1110),
                 ("soc", 9900, 59))
        with storage.connect(self.cfg.db_path) as c:
            t = report.build(c, self.cfg.tz, T + 1e6, 0.3)["total"]
            short = report.build(c, self.cfg.tz, T + 1e6, None)
        per = 54.4 / 100 / 0.88
        self.assertAlmostEqual(t["kwh_100"], 21 * per / 110 * 100)
        self.assertAlmostEqual(t["cost_100"], 21 * per * 0.3 / 110 * 100)
        self.assertIsNone(short["total"]["cost_100"])

    def test_no_battery_figure_for_a_short_drive(self):
        self.car(("km", 0, 1000), ("soc", 0, 80), ("km", 9000, 1030), ("soc", 9000, 70))
        with storage.connect(self.cfg.db_path) as c:
            t = report.build(c, self.cfg.tz, T + 1e6, 0.3)["total"]
        self.assertEqual((t["kwh_100"], t.get("battery")), (None, None))

    def test_battery_unknown_after_driving(self):
        self.feed(s(3000, "plugged_in", 20, 2000))
        self.manual(3500, 1000)
        self.car(("km", 9000, 1060), ("soc", 9000, 60))
        x = self.build()["charges"][0]
        self.assertEqual((x["soc_start"], x["soc_end"]), (None, None))


class WebTest(Base):
    def setUp(self):
        super().setUp()
        srv = make_server(self.cfg, SimpleNamespace(error=None))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}"

    def call(self, path, body=None, ctype="application/json"):
        data = None if body is None else json.dumps(body).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url + path, data, {"Content-Type": ctype})) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_entries(self):
        self.assertEqual(self.call("/api/odometer/save", {"ts": "2026-12-01T10:00", "km": "12 000,5"})[0], 200)
        self.assertIn("lower", self.call("/api/odometer/save", {"ts": "2026-12-02T10:00", "km": 11})[1])
        self.assertIn("higher", self.call("/api/odometer/save", {"ts": "2026-11-02T10:00", "km": 99999})[1])
        self.assertIn("Cost is missing", self.call("/api/charge/save", {"kind": "away", "ts": "2026-12-01T11:00", "kwh": 30})[1])
        self.assertEqual(self.call("/api/charge/save", {"kind": "away", "ts": "2026-12-01T11:00", "kwh": 30, "cost": "15,5",
                                                        "place": "=x"})[0], 200)
        code, r = self.call("/api/charge/save", {"kind": "home", "ts": "2026-12-01T12:00", "kwh": 10})
        st = json.loads(self.call("/api/state")[1])
        self.assertAlmostEqual(st["total"]["cost"], 17.5)
        self.assertIn("'=x", self.call("/export.csv?kind=charges")[1])
        self.assertEqual(self.call("/api/charge/delete", {"id": json.loads(r)["id"]})[0], 200)
        self.assertEqual(len(json.loads(self.call("/api/state")[1])["charges"]), 1)
        for k in ("odometer", "expenses", "months"):
            self.assertEqual(self.call("/export.csv?kind=" + k)[0], 200)

    def test_odometer_against_car(self):
        ts = datetime(2026, 12, 1, 10, tzinfo=self.cfg.tz).timestamp()
        with storage.connect(self.cfg.db_path) as c:
            c.execute("INSERT INTO car(kind,ts,last_ts,value) VALUES('km',?,?,1000)", (ts, ts))
        post = lambda t, km: self.call("/api/odometer/save", {"ts": t, "km": km})  # noqa: E731
        self.assertIn("lower", post("2026-12-01T11:00", 900)[1])
        self.assertIn("higher", post("2026-12-01T09:00", 1100)[1])
        self.assertEqual(post("2026-12-01T11:00", 1010)[0], 200)

    def test_refused(self):
        self.assertEqual(self.call("/api/odometer/save", {"ts": "2026-12-01T10:00", "km": 1}, "text/plain")[0], 415)
        self.assertEqual(self.call("/../config.toml")[0], 404)
        self.assertEqual(self.call("/api/odometer/save", {"ts": "2099-01-01T10:00", "km": 1})[0], 400)
        for p in ("/", "/app.js", "/app.css", "/healthz"):
            self.assertEqual(self.call(p)[0], 200)


class BackupTest(Base):
    def test_keep(self):
        for d in ("2026-01-01", "2026-01-02", "2026-01-03"):
            self.assertTrue(storage.backup(self.cfg.db_path, self.cfg.backup_dir, d, 2))
        self.assertFalse(storage.backup(self.cfg.db_path, self.cfg.backup_dir, "2026-01-03", 2))
        self.assertEqual(len(os.listdir(self.cfg.backup_dir)), 2)


if __name__ == "__main__":
    unittest.main()
