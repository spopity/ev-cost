"""Totals and cost per km.

Cost per km uses the energy charged plus what the battery level went down by (or minus what it went up by), between
the first and last time in the period when the car reported both its odometer and battery level. Battery % turn into
kWh at the charger from home charges where the car reported the level before and after, and from the battery size and
a charging efficiency (config) until there is one. Without battery levels (periods before the car was connected), it
falls back to the charges between the first and last odometer reading, which gets accurate only over many charges.

Odometer readings come from the car and from the form; both are merged into one line of points.
"""
from bisect import bisect_left
from datetime import datetime, time, timedelta

SLACK_KM = 50    # the car's reading can be a drive behind its time, so small differences with the form are normal
MIN_KM = 50      # fewer km and a 1 % rounding of the battery level would swing the result too much
MIN_RISE = 10    # battery % a charge must add to measure kWh per %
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


def odometer_at(x, odo, now):
    """Odometer during a charge: the car stands still while charging, so a reading taken during the charge is exact;
    otherwise the last reading before it started. None when the car hadn't reported yet."""
    end = now if x["charging"] else x["end"]
    during = [p["km"] for p in odo if x["start"] <= p["ts"] <= end]
    if during:
        return during[0]
    before = [p["km"] for p in odo if p["ts"] <= x["start"]]
    return before[-1] if before else None


def anchors(soc, odo, charges):
    """Times when both the odometer and battery level are known, outside charging (a charge would be half counted)."""
    busy = [(x["start"] - 60, float("inf") if x["charging"] else x["end"] + 60) if x["source"] == "charger"
            else (x["start"] - 7200, x["start"] + 7200) for x in charges]   # typed times are rough
    out = []
    for s in soc:
        for t in sorted({s["ts"], s["last_ts"]}):
            km = km_at(odo, t)
            if km is not None and not any(a <= t <= b for a, b in busy):
                out.append({"ts": t, "km": km, "soc": s["value"]})
    return out


def kwh_per_pct(charges, battery_kwh, efficiency):
    """kWh at the charger per battery %, measured when possible; also how many charges it comes from."""
    seen = [(x["kwh"], x["soc_end"] - x["soc_start"]) for x in charges if x["source"] == "charger"
            and x["soc_start"] is not None and x["soc_end"] is not None and x["soc_end"] - x["soc_start"] >= MIN_RISE]
    if seen:
        return sum(k for k, _ in seen) / sum(p for _, p in seen), len(seen)
    return battery_kwh / 100 / efficiency, 0


def stats(charges, odo, expenses, t0, t1, ctx=None):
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
    points = [p for p in (ctx or {}).get("anchors", []) if t0 <= p["ts"] < t1]
    if len(points) < 2 or points[-1]["km"] - points[0]["km"] < MIN_KM:
        return r
    a, b = points[0], points[-1]
    km, used = b["km"] - a["km"], [x for x in inside if a["ts"] <= x["start"] < b["ts"]]
    drop = (a["soc"] - b["soc"]) * ctx["kwh_per_pct"]
    kwh = sum(x["kwh"] for x in used) + drop
    if kwh <= 0:
        return r
    r.update(kwh_100=kwh / km * 100, cost_100=None, all_cost_100=None, battery=True)
    if ctx["price"] is not None:
        cost = sum(x["cost"] for x in used) + drop * ctx["price"]
        r["cost_100"] = cost / km * 100
        r["all_cost_100"] = (cost + sum(x["amount"] for x in expenses if a["ts"] <= x["ts"] <= b["ts"])) / km * 100
    return r


def drive_cost(km, cost_100):
    """What the km driven cost in electricity at the overall cost per km. Charges come in lumps (a week with no charge
    would cost nothing), so this spreads them over the km instead."""
    return None if km is None or cost_100 is None else km * cost_100 / 100


def rows(c, table, order):
    return [dict(r) for r in c.execute(f"SELECT * FROM {table} WHERE deleted=0 ORDER BY {order}")]


def build(c, tz, now, price=None, battery_kwh=54.4, efficiency=0.88):
    """`price` per kWh values battery energy when there are no charges yet to average."""
    charges, manual, exp = rows(c, "charges", "start"), rows(c, "odometer", "ts"), rows(c, "expenses", "ts")
    car = {k: [dict(r) for r in c.execute("SELECT ts,last_ts,value FROM car WHERE kind=? ORDER BY id", (k,))]
           for k in ("km", "soc")}
    odo = merge(manual, car["km"])
    for x, after in zip(charges, charges[1:] + [None]):
        x["soc_start"], x["soc_end"] = battery(x, after["start"] if after else float("inf"), car["soc"], odo)
    prev = None
    for x in charges:   # oldest first
        x["odometer"] = odometer_at(x, odo, now)
        x["km_since"] = x["odometer"] - prev if x["odometer"] is not None and prev is not None else None
        prev = x["odometer"]
    per_pct, measured = kwh_per_pct(charges, battery_kwh, efficiency)
    kwh = sum(x["kwh"] for x in charges)
    ctx = {"anchors": anchors(car["soc"], odo, charges), "kwh_per_pct": per_pct,
           "price": sum(x["cost"] for x in charges) / kwh if kwh else price}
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
        months.append({"month": f"{y}-{m:02d}", **stats(charges, odo, exp, month(y, m), month(ny, nm), ctx)})
        years[y] = {"year": y, **stats(charges, odo, exp, month(y, 1), month(y + 1, 1), ctx)}
        y, m = ny, nm
    weeks, day = [], datetime.fromtimestamp(first, tz).date()
    day -= timedelta(days=day.weekday())   # weeks start on Monday
    while day <= end.date():
        nxt = day + timedelta(days=7)
        t0, t1 = (datetime.combine(d, time(), tz).timestamp() for d in (day, nxt))
        weeks.append({"week": f"{day.isocalendar()[0]}-W{day.isocalendar()[1]:02d}", "from": day.isoformat(),
                      "to": (nxt - timedelta(days=1)).isoformat(), **stats(charges, odo, exp, t0, t1, ctx)})
        day = nxt
    total = stats(charges, odo, exp, float("-inf"), float("inf"), ctx)
    for r in [total] + months + weeks + list(years.values()):
        r["drive_cost"] = drive_cost(r["km"], total["cost_100"])
    return {"total": total, "weeks": weeks[::-1],
            "kwh_per_pct": per_pct, "kwh_per_pct_from": measured, "months": months[::-1],
            "years": list(years.values())[::-1], "charges": charges[::-1], "odometer": listed[::-1],
            "expenses": exp[::-1], "car": latest}
