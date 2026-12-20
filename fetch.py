"""Fetch free market data (Yahoo Finance chart API, FRED CSV) and write site/data.json.
Standard library only. If one source fails, the previous value from the live site is kept."""
import calendar, csv, io, json, os, sys, time, urllib.parse, urllib.request

UA = {"User-Agent": "markets-dashboard/1.0 (personal GitHub Pages dashboard; hourly refresh)", "Accept": "*/*"}
ASSETS = {"gold": "GC=F", "silver": "SI=F", "dxy": "DX-Y.NYB", "oil": "BZ=F", "btc": "BTC-USD",
          "eth": "ETH-USD", "tnx": "^TNX"}
# public fallbacks when Yahoo refuses the runner: Stooq daily CSV, then a FRED daily series (close only)
STOOQ = {"gold": "xauusd", "silver": "xagusd", "dxy": "dx.f", "oil": "cb.f", "btc": "btcusd", "eth": "ethusd",
         "tnx": "10usy.b"}
FRED_ALT = {"dxy": "DTWEXBGS", "oil": "DCOILBRENTEU", "btc": "CBBTCUSD", "eth": "CBETHUSD", "tnx": "DGS10"}
# key: (series id, start date, monthly average?)
FRED = {"ff": ("DFF", "2005-01-01", True),
        "y2": ("DGS2", "2005-01-01", True), "cpi": ("CPIAUCSL", "2005-01-01", False),
        "ezcpi": ("CP0000EZ19M086NEST", "2005-01-01", False), "wcpi": ("FPCPITOTLZGWLD", "2000-01-01", False),
        "be": ("T5YIFR", "2005-01-01", True)}
START = 1162339200  # 2006-11-01
# Free-market US dollar in Iran, in toman (1 toman = 10 rials): public JSON files built from TGJU, two mirrors
IRAN = ["https://raw.githubusercontent.com/iran-market/iran-market.github.io/main/data/",
        "https://raw.githubusercontent.com/hidevs/tabloo/main/data/"]


def get(url, tries=2):
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
                return r.read().decode("utf-8")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 + 3 * i)
    raise last


def pack(rows):
    """rows: sorted (day number, high, low, close) -> the compact shape the page reads."""
    if len(rows) < 200:
        raise ValueError("too few bars")
    r5 = lambda x: float(f"{x:.6g}")
    hist = []
    for d, _, _, c in rows:
        hist += [d, r5(c)]
    daily = [[time.strftime("%Y-%m-%d", time.gmtime(d * 86400)), r5(h), r5(l), r5(c)] for d, h, l, c in rows[-270:]]
    return {"hist": hist, "daily": daily}


def daynum(s):
    return calendar.timegm(time.strptime(s, "%Y-%m-%d")) // 86400


def yahoo(sym):
    q = urllib.parse.quote(sym)
    j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{q}?period1={START}&period2={int(time.time())}&interval=1d", tries=1))
    res = j["chart"]["result"][0]
    off = res["meta"].get("gmtoffset", 0)
    ts, qt = res["timestamp"], res["indicators"]["quote"][0]
    rows = {}
    for t, h, l, c in zip(ts, qt["high"], qt["low"], qt["close"]):
        if c is None:
            continue
        day = (t + off) // 86400
        rows[day] = (day, h if h is not None else c, l if l is not None else c, c)
    return pack([rows[k] for k in sorted(rows)])


def stooq(sym):
    txt = get(f"https://stooq.com/q/d/l/?s={urllib.parse.quote(sym)}&d1=20061101&d2={time.strftime('%Y%m%d')}&i=d", tries=1)
    rows = []
    for r in list(csv.reader(io.StringIO(txt)))[1:]:
        try:
            rows.append((daynum(r[0]), float(r[2]), float(r[3]), float(r[4])))
        except (ValueError, IndexError):
            pass
    if not rows:
        raise ValueError("stooq: " + txt[:60].strip())
    return pack(sorted(rows))


def fred_price(sid):
    return pack([(daynum(d), v, v, v) for d, v in fred(sid, "2006-11-01", False)])


def iran_usd():
    """Daily candles since 2011 plus the latest 30-minute reading; the fresher mirror wins."""
    best, errs = None, []
    for base in IRAN:
        try:
            rows = {}
            for c in json.loads(get(base + "history/USD_IRR_FREE.json", tries=1))["data"]:
                if c.get("close") and c["close"] > 0:
                    d = daynum(c["t_tehran"][:10])
                    rows[d] = (d, c.get("high") or c["close"], c.get("low") or c["close"], c["close"])
            stamp = max(rows) * 86400
            try:
                now = next(x for x in json.loads(get(base + "popular.json", tries=1))["data"] if x["symbol"] == "USD_IRR_FREE")
                if now.get("price") and not now.get("stale"):
                    d, p = daynum(now["timestamp_tehran"][:10]), now["price"]
                    o = rows.get(d, (d, p, p, p))
                    rows[d] = (d, max(o[1], p), min(o[2], p), p)
                    stamp = calendar.timegm(time.strptime(now["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
            except Exception as e:  # noqa: BLE001
                errs.append(f"latest: {e!r}"[:100])
            if best is None or stamp > best[0]:
                best = (stamp, pack([rows[k] for k in sorted(rows)]))
                best[1]["asof"] = stamp
        except Exception as e:  # noqa: BLE001
            errs.append(f"{base[34:60]}: {e!r}"[:140])
    if best is None:
        raise RuntimeError(" | ".join(errs))
    return best[1]


def bonbast():
    """Latest daily Bonbast reading (toman) from the public archive, as a cross-check; it runs about a day behind."""
    base = "https://raw.githubusercontent.com/SamadiPour/rial-exchange-rates-archive/main/gregorian/"
    now = time.gmtime()
    for y, m in ((now.tm_year, now.tm_mon), (now.tm_year - (now.tm_mon == 1), (now.tm_mon - 2) % 12 + 1)):
        try:
            j = json.loads(get(f"{base}{y}/{m:02d}/full", tries=1))
            days = sorted(d for d in j if j[d].get("usd", {}).get("sell"))
            if days:
                u = j[days[-1]]["usd"]
                return {"d": days[-1].replace("/", "-"), "sell": u["sell"], "buy": u.get("buy")}
        except Exception:  # noqa: BLE001
            pass
    return None


def tehran_index(prev):
    """Tehran Stock Exchange overall index (TEDPIX), daily, in index points.

    The exchange's own site does not answer GitHub's servers, so the series is stitched from two public copies:
    a full archive from 2008 (Farmaanaa on Hugging Face, read once and then carried over from the previous run)
    and the priceto.day API for the recent years.
    """
    rows, errs = {}, []
    old = prev.get("assets", {}).get("tse") or {}
    h = old.get("hist") or []
    for i in range(0, len(h) - 1, 2):
        rows[h[i]] = (h[i], h[i + 1], h[i + 1], h[i + 1])
    for d, hi, lo, c in old.get("daily") or []:
        rows[daynum(d)] = (daynum(d), hi, lo, c)
    if len(rows) < 3000:
        try:
            base = "https://datasets-server.huggingface.co/rows?dataset=Farmaanaa/iran_tedpix_stock_index_daily&config=mart&split=train"
            off, total = 0, 1
            while off < total:
                j = json.loads(get(f"{base}&offset={off}&length=100"))
                total = j["num_rows_total"]
                for x in j["rows"]:
                    r = x["row"]
                    if r.get("close") and r["close"] > 0:
                        d = daynum(r["date_greg"][:10])
                        rows[d] = (d, r.get("high") or r["close"], r.get("low") or r["close"], r["close"])
                off += 100
                time.sleep(0.2)
        except Exception as e:  # noqa: BLE001
            errs.append(f"archive: {e!r}"[:140])
    try:
        j = json.loads(get(f"https://api.priceto.day/v1/history/points/tedpix?from=2023-01-01&to={time.strftime('%Y-%m-%d', time.gmtime(time.time() + 86400))}"))
        for x in j["result"]:
            if x.get("price") and x["price"] > 0:
                d = daynum(x["time"][:10])
                rows[d] = (d, max(x.get("high") or x["price"], x["price"]), min(x.get("low") or x["price"], x["price"]), x["price"])
    except Exception as e:  # noqa: BLE001
        errs.append(f"recent: {e!r}"[:140])
    if len(rows) < 200:
        raise RuntimeError(" | ".join(errs) or "no data")
    out = pack([rows[k] for k in sorted(rows)])
    out["asof"] = max(rows) * 86400
    out["notes"] = errs
    return out


def asset(key, sym):
    errs = []
    for name, fn in (("yahoo", lambda: yahoo(sym)), ("stooq", lambda: stooq(STOOQ[key])),
                     ("fred", lambda: fred_price(FRED_ALT[key]))):
        if name in DEAD:
            continue
        try:
            out = fn()
            out["source"] = name
            OK.add(name)
            print("ok", key, "via", name, flush=True)
            return out
        except KeyError:
            continue
        except Exception as e:  # noqa: BLE001
            errs.append(f"{name}: {e!r}"[:140])
            FAILS[name] = FAILS.get(name, 0) + 1
            if FAILS[name] >= 2 and name not in OK:
                DEAD.add(name)  # stop asking a source that refuses this runner
    raise RuntimeError(" | ".join(errs) or "no source")


FAILS, DEAD, OK = {}, set(), set()


def fred(sid, start, monthly):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}" + ("&fq=Monthly&fam=avg" if monthly else "")
    out = []
    if "fredgraph" in DEAD:
        raise RuntimeError("FRED skipped after repeated timeouts")
    try:
        txt = get(url, tries=1)
        OK.add("fredgraph")
    except Exception:
        FAILS["fredgraph"] = FAILS.get("fredgraph", 0) + 1
        if FAILS["fredgraph"] >= 2 and "fredgraph" not in OK:
            DEAD.add("fredgraph")
        raise
    for row in list(csv.reader(io.StringIO(txt)))[1:]:
        try:
            out.append([row[0], float(row[1])])
        except (ValueError, IndexError):
            pass
    if not out:
        raise ValueError("empty series")
    return out


def main():
    prev = {}
    if os.environ.get("PREV_URL"):
        try:
            prev = json.loads(get(os.environ["PREV_URL"], tries=1))
        except Exception:  # noqa: BLE001
            prev = {}
    data = {"stamp": int(time.time()), "assets": {}, "fred": {}, "errors": []}
    for key, sym in ASSETS.items():
        try:
            data["assets"][key] = asset(key, sym)
        except Exception as e:  # noqa: BLE001
            data["errors"].append(f"{key}: {e}")
            print("FAIL", key, repr(e), flush=True)
            if key in prev.get("assets", {}):
                data["assets"][key] = prev["assets"][key]
        time.sleep(1)
    try:
        data["assets"]["irr"] = iran_usd()
        data["assets"]["irr"]["bonbast"] = bonbast()
        data["assets"]["irr"]["source"] = "tgju"
        print("ok irr asof", time.strftime("%F %T", time.gmtime(data["assets"]["irr"]["asof"])), flush=True)
    except Exception as e:  # noqa: BLE001
        data["errors"].append(f"irr: {e}")
        print("FAIL irr", repr(e), flush=True)
        if "irr" in prev.get("assets", {}):
            data["assets"]["irr"] = prev["assets"]["irr"]
    try:
        data["assets"]["tse"] = tehran_index(prev)
        age = (time.time() - data["assets"]["tse"]["asof"]) / 86400
        if age < 8:  # only a fresh series is tracked in the performance ledger
            data["assets"]["tse"]["source"] = "tedpix"
        print("ok tse last bar", time.strftime("%F", time.gmtime(data["assets"]["tse"]["asof"])), f"({age:.0f} days old)",
              "bars", len(data["assets"]["tse"]["hist"]) // 2, data["assets"]["tse"]["notes"], flush=True)
    except Exception as e:  # noqa: BLE001
        data["errors"].append(f"tse: {e}")
        print("FAIL tse", repr(e), flush=True)
    for key, (sid, start, monthly) in FRED.items():
        try:
            data["fred"][key] = fred(sid, start, monthly)
            print("ok", key, flush=True)
        except Exception as e:  # noqa: BLE001
            data["errors"].append(f"{key}: {e}")
            print("FAIL", key, repr(e), flush=True)
            if key in prev.get("fred", {}):
                data["fred"][key] = prev["fred"][key]
    os.makedirs("site", exist_ok=True)
    with open("site/data.json", "w") as f:
        json.dump(data, f, separators=(",", ":"))
    print("assets:", sorted(data["assets"]), "fred:", sorted(data["fred"]), "errors:", data["errors"])
    if not data["assets"]:
        sys.exit("no market data at all")


if __name__ == "__main__":
    main()
