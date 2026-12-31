# 财报日历：只列"好公司"未来 30 天的财报，写入 earnings.json；由 bbi.py 调用，每天更新一次
#   范围（都是标普 500 成分股，所以都是美国公司）：
#     优质：智能选股的基本面合格名单（screen.json）
#     龙头：下面 BIG 里的大公司
#     持仓/关注：tracked.txt 里的代码，只保留标普 500 成分股
#     例外：台积电 TSM、阿斯麦 ASML 也算龙头
#     成长：不在标普 500 里、但市值 > 100 亿的美国公司，且营收在增长（季度同比 > 5%，财年同比 > 0%）
#           名单来自 SEC 申报的股数 × 雅虎收盘价（见 us_caps）；只用于财报前瞻，智能选股不受影响
#   数据：雅虎财经的财报日期、盘前/盘后、EPS 和营收预期
import io
import json
import os
import re
import requests
import pandas as pd
import yfinance as yf

TZ = "America/New_York"
BIG = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "NFLX", "ORCL", "JPM", "V", "MA",
       "LLY", "UNH", "XOM", "WMT", "COST", "HD", "BAC", "AMD", "CRM", "ADBE", "PLTR"]
FOREIGN = {"TSM": ("台积电", "Information Technology"), "ASML": ("阿斯麦", "Information Technology")}   # 例外：两家非美国龙头
VER = 8
MIN_CAP = 1e10                                               # 成长：市值门槛 100 亿美元
GICS = {"Technology": "Information Technology", "Healthcare": "Health Care", "Consumer Cyclical": "Consumer Discretionary",
        "Consumer Defensive": "Consumer Staples", "Financial Services": "Financials", "Basic Materials": "Materials"}
DAYS = 30

def load(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception: return default

def sp1000(today):
    """标普 400（中盘）+ 标普 600（小盘）成分股：从维基百科读，每天读一次，存 sp1000.json；读取失败或数量不对，用上一次的名单"""
    old = load("sp1000.json", {})
    if old.get("date") == today and old.get("400") and old.get("600"): return old
    out = {"date": today}
    for n, lo, hi in (("400", 390, 410), ("600", 590, 615)):
        try:
            html = requests.get(f"https://en.wikipedia.org/wiki/List_of_S%26P_{n}_companies",
                                headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
            for t in pd.read_html(io.StringIO(html)):
                col = {str(c).strip().lower(): c for c in t.columns}
                sym = col.get("symbol") or col.get("ticker symbol") or col.get("ticker")
                if sym is None: continue
                nm, sec = col.get("security") or col.get("company"), col.get("gics sector")
                rows = [{"ticker": str(r[sym]).strip().upper().replace(".", "-"),
                         "name": str(r[nm]) if nm is not None else "", "sector": str(r[sec]) if sec is not None else ""}
                        for _, r in t.iterrows()]
                if lo <= len(rows) <= hi: out[n] = rows; break
            else:
                raise ValueError("没找到成分股表，或数量不对")
        except Exception as e:
            print(f"标普{n}：维基百科读取失败，改用上一次的名单:", e)
            out[n] = old.get(n, [])
    if out["400"] or out["600"]:
        with open("sp1000.json", "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False)
    return out

def _ndx_nasdaq():
    """纳斯达克官网的成分股接口（JSON）"""
    r = requests.get("https://api.nasdaq.com/api/quote/list-type/nasdaq100", timeout=30,
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
                              "Accept": "application/json, text/plain, */*", "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"})
    r.raise_for_status()
    rows = ((r.json().get("data") or {}).get("data") or {}).get("rows") or []
    return sorted({str(x.get("symbol", "")).strip().upper().replace(".", "-") for x in rows if x.get("symbol")})


def _ndx_wiki():
    """维基百科（2026 年底这页已经没有成分股表了，留着备用）"""
    html = requests.get("https://en.wikipedia.org/wiki/Nasdaq-100", headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
    best = []
    for t in pd.read_html(io.StringIO(html)):
        name = lambda c: " ".join(map(str, c)) if isinstance(c, tuple) else str(c)
        sym = next((c for c in t.columns if re.search(r"ticker|symbol", name(c), re.I)), None)
        if sym is None: continue
        ms = sorted({str(x).strip().upper().replace(".", "-") for x in t[sym] if re.fullmatch(r"[A-Z][A-Z.\-]{0,5}", str(x).strip())})
        if 95 <= len(ms) <= 106: return ms
        best = max(best, ms, key=len)
    return best


def ndx100(today):
    """纳斯达克 100 成分股：先读纳斯达克官网，不行再读维基百科；每天读一次，存 ndx100.json；都失败就用上一次的名单"""
    old = load("ndx100.json", {})
    if old.get("date") == today and old.get("members"): return old
    errs = []
    for src, fn in (("纳斯达克", _ndx_nasdaq), ("维基百科", _ndx_wiki)):
        try:
            ms = fn()
            if 95 <= len(ms) <= 106:
                out = {"date": today, "src": src, "members": ms}
                with open("ndx100.json", "w", encoding="utf-8") as f: json.dump(out, f)
                if os.path.exists("ndx100_err.json"): os.remove("ndx100_err.json")
                return out
            errs.append(f"{src}: 只读到 {len(ms)} 只")
        except Exception as e:
            errs.append(f"{src}: {type(e).__name__}: {str(e)[:150]}")
    print("纳指100：读取失败，改用上一次的名单:", errs)
    with open("ndx100_err.json", "w", encoding="utf-8") as f: json.dump({"date": today, "err": errs}, f, ensure_ascii=False)   # 留个记录方便排查
    return old

def tracked():
    try:
        with open("tracked.txt", encoding="utf-8") as f:
            return {l.strip().upper() for l in f if l.strip() and not l.startswith("#")}
    except FileNotFoundError:
        return set()

def num(v):
    try:
        v = float(v)
        return None if v != v else v
    except Exception:
        return None

_caps = {}

def build_caps():
    """美国公司市值 = 股数 × 收盘价
       股数：SEC XBRL 汇总（10-Q/10-K 封面上的流通股数，一次请求拿到全部公司）；只有向 SEC 交 10-Q/10-K 的公司才有，
             交 20-F 的外国公司自然不在里面（和原来"总部在美国"的意思接近）
       代码：SEC 公司名单，只要 Nasdaq / NYSE 上市的，每家公司取第一个代码
       价格：雅虎最近的收盘价"""
    email = os.environ.get("SEC_EMAIL", "").strip()
    if not email: raise RuntimeError("没有 SEC_EMAIL")
    h = {"User-Agent": f"HXH818-Stock {email}", "Accept-Encoding": "gzip, deflate"}
    j = requests.get("https://www.sec.gov/files/company_tickers_exchange.json", headers=h, timeout=30).json()
    tick = {}
    for r in (dict(zip(j["fields"], x)) for x in j["data"]):
        t = str(r.get("ticker") or "").upper()
        if r.get("exchange") in ("Nasdaq", "NYSE") and r["cik"] not in tick and t.isalpha(): tick[r["cik"]] = t
    shares, now = {}, pd.Timestamp.now(tz=TZ)
    for k in range(4):                                       # 最近 4 个季度，每家公司取日期最新的股数
        q = (now.tz_localize(None) - pd.DateOffset(months=3 * k)).to_period("Q")
        try:
            r = requests.get(f"https://data.sec.gov/api/xbrl/frames/dei/EntityCommonStockSharesOutstanding/shares/CY{q.year}Q{q.quarter}I.json",
                             headers=h, timeout=60)
            if r.status_code != 200: continue
            for x in r.json().get("data", []):
                c = x.get("cik")
                if c in tick and x.get("val") and (c not in shares or x["end"] > shares[c][1]): shares[c] = (float(x["val"]), x["end"])
        except Exception as e:
            print("市值名单：SEC 股数", q, type(e).__name__)
    if len(shares) < 2000: raise RuntimeError(f"SEC 股数只有 {len(shares)} 家")
    tk = sorted({tick[c] for c in shares})
    px = {}
    for i in range(0, len(tk), 250):
        part = tk[i:i + 250]
        try:
            df = yf.download(part, period="5d", interval="1d", group_by="ticker", progress=False, threads=True, auto_adjust=False)
        except Exception as e:
            print("市值名单：雅虎价格", type(e).__name__); continue
        lv0 = set(df.columns.get_level_values(0)) if isinstance(df.columns, pd.MultiIndex) else set()
        for t in part:
            try:
                c = (df[t] if t in lv0 else df)["Close"].dropna()
                if len(c): px[t] = float(c.iloc[-1])
            except Exception:
                continue
    return {tick[c]: round(v * px[tick[c]]) for c, (v, _) in shares.items() if tick[c] in px}

def us_caps():
    """美国公司 → 市值（美元），每天更新一次（us_caps.json）；更新失败时用上次保存的，并记在 status.json（会提醒）"""
    if _caps: return _caps
    import status
    c = load("us_caps.json", {})
    caps = c.get("caps", {}) if "caps" in c else c           # 兼容旧格式（直接是 代码 → 市值）
    today = pd.Timestamp.now(tz=TZ).strftime("%Y-%m-%d")
    if c.get("date") != today:
        try:
            new = build_caps()
            if len(new) < 2000: raise RuntimeError(f"只有 {len(new)} 家")
            for t, v in caps.items():                        # 这次没算出来的（如多种股份的公司）保留上次的
                new.setdefault(t, v)
            caps = new
            with open("us_caps.json", "w") as f: json.dump({"date": today, "caps": caps}, f)
            status.mark("市值名单", True)
            print(f"市值名单更新：{len(caps)} 家")
        except Exception as e:
            print("市值名单更新失败，用上次的:", type(e).__name__, e)
            status.mark("市值名单", False, e)
    _caps.update(caps or {t: MIN_CAP * 2 for t in load("us_big.json", [])})
    return _caps

def us_list(sp, lo, hi=float("inf")):
    """市值在 [lo, hi) 之间、不在标普 500 的美国公司；去掉优先股、单位等
       （5 个字母、去掉最后一个字母后是另一家已有公司，如 HBANZ → HBAN、GOOGM → GOOG）"""
    caps = us_caps()
    allt = set(caps) | set(sp)
    return sorted(t for t, v in caps.items() if lo <= v < hi and t not in sp and not (len(t) >= 5 and t[:-1] in allt))

def us_big(sp):
    """成长候选：市值 > 100 亿、总部在美国、不在标普 500 的公司"""
    return us_list(sp, MIN_CAP)

def growing(t):
    """营收在增长：最近一季同比 > 5%，最近一个财年同比 > 0%；同时返回名称和板块"""
    tk = yf.Ticker(t)
    i = tk.info
    rq, ry = num(i.get("revenueGrowth")), None
    r = tk.income_stmt.loc["Total Revenue"].dropna().sort_index(ascending=False)
    if len(r) >= 2 and r.iloc[1] > 0:
        ry = float(r.iloc[0] / r.iloc[1] - 1)
    ok = rq is not None and ry is not None and rq > 0.05 and ry > 0
    return ok, {"name": i.get("shortName") or t, "sector": GICS.get(i.get("sector"), i.get("sector") or "")}

def growth_list(sp, today):
    """成长名单（给内部交易用）：不在标普 500、市值 > 100 亿、营收在增长的美国公司；结果缓存 7 天（growth.json）"""
    c = load("growth.json", {})
    if c.get("date") and (pd.Timestamp(today) - pd.Timestamp(c["date"])).days < 7:
        ok = set(us_big(sp))                                 # 已缓存的名单也按最新规则过滤一次
        return {t: m for t, m in c["rows"].items() if t in ok}
    rows = {}
    for t in us_big(sp):
        try:
            ok, m = growing(t)
            if ok: rows[t] = m
        except Exception as e:
            print("营收失败:", t, type(e).__name__)
    with open("growth.json", "w", encoding="utf-8") as f:
        json.dump({"date": today, "rows": rows}, f, ensure_ascii=False)
    return rows

FAIL = [0]                     # 单家公司出错的次数（大部分都出错 = 代码或接口有问题，不保存）
SEEN = [0]                     # 这次运行里拿到"今天以后的财报日期"的公司数（几乎没有 = 雅虎出问题，不保存）
DIAG = {"cal": 0, "ed": 0, "none": 0, "past_only": 0, "err": {}, "sample": {}}   # 诊断：每种情况各多少家，写进 earnings.json

def next_dates(tk):
    """下次财报日期：先看 calendar（字典或表格两种格式），没有再看 get_earnings_dates 里未来的日期"""
    ds, cal = [], {}
    try:
        cal = tk.calendar
        if isinstance(cal, pd.DataFrame):
            cal = {str(i): list(cal.loc[i].dropna()) for i in cal.index} if "Earnings Date" in cal.index else cal.to_dict("list")
        ed = (cal or {}).get("Earnings Date") or []
        ds = [pd.Timestamp(d).strftime("%Y-%m-%d") for d in (ed if isinstance(ed, (list, tuple)) else [ed])]
        if ds: DIAG["cal"] += 1
    except Exception as e:
        print("财报日期（calendar）失败:", type(e).__name__)
        DIAG["err"]["calendar " + type(e).__name__] = DIAG["err"].get("calendar " + type(e).__name__, 0) + 1
    if not ds:
        try:
            ds = [pd.Timestamp(x).strftime("%Y-%m-%d") for x in tk.get_earnings_dates(limit=8).index]
            if ds: DIAG["ed"] += 1
        except Exception as e:
            print("财报日期（earnings_dates）失败:", type(e).__name__)
            DIAG["err"]["earnings_dates " + type(e).__name__] = DIAG["err"].get("earnings_dates " + type(e).__name__, 0) + 1
    today = pd.Timestamp.now(tz=TZ).strftime("%Y-%m-%d")
    if not ds: DIAG["none"] += 1
    elif max(ds) < today: DIAG["past_only"] += 1
    else: SEEN[0] += 1
    if getattr(tk, "ticker", "") in ("AAPL", "MSFT", "JPM", "NVDA"): DIAG["sample"][tk.ticker] = ds[:4]
    return ds, (cal if isinstance(cal, dict) else {})

def one(t, today):
    tk = yf.Ticker(t)
    ds, cal = next_dates(tk)                                 # cal 里还有预期 EPS / 营收
    ds = [d for d in ds if d >= today]
    if not ds: return None
    d = ds[0]
    if d > (pd.Timestamp(today) + pd.Timedelta(days=DAYS)).strftime("%Y-%m-%d"): return None
    when = ""
    try:                                                     # 盘前 / 盘后：看雅虎给的具体时间
        ed = tk.get_earnings_dates(limit=4)
        for ts in ed.index:
            ts = pd.Timestamp(ts).tz_convert(TZ) if pd.Timestamp(ts).tzinfo else pd.Timestamp(ts)
            if ts.strftime("%Y-%m-%d") == d and (ts.hour or ts.minute):
                when = "盘前" if ts.hour < 12 else "盘后"
    except Exception:
        pass
    try:
        mcap = num(tk.fast_info["marketCap"])                # 市值（美元）
    except Exception:
        mcap = None
    px = {}
    try:                                                     # 一年日线：日线 BBI 状态 + 距 52 周高点
        h = tk.history(period="1y", interval="1d")[["High", "Close"]].dropna()
        c = h["Close"]
        bbi = (c.rolling(3).mean() + c.rolling(6).mean() + c.rolling(12).mean() + c.rolling(24).mean()) / 4
        last, b, hi = float(c.iloc[-1]), float(bbi.iloc[-1]), float(h["High"].max())
        if b == b:                                           # 不是 NaN（上市不到 24 天就没有 BBI）
            px.update({"bull": last > b, "bbi_pct": round((last / b - 1) * 100, 2)})
        px.update({"last": round(last, 2), "hi52_pct": round((last / hi - 1) * 100, 1)})
    except Exception:
        pass
    return {"t": t, "date": d, "when": when, "tentative": len(ds) > 1,          # 给出两个日期 = 还没正式确认
            "eps": num(cal.get("Earnings Average")), "rev": num(cal.get("Revenue Average")), "mcap": mcap, **px}

def main():
    now = pd.Timestamp.now(tz=TZ)
    today = now.strftime("%Y-%m-%d")
    prev = load("earnings.json", {})
    if prev and prev.get("ver") == VER and (prev.get("run_date") == today or now.hour < 3):      # 每天凌晨 3 点以后更新一次（错开交易时段；改了代码会立即运行）
        print("财报：这次不需要更新"); return
    sp = {m["ticker"]: m for m in load("sp500.json", [])}
    good = {r["ticker"] for r in load("screen.json", {}).get("rows", [])}
    mine = {t for t in tracked() if t in sp}                 # 持仓/关注里的美国大公司（标普 500 成分股）
    cats = {}
    for t in good: cats.setdefault(t, []).append("优质")
    for t in BIG + list(FOREIGN): cats.setdefault(t, []).append("龙头")
    for t in mine: cats.setdefault(t, []).append("持仓/关注")
    extra = [t for t in us_big(sp) if t not in cats]         # 成长：先查财报日期，有财报的再查营收
    rows = []
    for t in sorted(cats):
        try:
            r = one(t, today)
        except Exception as e:
            print("财报失败:", t, type(e).__name__); FAIL[0] += 1; continue
        if r:
            m = sp.get(t) or ({"name": FOREIGN[t][0], "sector": FOREIGN[t][1]} if t in FOREIGN else {})
            rows.append({**r, "name": m.get("name", t), "sector": m.get("sector", ""), "cats": cats[t]})
    for t in extra:
        try:
            r = one(t, today)
            if not r: continue
            ok, m = growing(t)
        except Exception as e:
            print("财报失败:", t, type(e).__name__); FAIL[0] += 1; continue
        if ok:
            rows.append({**r, **m, "cats": ["成长"] + (["持仓/关注"] if t in tracked() else [])})
    if FAIL[0] > 0.5 * (len(cats) + len(extra)):
        raise RuntimeError(f"财报：{FAIL[0]} 家出错，超过一半，这次不保存")
    if SEEN[0] < 0.1 * (len(cats) + len(extra)):            # 正常时大部分公司都有下次财报日期：几乎没有 = 雅虎接口出问题，保留上次结果，下次运行再试
        with open("earnings_diag.json", "w", encoding="utf-8") as f: json.dump({"time": now.strftime("%Y-%m-%d %H:%M"), **DIAG}, f, ensure_ascii=False)
        raise RuntimeError(f"财报：只有 {SEEN[0]} 家拿到今天以后的财报日期，雅虎接口可能有问题，这次不保存（诊断见 earnings_diag.json）")
    rows.sort(key=lambda r: (r["date"], r["when"] != "盘前", r["t"]))
    out = {"ver": VER, "run_date": today, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "n": len(cats) + len(extra), "rows": rows, "diag": DIAG}
    with open("earnings.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"财报完成：检查 {out['n']} 家，未来 {DAYS} 天有财报 {len(rows)} 家")

if __name__ == "__main__":
    main()
