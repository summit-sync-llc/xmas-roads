#!/usr/bin/env python3
"""Road trip page for the Whidbey Island -> Schweitzer drive (Dec 27) and back (Dec 30).

Pulls weather models (Open-Meteo), ensembles (Open-Meteo ensemble API), NWS forecasts and alerts,
and live WSDOT pass reports, cameras and road alerts, then writes one static index.html.
Standard library only. Every source is optional: if one fails, its section says so and the rest still builds.
"""
import datetime as dt
import html
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
OUT_DIR = os.environ.get("OUT_DIR", "site")
UA = "xmas-roads-trip-page (github.com/summit-sync-llc)"
NOW = dt.datetime.now(PT)
if os.environ.get("FAKE_NOW"):  # for testing how the page looks on other days
    NOW = dt.datetime.fromisoformat(os.environ["FAKE_NOW"]).replace(tzinfo=PT)
TODAY = NOW.date()

GO_DAY = dt.date(2026, 12, 27)
BACK_DAY = dt.date(2026, 12, 30)
GO_ALTS = [dt.date(2026, 12, 26), dt.date(2026, 12, 28)]
BACK_ALTS = [dt.date(2026, 12, 29), dt.date(2026, 12, 31)]

# ---------------------------------------------------------------------------------------------
# The route. Miles and minutes are our own estimates of plain driving time from north Whidbey with
# no stops and no traffic. They are labelled as estimates on the page.
#   key, name shown, lat, lon, elevation ft, miles from north Whidbey, minutes from north Whidbey, kind
# kind: "pass" = mountain pass, "high" = high open ground (wind, blowing snow), "town", "mtn"
# ---------------------------------------------------------------------------------------------
I90 = [
    ("deception", "Deception Pass Bridge", 48.406, -122.645, 180, 9, 15, "town"),
    ("burlington", "I-5 at Burlington", 48.475, -122.335, 40, 30, 40, "town"),
    ("everett", "I-5 / I-405 through Everett and Bellevue", 47.85, -122.21, 300, 62, 75, "town"),
    ("northbend", "North Bend (bottom of the pass)", 47.495, -121.786, 450, 115, 135, "town"),
    ("snoqualmie", "Snoqualmie Pass (top)", 47.424, -121.413, 3022, 138, 160, "pass"),
    ("cleelum", "Cle Elum", 47.195, -120.94, 1900, 168, 188, "town"),
    ("ryegrass", "Ryegrass Summit and the Vantage Bridge", 46.94, -120.15, 2500, 210, 228, "high"),
    ("moseslake", "Moses Lake", 47.11, -119.28, 1100, 253, 266, "high"),
    ("ritzville", "Ritzville", 47.127, -118.38, 1800, 303, 312, "high"),
    ("spokane", "Spokane", 47.659, -117.425, 1900, 360, 365, "town"),
    ("cda", "Coeur d'Alene (turn north on US-95)", 47.70, -116.78, 2180, 393, 397, "town"),
    ("sandpoint", "Sandpoint (Long Bridge)", 48.26, -116.55, 2100, 438, 448, "town"),
    ("schweitzer", "Schweitzer Mountain Road (up to the village)", 48.3676, -116.623, 4700, 449, 475, "mtn"),
]
TOTAL_MIN = I90[-1][6]
TOTAL_MILES = I90[-1][5]
STOP_MIN = 45  # gas, lunch, stretch: added to every trip estimate
PASS_KEYS = {"snoqualmie"}

MODELS = ["ecmwf_ifs025", "gfs_global", "gem_global", "icon_global"]
MODEL_NAMES = {"ecmwf_ifs025": "European", "gfs_global": "American", "gem_global": "Canadian", "icon_global": "German"}

LEVELS = [
    ("good", "Looks good", "#15803d", "Normal winter driving. Roads should be bare or wet."),
    ("care", "Use extra care", "#b45309", "Some slick spots, light snow or wind are possible. Slow down and leave space."),
    ("winter", "Snowy roads likely", "#c2410c", "Expect snow on the road. Traction tires or chains may be required on the pass."),
    ("bad", "Think about waiting", "#b91c1c", "Heavy snow, ice or strong wind. The pass could close. A different day may be safer."),
]

errors = []


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def get_json(url, tries=4, timeout=40):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/geo+json, application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 + 3 * i)
    raise RuntimeError(f"{url[:90]}... failed: {last}")


def esc(s):
    return html.escape(str(s), quote=True)


# ---------------------------------------------------------------------------------------------
# Weather models
# ---------------------------------------------------------------------------------------------
POINTS = I90


def fetch_models():
    """Returns {key: {model: {iso_hour: dict(t, snow, precip, code, gust)}}}"""
    lats = ",".join(str(p[2]) for p in POINTS)
    lons = ",".join(str(p[3]) for p in POINTS)
    elev = ",".join(str(round(p[4] * 0.3048)) for p in POINTS)
    start = max(GO_ALTS[0] - dt.timedelta(days=1), TODAY - dt.timedelta(days=1)).isoformat()
    end = min(BACK_ALTS[-1], TODAY + dt.timedelta(days=15))
    q = dict(latitude=lats, longitude=lons, elevation=elev,
             hourly="temperature_2m,snowfall,precipitation,rain,weather_code,wind_gusts_10m",
             models=",".join(MODELS), timezone="America/Los_Angeles",
             start_date=start, end_date=end.isoformat(),
             temperature_unit="fahrenheit", wind_speed_unit="mph", precipitation_unit="inch")
    data = get_json("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q))
    if isinstance(data, dict):
        data = [data]
    out = {}
    for p, loc in zip(POINTS, data):
        h = loc["hourly"]
        per = {}
        for m in MODELS:
            series = {}
            for i, t in enumerate(h["time"]):
                v = lambda var: (h.get(f"{var}_{m}") or [None] * len(h["time"]))[i]
                if v("temperature_2m") is None:
                    continue
                series[t] = dict(t=v("temperature_2m"), snow=v("snowfall") or 0.0, precip=v("precipitation") or 0.0,
                                 rain=v("rain") or 0.0, code=v("weather_code") or 0, gust=v("wind_gusts_10m") or 0.0)
            if series:
                per[m] = series
        out[p[0]] = per
    return out


SNOW_KEYS = ["snoqualmie", "ryegrass", "spokane", "sandpoint", "schweitzer"]
SNOW_LABELS = {"snoqualmie": "Snoqualmie Pass", "ryegrass": "Ellensburg to Vantage", "spokane": "Spokane",
               "sandpoint": "Sandpoint (town)", "schweitzer": "Schweitzer village"}


def fetch_ensemble():
    """Ensemble members (European 51 + American 31): {key: {member: {iso_hour: snow_in}}}"""
    pts = [p for p in POINTS if p[0] in SNOW_KEYS]
    q = dict(latitude=",".join(str(p[2]) for p in pts), longitude=",".join(str(p[3]) for p in pts),
             elevation=",".join(str(round(p[4] * 0.3048)) for p in pts),
             hourly="snowfall", models="ecmwf_ifs025,gfs05", timezone="America/Los_Angeles",
             start_date=TODAY.isoformat(), end_date=min(BACK_ALTS[-1], TODAY + dt.timedelta(days=14)).isoformat(),
             precipitation_unit="inch")
    data = get_json("https://ensemble-api.open-meteo.com/v1/ensemble?" + urllib.parse.urlencode(q))
    if isinstance(data, dict):
        data = [data]
    out = {}
    for p, loc in zip(pts, data):
        h = loc["hourly"]
        members = {}
        for k, vals in h.items():
            if not k.startswith("snowfall"):
                continue
            s = {t: v for t, v in zip(h["time"], vals) if v is not None}
            if s:
                members[k] = s
        out[p[0]] = members
    return out


def fetch_totals():
    """Deterministic American (GFS) and European totals from now: water and snow. Used to explain online snow maps."""
    pts = [p for p in POINTS if p[0] in SNOW_KEYS]
    q = dict(latitude=",".join(str(p[2]) for p in pts), longitude=",".join(str(p[3]) for p in pts),
             elevation=",".join(str(round(p[4] * 0.3048)) for p in pts),
             hourly="snowfall,precipitation", models="gfs_global,ecmwf_ifs025", timezone="America/Los_Angeles",
             start_date=TODAY.isoformat(), end_date=min(BACK_ALTS[-1], TODAY + dt.timedelta(days=15)).isoformat(),
             precipitation_unit="inch")
    data = get_json("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q))
    if isinstance(data, dict):
        data = [data]
    now_k = NOW.strftime("%Y-%m-%dT%H:00")
    end_k = dt.datetime.combine(BACK_DAY, dt.time(18)).strftime("%Y-%m-%dT%H:00")
    out = {}
    for p, loc in zip(pts, data):
        h = loc["hourly"]
        r = {}
        for m in ("gfs_global", "ecmwf_ifs025"):
            sn = h.get(f"snowfall_{m}") or []
            pr = h.get(f"precipitation_{m}") or []
            pairs = [(t, a, b) for t, a, b in zip(h["time"], sn, pr) if now_k <= t <= end_k]
            if pairs and pairs[-1][0] >= end_k[:10]:
                r[m] = dict(snow=sum(a or 0 for _, a, _ in pairs), water=sum(b or 0 for _, _, b in pairs))
        out[p[0]] = r
    return out


def ens_window(ens, key, start, end):
    """Low / typical / high (10th, 50th, 90th percentile) snow in inches between two datetimes."""
    mem = ens.get(key) or {}
    ks = []
    t = start.replace(minute=0, second=0, microsecond=0)
    while t < end:
        ks.append(t.strftime("%Y-%m-%dT%H:00"))
        t += dt.timedelta(hours=1)
    tots = []
    for series in mem.values():
        if ks and ks[-1] in series and ks[0] in series:
            tots.append(sum(series.get(k) or 0 for k in ks))
    if len(tots) < 10:
        return None
    tots.sort()
    q = lambda f: tots[min(len(tots) - 1, int(f * len(tots)))]
    return dict(lo=q(0.1), mid=q(0.5), hi=q(0.9), n=len(tots))


SNOW_WORDS = [
    (0.5, "little or none", "Roads wet or dry."),
    (2, "light", "A dusting to a couple of inches. Plows keep up on I-90, some slush."),
    (5, "moderate", "Snowy patches on the road and slower traffic, often 35 to 45 mph."),
    (10, "heavy", "Snow-covered road likely. Traction tires or chains likely on the pass."),
    (999, "very heavy", "Delays likely, and the pass may close for a while."),
]


def snow_words(x):
    for lim, word, txt in SNOW_WORDS:
        if x < lim:
            return word, txt
    return SNOW_WORDS[-1][1:]


def fmt_in(x):
    if x < 0.5:
        return "0"
    return f"{x:.0f}" if x >= 3 else f"{x:.1f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------------------------------------
# Turning weather into plain-language road risk
# ---------------------------------------------------------------------------------------------
def hour_level(w, prev6_precip, kind):
    """0 good, 1 care, 2 winter, 3 bad, plus the reasons in plain words."""
    lvl, why = 0, []
    t, snow, gust, code = w["t"], w["snow"], w["gust"], int(w["code"] or 0)
    freezing_rain = code in (56, 57, 66, 67) or (w["rain"] >= 0.03 and t <= 30 and snow < 0.05)
    if freezing_rain:
        lvl, why = 3, ["freezing rain (ice on the road)"]
    if snow >= 1.0:
        lvl = max(lvl, 3); why.append("heavy snow")
    elif snow >= 0.3:
        lvl = max(lvl, 2); why.append("steady snow")
    elif snow >= 0.05:
        lvl = max(lvl, 1); why.append("light snow")
    if gust >= 60:
        lvl = max(lvl, 3); why.append(f"very strong wind gusts near {round(gust)} mph")
    elif gust >= 45 or (gust >= 35 and kind == "high" and snow >= 0.05):
        lvl = max(lvl, 2 if kind in ("high", "pass") else 1); why.append(f"strong wind gusts near {round(gust)} mph")
    elif gust >= 35:
        lvl = max(lvl, 1); why.append("gusty wind")
    if t <= 33 and prev6_precip >= 0.02 and snow < 0.05 and not freezing_rain:
        lvl = max(lvl, 1); why.append("icy spots possible")
    elif t <= 28 and snow < 0.05 and not why:
        lvl = max(lvl, 1 if kind in ("pass", "mtn") else 0)
        if kind in ("pass", "mtn"):
            why.append("cold, watch for ice")
    if code in (45, 48) and lvl < 1:
        lvl = 1; why.append("fog")
    return lvl, why


def window_level(series, when, kind, half=1):
    """Worst level within +-half hours of `when` for one model. None if the model has no data."""
    worst, reasons, temps, snow = None, [], [], 0.0
    for dh in range(-half, half + 1):
        t = (when + dt.timedelta(hours=dh)).replace(minute=0)
        k = t.strftime("%Y-%m-%dT%H:00")
        w = series.get(k)
        if not w:
            continue
        prev = sum((series.get((t - dt.timedelta(hours=j)).strftime("%Y-%m-%dT%H:00")) or {}).get("precip", 0) for j in range(1, 7))
        lvl, why = hour_level(w, prev, kind)
        temps.append(w["t"])
        snow += w["snow"]
        if worst is None or lvl > worst:
            worst = lvl
        for r in why:
            if r not in reasons:
                reasons.append(r)
    if worst is None:
        return None
    return dict(level=worst, why=reasons, temp=statistics.mean(temps), snow=snow)


def point_outlook(models_for_point, when, kind):
    """Combine models at one point and time. Returns level (median, rounded up), spread, temp, reasons."""
    per = {}
    for m, series in models_for_point.items():
        r = window_level(series, when, kind)
        if r:
            per[m] = r
    if not per:
        return None
    lv = sorted(r["level"] for r in per.values())
    med = int(math.floor(statistics.mean(lv) + 0.5))  # rounded mean, halves round up (toward caution)
    reasons = []
    same = [r for r in per.values() if r["level"] == med]
    src = same if same else sorted(per.values(), key=lambda r: -r["level"])[:1]
    for r in src:
        for w in r["why"]:
            if "wind" in w and any("wind" in x for x in reasons):
                continue
            if w not in reasons:
                reasons.append(w)
    if reasons and not same:
        reasons = ["some forecasts show " + " or ".join(reasons[:2])]
    return dict(level=med, lo=lv[0], hi=lv[-1], n=len(per), models=sorted(per),
                temp=statistics.mean(r["temp"] for r in per.values()),
                snow=statistics.median(r["snow"] for r in per.values()), why=reasons[:2])


def sun_times(day, lat=47.4, lon=-119.5):
    """Approximate sunrise/sunset in Pacific time (good to a few minutes)."""
    n = day.timetuple().tm_yday
    decl = math.radians(23.44) * math.sin(2 * math.pi * (284 + n) / 365)
    ha = math.degrees(math.acos(-math.tan(math.radians(lat)) * math.tan(decl)))
    b = 2 * math.pi * (n - 81) / 364
    eot = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    noon_utc_min = 720 - 4 * lon - eot
    off = dt.datetime.combine(day, dt.time(12), PT).utcoffset().total_seconds() / 60
    rise = noon_utc_min - 4 * ha + off
    sett = noon_utc_min + 4 * ha + off
    mk = lambda m: dt.datetime.combine(day, dt.time(0), PT) + dt.timedelta(minutes=m)
    return mk(rise), mk(sett)


def route_for(direction, via="I90"):
    """Ordered stops with minutes from departure. direction 'go' (north Whidbey->Schweitzer) or 'back'."""
    stops = list(I90)
    if direction == "go":
        return [(s, s[6]) for s in stops]
    total = stops[-1][6]
    return [(s, total - s[6]) for s in reversed(stops)]


def plan_trip(models, day, direction, via="I90", depart_hours=None):
    """Try several departure times and pick the safest one that keeps the pass in daylight."""
    stops = route_for(direction, via)
    end = stops[-1][0]
    rise, sett = sun_times(day, end[2], end[3])
    if depart_hours is None:
        if (day - TODAY).days > 4:
            # Too early to time the weather: use the plan that keeps passes and the mountain road in daylight.
            depart_hours = [6.5] if direction == "go" else [8]
        else:
            depart_hours = [5, 5.5, 6, 6.5, 7, 7.5, 8, 9, 10] if direction == "go" else [6, 7, 7.5, 8, 8.5, 9, 10, 11]
    if day == TODAY:
        soon = NOW.hour + NOW.minute / 60 + 0.25
        later = [h for h in depart_hours if h >= soon]
        depart_hours = later or [min(23.5, math.ceil(soon * 2) / 2)]
    options = []
    for hr in depart_hours:
        dep = dt.datetime.combine(day, dt.time(int(hr), int(round((hr % 1) * 60))), PT)
        rows, score, missing = [], 0.0, 0
        # stops add time: one break near Ellensburg/Cle Elum and one near Spokane
        for s, mins in stops:
            extra = 0
            frac = mins / max(stops[-1][1], 1)
            if frac > 0.35:
                extra += 20
            if frac > 0.75:
                extra += 25
            eta = dep + dt.timedelta(minutes=mins + extra)
            o = point_outlook(models.get(s[0], {}), eta, s[7])
            if o is None:
                missing += 1
            else:
                w = 3.0 if s[7] == "pass" else 1.5 if s[7] in ("high", "mtn") else 1.0
                score += w * (o["level"] ** 2)
            r_, s_ = sun_times(day, s[2], s[3])
            dark = not (r_ <= eta <= s_)
            if s[7] in ("pass", "mtn") and dark:
                score += 5
            rows.append(dict(stop=s, eta=eta, o=o, dark=dark))
        arrive = rows[-1]["eta"]
        if arrive > sett + dt.timedelta(minutes=30):
            score += 3
        if hr <= 5:
            score += 1.0  # very early start in the dark on the home roads
        score += 0.15 * abs(hr - (6.5 if direction == "go" else 8))  # mild preference for the daylight plan
        options.append(dict(depart=dep, rows=rows, score=score, missing=missing, arrive=arrive))
    have = [o for o in options if o["missing"] < len(stops)]
    if not have:
        return None
    best = min(have, key=lambda o: (o["missing"], o["score"]))
    levels = [r["o"]["level"] for r in best["rows"] if r["o"]]
    overall = max(levels) if levels else 0
    # Delays: our rule of thumb for slow-downs in winter weather.
    delay = 0
    for r in best["rows"]:
        if not r["o"]:
            continue
        lv = r["o"]["level"]
        if r["stop"][7] == "pass":
            delay += [0, 10, 40, 90][lv]
        else:
            delay += [0, 3, 10, 20][lv]
    base = best["rows"][-1]["eta"] - best["depart"]
    return dict(day=day, direction=direction, via=via, best=best, overall=overall, delay=delay,
                base_min=int(base.total_seconds() // 60), rise=rise, sett=sett,
                coverage=1 - best["missing"] / len(stops), options=options, timed=len(options) > 1)


def ens_prob(ens, key, when, threshold=0.5, half=1):
    """Share of ensemble members with at least `threshold` inches of snow in the window around `when`."""
    mem = ens.get(key) or {}
    if not mem:
        return None
    hits, n = 0, 0
    hours = [(when + dt.timedelta(hours=dh)).strftime("%Y-%m-%dT%H:00") for dh in range(-half, half + 1)]
    for s in mem.values():
        vals = [s.get(h) for h in hours]
        if all(v is None for v in vals):
            continue
        n += 1
        if sum(v or 0 for v in vals) >= threshold:
            hits += 1
    return (hits / n, n) if n >= 10 else None


def confidence(day):
    d = (day - TODAY).days
    if d < 0:
        return "past", "This day has passed."
    if d <= 1:
        return "high", "Forecasts this close are usually right. Live road reports below matter most now."
    if d <= 3:
        return "good", "Forecasts are fairly reliable now, but timing of snow can still shift by a few hours."
    if d <= 7:
        return "fair", "Getting clearer. The general pattern is usually right, details can still change."
    return "low", f"Early look, {d} days out. Forecasts this far ahead often change, so use it only as a rough idea."


# ---------------------------------------------------------------------------------------------
# NWS: plain-language forecasts and warnings
# ---------------------------------------------------------------------------------------------
NWS_POINTS = [("snoqualmie", "Snoqualmie Pass"), ("ryegrass", "Ellensburg to Vantage"), ("spokane", "Spokane"),
              ("sandpoint", "Sandpoint"), ("schweitzer", "Schweitzer"),
              ("burlington", "Skagit Valley"), ("everett", "Everett and Bellevue"), ("moseslake", "Moses Lake")]


def fetch_nws():
    fc, alerts = {}, {}
    by = {p[0]: p for p in POINTS}
    for key, label in NWS_POINTS:
        p = by[key]
        try:
            meta = get_json(f"https://api.weather.gov/points/{p[2]:.4f},{p[3]:.4f}", tries=3)
            f = get_json(meta["properties"]["forecast"], tries=3)
            fc[key] = f["properties"]["periods"]
        except Exception as e:  # noqa: BLE001
            errors.append(f"NWS forecast {label}: {e}")
        try:
            a = get_json(f"https://api.weather.gov/alerts/active?point={p[2]:.4f},{p[3]:.4f}", tries=3)
            for feat in a.get("features", []):
                pr = feat["properties"]
                aid = pr.get("id") or feat.get("id")
                if aid not in alerts:
                    alerts[aid] = dict(event=pr.get("event"), headline=pr.get("headline"), ends=pr.get("ends") or pr.get("expires"),
                                       onset=pr.get("onset"), severity=pr.get("severity"), where=[label],
                                       desc=(pr.get("description") or "")[:900], instr=(pr.get("instruction") or "")[:500])
                elif label not in alerts[aid]["where"]:
                    alerts[aid]["where"].append(label)
        except Exception as e:  # noqa: BLE001
            errors.append(f"NWS alerts {label}: {e}")
    return fc, alerts


def nws_for_day(periods, day):
    out = []
    for p in periods or []:
        st = dt.datetime.fromisoformat(p["startTime"]).astimezone(PT)
        if st.date() == day:
            out.append(p)
    return out


# ---------------------------------------------------------------------------------------------
# WSDOT live data (public ArcGIS layers, no key)
# ---------------------------------------------------------------------------------------------
ARC = "https://data.wsdot.wa.gov/arcgis/rest/services/TravelInformation"
# Cameras in driving order, Snoqualmie Pass to Sandpoint. (group, exact WSDOT CameraTitle)
WSDOT_CAMS = [
    ("Snoqualmie Pass", "I-90 at MP 52: Snoqualmie Summit"),
    ("Snoqualmie Pass", "I-90 at MP 53.4: East Snoqualmie Summit"),
    ("Snoqualmie Pass", "I-90 at MP 55.1: Hyak"),
    ("East of the pass", "I-90 at MP 70.6: Easton"),
    ("East of the pass", "I-90 at MP 84.6: Cle Elum"),
    ("East of the pass", "I-90 at MP 92.1: Elk Heights"),
    ("Ellensburg to the Columbia River", "I-90 at MP 107.5: Ellensburg"),
    ("Ellensburg to the Columbia River", "I-90 at MP 125.8: Ryegrass Summit"),
    ("Ellensburg to the Columbia River", "I-90 at MP 138: Vantage Br. (View East)"),
    ("Moses Lake to Spokane", "I-90 at MP 189: Warden Exit"),
    ("Moses Lake to Spokane", "I-90 at MP 220: US 395 Interchange @ Ritzville (1)"),
    ("Moses Lake to Spokane", "I-90 at MP 257.9: Tyler Interchange (1)"),
    ("Moses Lake to Spokane", "I-90 at MP 281.3: Division #1"),
    ("Moses Lake to Spokane", "I-90 at MP 296: Liberty Lake (1)"),
]
# Idaho 511 public camera images (https://511.idaho.gov/map/Cctv/<id>), Post Falls to Sandpoint.
IDAHO_CAMS = [
    ("Idaho: Coeur d'Alene to Sandpoint", "I-90 Post Falls (Railroad Bridge)", 545),
    ("Idaho: Coeur d'Alene to Sandpoint", "US-95 at I-90, Coeur d'Alene", 1236),
    ("Idaho: Coeur d'Alene to Sandpoint", "US-95 at Garwood", 1240),
    ("Idaho: Coeur d'Alene to Sandpoint", "US-95 Granite Hill", 561),
    ("Idaho: Coeur d'Alene to Sandpoint", "US-95 Sandpoint", 574),
]
ROAD_WORDS = ["I-90", "I 90", "090", "US 2", "US-2", "002", "SR 20", "SR-20", "020", "I-5", "005", "I-405", "405"]


SKIP_WORDS = ("North Cascades", "Sherman", "Loup Loup", "Wauconda", "Okanogan", "Tonasket", "Cayuse", "Chinook", "Newport",
              "Rest Area", "rest area", "RV dump")
NIGHT_WORK = ("Construction", "Maintenance")


def mileposts(text):
    return [float(m) for m in re.findall(r"(?:MP|[Mm]ilepost)s?\s*(\d+(?:\.\d+)?)", text)]


def on_route(road, head, cat, pri):
    """Keep only alerts on the roads they will actually drive, and only ones that matter to a daytime driver."""
    if any(w.lower() in head.lower() for w in SKIP_WORDS) or cat in ("Rest Area", "Pass Report"):
        return False
    norm = road.replace("-", " ").upper()
    if norm in ("I 90", "I90"):
        return cat == "Road Report" or cat not in NIGHT_WORK or pri <= 2
    if norm in ("SR 20",):
        mp = mileposts(head)
        return (not mp or min(mp) <= 59) and cat != "Road Report"  # Whidbey to I-5 at Burlington
    if norm in ("I 5", "I 405"):
        lo, hi = (180, 232) if norm == "I 5" else (11, 31)
        mp = mileposts(head)
        if not mp or not any(lo <= m <= hi for m in mp):
            return False
        return cat not in NIGHT_WORK or pri <= 2
    if norm in ("US 2",):
        return cat == "Road Report" and "Spokane" not in head
    return False


def arc_query(layer, where="1=1", fields="*"):
    q = dict(where=where, outFields=fields, returnGeometry="false", f="json")
    return get_json(f"{ARC}/{layer}/query?" + urllib.parse.urlencode(q))


def fetch_wsdot():
    out = dict(passes={}, cams=[], alerts=[], reports=[])
    if os.environ.get("OFFLINE_WSDOT"):
        return out
    try:
        d = arc_query("TravelInfoMtPassReports/FeatureServer/0")
        for f in d.get("features", []):
            a = f["attributes"]
            if any(n in (a.get("PassName") or "") for n in ("Snoqualmie",)):
                out["passes"][a["PassName"]] = a
        log("WSDOT passes:", list(out["passes"]))
    except Exception as e:  # noqa: BLE001
        errors.append(f"WSDOT passes: {e}")
    try:
        titles = ",".join("'" + t.replace("'", "''") + "'" for _, t in WSDOT_CAMS)
        d = arc_query("TravelInfoCamerasWeather/FeatureServer/0", where=f"CameraTitle IN ({titles})")
        by = {}
        for f in d.get("features", []):
            a = f["attributes"]
            if a.get("ImageURL"):
                by.setdefault(a["CameraTitle"], a["ImageURL"].replace("http://", "https://"))
        for group, t in WSDOT_CAMS:
            if t in by:
                label = re.sub(r"^I-90 at MP [\d.]+:\s*", "", t).replace(" (1)", "").replace("Br.", "Bridge")
                out["cams"].append(dict(group=group, title=f"I-90 {label}", url=by[t]))
        log("WSDOT cams:", len(out["cams"]), "of", len(WSDOT_CAMS))
    except Exception as e:  # noqa: BLE001
        errors.append(f"WSDOT cameras: {e}")
    for group, label, cid in IDAHO_CAMS:
        out["cams"].append(dict(group=group, title=label, url=f"https://511.idaho.gov/map/Cctv/{cid}"))
    try:
        rows = []
        for layer in ("TravelInfoRoadAlerts/FeatureServer/2", "TravelInfoRoadAlerts/FeatureServer/0", "TravelInfoRoadAlerts/FeatureServer/1"):
            try:
                d = arc_query(layer)
            except Exception as e:  # noqa: BLE001
                errors.append(f"WSDOT alerts {layer}: {e}")
                continue
            for f in d.get("features", []):
                rows.append(f["attributes"])
        if rows:
            log("WSDOT alert sample:", json.dumps(rows[0])[:400])
        keep, reports, seen = [], [], set()
        for a in rows:
            road = str(a.get("Road") or "").strip()
            head = re.sub(r"<[^>]+>", " ", a.get("HeadlineMessage") or "").strip()
            cat = a.get("EventCategoryDescription") or ""
            pri = a.get("EventPriorityID") or 9
            if not head or head in seen:
                continue
            seen.add(head)
            if not on_route(road, head, cat, pri):
                continue
            item = dict(road=road, head=head, closed=bool(a.get("RoadClosedFlag")), cat=cat, pri=pri)
            (reports if cat == "Road Report" else keep).append(item)
        out["reports"] = reports[:8]
        keep.sort(key=lambda a: (not a["closed"], a["pri"]))
        for a in keep:
            log("ALERT", a["road"], "|", a["closed"], a["pri"], "|", a["cat"], "|", a["head"][:150])
        out["alerts"] = keep[:10]
        log("WSDOT alerts on route:", len(keep), "of", len(rows))
    except Exception as e:  # noqa: BLE001
        errors.append(f"WSDOT alerts: {e}")
    return out


# ---------------------------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------------------------
# ---------------------------------------------------------------------------------------------
# Sass. Family friendly, aimed at Denny. Lines rotate once a day (not every refresh) and never
# replace the safety info: they sit on top of it in their own little bubble.
# ---------------------------------------------------------------------------------------------
import hashlib

SASS = {
    "header": [
        "Built with love, and with Denny's driving record firmly in mind.",
        "Denny, this page is smarter than your GPS and it doesn't sigh when you miss the exit.",
        "Approved by everyone in the family except the guy who says he doesn't need a page.",
        "Denny: yes, you've driven this before. No, the mountain does not remember you.",
        "Now with live cameras, so we can all watch Denny pass the same semi four times.",
        "The one drive where Denny gets a tax cut just by heading east.",
        "The co-pilot has final say on all driving decisions. Reviewed by our legal team (also the co-pilot).",
        "Four hundred fifty miles, two states, one man who refuses to use the cupholders correctly.",
        "Warning: this page contains facts. Denny's stories about this drive may differ.",
        "Updated every 30 minutes, which is still less often than Denny checks the fuel gauge.",
        "Like a Christmas card, but with mountain passes and gentle mockery.",
        "Every road report Denny will pretend he already knew.",
        "Made by the family tech department, which Denny still calls 'the computer guy.'",
        "If found, please return Denny to Schweitzer. He'll be the one explaining the route to a stranger.",
    ],
    "truck": [
        "Denny's bringing the dually. Somebody warn the Schweitzer parking crew; it takes up two spots and three opinions.",
        "A one-ton truck with two-ton opinions. Drive it like the snow doesn't care how much it weighs. Because it doesn't.",
        "That Cummins will wake up the whole village at 6 AM. Denny calls it a 'gentle idle.'",
        "Four wheels on the back is not four-wheel drive, Denny. We checked.",
        "The dually is heavy, which helps it go. It also helps it keep going when you want it to stop. Leave room.",
        "Fun fact: Denny's truck is old enough to have its own Christmas list. It wants an anti-gel additive.",
        "The 2004.5 Ram: the half-year that Denny will explain to you, in full, at the first stop.",
        "Chains for a dually are a two-person job. Denny will say it's a one-person job. The co-pilot will be holding the flashlight anyway.",
    ],
    "button": [
        "Tap it when you pull out. Tap it again every time Denny 'just needs a quick stop.' It's done the math so you don't have to.",
        "Resets every time Denny needs yet another bathroom break. We've budgeted for at least four.",
        "One tap per departure. Denny's bladder has its own schedule, and this button respects it.",
        "Pulled over again? Tap it. The button doesn't judge. The co-pilot might.",
        "Works for gas stops, snack stops, and the 'I thought I heard a noise' stops.",
        "Tap when the wheels start rolling. Tap again after Denny's 'last' stop. And the one after that.",
    ],
    "early": [
        "Too early to call. Denny already called it, of course, but we're waiting on actual weather.",
        "This far out, the forecast is about as reliable as Denny's 'five more minutes' at a rest stop.",
        "Long range forecasts are like Denny's fishing stories: big numbers, loose facts.",
        "The weather models are still arguing. Think Thanksgiving dinner, but with more math.",
        "Check back in a few days. The forecast is still warming up, much like Denny's truck in December.",
        "It's a rough sketch right now. Denny's handwriting on a Christmas card is more precise.",
        "The computers can't agree yet. Neither can Denny and the GPS, so we're in good company.",
        "Weather this far out changes more often than Denny changes the radio station.",
        "Early guess only. Don't cancel anything yet, and don't let Denny pack the chains in the trunk under all the presents.",
        "Ten days out the models are basically guessing. So is Denny when he says 'it's just up here on the left.'",
        "The forecast is still in the 'we'll see' stage. Denny knows that stage well; it's how he answers every question about stopping.",
        "Not enough data yet. Unlike Denny, the page admits when it doesn't know.",
        "Too far out to trust. Kind of like the expiration date on the jerky in Denny's glovebox.",
        "Still fuzzy. This is the weather equivalent of Denny squinting at a road sign without his glasses.",
        "Early outlook. Plenty of time to find the ice scraper Denny swears is 'in the car somewhere.'",
        "Way too early. The forecast will change at least three times, and so will Denny's departure time.",
    ],
    "go": [
        ["Smooth sailing. Even Denny can't mess this one up. Probably.",
         "Easy day. Denny, cruise control is not a personality, but today it'll do.",
         "Roads look great. The biggest hazard on this trip is Denny's playlist.",
         "Clear roads. Denny, this is not permission to try the 'shortcut.'",
         "Nice driving day. The only thing slowing you down is Denny reading every historical marker.",
         "Easy trip. Save some of that confidence for the mountain road, Denny."],
        ["A little slick in spots. Denny, drive like the co-pilot is grading you. Because they are.",
         "Some ice and wind out there. Leave room. Tailgating doesn't get you to the hot tub faster, Denny.",
         "Use care. 'I've got all-wheel drive' is famous last words in a lot of ditches every winter.",
         "Slick spots possible. All-wheel drive helps you go. It does not help you stop, Denny.",
         "Patchy ice. The bridges freeze first. Denny's opinion about that is noted and ignored.",
         "A bit of everything today. Hands at ten and two, Denny, not one on the wheel and one on the beef jerky."],
        ["Snowy pass. Chains in the car, Denny, and no, 'I'll figure it out' is not a plan. Practice in the driveway.",
         "Real winter driving today. Slow and steady. The semis can go first. Your ego can ride in the trunk.",
         "Snow on the road. Denny, this is not the day to prove anything to the Subarus.",
         "Snowy pass. If the sign says chains, it means you, Denny. Not the other guy. You.",
         "Winter's showing up. Leave early, go slow, and let the plows win every argument.",
         "Snow likely. Denny, the left lane is not a reward for good behavior. Stay right, stay slow."],
        ["Honestly? Wait it out. A day late with all your fenders beats on time without them.",
         "Big storm. Nobody gets a trophy for crossing a closed pass, Denny. Stay put, eat pie.",
         "This is a 'text Ryan and stay another night' kind of day. The co-pilot agrees. The co-pilot always agrees with this page.",
         "Rough day to drive. The mountain is not going anywhere, and neither should you.",
         "Stay home. Denny, the pass doesn't care that you 'did it in '87.'",
         "Serious weather. Reschedule, make cocoa, and let Denny tell everyone how he would have made it."],
    ],
    "back": [
        ["Easy trip home. Denny, try to make it past Spokane before the first 'I'm making good time' announcement.",
         "Good roads home. You'll be back on the island before Denny finishes explaining the Long Bridge.",
         "Clear sailing home. Denny, the leftovers are in the back, not on your lap.",
         "Nice day to drive. Wave at the snowplow crews on the way past, they earned it.",
         "Good roads. Bring home the souvenirs, leave behind the driving opinions."],
        ["Some slick spots heading home. Denny, nobody back home needs you early. Slow down.",
         "Use care coming home. The leftovers will keep, Denny. Drive like it.",
         "A few icy patches. Coming home is not a race, even if Denny has already calculated the ETA to the minute.",
         "Slick in places. Denny, brake early, brake gently, and no, the brakes are not 'just fine.' Test them gently first.",
         "Watch for ice. The island will still be there if you take an extra hour."],
        ["Snowy pass on the way home. Good news: you've done it once. Bad news: so had everyone in that ditch.",
         "Winter driving home. Chains in the car, phone charged, and the co-pilot holds the snacks hostage until Cle Elum.",
         "Snow on the pass. Denny, this is a 'follow the plow' day, not a 'pass the plow' day.",
         "Snowy trip home. If the semis are chaining up, take the hint.",
         "Winter's back. Slow down, Denny. The garbage cans will get to the curb without you."],
        ["Stay another night. We'll make more coffee. Denny can complain from the couch.",
         "Don't go today. The pass doesn't care about your recycling day, Denny.",
         "Bad day to drive. There's a spare bed and a whole fridge of leftovers. Choose wisely.",
         "Stay put. Denny, the house plants will survive one more day. You will too.",
         "Not today. Even the semis are parked, and they're braver than all of us."],
    ],
    "snoqualmie": ["The summit. Denny, the chain-up area is the wide spot with all the sad people. Wave.",
                   "Top of the pass. It's all downhill from here, which Denny will announce every single time.",
                   "Snoqualmie summit. If the sign says chains, it means you. Yes, even you, Denny.",
                   "The top. Take a breath, take a picture (passenger only), and keep it slow down the east side."],
    "snoqualmie_back": ["Snoqualmie again, heading home. The west side drops quick. Low gear and patience, Denny.",
                        "Last mountain of the trip. Act like the co-pilot is filming. Because they might be."],
    "ryegrass": ["Wind turbine country. If the car feels like it's dancing, slow down. That's not Denny's driving. This time.",
                 "Windy stretch to the Columbia River. Both hands on the wheel, Denny. Yes, both.",
                 "Ryegrass. The wind out here could move a minivan. Denny is not lighter than a minivan, but slow down anyway.",
                 "Vantage Bridge ahead. Great view of the river. The co-pilot can enjoy it. Denny can enjoy the lane lines."],
    "ritzville": ["Ritzville, the family's official pit stop. Fill up one tank, empty the other. Just don't fill the diesel tank too full, Denny. Idaho diesel is cheaper.",
                  "Ritzville: the most important bathroom in Eastern Washington. Empty one tank, top off the other just enough to reach Idaho.",
                  "Ritzville, the family's official stop. Denny, put in just enough to get out of Washington (keep it over half a tank, it's winter), then fill up in Idaho, where the gas tax doesn't need its own zip code.",
                  "Ritzville. Bathroom, stretch, and the bare minimum of Washington diesel. Save the real fill-up for Idaho.",
                  "Ritzville. Washington wants a little more for every gallon. Give it a little less. Top off in Post Falls and keep the change for huckleberry pie.",
                  "The sacred Ritzville stop. Same bathroom, same snacks, same speech from Denny about diesel prices. Tradition."],
    "ritzville_back": ["Ritzville, homeward. Same deal as before: empty one tank. The other one you already filled in Idaho. Right, Denny?",
                       "Ritzville again. You filled up in Idaho, right Denny? Right? Good. Wave at the Washington diesel prices on your way past.",
                       "Ritzville on the way home. If you filled up in Idaho like we told you, this is a bathroom stop only.",
                       "Ritzville, homeward edition. Stretch your legs. Denny can stretch the truth about how fast you made it."],
    "spokane": ["Spokane. Bathroom and stretch. Denny's 'we don't need to stop' has been overruled in advance.",
                "Spokane. Almost to Idaho. Denny, your bladder is not a time-saving device.",
                "Spokane. Traffic picks up here. Denny, merging is a team sport, not a contest."],
    "spokane_back": ["Spokane, heading west. Big city traffic, small patience. Let 'em in, Denny.",
                     "Back through Spokane. Time to put the Idaho diesel to good use."],
    "cda": ["Welcome to Idaho, Denny. Cheaper diesel, lower taxes, and nobody charges you 8 cents for a paper bag.",
            "You're in Idaho now. Breathe in. That's the smell of nobody asking you to fill out a form.",
            "Idaho! Fill the tank here. Same diesel, fewer of Olympia's fingerprints on the receipt.",
            "Coeur d'Alene. Turn north on US-95. Denny, that's north. The way the snow is."],
    "cda_back": ["Last stop in Idaho. Fill the tank and grab the snacks. Washington starts charging extra for both in about ten miles.",
                 "Say goodbye to Idaho. From the state line on, every gallon of diesel comes with a little donation to Olympia.",
                 "Leaving Idaho. Fill up now, Denny. Your wallet will thank you in Ritzville."],
    "sandpoint": ["The Long Bridge. Two miles of lake. Denny will tell you how long it is. It's two miles.",
                  "Sandpoint! Almost there. Denny, the road up the mountain is twisty, so no need to rush.",
                  "Sandpoint. If you see the lake, you made it. If you see Montana, Denny missed a turn."],
    "sandpoint_back": ["The Long Bridge, homeward. Slow down for the bridge deck. It freezes first.",
                       "Leaving Sandpoint. Long drive ahead. Denny, this is your cue to stop telling the bridge story."],
    "schweitzer": ["The mountain road. Low gear, slow and steady. If it's snowing hard, call Ryan before you start up.",
                   "The last climb up the hill. Switchbacks ahead. This is not the Daytona 500, Denny.",
                   "Mountain road. Ride the low gear, not the brakes. And no, Denny, 'snow mode' is not a force field."],
    "schweitzer_back": ["Heading down the mountain. Low gear, easy on the brakes. Gravity is not a co-pilot, Denny.",
                        "Down the hill first thing. Go slow. The ice is still waking up."],
    "snow": ["Translation for Denny: 'a few inches' means slow down, not 'perfect, the car's got snow mode.'",
             "Snow totals: the one time a big number does not mean you're winning, Denny.",
             "Mountain snow is great for skiing and terrible for Denny's patience. Plan for both.",
             "Fresh snow piled along the road looks pretty. The road itself is the part to watch.",
             "Remember: the snow on the roadside is a postcard. The snow on the road is a warning.",
             "If these numbers go up, the drive gets slower. If Denny says otherwise, the numbers win."],
    "check": ["Yes, Denny, the snacks count as an emergency kit. No, not if you eat them by Everett.",
              "Denny: the low fuel light is not a suggestion of how far you can make it.",
              "Pack the chains where you can reach them, not under every present in the car, Denny.",
              "Charge the phones. The 'I'll charge it in the car' plan has never once worked, Denny.",
              "Bring a real ice scraper, Denny. A credit card is not an ice scraper. We've all seen you try."],
}

_USED = set()


def sass(slot, sub=None):
    """Pick a line for today. It rotates in order through the pool, so tomorrow's line is always a different one,
    and no line shows twice on the same page."""
    pool = SASS[slot] if sub is None else SASS[slot][sub]
    start = (TODAY.toordinal() * 3 + int(hashlib.md5(f"{slot}|{sub}".encode()).hexdigest(), 16)) % len(pool)
    for i in range(len(pool)):
        line = pool[(start + i) % len(pool)]
        if line not in _USED:
            _USED.add(line)
            return line
    return pool[start]


def quip(text):
    return f'<p class="quip">{esc(text)}</p>'


def fmt_time(t):
    return t.strftime("%-I:%M %p").replace(":00 ", " ")


def fmt_day(d):
    return d.strftime("%A, %B %-d")


def fmt_dur(m):
    h, mm = divmod(int(round(m / 15.0) * 15), 60)
    if mm == 0:
        return f"{h} hours"
    return f"{h} hours {mm} min" if mm != 30 else f"{h}½ hours"


def badge(lv, big=False):
    k, label, color, _ = LEVELS[lv]
    return f'<span class="badge{" big" if big else ""}" style="--c:{color}">{esc(label)}</span>'


def trip_card(plan, title, ens, alts, alt_plans):
    if plan is None:
        return f'<section class="card trip"><h2>{esc(title)}</h2><p class="big">Too far out for a forecast yet. Check back in a few days.</p></section>'
    b = plan["best"]
    conf_k, conf_txt = confidence(plan["day"])
    lv = plan["overall"]
    pass_row = next((r for r in b["rows"] if r["stop"][7] == "pass"), None)
    lines = []
    if pass_row and pass_row["o"]:
        o = pass_row["o"]
        snow_txt = ""
        if o["snow"] >= 0.1:
            snow_txt = f", with about {o['snow']:.1f} inches of new snow falling around then" if o["snow"] < 3 else ", with heavy snow falling"
        lines.append(f'You would reach <b>{esc(pass_row["stop"][1].replace(" (top)", ""))}</b> around <b class="pass-eta" data-m="{int((pass_row["eta"] - b["depart"]).total_seconds() // 60)}">{fmt_time(pass_row["eta"])}</b>. '
                     f'Expect about <b>{round(o["temp"])}°F</b>{snow_txt}.')
        if o["why"]:
            lines.append("What to watch for there: " + esc(", ".join(o["why"])) + ".")
        p = ens_prob(ens, pass_row["stop"][0], pass_row["eta"])
        if p:
            pct = round(p[0] * 100 / 5) * 5
            lines.append(f'Chance of snow piling up on the pass (half an inch or more) while you cross: <b>{pct}%</b> '
                         f'<span class="muted">({p[1]} forecast runs)</span>.')
    worst = [r for r in b["rows"] if r["o"] and r["o"]["level"] == lv and lv >= 2]
    if worst and not (pass_row and worst[0] is pass_row and len(worst) == 1):
        names = ", ".join(dict.fromkeys(r["stop"][1].split(" (")[0] for r in worst[:3]))
        lines.append(f"Trickiest part of the drive: {esc(names)}.")
    early = conf_k == "low"
    if early:
        status_html = '<span class="badge big" style="--c:#4b5563">Early look</span><p>' + esc(early_summary(ens, b)) + "</p>"
        lines = [l for l in lines if "Chance of snow" in l]
        alt_html = ""
    else:
        status_html = f'{badge(lv, True)}<p>{esc(LEVELS[lv][3])}</p>'
    lo = plan["base_min"] + 0
    hi = plan["base_min"] + plan["delay"] + 30
    arrive_hi = b["depart"] + dt.timedelta(minutes=hi)
    where_to = "Schweitzer" if plan["direction"] == "go" else "home on Whidbey"
    dark_note = ""
    if plan["direction"] == "go" and arrive_hi > plan["sett"]:
        dark_note = f' It gets dark around {fmt_time(plan["sett"])}, so the last part may be after dark.'
    if plan["direction"] == "back" and arrive_hi > plan["sett"]:
        dark_note = f' It gets dark around {fmt_time(plan["sett"])}, so the last hour or two (on familiar roads near home) will be after dark.'
    spread = ""
    if pass_row and pass_row["o"] and pass_row["o"]["hi"] - pass_row["o"]["lo"] >= 2:
        spread = '<p class="note">The weather models disagree about the pass that day, so this could go either way.</p>'
    alt_html = ""
    if alt_plans:
        cells = []
        for d, ap in zip(alts, alt_plans):
            cells.append(f'<li><span class="altday">{esc(d.strftime("%a %b %-d"))}</span> '
                         f'{badge(ap["overall"]) if ap else "<span class=muted>no forecast yet</span>"}</li>')
        alt_html = '<div class="alts"><p class="muted">If you can be flexible, the days around it look like this:</p><ul>' + "".join(cells) + "</ul></div>"
    btn_label = "We're leaving for Schweitzer now" if plan["direction"] == "go" else "We're heading home now"
    return f'''<section class="card trip lv{lv}" data-dir="{plan["direction"]}" data-lo="{lo}" data-hi="{hi}">
  <p class="kicker">{esc(title)}</p>
  <h2>{esc(fmt_day(plan["day"]))}</h2>
  <div class="status">{status_html}</div>
  {quip(sass("early") if early else sass(plan["direction"], lv))}
  <div class="facts">
    <div><span class="f-dep-l">{"Best time to leave" if plan["timed"] else "Suggested time to leave"}</span><b class="f-dep">{fmt_time(b["depart"])}</b></div>
    <div><span>Drive time with stops</span><b class="f-dur">{fmt_dur(lo)} to {fmt_dur(hi)}</b></div>
    <div><span>Arrive {esc(where_to)}</span><b class="f-arr">{fmt_time(b["depart"] + dt.timedelta(minutes=lo))} to {fmt_time(arrive_hi)}</b></div>
  </div>
  {f'<button class="go-btn" type="button" data-dir="{plan["direction"]}">{esc(btn_label)}</button><p class="btn-quip">{esc(sass("button"))}</p>' if -1 <= (plan["day"] - TODAY).days <= 1 else ""}
  <p class="left-msg" hidden></p>
  {"".join(f"<p>{l}</p>" for l in lines)}
  {"" if plan["timed"] else f'<p class="muted">This start time keeps the mountain pass in daylight. About 4 days before, on {esc((plan["day"] - dt.timedelta(days=4)).strftime("%A, %b %-d"))}, this page starts picking the best time to leave around the weather.</p>'}
  <p class="muted">Daylight: {fmt_time(plan["rise"])} to {fmt_time(plan["sett"])}.{dark_note}</p>
  {"" if early else spread}
  <p class="conf conf-{conf_k}"><b>How sure are we?</b> {esc(conf_txt)}</p>
  {"" if early else alt_html}
</section>'''


def early_summary(ens, best):
    """Plain words for a day more than a week out, from the ensemble (not one model run)."""
    pr = next((r for r in best["rows"] if r["stop"][0] == "snoqualmie"), None)
    p = ens_prob(ens, "snoqualmie", pr["eta"]) if pr else None
    if not p:
        return "Too far out to say much yet. Check back in a few days."
    pct = p[0]
    if pct < 0.2:
        w = "Most forecast runs show little or no snow falling on the pass while you cross. That can still change."
    elif pct < 0.5:
        w = "Some forecast runs show snow on the pass while you cross, most don't. Plan for winter driving, just in case."
    else:
        w = "Many forecast runs show snow on the pass while you cross. Plan for winter driving."
    return w + " We'll show a road-by-road outlook starting a week before."


FUEL_STOPS = {"ritzville": ["Ritzville, WA"], "cda": ["Post Falls, ID", "Coeur d'Alene, ID"], "sandpoint": ["Sandpoint, ID"]}


def route_table(plan, title):
    if not plan:
        return ""
    early = (plan["day"] - TODAY).days > 7
    rows = []
    for r in plan["best"]["rows"]:
        s, o = r["stop"], r["o"]
        if o and early:
            cell, temp = '', f'<span class="tp">about {round(o["temp"])}°F</span>'
        elif o:
            cell = badge(o["level"]) + (f'<span class="why">{esc(", ".join(o["why"]))}</span>' if o["why"] else "")
            temp = f'<span class="tp">{round(o["temp"])}°F</span>'
        else:
            cell, temp = '<span class="muted">no forecast yet</span>', ""
        dark = ' <span class="dark" title="after dark">🌙</span>' if r["dark"] else ""
        elev = f' <span class="elev">{s[4]:,} ft</span>' if s[7] in ("pass", "mtn") else ""
        qk = s[0] + "_back" if plan["direction"] == "back" and s[0] + "_back" in SASS else s[0]
        q = f'<span class="rq">{esc(sass(qk))}</span>' if qk in SASS else ""
        mins = int((r["eta"] - plan["best"]["depart"]).total_seconds() // 60)
        fuel = ""
        if s[0] in FUEL_STOPS:
            fuel = "".join(f'<a class="fuel" href="https://www.gasbuddy.com/home?search={urllib.parse.quote(t)}&fuel=4" target="_blank" rel="noopener">⛽ Diesel prices in {esc(t.split(",")[0])}</a>' for t in FUEL_STOPS[s[0]])
        rows.append(f'<li class="k-{s[7]}"><div class="t" data-m="{mins}"><span class="tt">{fmt_time(r["eta"])}</span>{dark}</div>'
                    f'<div class="w"><b>{esc(s[1])}</b>{elev}<div class="rw">{cell}{temp}</div>{q}{fuel}</div></li>')
    return f'''<details class="card route" {"open" if plan["direction"] == "go" else ""}>
<summary><h3>{esc(title)}</h3><span class="muted route-sub">Stop by stop, if you leave at {fmt_time(plan["best"]["depart"])}</span></summary>
{'<p class="muted">More than a week out, so this shows times and rough temperatures only. Road-by-road weather starts ' + esc((plan["day"] - dt.timedelta(days=7)).strftime("%A, %b %-d")) + '.</p>' if early else ''}
<ol class="stops" data-dir="{plan["direction"]}">{"".join(rows)}</ol>
<p class="muted">Times include two short breaks and are our estimates. 🌙 means it will be dark.</p>
</details>'''


def snow_section(ens, totals):
    go_start = dt.datetime.combine(GO_DAY, dt.time(5), PT)
    windows = [
        ("Now until Sunday morning", max(NOW, NOW), go_start, "Snow that falls before you leave. This is what you will see piled along the road."),
        ("While you drive Sunday", go_start, dt.datetime.combine(GO_DAY, dt.time(17), PT), "Snow falling during the drive, 5 AM to 5 PM."),
        ("While you drive Wednesday", dt.datetime.combine(BACK_DAY, dt.time(6), PT), dt.datetime.combine(BACK_DAY, dt.time(18), PT), "Snow falling during the drive home, 6 AM to 6 PM."),
    ]
    if NOW >= go_start:
        windows = windows[1:] if NOW < dt.datetime.combine(GO_DAY, dt.time(17), PT) else windows[2:]
    if not ens:
        return '<section class="card"><h2>What the snow could look like</h2><p class="muted">The snow outlook did not load this time. It tries again every 30 minutes.</p></section>'
    blocks = []
    for k in SNOW_KEYS:
        items = []
        for name, a, b, _ in windows:
            r = ens_window(ens, k, a, b) if b > NOW else None
            if not r:
                items.append(f'<div class="sr"><span class="sl">{esc(name)}</span><span class="muted">too far out yet</span></div>')
                continue
            word, _ = snow_words(r["mid"])
            rng = "probably none" if r["hi"] < 0.5 else f'could be {fmt_in(r["lo"])} to {fmt_in(r["hi"])}"'
            items.append(f'<div class="sr"><span class="sl">{esc(name)}</span><span><b class="in">{fmt_in(r["mid"])}"</b> '
                         f'<span class="sw">{esc(word)}</span><span class="rng">{rng}</span></span></div>')
        blocks.append(f'<div class="sp"><h4>{esc(SNOW_LABELS[k])}</h4>{"".join(items)}</div>')
    scale = "".join(f"<li><b>{esc(w)}</b>: {esc(t)}</li>" for _, w, t in SNOW_WORDS)
    maps = ""
    sp = (totals or {}).get("sandpoint", {}).get("gfs_global")
    sw = (totals or {}).get("schweitzer", {}).get("gfs_global")
    if sp and sp["water"] >= 0.5:
        maps = f'''<div class="maps"><h3>Why snow maps online can look scary</h3>
<p>You may see long-range maps showing 30 to 40 inches or more around Sandpoint. Those maps usually take every drop of water a model
forecasts and count it as snow, at 10 inches of snow per inch of water. Right now the American model has about <b>{sp["water"]:.1f} inches of water</b>
falling on Sandpoint between now and Dec 30. Counted that way, that's about <b>{sp["water"] * 10:.0f} inches</b>.</p>
<p>But at lake level a lot of that falls as rain or wet snow that settles and melts. The same model expects about <b>{fmt_in(sp["snow"])} inches</b>
of actual snow in town{f", and about <b>{fmt_in(sw['snow'])} inches</b> up at Schweitzer village" if sw else ""}. Also, any single model run 10 or more days out
often changes a lot from one run to the next. That's why this page uses {ens_count(ens)} runs and shows a range.</p></div>'''
    return f'''<section class="card snow"><h2>What the snow could look like</h2>
{quip(sass("snow"))}
<p>Inches of new snow, from {ens_count(ens)} forecast runs. The big number is the middle of the pack. The range covers most of the runs.</p>
<div class="sps">{"".join(blocks)}</div>
<p class="muted">{" ".join(esc(w[0] + ": " + w[3]) for w in windows)}</p>
<details><summary class="lnk">What do those amounts mean on the road?</summary><ul class="plain">{scale}</ul>
<p class="muted">These are rules of thumb. I-90 gets plowed around the clock, so the road is usually in better shape than the snow totals suggest. Smaller roads like the Schweitzer road get plowed less often.</p></details>
{maps}
</section>'''


def ens_count(ens):
    n = max((len(v) for v in ens.values()), default=0)
    return n if n else "many"


def coldest_night(models):
    """Coldest hour at Schweitzer village while the truck is parked there (Dec 27 evening to Dec 30 morning), averaged over models."""
    per = models.get("schweitzer", {})
    if not per:
        return None
    start = dt.datetime.combine(GO_DAY, dt.time(16)).strftime("%Y-%m-%dT%H:00")
    end = dt.datetime.combine(BACK_DAY, dt.time(9)).strftime("%Y-%m-%dT%H:00")
    hours = {}
    for series in per.values():
        for k, w in series.items():
            if start <= k <= end:
                hours.setdefault(k, []).append(w["t"])
    if len(hours) < 24:
        return None
    k, v = min(hours.items(), key=lambda kv: statistics.mean(kv[1]))
    return dict(temp=statistics.mean(v), when=dt.datetime.fromisoformat(k), n=len(per))


def truck_section(cold):
    cold_html = ""
    if cold:
        t = round(cold["temp"])
        when = cold["when"].strftime("%A night") if cold["when"].hour >= 12 else (cold["when"] - dt.timedelta(days=1)).strftime("%A night")
        if t <= 10:
            w = "That's cold enough to gel diesel. Use the anti-gel additive and plug in the block heater if there's an outlet."
        elif t <= 20:
            w = "Cold. Winter-blend diesel should be fine, but add anti-gel to be safe and plug in if you can."
        else:
            w = "Not too bad for diesel. Still worth a bottle of anti-gel in the truck."
        cold_html = f'<p class="note"><b>Coldest night up at Schweitzer:</b> about {t}°F ({esc(when)}{", early look" if (GO_DAY - TODAY).days > 7 else ""}). {esc(w)}</p>'
    return f'''<section class="card"><h2>Denny's truck: the 2004.5 Ram dually</h2>
{quip(sass("truck"))}
<h3>Chains: the rules are different for this truck</h3>
<ul class="plain">
<li>Most Ram 3500 duallys are rated over 10,000 lbs. <b>Check the sticker in the driver's door jamb</b> (it says GVWR). If it's over 10,000, these rules apply.</li>
<li>From Nov 1 to Apr 1, trucks over 10,000 lbs <b>must carry chains</b> on I-90 from North Bend to Ellensburg, plus at least two extra chains in case one breaks.</li>
<li>The all-wheel-drive exception doesn't apply. When WSDOT says “chains required,” the dually chains up, 4x4 or not.</li>
<li>With one drive axle, chain <b>one tire on each side of the rear axle</b>. On duals that's usually the outside tire. Practice once at home. It's a lot easier in the driveway than in the dark at the chain-up area.</li>
</ul>
<h3>Diesel in the cold</h3>
<ul class="plain">
<li>Fill up in Post Falls, Coeur d'Alene or Sandpoint. Stations in cold areas usually sell a winter blend in December, which resists gelling better.</li>
<li>Bring a bottle of anti-gel additive and add it at fill-up, before the fuel gets cold, not after.</li>
<li>Plug in the block heater overnight if there's an outlet. On cold mornings, wait for the “wait to start” light to go out before cranking, and give it a few minutes to warm up before heading down the hill.</li>
</ul>
{cold_html}
<p class="muted">Rules from WSDOT and WAC 204-24-050. The rule for trucks this size requires carrying chains, so check the truck's actual GVWR.</p>
</section>'''


def live_section(ws, nws_alerts):
    parts = []
    if nws_alerts:
        items = []
        for a in nws_alerts.values():
            ends = ""
            try:
                ends = " until " + dt.datetime.fromisoformat(a["ends"]).astimezone(PT).strftime("%a %b %-d, %-I %p")
            except Exception:  # noqa: BLE001
                pass
            sev = "warn" if "Warning" in (a["event"] or "") else "adv"
            items.append(f'<details class="alert {sev}"><summary><b>{esc(a["event"])}</b>{esc(ends)} '
                         f'<span class="muted">for {esc(", ".join(a["where"]))}</span></summary>'
                         f'<p>{esc(a["desc"]).replace(chr(10) + chr(10), "<br><br>")}</p></details>')
        note = ""
        if TODAY < GO_DAY - dt.timedelta(days=5):
            note = '<p class="muted">These are about the next few days, not your trip yet. They show what the mountains are getting now.</p>'
        parts.append('<h3>Weather warnings in effect right now</h3>' + note + "".join(items))
    else:
        parts.append('<p class="ok">No weather warnings along the route right now.</p>')
    if ws["passes"]:
        cards = []
        for name in sorted(ws["passes"]):
            a = ws["passes"][name]
            msgs = []
            for i in ("1", "2"):
                d, m = a.get("TravelDirection" + i), a.get("PublicMessage" + i)
                if m:
                    msgs.append(f"<li><b>{esc(d or '')}:</b> {esc(m)}</li>")
            joined = " ".join((a.get("PublicMessage1") or "", a.get("PublicMessage2") or "")).lower()
            if "chains required" in joined or "10,000" in joined:
                msgs.append('<li class="truck"><b>For Denny\'s truck: chains required.</b> The all-wheel-drive exception doesn\'t apply to trucks over 10,000 lbs.</li>')
            elif "traction tires required" in joined:
                msgs.append('<li class="truck"><b>For Denny\'s truck:</b> traction tires required, and chains must be in the truck.</li>')
            cards.append(f'''<div class="pass"><h4>{esc(name)} <span class="elev">{esc(a.get("Elevation") or "")} ft</span></h4>
<p><b>Road:</b> {esc(a.get("RoadCondition") or "no report")}</p><p><b>Weather:</b> {esc(a.get("Weather") or "no report")}</p>
<ul class="plain">{"".join(msgs)}</ul></div>''')
        parts.append('<h3>Pass reports from WSDOT</h3><div class="passes">' + "".join(cards) + "</div>")
    else:
        parts.append('<p class="muted">The WSDOT pass report did not load this time. Use the WSDOT link below.</p>')
    if ws["alerts"]:
        li = []
        for a in ws["alerts"]:
            tag = '<b class="closed">CLOSED</b> ' if a["closed"] else ""
            txt = a["head"] if len(a["head"]) <= 230 else a["head"][:a["head"].rfind(" ", 0, 220)] + " …"
            li.append(f"<li>{tag}{esc(txt)}</li>")
        parts.append('<h3>Road alerts on our route</h3><ul class="alerts">' + "".join(li) + "</ul>")
    else:
        parts.append('<p class="ok">No WSDOT alerts on the route right now.</p>')
    if ws.get("reports"):
        li = "".join(f"<li>{esc(a['head'])}</li>" for a in ws["reports"])
        parts.append('<h3>Road reports, eastern Washington</h3><ul class="alerts">' + li + "</ul>")
    if ws["cams"]:
        stamp = int(time.time())
        groups = {}
        for c in ws["cams"]:
            groups.setdefault(c["group"], []).append(c)
        html_g = []
        for g, cs in groups.items():
            figs = "".join(f'<figure><img loading="lazy" src="{esc(c["url"])}?t={stamp}" alt="{esc(c["title"])}" '
                           f'onerror="this.closest(\'figure\').remove()"><figcaption>{esc(c["title"])}</figcaption></figure>' for c in cs)
            html_g.append(f'<h4 class="camg">{esc(g)}</h4><div class="cams">{figs}</div>')
        parts.append('<h3>Road cameras, Snoqualmie Pass to Sandpoint</h3><p class="muted">Live pictures from WSDOT and Idaho 511, in the order you drive. Tap one to see it bigger.</p>' + "".join(html_g))
    return "\n".join(parts)


def nws_section(fc, day, keys, title):
    if (day - TODAY).days > 6 or (day - TODAY).days < 0:
        return ""
    blocks = []
    for key, label in NWS_POINTS:
        if key not in keys:
            continue
        ps = nws_for_day(fc.get(key), day)
        if not ps:
            continue
        txt = "".join(f"<p><b>{esc(p['name'])}:</b> {esc(p['detailedForecast'])}</p>" for p in ps)
        blocks.append(f"<div class=nws><h4>{esc(label)}</h4>{txt}</div>")
    if not blocks:
        return ""
    return f'<details class="card"><summary><h3>{esc(title)}</h3><span class="muted">In the National Weather Service\'s own words</span></summary>{"".join(blocks)}</details>'


CSS = """
:root{--ink:#111827;--mut:#4b5563;--bg:#f6f7f9;--card:#fff;--line:#e5e7eb;--v:#8b5cf6;--p:#ec4899}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:400 20px/1.55 Manrope,system-ui,-apple-system,Segoe UI,sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:0 18px}
header{background:radial-gradient(120% 80% at 90% -20%,#8b5cf655 0,transparent 60%),radial-gradient(80% 60% at -10% 0,#ec489933 0,transparent 55%),#000;color:#fff;padding:22px 0 30px}
.sponsor{display:inline-flex;align-items:center;gap:8px;padding:6px 12px 6px 10px;border-radius:999px;background:#ffffff14;border:1px solid #ffffff2a;color:#e6e6ee;text-decoration:none;font:600 14px Manrope,sans-serif}
.sponsor img{height:20px;width:auto;display:block}.sponsor img+.sp-w{display:none}.sponsor .sp-w{font-weight:800;color:#fff}
h1{font:800 clamp(34px,7vw,52px)/1.05 Manrope,sans-serif;margin:18px 0 8px;letter-spacing:-.5px}
header p{margin:6px 0;color:#d4d4de;font-size:21px}header .count{display:inline-block;margin-top:10px;font-weight:800;color:#fff;background:linear-gradient(90deg,#8b5cf6,#ec4899);padding:6px 14px;border-radius:999px;font-size:18px}
main{padding:22px 0 40px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px;margin:0 0 20px;box-shadow:0 1px 2px #0000000d}
.trip{border-top:8px solid var(--c,#15803d)}.trip.lv0{--c:#15803d}.trip.lv1{--c:#b45309}.trip.lv2{--c:#c2410c}.trip.lv3{--c:#b91c1c}
.kicker{margin:0;font-weight:800;text-transform:uppercase;letter-spacing:1px;font-size:16px;color:var(--mut)}
h2{font-size:32px;line-height:1.15;margin:4px 0 14px}h3{font-size:24px;margin:22px 0 10px}h4{font-size:21px;margin:0 0 6px}
.badge{display:inline-block;background:var(--c);color:#fff;font-weight:800;border-radius:999px;padding:3px 12px;font-size:17px;white-space:nowrap}
.badge.big{font-size:24px;padding:8px 18px}
.status{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin:0 0 14px}.status p{margin:0;flex:1 1 260px;font-size:21px}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin:8px 0 16px}
.facts div{background:#f3f4f6;border-radius:14px;padding:12px 14px}.facts span{display:block;color:var(--mut);font-size:16px;font-weight:600}.facts b{font-size:24px;line-height:1.2}
.muted{color:var(--mut);font-size:17px}.note{background:#fff7ed;border-left:5px solid #c2410c;padding:10px 14px;border-radius:8px}
.conf{background:#eef2ff;border-radius:12px;padding:12px 14px}.conf-low{background:#f3f4f6}
.alts ul{list-style:none;padding:0;margin:6px 0 0;display:flex;gap:18px;flex-wrap:wrap}.altday{font-weight:700;margin-right:6px}
details>summary{cursor:pointer;list-style:none}details>summary::-webkit-details-marker{display:none}
details.card>summary h3{display:inline;margin:0}details.card>summary::after{content:"Show ▾";float:right;font-size:17px;color:#6d28d9;font-weight:700}
details.card[open]>summary::after{content:"Hide ▴"}details.card>summary .muted{display:block;margin-top:4px}
table{width:100%;border-collapse:collapse;margin-top:14px;font-size:18px}th{text-align:left;color:var(--mut);font-size:15px;font-weight:700;border-bottom:2px solid var(--line);padding:6px}
td{border-bottom:1px solid var(--line);padding:10px 6px;vertical-align:top}td.t{white-space:nowrap;font-weight:700}td.tp{white-space:nowrap}
.stops{list-style:none;padding:0;margin:14px 0 6px}.stops li{display:flex;gap:14px;padding:12px 8px;border-bottom:1px solid var(--line)}
.stops li.k-pass,.stops li.k-mtn{background:#faf5ff;border-radius:10px}.stops .t{flex:0 0 92px;font-weight:800;white-space:nowrap}.stops .w{flex:1}
.rw{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;margin-top:4px}.tp{color:var(--mut);font-weight:700;font-size:17px}
.elev{color:var(--mut);font-size:15px;font-weight:600;white-space:nowrap}.why{color:var(--mut);font-size:16px}
.passes{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}.pass{background:#f9fafb;border:1px solid var(--line);border-radius:14px;padding:14px}.pass p{margin:4px 0}
ul.plain{padding-left:22px;margin:8px 0}ul.alerts{padding-left:22px}ul.alerts li{margin:6px 0}.closed{color:#fff;background:#b91c1c;border-radius:6px;padding:1px 6px}
.alert{border-radius:12px;padding:12px 14px;margin:8px 0;background:#fef3c7}.alert.warn{background:#fee2e2}.alert summary{font-size:19px}.alert p{font-size:17px}
.ok{background:#dcfce7;border-radius:12px;padding:12px 14px;font-weight:700}
.cams{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}.cams figure{margin:0}.cams img{width:100%;border-radius:12px;display:block;background:#e5e7eb;min-height:120px;cursor:zoom-in}
.camg{margin:18px 0 8px;font-size:19px}.cams figcaption{font-size:15px;color:var(--mut);margin-top:4px}
.signs dt{font-weight:800;margin-top:12px}.signs dd{margin:2px 0 0 0}
.check li{margin:6px 0}.links a{display:block;padding:14px 16px;margin:8px 0;border-radius:12px;background:#f5f3ff;color:#4c1d95;font-weight:700;text-decoration:none;border:1px solid #ddd6fe}
.links a span{display:block;font-weight:500;color:var(--mut);font-size:16px}
.nws{border-top:1px solid var(--line);padding-top:10px;margin-top:10px}.nws p{font-size:18px}
footer{color:var(--mut);font-size:15px;padding:10px 0 40px}footer a{color:#6d28d9}
.sps{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px}.sp{background:#f9fafb;border:1px solid var(--line);border-radius:14px;padding:12px 14px}
.sr{display:flex;justify-content:space-between;gap:10px;border-top:1px solid var(--line);padding:8px 0}.sr:first-of-type{border-top:0}.sl{color:var(--mut);font-size:16px;flex:0 0 46%}.sr>span:last-child{text-align:right}
.tw{overflow-x:auto}.snowt{font-size:17px}.snowt th{color:var(--ink);font-size:15px}.snowt tbody th{font-size:17px;text-align:left;padding-right:8px}
.snowt td{min-width:120px}.in{font-size:24px}.sw{font-weight:700;color:var(--mut)}.rng{display:block;color:var(--mut);font-size:15px}
.lnk{color:#6d28d9;font-weight:700;margin:6px 0}.maps{background:#f5f3ff;border-radius:14px;padding:4px 16px;margin-top:16px}
.quip{background:#fdf2f8;border-left:5px solid #ec4899;border-radius:10px;padding:10px 14px;font-style:italic;color:#831843;margin:10px 0 14px}
.hq{font-style:italic;color:#f9a8d4!important;font-size:19px!important}.rq{display:block;margin-top:6px;font-style:italic;color:#9d174d;font-size:16px}
li.truck{background:#fee2e2;border-radius:8px;padding:6px 10px;list-style:none;margin-left:-22px;margin-top:6px}
.go-btn{display:block;width:100%;margin:6px 0 14px;padding:18px;border:0;border-radius:16px;font:800 22px Manrope,sans-serif;color:#fff;background:linear-gradient(90deg,#8b5cf6,#ec4899);cursor:pointer;box-shadow:0 8px 24px -10px #ec4899}
.btn-quip{margin:-6px 0 14px;text-align:center;font-style:italic;color:#9d174d;font-size:16px}.adds{margin:8px 0;font-size:17px}.adds li{margin:4px 0}.go-btn:active{transform:scale(.98)}.left-msg{background:#dcfce7;border-radius:12px;padding:12px 14px;font-size:19px}.left-msg a{color:#166534;font-weight:700}
a.fuel{display:inline-block;margin-top:8px;margin-right:8px;padding:8px 12px;border-radius:10px;background:#ecfdf5;border:1px solid #a7f3d0;color:#065f46;font-weight:700;font-size:16px;text-decoration:none}
.zoom{position:fixed;inset:0;background:#000e;display:flex;align-items:center;justify-content:center;z-index:9;padding:10px}.zoom img{max-width:100%;max-height:100%}
@media (max-width:560px){body{font-size:19px}.card{padding:18px}h2{font-size:28px}td,th{padding:8px 4px}}
"""


PASS_DELAY = [0, 10, 40, 90]   # minutes added at the pass for forecast level 0-3 (our rule of thumb)
LEG_DELAY = [0, 3, 10, 20]     # minutes added at other stops


def live_penalties(ws, direction):
    """Extra minutes from what WSDOT is reporting right now, with plain-words reasons."""
    out = []
    want = "eastbound" if direction == "go" else "westbound"
    for name, a in (ws.get("passes") or {}).items():
        if "Snoqualmie" not in name:
            continue
        msg = ""
        for i in ("1", "2"):
            if (a.get("TravelDirection" + i) or "").lower() == want:
                msg = (a.get("PublicMessage" + i) or "").lower()
        if not msg:
            msg = " ".join((a.get("PublicMessage1") or "", a.get("PublicMessage2") or "")).lower()
        road = (a.get("RoadCondition") or "").lower()
        if "closed" in msg:
            out.append((90, "Snoqualmie Pass is closed right now. Closures often last an hour or two, so check WSDOT before you get there."))
        elif "chains required" in msg or "10,000" in msg:
            out.append((45, "Chains required on Snoqualmie right now. The dually has to chain up, crawl over the top, and take them off."))
        elif "traction tires required" in msg:
            out.append((25, "Traction tires required on Snoqualmie right now. Slow going over the top."))
        elif "traction" in msg or any(w in road for w in ("snow", "ice", "slush")):
            out.append((15, f"Snoqualmie Pass report right now: {a.get('RoadCondition') or 'winter conditions'}."))
    closures = [x for x in (ws.get("alerts") or []) if x["closed"] and x["road"].replace("-", " ").upper() in ("I 90",)]
    for x in closures[:2]:
        out.append((30, "Closure on I-90: " + (x["head"][:140] + ("…" if len(x["head"]) > 140 else ""))))
    return [dict(min=m, why=w) for m, w in out]


def trip_data(models, go, back, ws):
    """Data for the in-browser 'Leaving now' re-timing: stop offsets, hourly forecast level per stop, live WSDOT penalties."""
    data = {"gen": int(NOW.timestamp() * 1000), "lv": {}}
    for plan in (go, back):
        if not plan:
            continue
        dep = plan["best"]["depart"]
        data[plan["direction"]] = dict(
            stops=[[r["stop"][0], r["stop"][1], int((r["eta"] - dep).total_seconds() // 60), r["stop"][7]] for r in plan["best"]["rows"]],
            live=live_penalties(ws, plan["direction"]))
    start = dt.datetime.combine(TODAY, dt.time(0), PT)
    end = dt.datetime.combine(BACK_ALTS[-1], dt.time(23), PT)
    for stop in I90:
        lv = {}
        t = start
        while t <= end:
            o = point_outlook(models.get(stop[0], {}), t, stop[7])
            if o and o["level"]:
                lv[t.strftime("%Y-%m-%dT%H")] = o["level"]
            t += dt.timedelta(hours=1)
        data["lv"][stop[0]] = lv
    return data


def render(go, back, go_alts, back_alts, ens, fc, alerts, ws, totals, cold=None, tdata=None):
    _USED.clear()
    truck_html = truck_section(cold)
    snow_html = snow_section(ens, totals)
    days_to = (GO_DAY - TODAY).days
    if days_to > 1:
        count = f"{days_to} days to go"
    elif days_to == 1:
        count = "Tomorrow!"
    elif days_to == 0:
        count = "Today is the day. Drive safe!"
    elif TODAY <= BACK_DAY:
        count = f"Heading home {'today' if TODAY == BACK_DAY else BACK_DAY.strftime('%A')}"
    else:
        count = "Hope it was a great trip!"
    updated = NOW.strftime("%A %-I:%M %p").replace(":00 ", " ")
    signs = """<dl class="signs">
<dt>“Traction tires advised”</dt><dd>Snow or ice on the road. Slow down. Good all-season or winter tires are fine.</dd>
<dt>“Traction tires required”</dt><dd>You need tires marked for snow (M+S or a mountain snowflake), or put chains on.</dd>
<dt>“Chains required, except all-wheel drive”</dt><dd>Two-wheel-drive cars must put chains on. All-wheel drive cars may skip them if they have snow-rated tires, but must still carry chains. <b>This exception does not apply to Denny's truck</b>: it is over 10,000 lbs, so when this sign is up, the dually chains up, 4x4 or not.</dd>
<dt>“Chains required, vehicles over 10,000 lbs”</dt><dd>This one is aimed at big trucks and RVs, and it means Denny's dually too, even when regular cars don't need chains.</dd>
<dt>“Pass closed”</dt><dd>Usually for avalanche control or crashes, often for an hour or two. Wait it out at a town below the pass (North Bend or Cle Elum on I-90). Do not try another road around it.</dd>
</dl>"""
    check = """<ul class="check">
<li>Diesel: going east, stop in Ritzville and keep it over half full, then fill up in Post Falls or Coeur d'Alene, Idaho, where the fuel tax is lower. Coming home, fill up in Idaho before you cross back. Never let it get below half a tank in winter.</li>
<li>Pack warm coats, gloves, blankets, water, snacks, a phone charger and any medicines in the car itself, not the trunk.</li>
<li>Carry real tire chains that fit the truck's tires (metal cross chains, not plastic), plus spares, and practice putting them on once at home. Snoqualmie has chain-up areas on both sides.</li>
<li>Check this page and call 511 the night before and the morning you leave.</li>
<li>Tell family when you leave and text from Spokane.</li>
<li>If it is snowing hard or a pass is closed, it is perfectly fine to wait a few hours or stay an extra night.</li>
</ul>"""
    links = """<div class="links">
<a href="https://wsdot.com/travel/real-time/mountainpasses/snoqualmie" target="_blank" rel="noopener">Snoqualmie Pass report and cameras<span>WSDOT, updated through the day</span></a>
<a href="https://511.idaho.gov/" target="_blank" rel="noopener">Idaho roads (US-95 to Sandpoint)<span>Idaho 511 map, cameras and alerts</span></a>
<a href="tel:511">Call 511<span>Road reports by phone, in Washington and in Idaho</span></a>
</div>"""
    gone = TODAY > BACK_DAY
    route_go = route_table(go, "Going: Sunday, December 27") if go and TODAY <= GO_DAY else ""
    route_back = route_table(back, "Coming home: Wednesday, December 30") if back and not gone else ""
    nws_go = nws_section(fc, GO_DAY, {"burlington", "everett", "snoqualmie", "ryegrass", "moseslake", "spokane", "sandpoint", "schweitzer"}, "Weather Service forecast for Sunday")
    nws_back = nws_section(fc, BACK_DAY, {"schweitzer", "sandpoint", "spokane", "moseslake", "ryegrass", "snoqualmie", "everett", "burlington"}, "Weather Service forecast for Wednesday")
    live_html = f'''<section class="card"><h2>Right now on the roads</h2>
<p class="muted">Live from WSDOT and the National Weather Service. Updated {esc(updated)}.</p>
{live_section(ws, alerts)}
</section>'''
    live_first = (GO_DAY - TODAY).days <= 1 or (BACK_DAY - TODAY).days in (0, 1)
    err_html = ""
    if errors:
        err_html = '<p class="muted">Some information did not load this time: ' + esc("; ".join(e.split(":")[0] for e in errors[:6])) + ". It tries again every 30 minutes.</p>"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Your drive to Schweitzer</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body>
<header><div class="wrap">
<a class="sponsor" href="https://vexoapp.ai/?utm_source=xmas-roads&utm_medium=sponsor&utm_campaign=xmas" target="_blank" rel="sponsored noopener"><span>Sponsored by</span><img src="vexo-logo.png" alt="VEXO" onerror="this.remove()"><b class="sp-w">VEXO</b></a>
<h1>Your drive to Schweitzer</h1>
<p>Whidbey Island to Schweitzer on <b>Sunday, Dec 27</b>, and home on <b>Wednesday, Dec 30</b>.</p>
<p>About {round(TOTAL_MILES, -1)} miles each way: Deception Pass, I-5, then I-90 over Snoqualmie Pass to Spokane, then US-95 north to Sandpoint.</p>
<p class="hq">{esc(sass("header"))}</p>
<span class="count">{esc(count)}</span>
</div></header>
<main class="wrap">
{"" if gone else trip_card(go, "Going to Schweitzer", ens, GO_ALTS, go_alts)}
{"" if gone else trip_card(back, "Coming home", ens, BACK_ALTS, back_alts)}
{live_html if live_first else ""}
{route_go}
{route_back}
{nws_go}
{nws_back}
{"" if live_first else live_html}
{snow_html}
{truck_html}
<section class="card"><h2>What the road signs mean</h2>{signs}</section>
<section class="card"><h2>Before you leave</h2>{quip(sass("check"))}{check}</section>
<section class="card"><h2>Helpful links</h2>{links}</section>
{err_html}
<footer>
<p><b>How this works:</b> Every 30 minutes this page checks four weather models (European, American, Canadian and German), extra "ensemble" runs for the chance of snow, the National Weather Service, and WSDOT's live pass reports. Drive times are our own estimates (about {fmt_dur(TOTAL_MIN)} of plain driving plus stops), with extra time added when snow or ice is expected. Always follow WSDOT, Idaho 511 and road signs over this page.</p>
<p>Weather data by <a href="https://open-meteo.com/">Open-Meteo.com</a> (CC BY 4.0) and the <a href="https://www.weather.gov/">National Weather Service</a>. Road data from <a href="https://wsdot.com/">WSDOT</a>. Updated {esc(updated)} Pacific.</p>
</footer>
</main>
<script>
document.querySelectorAll('.cams img').forEach(i=>i.addEventListener('click',()=>{{const z=document.createElement('div');z.className='zoom';z.innerHTML='<img src="'+i.src+'">';z.onclick=()=>z.remove();document.body.appendChild(z);}}));
setInterval(()=>{{if(!document.hidden)location.reload()}},15*60*1000);
// "Leaving now": re-time the trip from the moment they tap. Saved on the phone so it survives the auto-refresh.
const fmt=t=>new Date(t).toLocaleTimeString('en-US',{{hour:'numeric',minute:'2-digit',timeZone:'America/Los_Angeles'}});
const TRIP={json.dumps(tdata or {})};
const PD=[0,10,40,90],LD=[0,3,10,20];
const AGAIN=["Back on the road. Stop #N. Denny swears that was the last one.","Stop #N logged. At this rate you'll arrive in time for New Year's.","Stop #N. The co-pilot has started keeping a tally. It's on the fridge when you get home.","Rolling again after stop #N. Denny, the truck has a bigger tank than you do. That's the problem.","Stop #N. Ritzville called; they're naming a stall after you.","And we're off again (stop #N). Nobody say the word 'coffee' for the next hour.","Stop #N. The semis you passed an hour ago just waved."];
const hk=t=>{{const p=Object.fromEntries(new Intl.DateTimeFormat('en-CA',{{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',hourCycle:'h23'}}).formatToParts(new Date(t)).map(x=>[x.type,x.value]));return p.year+'-'+p.month+'-'+p.day+'T'+p.hour}};
const LVW=['','some slick spots','snow on the road','heavy snow or ice'];
function retime(dir,segs){{
  const d=TRIP[dir];if(!d)return null;
  let add=0,base=0,mBase=0,why=[],small={{min:0,at:[]}};const etas=[];const liveOn=d.live&&d.live.length;
  d.stops.forEach(([k,name,m,kind],i)=>{{
    const sg=segs.filter(x=>x.from===i).pop();
    if(sg||i===0){{const g=sg||segs[0];base=g.t;mBase=m;add=0;why=[];small={{min:0,at:[]}}}}
    const eta=base+(m-mBase+add)*6e4;etas.push(eta);
    const isPass=kind==='pass';
    if(isPass&&liveOn&&eta-Date.now()<4*3600e3){{d.live.forEach(x=>{{add+=x.min;why.push('+'+x.min+' min: '+x.why+' (WSDOT, live)')}});return}}
    const lv=(TRIP.lv[k]||{{}})[hk(eta)]||0;
    const extra=(isPass?PD:LD)[lv];
    if(extra>=10){{add+=extra;why.push('+'+extra+' min: '+LVW[lv]+' expected at '+name.split(' (')[0]+' around '+fmt(eta)+' (forecast)')}}
    else if(extra){{add+=extra;small.min+=extra;small.at.push(name.split(' (')[0].split(' and ')[0].replace('I-5 / I-405 through ',''))}}
  }});
  if(small.min)why.push('+'+small.min+' min: possible slick spots around '+small.at.join(', ')+' (forecast)');
  return {{etas,add,why,arrive:etas[etas.length-1]}};
}}
function loadLeft(){{let s=null;try{{s=JSON.parse(localStorage.getItem('xmasLeft')||'null')}}catch(e){{}}
  if(!s)return null;if(!s.segs)s.segs=[{{t:s.t,from:0}}];if(Date.now()-s.segs[s.segs.length-1].t>16*3600e3){{localStorage.removeItem('xmasLeft');return null}}return s}}
function applyLeft(){{
  const s=loadLeft();if(!s)return;const last=s.segs[s.segs.length-1].t;
  const card=document.querySelector('.trip[data-dir="'+s.dir+'"]');if(!card)return;
  const r=retime(s.dir,s.segs);if(!r)return;
  card.querySelector('.f-dep-l').textContent='You left at';card.querySelector('.f-dep').textContent=fmt(s.segs[0].t);
  const dm=Math.round((r.arrive-s.segs[0].t)/6e4/15)*15;card.querySelector('.f-dur').textContent='about '+Math.floor(dm/60)+' hr '+(dm%60?dm%60+' min':'')+' now';
  card.querySelector('.f-arr').textContent='about '+fmt(r.arrive)+' (maybe '+fmt(r.arrive+30*6e4)+')';
  const m=card.querySelector('.left-msg');m.hidden=false;
  const list=r.why.length?'<ul class="plain adds">'+r.why.map(w=>'<li>'+w.replace(/&/g,'&amp;').replace(/</g,'&lt;')+'</li>').join('')+'</ul>':'<p>No extra time needed for weather or road reports right now.</p>';
  const n=s.n||1;const hello=n<2?'<b>Drive safe!</b>':'<b>'+AGAIN[(n-2)%AGAIN.length].replace('#N','#'+(n-1))+'</b>';
  m.innerHTML=hello+' Times ahead now count from '+fmt(last)+(r.add?', with <b>'+r.add+' extra minutes</b> for road conditions:':'.')+list+'<p class="muted">Updates every time this page refreshes (every 15 minutes) with the latest WSDOT reports. <a href="#" class="reset">Undo</a></p>';
  m.querySelector('.reset').onclick=e=>{{e.preventDefault();localStorage.removeItem('xmasLeft');location.reload()}};
  const pi=TRIP[s.dir].stops.findIndex(x=>x[3]==='pass');
  card.querySelectorAll('.pass-eta').forEach(e=>e.textContent=fmt(r.etas[pi]));
  card.querySelector('.go-btn').textContent=n<2?'Stopped? Tap when you’re back on the road':'Back on the road (again)';
  const ol=document.querySelector('.stops[data-dir="'+s.dir+'"]');
  if(ol){{ol.querySelectorAll('.t').forEach((d,i)=>{{d.querySelector('.tt').textContent=fmt(r.etas[i])}});
    const sub=ol.closest('details').querySelector('.route-sub');if(sub)sub.textContent='Stop by stop, since you left at '+fmt(s.segs[0].t);ol.closest('details').open=true;ol.querySelectorAll('.dark').forEach(x=>x.remove())}}
}}
document.querySelectorAll('.go-btn').forEach(b=>b.addEventListener('click',()=>{{const now=Date.now();let o=loadLeft();
  if(o&&o.dir===b.dataset.dir){{const r=retime(o.dir,o.segs);let from=r.etas.findIndex(e=>e>now-15*6e4);if(from<1)from=from<0?r.etas.length-1:1;
    o.segs=o.segs.filter(x=>x.from<from);o.segs.push({{t:now,from}});o.n=(o.n||1)+1}}
  else o={{dir:b.dataset.dir,segs:[{{t:now,from:0}}],n:1}};
  localStorage.setItem('xmasLeft',JSON.stringify(o));applyLeft();b.closest('.trip').scrollIntoView({{behavior:'smooth'}})}}));
applyLeft();
</script>
</body></html>"""


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    try:
        models = fetch_models()
    except Exception as e:  # noqa: BLE001
        errors.append(f"Weather models: {e}")
        models = {}
    try:
        if os.environ.get("OFFLINE_WSDOT"):
            raise RuntimeError("skipped locally")
        ens = fetch_ensemble()
        log("ensemble members:", {k: len(v) for k, v in ens.items()})
    except Exception as e:  # noqa: BLE001
        errors.append(f"Ensemble: {e}")
        ens = {}
    fc, alerts = fetch_nws()
    ws = fetch_wsdot()
    go = plan_trip(models, GO_DAY, "go")
    back = plan_trip(models, BACK_DAY, "back")
    go_alts = [plan_trip(models, d, "go") for d in GO_ALTS]
    back_alts = [plan_trip(models, d, "back") for d in BACK_ALTS]
    try:
        totals = fetch_totals()
    except Exception as e:  # noqa: BLE001
        errors.append(f"Snow totals: {e}")
        totals = {}
    cold = coldest_night(models)
    tdata = trip_data(models, go, back, ws)
    page = render(go, back, go_alts, back_alts, ens, fc, alerts, ws, totals, cold, tdata)
    with open(os.path.join(OUT_DIR, "index.html"), "w") as f:
        f.write(page)
    summary = dict(updated=NOW.isoformat(), errors=errors,
                   go=None if not go else dict(level=go["overall"], depart=go["best"]["depart"].isoformat(), delay=go["delay"]),
                   back=None if not back else dict(level=back["overall"], depart=back["best"]["depart"].isoformat(), delay=back["delay"]))
    with open(os.path.join(OUT_DIR, "status.json"), "w") as f:
        json.dump(summary, f, indent=1)
    log(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
