#!/usr/bin/env python3
"""firms_fetch.py - variable-region NASA FIRMS active-fire fetch, cache, and text readout.
Python 3 stdlib only. Network only in fetch mode; cache and --from-csv modes run offline.
written by: Claude (claude-opus-5-5) · fire-heat rebuild · 2026-12-07 · co-authored, CC0

Rebuild of the 2026-06-01 design (chat "Casual greeting exchange": firms_fetch.py for the operator kit;
the saved copy is on a packed computer, UNKNOWN when recoverable). Updated with what gods-eye-view-fork
learned running FIRMS live (src/data/firmsCsv.js, vite.config.js firmsProxy, 89ce98d):
  - three VIIRS NRT sources merged (NOAA-20, NOAA-21, SNPP), fetched one after another, never in parallel
  - days=1 means "current UTC day" (near empty after 00:00 UTC): fetch 2 days, clamp to the trailing window
  - acq_time is not zero-padded ("45" = 00:45 UTC)
  - VIIRS confidence is categorical (l / n / h), kept raw
  - FIRMS errors come back as HTML or plain text ("Invalid MAP_KEY"), never CSV: such a body is NO DATA,
    not "no fires"
  - the URL carries the key: never printed or logged

FAIL CLOSED (Nexus critical rule 6). These states are kept apart and never collapse into each other:
  DETECTIONS                 sources answered; heat detections in the window
  NO_DETECTIONS_IN_WINDOW    sources answered; zero detections. NOT a finding of no fire (see SCOPE)
  NO_DATA                    reason: NO_KEY / UPSTREAM_ERROR / NO_CACHE / CACHE_EXPIRED / NOT_CSV / UNPARSEABLE_TIMES
                             (a good header over unreadable rows is NOT_CSV; Kimi JinnZ2 WO-X35 D-a, D-b, D-c)
A partial answer (some sources failed) carries sources_failed; it never reads as complete.

SCOPE (printed with every readout): satellite point detections, not perimeters. Each satellite passes about
twice a day; small, cool, low or cloud-covered fires are missed; NRT latency ~3 h. Complements perimeter maps
(NIFC) and what is seen from the road; replaces neither. No parcel-level or regulatory determination.

usage
  HOME / WIFI (shift start):  python3 firms_fetch.py fetch DRIFTLESS [--days 3]
  ROAD (offline, one tap):    python3 firms_fetch.py cache DRIFTLESS
  any box:                    python3 firms_fetch.py fetch --bbox W,S,E,N --name US41
  offline test:               python3 firms_fetch.py csv FILE.csv [--now ISO]
  key: env FIRMS_MAP_KEY, or one line in ~/.firms_key   (free: https://firms.modaps.eosdis.nasa.gov/api/map_key/)
exit: 0 data state (DETECTIONS or NO_DETECTIONS_IN_WINDOW); 3 NO_DATA; 2 usage error
"""
import argparse
import csv
import io
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

SOURCES = ("VIIRS_NOAA20_NRT", "VIIRS_NOAA21_NRT", "VIIRS_SNPP_NRT")
CACHE = os.path.expanduser(os.environ.get("FIRE_CACHE", "~/fire_cache"))
HOUR = 3600.0
FORWARD_SLACK_H = 2.0      # upstream / local clock skew (gods-eye-view firmsCsv.js)
MAX_DAYS = 5               # FIRMS area API day range for NRT
REQUIRED = ("latitude", "longitude", "acq_date", "acq_time", "confidence", "frp")
SCOPE = ("satellite point detections, not perimeters; ~2 passes/day per satellite; small, cool, low or "
         "cloud-covered fires missed; NRT latency ~3 h. A zero is not a finding of no fire.")

# ---- REGIONS: west, south, east, north (lon/lat). From the 2026-06-01 design, unchanged. -----------------
# add the corridors you run, one line each, or pass --bbox for a one-off box.
REGIONS = {
    "MARQUETTE":  (-88.6, 46.0, -87.0, 47.0),   # Upper MI
    "IRONMTN":    (-88.4, 45.6, -87.6, 46.2),   # Iron Mountain / WI border
    "DRIFTLESS":  (-91.6, 42.6, -90.0, 44.2),   # SW WI / NE IA
    "SUPERIOR":   (-92.8, 46.4, -90.5, 47.9),   # NW MN / Lake Superior
    "TWINCITIES": (-94.0, 44.5, -92.5, 45.5),   # metro corridor
}


# ---- parse -----------------------------------------------------------------------------------------------
def is_likely_csv(text):
    """FIRMS error bodies are HTML or text, never CSV. True only if the first line holds the header fields."""
    if not isinstance(text, str):
        return False
    t = text.lstrip()
    if not t or t[0] == "<":
        return False
    head = [f.strip() for f in t.split("\n", 1)[0].strip().lower().split(",")]
    return all(r in head for r in REQUIRED)


def acq_epoch(acq_date, acq_time):
    """'2026-06-01' + unpadded HHMM UTC ('45' -> 00:45) -> epoch seconds, or None."""
    t = str(acq_time or "").strip()
    if not t.isdigit() or len(t) > 4:
        return None
    t = t.zfill(4)
    try:
        dt = datetime.strptime(f"{acq_date} {t}", "%Y-%m-%d %H%M").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return dt.timestamp()


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


class Points(list):
    """Parsed points plus how many data rows were dropped (Kimi WO-X35 D-a)."""
    rows_total = 0
    rows_dropped = 0


def parse(text):
    """CSV -> Points, or None when the body is not FIRMS CSV (an upstream error, not zero fires). A body whose header
    is right but whose every data row is unreadable ("Invalid MAP_KEY" under a good header) is also None."""
    if not is_likely_csv(text):
        return None
    pts = Points()
    for row in csv.DictReader(io.StringIO(text.lstrip())):
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        if any((v or "").strip().lower().startswith("written by:") for v in row.values() if isinstance(v, str)):
            continue        # a signature line kept in a test fixture is not a data row
        pts.rows_total += 1
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if isinstance(v, str)}
        lat, lon = _num(row.get("latitude")), _num(row.get("longitude"))
        if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
            pts.rows_dropped += 1
            continue        # blank or out-of-range position dropped, never read as 0 (gods-eye-view 8b68ff8)
        pts.append({
            "lat": lat, "lon": lon,
            "frp": _num(row.get("frp")),                                   # MW; None stays None, never 0
            "briK": _num(row.get("bright_ti4") or row.get("brightness")),  # K
            "date": row.get("acq_date", ""), "time": row.get("acq_time", ""),
            "t": acq_epoch(row.get("acq_date", ""), row.get("acq_time", "")),
            "conf": row.get("confidence", ""),                             # VIIRS: l / n / h, raw
            "daynight": row.get("daynight", ""),
            "satellite": row.get("satellite", ""),
        })
    if pts.rows_total and not pts:
        return None         # rows present, none readable: an upstream failure, not zero fires
    return pts


def in_window(pts, now, hours):
    lo, hi = now - hours * HOUR, now + FORWARD_SLACK_H * HOUR
    return [p for p in pts if p["t"] is not None and lo <= p["t"] <= hi]


def in_bbox(pts, bbox):
    w, s, e, n = bbox
    return [p for p in pts if w <= p["lon"] <= e and s <= p["lat"] <= n]


# ---- shape -----------------------------------------------------------------------------------------------
def km(a, b):
    R = 6371.0
    dlat, dlon = math.radians(b["lat"] - a["lat"]), math.radians(b["lon"] - a["lon"])
    h = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(a["lat"])) * math.cos(math.radians(b["lat"])) * math.sin(dlon / 2) ** 2)
    return 2 * R * math.asin(math.sqrt(min(1.0, h)))


def cluster(pts, radius_km=3.0):
    """Greedy grouping against each group's first point (2026-06-01 design). A chain of detections longer
    than the radius splits into several groups: read neighbouring groups together."""
    groups, used = [], [False] * len(pts)
    for i, p in enumerate(pts):
        if used[i]:
            continue
        g, used[i] = [p], True
        for j in range(i + 1, len(pts)):
            if not used[j] and km(p, pts[j]) <= radius_km:
                g.append(pts[j])
                used[j] = True
        groups.append(g)
    return groups


def centroid(g):
    return (sum(p["lat"] for p in g) / len(g), sum(p["lon"] for p in g) / len(g))


def drift(g):
    """Centroid of the latest UTC day minus the earliest. Needs 2+ days of detections, else None (VOID).
    A centroid shift mixes spread with where each pass happened to see heat: a crude vector, not a rate."""
    dates = sorted({p["date"] for p in g if p["date"]})
    if len(dates) < 2:
        return None
    c0 = centroid([p for p in g if p["date"] == dates[0]])
    c1 = centroid([p for p in g if p["date"] == dates[-1]])
    dn = km({"lat": c0[0], "lon": c0[1]}, {"lat": c1[0], "lon": c0[1]}) * (1 if c1[0] >= c0[0] else -1)
    de = km({"lat": c0[0], "lon": c0[1]}, {"lat": c0[0], "lon": c1[1]}) * (1 if c1[1] >= c0[1] else -1)
    bearing = (math.degrees(math.atan2(de, dn)) + 360) % 360 if (dn or de) else None
    return {"north_km": round(dn, 2), "east_km": round(de, 2),
            "toward_deg": None if bearing is None else round(bearing), "from_date": dates[0],
            "to_date": dates[-1]}


def _iso(t):
    return None if t is None else datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _max(vals):
    vals = [v for v in vals if v is not None]
    return round(max(vals), 1) if vals else None


def readout(name, bbox, pts, sources, fetched_at, now, hours, radius_km=3.0):
    boxed = in_bbox(pts, bbox)
    unclocked = sum(1 for p in boxed if p["t"] is None)
    if boxed and unclocked == len(boxed):
        # every detection in the box has a time that does not parse: unknown, not "no detections" (Kimi WO-X35 D-c)
        return no_data(name, "UNPARSEABLE_TIMES", f"{unclocked} rows in the box, none with a readable acq_date/acq_time")
    win = in_bbox(in_window(pts, now, hours), bbox)
    failed = [s["source"] for s in sources if not s["ok"]]
    base = {"region": name, "bbox": list(bbox), "window_hours": hours,
            "fetched_at": _iso(fetched_at), "data_age_hours": round((now - fetched_at) / HOUR, 1),
            "sources_ok": [s["source"] for s in sources if s["ok"]], "sources_failed": failed,
            "rows_unclocked": unclocked, "rows_dropped": getattr(pts, "rows_dropped", 0),
            "scope": SCOPE}
    if not win:
        return {"state": "NO_DETECTIONS_IN_WINDOW", **base, "fire_count": 0}
    fires = []
    groups = sorted(cluster(win, radius_km), key=lambda g: -(_max(p["frp"] for p in g) or 0))
    for k, g in enumerate(groups, 1):
        c = centroid(g)
        frps = [p["frp"] for p in g if p["frp"] is not None]
        fires.append({
            "id": f"{name}_{k}",
            "centroid": [round(c[0], 5), round(c[1], 5)],
            "n_detections": len(g),
            "frp_max_MW": _max(frps),
            "frp_sum_MW": round(sum(frps), 1) if frps else None,
            "briK_max": _max(p["briK"] for p in g),
            "confidence": sorted({p["conf"] for p in g if p["conf"]}),
            "latest_utc": _iso(max(p["t"] for p in g)),
            "night_detections": sum(1 for p in g if p["daynight"] == "N"),
            "spread_vec": drift(g),
        })
    return {"state": "DETECTIONS", **base, "fire_count": len(fires), "fires": fires}


def no_data(name, reason, detail=""):
    return {"state": "NO_DATA", "region": name, "reason": reason, "detail": detail,
            "read_as": "unknown: no reading, not low risk", "scope": SCOPE}


# ---- network + cache -------------------------------------------------------------------------------------
def map_key():
    k = os.environ.get("FIRMS_MAP_KEY", "").strip()
    if not k:
        p = os.path.expanduser("~/.firms_key")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                k = fh.read().strip()
    return k


def fetch_source(key, source, bbox, days, opener=urllib.request.urlopen):
    area = ",".join(str(x) for x in bbox)
    url = f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{source}/{area}/{days}"
    req = urllib.request.Request(url, headers={"User-Agent": "nexus-fire-heat-toolkit"})
    with opener(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def fetch_all(key, bbox, days, opener=urllib.request.urlopen):
    """Sources one after another (quota courtesy). Returns (points, sources); points None if all failed."""
    pts, sources = [], []
    for s in SOURCES:
        try:
            got = parse(fetch_source(key, s, bbox, days, opener))
            if got is None:
                sources.append({"source": s, "ok": False, "why": "NOT_CSV_OR_UNREADABLE_ROWS"})
                continue
            pts.extend(got)
            sources.append({"source": s, "ok": True, "count": len(got)})
        except (urllib.error.URLError, OSError, ValueError) as e:   # message only: the URL holds the key
            sources.append({"source": s, "ok": False, "why": type(e).__name__})
    return (pts if any(s["ok"] for s in sources) else None), sources


def cache_path(name):
    return os.path.join(CACHE, f"fire_{name}.json")


def cache_write(name, bbox, pts, sources, at):
    os.makedirs(CACHE, exist_ok=True)
    p = cache_path(name)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"name": name, "bbox": list(bbox), "at": at, "sources": sources, "points": pts}, fh)
    os.replace(tmp, p)
    return p


def cache_read(name):
    p = cache_path(name)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def window_hours(days):
    return 24.0 if days <= 2 else 24.0 * days


# ---- modes -----------------------------------------------------------------------------------------------
def run_fetch(name, bbox, days, now=None, opener=urllib.request.urlopen, key=None):
    key = map_key() if key is None else key
    if not key:
        return no_data(name, "NO_KEY", "set FIRMS_MAP_KEY or ~/.firms_key")
    fetch_days = max(2, min(MAX_DAYS, days))
    pts, sources = fetch_all(key, bbox, fetch_days, opener)
    now = time.time() if now is None else now
    if pts is None:
        return no_data(name, "UPSTREAM_ERROR", "; ".join(f"{s['source']}:{s['why']}" for s in sources))
    cache_write(name, bbox, pts, sources, now)
    return readout(name, bbox, pts, sources, now, now, window_hours(days))


def run_cache(name, days, now=None):
    c = cache_read(name)
    if c is None:
        return no_data(name, "NO_CACHE", "run fetch on wifi first")
    now = time.time() if now is None else now
    hours = window_hours(days)
    if now - c["at"] > hours * HOUR:
        return no_data(name, "CACHE_EXPIRED", f"cache from {_iso(c['at'])}, older than the {hours:.0f} h window")
    return readout(name, tuple(c["bbox"]), c["points"], c["sources"], c["at"], now, hours)


def run_csv(path, name, bbox, days, now=None):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    pts = parse(text)
    if pts is None:
        return no_data(name, "NOT_CSV", "body is not FIRMS CSV, or every data row is unreadable (an error page?)")
    now = time.time() if now is None else now
    src = [{"source": os.path.basename(path), "ok": True, "count": len(pts)}]
    return readout(name, bbox, pts, src, now, now, window_hours(days))


def _bbox(s):
    w, so, e, n = (float(x) for x in s.split(","))
    if not (w < e and so < n and -180 <= w <= 180 and -180 <= e <= 180 and -90 <= so <= 90 and -90 <= n <= 90):
        raise ValueError("bbox is W,S,E,N with W<E, S<N")
    return (w, so, e, n)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=["fetch", "cache", "csv", "regions"])
    ap.add_argument("target", nargs="?", help="region name (fetch/cache) or CSV file (csv)")
    ap.add_argument("--bbox", help="W,S,E,N; needs --name")
    ap.add_argument("--name", help="cache name for a --bbox box")
    ap.add_argument("--days", type=int, default=1, help=f"1..{MAX_DAYS}; 1-2 = trailing 24 h")
    ap.add_argument("--now", help="ISO UTC time for csv mode (tests, replays)")
    ap.add_argument("--radius-km", type=float, default=3.0)
    a = ap.parse_args(argv)
    if a.mode == "regions":
        for k, v in REGIONS.items():
            print(f"{k:11} {v}")
        return 0
    if not 1 <= a.days <= MAX_DAYS:
        ap.error(f"--days 1..{MAX_DAYS}")
    try:
        if a.bbox:
            bbox, name = _bbox(a.bbox), (a.name or "").upper()
            if not name:
                ap.error("--bbox needs --name")
        elif a.mode == "csv":
            name, bbox = "CSV", (-180.0, -90.0, 180.0, 90.0)
        else:
            name = (a.target or "").upper()
            if name not in REGIONS:
                ap.error(f"unknown region {name!r}; see 'regions' or use --bbox")
            bbox = REGIONS[name]
    except ValueError as e:
        ap.error(str(e))
    now = None
    if a.now:
        now = datetime.fromisoformat(a.now.replace("Z", "+00:00")).timestamp()
    if a.mode == "fetch":
        r = run_fetch(name, bbox, a.days)
    elif a.mode == "cache":
        r = run_cache(name, a.days, now)
    else:
        if not a.target:
            ap.error("csv mode needs a file")
        r = run_csv(a.target, name if a.bbox else "CSV", bbox, a.days, now)
    print(json.dumps(r, indent=1))
    return 3 if r["state"] == "NO_DATA" else 0


if __name__ == "__main__":
    sys.exit(main())
