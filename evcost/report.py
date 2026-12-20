"""Totals and cost per km.

Cost per km only uses the time between the first and last odometer reading: km from the readings, energy and cost
from charges that started in that time. The battery level at either end is ignored, so it gets accurate over several
charges, not after one.
"""
from datetime import datetime


def km_at(odo, ts):
    """Odometer at a time between the first and last reading, assuming steady driving between readings."""
    for a, b in zip(odo, odo[1:]):
        if a["ts"] <= ts <= b["ts"]:
            return a["km"] + (b["km"] - a["km"]) * ((ts - a["ts"]) / (b["ts"] - a["ts"]) if b["ts"] > a["ts"] else 1)
    return None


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
    charges, odo, exp = rows(c, "charges", "start"), rows(c, "odometer", "ts"), rows(c, "expenses", "ts")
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
            "years": list(years.values())[::-1], "charges": charges[::-1], "odometer": odo[::-1],
            "expenses": exp[::-1]}
