"""Totals and cost per km.

Cost per km only uses the time between the first and last odometer reading: km from the readings, energy and cost
from charges that started in that time. The battery level at either end is ignored, so it gets accurate over several
charges, not after one.

Odometer readings come from the car and from the form; both are merged into one line of points.
"""
from bisect import bisect_left
from datetime import datetime

SLACK_KM = 50    # the car's reading can be a drive behind its time, so small differences with the form are normal
NEAR_KM = 5      # a battery level belongs to a charge only if the car hadn't driven further than this


def km_at(odo, ts):
    """Odometer at a time between the first and last reading, assuming steady driving between readings."""
    if not odo or not odo[0]["ts"] <= ts <= odo[-1]["ts"]:
        return None
    i = bisect_left(odo, ts, key=lambda x: x["ts"])
    b = odo[i]
    if b["ts"] == ts:
        return b["km"]
    a = odo[i - 1]
    return a["km"] + (b["km"] - a["km"]) * (ts - a["ts"]) / (b["ts"] - a["ts"])


def merge(manual, car):
    """Odometer points that never go down. Typed readings well above a later one from the car get `ignored`."""
    points = [{"ts": t, "km": x["value"]} for x in car for t in sorted({x["ts"], x["last_ts"]})]
    for m in manual:
        later = next((x["value"] for x in car if x["last_ts"] >= m["ts"]), None)
        m["ignored"] = later is not None and m["km"] > later + SLACK_KM
        if not m["ignored"]:
            points.append({"ts": m["ts"], "km": m["km"]})
    points.sort(key=lambda x: (x["ts"], x["km"]))
    top = 0
    for p in points:
        top = p["km"] = max(top, p["km"])
    return points


def battery(x, until, soc, odo):
    """Battery % before and after a charge; None when the car didn't report it, or had driven in between."""
    def near(t0, t1):
        a, b = (odo[-1]["km"] if odo and t >= odo[-1]["ts"] else km_at(odo, t) for t in (t0, t1))
        return a is not None and b is not None and abs(a - b) <= NEAR_KM
    before = next((s for s in reversed(soc) if s["ts"] <= x["start"]), None)
    before = before["value"] if before and near(min(before["last_ts"], x["start"]), x["start"]) else None
    after = None
    if not x["charging"]:
        after = max((s["value"] for s in soc if s["last_ts"] >= x["end"] - 300 and s["ts"] <= min(x["end"] + 43200, until)
                     and near(x["end"], max(s["ts"], x["end"]))), default=None)
        if before is not None and after is not None and after <= before:
            after = None
    return before, after


def stats(charges, odo, expenses, t0, t1):
    inside = [x for x in charges if t0 <= x["start"] < t1]
    extra = sum(x["amount"] for x in expenses if t0 <= x["ts"] < t1)
    r = {"charges": len(inside), "kwh": sum(x["kwh"] for x in inside), "cost": sum(x["cost"] for x in inside),
         "home_kwh": sum(x["kwh"] for x in inside if x["kind"] == "home"), "other": extra,
         "km": None, "kwh_100": None, "cost_100": None, "all_cost_100": None}
    if len(odo) < 2:
        return r
    a, b = max(t0, odo[0]["ts"]), min(t1, odo[-1]["ts"])
    if a >= b:
        return r
    km = km_at(odo, b) - km_at(odo, a)
    r["km"] = km
    used = [x for x in inside if a <= x["start"] < b]
    if km > 0 and used:
        cost = sum(x["cost"] for x in used)
        r["kwh_100"] = sum(x["kwh"] for x in used) / km * 100
        r["cost_100"] = cost / km * 100
        r["all_cost_100"] = (cost + sum(x["amount"] for x in expenses if a <= x["ts"] <= b)) / km * 100
    return r


def rows(c, table, order):
    return [dict(r) for r in c.execute(f"SELECT * FROM {table} WHERE deleted=0 ORDER BY {order}")]


def build(c, tz, now):
    charges, manual, exp = rows(c, "charges", "start"), rows(c, "odometer", "ts"), rows(c, "expenses", "ts")
    car = {k: [dict(r) for r in c.execute("SELECT ts,last_ts,value FROM car WHERE kind=? ORDER BY id", (k,))]
           for k in ("km", "soc")}
    odo = merge(manual, car["km"])
    for x, after in zip(charges, charges[1:] + [None]):
        x["soc_start"], x["soc_end"] = battery(x, after["start"] if after else float("inf"), car["soc"], odo)
    # For the list: every typed reading, and the last one of each day from the car.
    daily = {datetime.fromtimestamp(x["ts"], tz).date(): {"ts": x["ts"], "km": x["value"], "note": "", "source": "car"}
             for x in car["km"]}
    listed = sorted([{**m, "source": "manual"} for m in manual] + list(daily.values()), key=lambda x: x["ts"])
    latest = {k: {"ts": v[-1]["last_ts"], "value": v[-1]["value"]} if v else None for k, v in car.items()}
    first = min([now] + [x["start"] for x in charges] + [x["ts"] for x in odo + exp])
    y, m = (lambda d: (d.year, d.month))(datetime.fromtimestamp(first, tz))
    end = datetime.fromtimestamp(now, tz)
    month = lambda y, m: datetime(y, m, 1, tzinfo=tz).timestamp()  # noqa: E731
    months, years = [], {}
    while (y, m) <= (end.year, end.month):
        ny, nm = (y, m + 1) if m < 12 else (y + 1, 1)
        months.append({"month": f"{y}-{m:02d}", **stats(charges, odo, exp, month(y, m), month(ny, nm))})
        years[y] = {"year": y, **stats(charges, odo, exp, month(y, 1), month(y + 1, 1))}
        y, m = ny, nm
    return {"total": stats(charges, odo, exp, float("-inf"), float("inf")), "months": months[::-1],
            "years": list(years.values())[::-1], "charges": charges[::-1], "odometer": listed[::-1],
            "expenses": exp[::-1], "car": latest}
