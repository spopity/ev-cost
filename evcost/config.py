"""Load config.toml and work out the electricity price at a given time."""
import os
import tomllib
from datetime import datetime
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _minutes(hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    if not (0 <= h <= 24 and 0 <= m < 60):
        raise ValueError(f"invalid time {hhmm!r}")
    return (h * 60 + m) % 1440


class Config:
    def __init__(self, d, token_file=""):
        ha, t, w, g = (d.get(k, {}) for k in ("homeassistant", "tariff", "web", "general"))
        self.ha_url = ha["url"].rstrip("/")
        self.entity = ha["charger_entity"]
        # Optional: the car's own odometer and battery level, as {kind: entity}
        self.car = {k: ha[n] for k, n in (("km", "car_odometer_entity"), ("soc", "car_battery_entity")) if ha.get(n)}
        self.poll_s = max(10, float(ha.get("poll_interval_s", 60)))
        self.first_days = float(ha.get("first_import_days", 9))
        self.token_file = token_file
        self.tariff_name = str(t.get("name", "Standard"))
        self.price = float(t["price_per_kwh"])
        self.periods = []
        for p in t.get("periods", []):
            days = {DAYS.index(x.lower()[:3]) for x in p.get("days", DAYS)}
            self.periods.append((str(p.get("name", "")), float(p["price_per_kwh"]), days,
                                 _minutes(p["start"]), _minutes(p["end"])))
        car = d.get("car", {})
        self.battery_kwh = float(car.get("battery_kwh", 54.4))
        self.efficiency = float(car.get("charging_efficiency", 0.88))
        self.host, self.port = w.get("host", "0.0.0.0"), int(w.get("port", 8090))
        self.tz = ZoneInfo(g.get("timezone", "Europe/Bratislava"))
        self.currency, self.locale = g.get("currency", "EUR"), g.get("locale", "sk-SK")
        self.data_dir = g.get("data_dir", "/var/lib/ev-cost")
        self.db_path = os.path.join(self.data_dir, "ev-cost.db")
        self.backup_dir = os.path.join(self.data_dir, "backups")
        self.backup_keep = int(g.get("backup_keep", 14))

    def token(self):
        """Read on every poll, so a new token works without a restart."""
        try:
            with open(self.token_file) as f:
                return f.read().strip()
        except FileNotFoundError:
            return ""

    def price_at(self, ts):
        """Price per kWh at a UTC epoch. The part of a window after midnight belongs to the day it started."""
        now = datetime.fromtimestamp(ts, self.tz)
        minute, wd = now.hour * 60 + now.minute, now.weekday()
        for _, price, days, start, end in self.periods:
            if start == end:
                hit = wd in days
            elif start < end:
                hit = wd in days and start <= minute < end
            else:
                hit = (minute >= start and wd in days) or (minute < end and (wd - 1) % 7 in days)
            if hit:
                return price
        return self.price


def load(path):
    with open(path, "rb") as f:
        return Config(tomllib.load(f), os.path.join(os.path.dirname(os.path.abspath(path)), "token"))
