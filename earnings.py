# 财报日历：只列"好公司"未来 30 天的财报，写入 earnings.json；由 bbi.py 调用，每天更新一次
#   范围（都是标普 500 成分股，所以都是美国公司）：
#     优质：智能选股的基本面合格名单（screen.json）
#     龙头：下面 BIG 里的大公司
#     持仓/关注：tracked.txt 里的代码，只保留标普 500 成分股
#     例外：台积电 TSM、阿斯麦 ASML 也算龙头
#   数据：雅虎财经的财报日期、盘前/盘后、EPS 和营收预期
import json
import pandas as pd
import yfinance as yf

TZ = "America/New_York"
BIG = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "NFLX", "ORCL", "JPM", "V", "MA",
       "LLY", "UNH", "XOM", "WMT", "COST", "HD", "BAC", "AMD", "CRM", "ADBE", "PLTR"]
FOREIGN = {"TSM": ("台积电", "Information Technology"), "ASML": ("阿斯麦", "Information Technology")}   # 例外：两家非美国龙头
VER = 3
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
    return {"t": t, "date": d, "when": when, "tentative": len(ds) > 1,          # 给出两个日期 = 还没正式确认
            "eps": num(cal.get("Earnings Average")), "rev": num(cal.get("Revenue Average")), "mcap": mcap}

def main():
    now = pd.Timestamp.now(tz=TZ)
    today = now.strftime("%Y-%m-%d")
    prev = load("earnings.json", {})
    if prev and prev.get("ver") == VER and (prev.get("run_date") == today or now.hour < 6):      # 每天早上 6 点以后更新一次（第一次部署时立即运行）
        print("财报：这次不需要更新"); return
    sp = {m["ticker"]: m for m in load("sp500.json", [])}
    good = {r["ticker"] for r in load("screen.json", {}).get("rows", [])}
    mine = {t for t in tracked() if t in sp}                 # 持仓/关注里的美国大公司（标普 500 成分股）
    cats = {}
    for t in good: cats.setdefault(t, []).append("优质")
    for t in BIG + list(FOREIGN): cats.setdefault(t, []).append("龙头")
    for t in mine: cats.setdefault(t, []).append("持仓/关注")
    rows = []
    for t in sorted(cats):
        try:
            r = one(t, today)
        except Exception as e:
            print("财报失败:", t, type(e).__name__); continue
        if r:
            m = sp.get(t) or ({"name": FOREIGN[t][0], "sector": FOREIGN[t][1]} if t in FOREIGN else {})
            rows.append({**r, "name": m.get("name", t), "sector": m.get("sector", ""), "cats": cats[t]})
    rows.sort(key=lambda r: (r["date"], r["when"] != "盘前", r["t"]))
    out = {"ver": VER, "run_date": today, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "n": len(cats), "rows": rows}
    with open("earnings.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"财报完成：检查 {len(cats)} 家，未来 {DAYS} 天有财报 {len(rows)} 家")

if __name__ == "__main__":
    main()
