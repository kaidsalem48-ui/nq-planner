#!/usr/bin/env python3
"""Collect timestamped public quotes; derive conditions with documented rules."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, time, timezone
import json
import math
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
from record_market_conditions import record, validate

HERE = Path(__file__).resolve().parent
NY = ZoneInfo("America/New_York")
TECH = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA"]
QUARTER_CODES = {3: "H", 6: "M", 9: "U", 12: "Z"}
QUARTER_NAMES = {3: "Mar", 6: "Jun", 9: "Sep", 12: "Dec"}


class MarketClosed(Exception):
    """A scheduled closure has no regular-session conditions to publish."""

def fetch(symbol, interval="1m"):
    explicit_nq = symbol.startswith("NQ") and symbol.endswith(".CME")

    def chart(chart_range):
        url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + quote(symbol, safe="") +
               "?interval=" + interval + "&range=" + chart_range + "&includePrePost=true")
        data = json.load(urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 NQPlanner/1.0"}), timeout=25))
        result = data["chart"]["result"][0]
        if result["meta"]["symbol"] != symbol:
            raise ValueError("Provider returned another instrument")
        if explicit_nq:
            verify_contract_metadata(symbol, result["meta"])
        q = result["indicators"]["quote"][0]
        bars = {}
        for i, timestamp in enumerate(result.get("timestamp", [])):
            values = [q[k][i] for k in ["open", "high", "low", "close"]]
            if timestamp % 60 == 0 and all(isinstance(v, (float, int)) and math.isfinite(v) for v in values):
                bars[timestamp] = values
        return {"meta": result["meta"], "bars": bars, "url": url}

    primary = chart("5d")
    # Yahoo can return current contract metadata but no chart timestamps for
    # 5d, while the same explicit contract has valid 7d bars. Never substitute
    # a continuous contract or treat an empty 5d chart as a zero range.
    return chart("7d") if explicit_nq and not primary["bars"] else primary


def verify_contract_metadata(symbol, meta):
    """Reject a Yahoo chart whose contract label disagrees with its explicit symbol."""
    code, year = symbol[2], symbol[3:5]
    month = next((m for m, c in QUARTER_CODES.items() if c == code), None)
    expected = f"{QUARTER_NAMES[month]} {year}" if month else ""
    if meta.get("symbol") != symbol or not expected or not str(meta.get("shortName", "")).endswith(expected):
        raise ValueError("Provider contract metadata does not match " + symbol)


def lead_contract(day: date):
    """Use CME's customary Monday roll, independent of Yahoo's lagging NQ=F label."""
    year, month = day.year, ((day.month + 2) // 3) * 3
    first = date(year, month, 1)
    third_friday = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    roll = third_friday - timedelta(days=4)
    if day >= roll:
        month += 3
        if month > 12:
            year, month = year + 1, 3
    return f"NQ{QUARTER_CODES[month]}{year % 100:02d}.CME"


def instant(day, hour, minute=0):
    return int(datetime.combine(day, time(hour, minute), NY).timestamp())

def complete(bars, start, end, step=60, stamped=False):
    # Every expected bar is required for an exact measurement. A provider gap
    # cannot be assumed to contain no new high or low.
    keys = list(range(start, end + 1, step))
    if not keys or not all(k in bars for k in keys):
        return None
    return [(k, bars[k]) for k in keys] if stamped else [bars[k] for k in keys]

def legs(stamped, start):
    # High, low and when each printed, as minutes after the 18:00 NY open, so the app can show both swings.
    hi = max(stamped, key=lambda kb: kb[1][1])
    lo = min(stamped, key=lambda kb: kb[1][2])
    return {"mcOvernightOpen": round(stamped[0][1][0], 2), "mcOvernightHigh": round(hi[1][1], 2),
            "mcOvernightLow": round(lo[1][2], 2), "mcOvernightClose": round(stamped[-1][1][3], 2),
            "mcOvernightHighMin": (hi[0] - start) // 60, "mcOvernightLowMin": (lo[0] - start) // 60}

def observed_range_floor(bars, start, end, step):
    """Return a high-low lower bound from actual same-contract bars, never a full range."""
    observed = [(k, bars[k]) for k in range(start, end + 1, step) if k in bars]
    if not observed or end not in bars:
        return None
    high = max(observed, key=lambda kb: kb[1][1])
    low = min(observed, key=lambda kb: kb[1][2])
    expected = (end - start) // step + 1
    return {"range": round(high[1][1] - low[1][2], 2), "high": high,
            "low": low, "first": observed[0][0], "missing": expected - len(observed),
            "expected": expected}

def direction(change, tolerance):
    return "Rising" if change > tolerance else "Falling" if change < -tolerance else "Flat"


def market_closed(day, calendar):
    return day.weekday() > 4 or calendar.get(day.isoformat(), {}).get("holidayType") == "closed"

def build(results, now, calendar):
    today = now.astimezone(NY).date()
    day = today.isoformat()
    if market_closed(today, calendar):
        return {"date": day, "recordedAt": now.isoformat(), "values": {}, "sources": []}, [
            "Market closed; no market-condition quotes collected"
        ]
    cutoff = int(now.timestamp()) // 60 * 60 - 60
    values, sources, diagnostics = {}, [], []
    def add(data, fields, timestamp, title):
        if not fields:
            return
        if datetime.fromtimestamp(timestamp, NY).date() != today or timestamp > now.timestamp():
            return
        values.update(fields)
        sources.append({"title": title, "url": data["url"], "asOf": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(), "fields": list(fields)})
    for symbol, key, trend, tolerance in [("^VIX", "mcVix", "mcVol", .02), ("^TNX", "mcYieldLevel", "mcYields", .01), ("DX-Y.NYB", "mcDxy", "mcDollar", .05)]:
        data = results.get(symbol)
        if not data:
            diagnostics.append(symbol + " feed unavailable")
            continue
        meta = data["meta"]
        timestamp, price = meta.get("regularMarketTime", 0), meta.get("regularMarketPrice")
        if not isinstance(price, (int, float)) or not math.isfinite(price):
            continue
        fields = {key: price}
        previous = meta.get("previousClose")
        if isinstance(previous, (int, float)) and previous > 0:
            change = (price / previous - 1) if symbol == "^VIX" else price - previous
            change_key = {"^VIX": "mcVixChange", "^TNX": "mcYieldChangeBp", "DX-Y.NYB": "mcDxyChange"}[symbol]
            fields[change_key] = round(change * (100 if symbol in ("^VIX", "^TNX") else 1), 4)
            fields[trend] = ("Expanding" if change > tolerance else "Contracting" if change < -tolerance else "Stable") if symbol == "^VIX" else direction(change, tolerance)
        add(data, fields, timestamp, symbol + " quote; direction versus prior close" + (" (VIX +/-2%)" if symbol == "^VIX" else ""))
    nq_symbols = [s for s in results if s.startswith("NQ") and s.endswith(".CME")]
    nq = results.get(nq_symbols[0]) if nq_symbols else None
    session = calendar.get(day)
    close_hour = 13 if session and session.get("holidayType") == "half" else 16
    if nq:
        bars = {k: v for k, v in nq["bars"].items() if k <= cutoff}
        previous = today - timedelta(days=1)
        while previous.weekday() > 4 or calendar.get(previous.isoformat(), {}).get("holidayType") == "closed":
            previous -= timedelta(days=1)
        prior_hour = 13 if calendar.get(previous.isoformat(), {}).get("holidayType") == "half" else 16
        prior_start, prior_end = instant(previous, 9, 30), instant(previous, prior_hour) - 60
        prior = complete(bars, prior_start, prior_end)
        # Prior-session data is calculated/observed now, with its baseline explicit.
        latest = max((k for k in bars if datetime.fromtimestamp(k, NY).date() == today), default=0)
        if prior and latest:
            add(nq, {"mcPriorRange": round(max(b[1] for b in prior) - min(b[2] for b in prior), 2)}, latest, nq_symbols[0] + " prior RTH range " + previous.isoformat() + " (recomputed at observation time)")
        # The 18:00–02:00 NY window ends with the 01:59 completed bar.
        overnight_start, overnight_end = instant(today - timedelta(days=1), 18), instant(today, 2) - 60
        premarket_end = max((k for k in bars if overnight_start <= k <= min(cutoff, overnight_end)), default=0)
        if cutoff < overnight_end and overnight_start in bars and premarket_end:
            add(nq, {"mcOvernightSoFar": round(bars[premarket_end][3] - bars[overnight_start][0], 2)}, premarket_end, nq_symbols[0] + " overnight so far: completed source-minute close minus prior 18:00 open; provisional until 02:00 NY")
        overnight = complete(bars, overnight_start, overnight_end, stamped=True) if cutoff >= overnight_end else None
        if cutoff >= overnight_end and overnight_start in bars and overnight_end in bars:
            add(nq, {"mcOvernight": round(bars[overnight_end][3] - bars[overnight_start][0], 2)}, overnight_end, nq_symbols[0] + " 01:59 close minus prior 18:00 open; 02:00 NY boundary, exact endpoints")
        overnight_data = nq
        resolution = "1-minute"
        if overnight is None and cutoff >= overnight_end and results.get(nq_symbols[0] + ":5m"):
            five = results[nq_symbols[0] + ":5m"]
            overnight = complete(five["bars"], overnight_start, overnight_end - 240, 300, stamped=True)
            overnight_data, resolution = five, "5-minute"
        if overnight:
            swing = legs(overnight, overnight_start)
            overnight = [b for _, b in overnight]
            net = overnight[-1][3] - overnight[0][0]
            span = max(b[1] for b in overnight) - min(b[2] for b in overnight)
            behavior = "Trend up" if span and net / span >= .6 else "Trend down" if span and net / span <= -.6 else "Balanced"
            add(overnight_data, {"mcOvernight": round(net, 2), "mcOvernightRange": round(span, 2), "mcOvernightType": behavior, **swing}, overnight_end, nq_symbols[0] + " complete " + resolution + " bars, 18:00 open to 01:59 close (02:00 NY boundary); trend if net/range >=60%")
            # London vs Asia (his seek & destroy check): did London (02:00 NY until 8:00) run the Asia
            # session's high, low or both? Asia = the 18:00-02:00 window above. Read until 7:59 only.
            london_start, london_end = instant(today, 2), min(cutoff, instant(today, 8) - 60)
            lk = [k for k in sorted(bars) if london_start <= k <= london_end]
            if len(lk) >= 10:
                ah, al = swing["mcOvernightHigh"], swing["mcOvernightLow"]
                lh, ll = max(bars[k][1] for k in lk), min(bars[k][2] for k in lk)
                took = "both" if lh > ah and ll < al else "high" if lh > ah else "low" if ll < al else "none"
                last = lk[-1]
                add(nq, {"mcLondonHigh": round(lh, 2), "mcLondonLow": round(ll, 2), "mcLondonAsiaHigh": ah, "mcLondonAsiaLow": al,
                         "mcLondonTook": took, "mcLondonThrough": datetime.fromtimestamp(last + 60, NY).strftime("%H:%M")},
                    last, nq_symbols[0] + " London 02:00 NY to " + datetime.fromtimestamp(last + 60, NY).strftime("%H:%M") + " vs Asia 18:00-02:00 high/low")
        elif cutoff >= overnight_end:
            # Missing bars prevent an exact range, but observed highs and lows are
            # still a valid *lower bound*. A 500+ floor alone establishes that the
            # user's 500-point Risky threshold was crossed. Never call it full.
            candidates = []
            for data, step, last_bar, label in [(nq, 60, overnight_end, "1m")]:
                floor = observed_range_floor(data["bars"], overnight_start, last_bar, step)
                if floor:
                    candidates.append((floor, data, label))
            five = results.get(nq_symbols[0] + ":5m")
            if five:
                floor = observed_range_floor(five["bars"], overnight_start, overnight_end - 240, 300)
                if floor:
                    candidates.append((floor, five, "5m"))
            if candidates:
                floor, data, label = max(candidates, key=lambda item: item[0]["range"])
                clock = lambda stamp: datetime.fromtimestamp(stamp, NY).strftime("%H:%M")
                title = (nq_symbols[0] + " 18:00-02:00 NY observed high-low lower bound " + label +
                         "; high " + str(floor["high"][1][1]) + " @" + clock(floor["high"][0]) +
                         ", low " + str(floor["low"][1][2]) + " @" + clock(floor["low"][0]) +
                         "; " + str(floor["missing"]) + "/" + str(floor["expected"]) + " bars missing, first " + clock(floor["first"]))
                add(data, {"mcOvernightRangeMin": floor["range"]}, overnight_end, title)
        rth_start = instant(today, 9, 30)
        end = min(cutoff, instant(today, close_hour) - 60, latest)
        current = complete(bars, rth_start, end) if end >= rth_start else None
        if current:
            span = max(b[1] for b in current) - min(b[2] for b in current)
            net = current[-1][3] - current[0][0]
            fields = {"mcRange": round(span, 2), "marketType": "Trend up" if span and net / span >= .6 else "Trend down" if span and net / span <= -.6 else "Range"}
            if prior:
                fields["marketGapPoints"] = round(current[0][0] - prior[-1][3], 2)
            add(nq, fields, end, nq_symbols[0] + " complete RTH bars; behavior heuristic net/range >=60%; gap versus prior RTH close")
        else:
            diagnostics.append("NQ RTH bars not yet available or incomplete")
        if not overnight:
            if "mcOvernightRangeMin" in values:
                diagnostics.append("Exact overnight range incomplete; observed-bar high-low lower bound " +
                                   str(values["mcOvernightRangeMin"]) + " NQ points only")
            else:
                diagnostics.append("Full defined overnight window not yet available or incomplete")
        # All eight instruments must share the exact same completed minute and a previous RTH baseline.
        if all(s in results for s in TECH):
            common = set(bars)
            for symbol in TECH:
                common &= set(results[symbol]["bars"])
            common = [k for k in common if instant(today, 4) <= k <= min(cutoff, instant(today, close_hour) - 60)]
            stamp = max(common, default=0)
            baselines = {}
            for symbol in TECH:
                prior_keys = [k for k in results[symbol]["bars"] if prior_start <= k <= prior_end]
                if prior_keys and max(prior_keys) >= prior_end - 60:
                    baselines[symbol] = results[symbol]["bars"][max(prior_keys)][3]
            if stamp and len(baselines) == 7 and prior:
                change = bars[stamp][3] - prior[-1][3]
                add(nq, {"mcDirection": "Up" if change > 0 else "Down" if change < 0 else "Flat"}, stamp, nq_symbols[0] + " direction vs prior RTH close; synchronized minute")
                for symbol in TECH:
                    add(results[symbol], {"mc" + symbol: round((results[symbol]["bars"][stamp][3] / baselines[symbol] - 1) * 100, 3)}, stamp, symbol + " synchronized change vs prior RTH close " + previous.isoformat())
    # Interpret rates and dollar only at a shared, completed observation minute.
    rate, dollar = results.get("^TNX"), results.get("DX-Y.NYB")
    if rate and dollar:
        common = set(rate["bars"]) & set(dollar["bars"])
        stamp = max((k for k in common if instant(today, 0) <= k <= cutoff), default=0)
        rb, db = rate["meta"].get("previousClose"), dollar["meta"].get("previousClose")
        if stamp and isinstance(rb, (int, float)) and isinstance(db, (int, float)):
            y = direction(rate["bars"][stamp][3] - rb, .01)
            d = direction(dollar["bars"][stamp][3] - db, .05)
            macro = "Headwinds" if y == d == "Rising" else "Supportive" if y == d == "Falling" else "Mixed"
            title = "Macro heuristic at synchronized minute: yield " + y.lower() + ", dollar " + d.lower() + "; both rising=headwinds, both falling=supportive, otherwise mixed (not a forecast)"
            add(rate, {"mcMacro": macro, "mcMacroYieldChangeBp": round((rate["bars"][stamp][3] - rb) * 100, 4)}, stamp, title)
            add(dollar, {"mcMacro": macro, "mcMacroDxyChange": round(dollar["bars"][stamp][3] - db, 4)}, stamp, title)
    return {"date": day, "recordedAt": now.isoformat(), "values": values, "sources": sources}, diagnostics

def collect():
    now = datetime.now(timezone.utc)
    local = now.astimezone(NY)
    calendar = {d["date"]: d for d in json.loads((HERE / "data.json").read_text(encoding="utf-8"))["days"]}
    if market_closed(local.date(), calendar):
        raise MarketClosed("Market closed on " + local.date().isoformat() +
                           " NY; previous recordings preserved, no quotes collected or published")
    # CME's customary lead-month roll is the Monday before the third Friday.
    # NQ=F metadata can remain on the expiring month after that roll; do not use it.
    contract = lead_contract(local.date())
    symbols = ["^VIX", "^TNX", "DX-Y.NYB", contract] + TECH
    results, failures = {}, []
    def one(symbol):
        try:
            return symbol, fetch(symbol), None
        except Exception as error:
            return symbol, None, type(error).__name__
    with ThreadPoolExecutor(max_workers=4) as pool:
        for symbol, data, error in pool.map(one, symbols):
            if data:
                results[symbol] = data
            else:
                failures.append(symbol + ": " + error)
    try:
        results[contract + ":5m"] = fetch(contract, "5m")
    except Exception:
        failures.append("NQ 5-minute fallback unavailable")
    snapshot, diagnostics = build(results, datetime.now(timezone.utc), calendar)
    # Use post-fetch timestamp so every included observation precedes recording.
    snapshot["recordedAt"] = datetime.now(timezone.utc).isoformat()
    validate(snapshot)
    return snapshot, failures + diagnostics

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deploy", action="store_true")
    parser.add_argument("--output", type=Path, default=HERE / "work" / "automatic-snapshot.json")
    args = parser.parse_args()
    try:
        snapshot, diagnostics = collect()
    except MarketClosed as closed:
        print(closed)
        raise SystemExit(0)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    print("Collected", len(snapshot["values"]), "fields for", snapshot["date"])
    print("Coverage:", "; ".join(diagnostics) or "All measurable quote fields available")
    if not snapshot["values"]:
        raise SystemExit("No verified measurements; previous recordings preserved")
    record(snapshot, args.deploy)
