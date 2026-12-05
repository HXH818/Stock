# 财报日历：只列"好公司"未来 30 天的财报，写入 earnings.json；由 bbi.py 调用，每天更新一次
#   范围（都是标普 500 成分股，所以都是美国公司）：
#     优质：智能选股的基本面合格名单（screen.json）
#     龙头：下面 BIG 里的大公司
#     持仓/关注：tracked.txt 里的代码，只保留标普 500 成分股
#     例外：台积电 TSM、阿斯麦 ASML 也算龙头
#     成长：不在标普 500 里、但市值 > 100 亿的美国公司，且营收在增长（季度同比 > 5%，财年同比 > 0%）
#           名单来自 Nasdaq 官网筛选器；只用于财报前瞻，智能选股不受影响
#   数据：雅虎财经的财报日期、盘前/盘后、EPS 和营收预期
import json
import requests
import pandas as pd
import yfinance as yf

TZ = "America/New_York"
BIG = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "NFLX", "ORCL", "JPM", "V", "MA",
       "LLY", "UNH", "XOM", "WMT", "COST", "HD", "BAC", "AMD", "CRM", "ADBE", "PLTR"]
FOREIGN = {"TSM": ("台积电", "Information Technology"), "ASML": ("阿斯麦", "Information Technology")}   # 例外：两家非美国龙头
VER = 5
MIN_CAP = 1e10                                               # 成长：市值门槛 100 亿美元
GICS = {"Technology": "Information Technology", "Healthcare": "Health Care", "Consumer Cyclical": "Consumer Discretionary",
        "Consumer Defensive": "Consumer Staples", "Financial Services": "Financials", "Basic Materials": "Materials"}
DAYS = 30

def load(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception: return default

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

def us_caps():
    """Nasdaq 筛选器：总部在美国的公司 → 市值（美元），每次运行只下载一次；失败时用上次保存的（us_caps.json）"""
    if _caps: return _caps
    try:
        r = requests.get("https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&download=true",
                         headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, timeout=30)
        out = {x["symbol"].strip().upper(): num(x.get("marketCap")) for x in r.json()["data"]["rows"]
               if x.get("country") == "United States" and num(x.get("marketCap")) and x["symbol"].strip().isalpha()}
        if len(out) > 2000:                                  # 正常应有 4000 多家，太少说明数据不对
            with open("us_caps.json", "w") as f: json.dump(out, f)
    except Exception as e:
        print("Nasdaq 名单失败，用上次的:", type(e).__name__)
    _caps.update(load("us_caps.json", {}) or {t: MIN_CAP * 2 for t in load("us_big.json", [])})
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

def one(t, today):
    tk = yf.Ticker(t)
    cal = tk.calendar or {}
    ds = [pd.Timestamp(d).strftime("%Y-%m-%d") for d in (cal.get("Earnings Date") or [])]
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
            print("财报失败:", t, type(e).__name__); continue
        if r:
            m = sp.get(t) or ({"name": FOREIGN[t][0], "sector": FOREIGN[t][1]} if t in FOREIGN else {})
            rows.append({**r, "name": m.get("name", t), "sector": m.get("sector", ""), "cats": cats[t]})
    for t in extra:
        try:
            r = one(t, today)
            if not r: continue
            ok, m = growing(t)
        except Exception as e:
            print("财报失败:", t, type(e).__name__); continue
        if ok:
            rows.append({**r, **m, "cats": ["成长"] + (["持仓/关注"] if t in tracked() else [])})
    rows.sort(key=lambda r: (r["date"], r["when"] != "盘前", r["t"]))
    out = {"ver": VER, "run_date": today, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "n": len(cats) + len(extra), "rows": rows}
    with open("earnings.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"财报完成：检查 {out['n']} 家，未来 {DAYS} 天有财报 {len(rows)} 家")

if __name__ == "__main__":
    main()
