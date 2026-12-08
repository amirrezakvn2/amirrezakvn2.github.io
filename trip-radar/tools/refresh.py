#!/usr/bin/env python3
"""Trip Radar refresh: cheapest return flights from Milan (MXP, LIN, BGY) to
Schengen cities for every 2- or 3-night trip inside 22-30 Dec 2026, plus the
cheapest private stays for two adults at those cities.

Data: SerpApi (Google Travel Explore for flights, Google Hotels for stays).
The key is read from the SERPAPI_KEY environment variable and is never written
to disk. Results are merged into state.json, which the page reads.

Usage: python3 refresh.py STATE_JSON [--budget N] [--dry] [--stays-only]
"""
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request

ORIGIN = "MXP,LIN,BGY"
WIN_START = dt.date(2026, 12, 22)
WIN_END = dt.date(2026, 12, 30)
NIGHTS = (2, 3)
EUROPE = "/m/02j9z"  # Google knowledge-graph id for Europe
SCHENGEN = {
    "Austria", "Belgium", "Bulgaria", "Croatia", "Czechia", "Czech Republic",
    "Denmark", "Estonia", "Finland", "France", "Germany", "Greece", "Hungary",
    "Iceland", "Italy", "Latvia", "Liechtenstein", "Lithuania", "Luxembourg",
    "Malta", "Netherlands", "Norway", "Poland", "Portugal", "Romania",
    "Slovakia", "Slovenia", "Spain", "Sweden", "Switzerland",
}
MILAN_CODES = {"MXP", "LIN", "BGY"}
STAY_STALE_DAYS = 3
TOP_CITIES = 10
API = "https://serpapi.com/search.json"


def pairs():
    out = []
    for n in NIGHTS:
        d = WIN_START
        while d + dt.timedelta(days=n) <= WIN_END:
            out.append((d, d + dt.timedelta(days=n)))
            d += dt.timedelta(days=1)
    return sorted(out)


def pkey(a, b):
    return f"{a.isoformat()}_{b.isoformat()}"


def call(params, key):
    q = dict(params, api_key=key, currency="EUR", hl="en", gl="it")
    url = API + "?" + urllib.parse.urlencode(q)
    with urllib.request.urlopen(url, timeout=90) as r:
        data = json.load(r)
    if data.get("error"):
        raise RuntimeError(data["error"])
    return data


def searches_left(key):
    try:
        with urllib.request.urlopen(
            "https://serpapi.com/account.json?" + urllib.parse.urlencode({"api_key": key}), timeout=30
        ) as r:
            acct = json.load(r)
        return int(acct.get("total_searches_left", acct.get("plan_searches_left", 0)))
    except Exception as e:  # noqa: BLE001
        print("account check failed:", e, file=sys.stderr)
        return None


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_flights(a, b, key):
    data = call({
        "engine": "google_travel_explore", "departure_id": ORIGIN,
        "arrival_area_id": EUROPE, "outbound_date": a.isoformat(),
        "return_date": b.isoformat(), "type": 1, "travel_mode": 1, "adults": 1,
    }, key)
    out = []
    for d in data.get("destinations", []):
        code = (d.get("destination_airport") or {}).get("code") or ""
        price = num(d.get("flight_price"))
        if price is None or d.get("country") not in SCHENGEN or code in MILAN_CODES:
            continue
        if (d.get("name") or "").lower() in {"milan", "bergamo"}:
            continue
        out.append({
            "city": d.get("name"), "country": d.get("country"), "iata": code,
            "price": round(price), "airline": d.get("airline"),
            "stops": d.get("number_of_stops"), "mins": d.get("flight_duration"),
            "lat": (d.get("gps_coordinates") or {}).get("latitude"),
            "lng": (d.get("gps_coordinates") or {}).get("longitude"),
        })
    out.sort(key=lambda x: x["price"])
    return out


HOSTEL_WORDS = ("hostel", "ho (s) tel", "dorm", "backpack", "st christopher", "safestay", "generator ")


def parse_props(data, nights, kind):
    out = []
    for p in data.get("properties", []):
        name = p.get("name") or ""
        total = num((p.get("total_rate") or {}).get("extracted_lowest"))
        night = num((p.get("rate_per_night") or {}).get("extracted_lowest"))
        if total is None and night is not None:
            total = night * nights
        if total is None or any(w in name.lower() for w in HOSTEL_WORDS):
            continue
        srcs = []
        for pr in p.get("prices") or []:
            s = pr.get("source")
            v = num((pr.get("rate_per_night") or {}).get("extracted_lowest"))
            if s:
                srcs.append({"s": s, "n": v})
        out.append({
            "name": name, "type": "holiday rental" if kind == "rental" else (p.get("type") or "hotel"),
            "kind": kind, "total": round(total), "night": round(night) if night else None,
            "rating": p.get("overall_rating"), "reviews": p.get("reviews"),
            "stars": p.get("extracted_hotel_class"),
            "loc": p.get("location_rating"), "src": srcs[:4],
            "lat": (p.get("gps_coordinates") or {}).get("latitude"),
            "lng": (p.get("gps_coordinates") or {}).get("longitude"),
        })
    return out


def fetch_stays(city, country, a, b, key):
    """Two searches: 2-5 star hotels (hostels have no class) and holiday rentals."""
    n = (b - a).days
    base = {"engine": "google_hotels", "q": f"{city}, {country}",
            "check_in_date": a.isoformat(), "check_out_date": b.isoformat(),
            "adults": 2, "sort_by": 3}
    out, used = [], 0
    for kind, extra in (("hotel", {"hotel_class": "2,3,4,5", "rating": 7}),
                        ("rental", {"vacation_rentals": "true", "rating": 7})):
        try:
            out += parse_props(call(dict(base, **extra), key), n, kind)
            used += 1
        except Exception as e:  # noqa: BLE001
            print("stays part failed", city, kind, e, file=sys.stderr)
    out.sort(key=lambda x: x["total"])
    hotels = [x for x in out if x["kind"] == "hotel"][:8]
    rentals = [x for x in out if x["kind"] == "rental"][:8]
    return sorted(hotels + rentals, key=lambda x: x["total"]), used


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    path = args[0]
    dry = "--dry" in args
    force_stays = "--stays-only" in args
    budget = None
    if "--budget" in args:
        budget = int(args[args.index("--budget") + 1])
    key = os.environ.get("SERPAPI_KEY", "").strip()
    if not key and not dry:
        sys.exit("SERPAPI_KEY is not set")

    try:
        with open(path) as f:
            st = json.load(f)
    except FileNotFoundError:
        st = {}
    st.setdefault("flights", {})
    st.setdefault("stays", {})
    # stays saved before the hotel/rental split could include hostels: drop them
    st["stays"] = {k: v for k, v in st["stays"].items() if v.get("v") == 2}
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()

    live = [(a, b) for a, b in pairs() if a >= today]
    if not live:
        print("window passed: nothing to refresh")
        return
    # drop trips that have already left
    st["flights"] = {k: v for k, v in st["flights"].items() if k in {pkey(a, b) for a, b in live}}

    left = None if dry else searches_left(key)
    last_dep = max(a for a, _ in live)
    days = max(1, (last_dep - today).days + 1)
    if budget is None:
        if left is None:
            budget = 12
        else:
            first = not any(st["flights"].values())
            budget = min(left, 26) if first else max(1, min(left // days, 30))
    if left is not None:
        budget = min(budget, max(0, left - 2))
    print(f"searches left {left}, days {days}, budget {budget}")
    used = 0

    # 1) flights: missing pairs first, then the stalest
    def age(k):
        return st["flights"].get(k, {}).get("checked", "")
    order = sorted((pkey(a, b) for a, b in live), key=age)
    fl_budget = min(len(order), max(3, round(budget * 0.6)) if any(st["flights"].values()) else budget - 8)
    fl_budget = 0 if force_stays else max(0, min(fl_budget, budget))
    for k in order[:fl_budget]:
        a, b = (dt.date.fromisoformat(x) for x in k.split("_"))
        if dry:
            print("would fetch flights", k)
            continue
        try:
            st["flights"][k] = {"checked": now.isoformat(timespec="minutes"), "dests": fetch_flights(a, b, key)}
            used += 1
            print("flights", k, len(st["flights"][k]["dests"]))
        except Exception as e:  # noqa: BLE001
            print("flights failed", k, e, file=sys.stderr)

    # 2) stays: for the cheapest cities, their cheapest date pair, stale first
    best = {}
    for k, v in st["flights"].items():
        for d in v.get("dests", []):
            c = (d["city"], d["country"])
            if c not in best or d["price"] < best[c][1]["price"]:
                best[c] = (k, d)
    ranked = sorted(best.items(), key=lambda x: x[1][1]["price"])
    queue = []
    for (city, country), (k, d) in ranked[:TOP_CITIES]:
        sk = f"{city}|{k}"
        old = st["stays"].get(sk)
        fresh = (not force_stays) and old and old.get("v") == 2 and (now - dt.datetime.fromisoformat(old["checked"])).days < STAY_STALE_DAYS
        if not fresh:
            queue.append((sk, city, country, k))
    for sk, city, country, k in queue:
        if budget - used < 2:
            break
        a, b = (dt.date.fromisoformat(x) for x in k.split("_"))
        if dry:
            print("would fetch stays", sk)
            used += 2
            continue
        items, u = fetch_stays(city, country, a, b, key)
        used += u
        if u:
            st["stays"][sk] = {"checked": now.isoformat(timespec="minutes"), "city": city, "v": 2,
                               "country": country, "pair": k, "items": items}
            print("stays", sk, len(items))

    st["stays"] = {k: v for k, v in st["stays"].items() if v.get("pair") in st["flights"]}
    st["updated"] = now.isoformat(timespec="minutes")
    st["searches_left"] = None if left is None else left - used
    st["window"] = [WIN_START.isoformat(), WIN_END.isoformat()]
    if not dry:
        with open(path, "w") as f:
            json.dump(st, f, ensure_ascii=False, separators=(",", ":"))
    print(f"used {used} searches")


if __name__ == "__main__":
    main()
