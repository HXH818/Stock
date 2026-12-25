# 成交量异常：今天的股票成交量是平时（前 20 个交易日平均）的几倍
#   范围 = 和内部交易一样：优质 + 龙头 + 成长 + 标普500 + 中大盘（市值 ≥ 20 亿的美国公司）+ 持仓/关注
#   今天的量：Nasdaq 筛选器一次请求拿到全部股票的现价、涨跌、成交量（盘中是开盘到现在的累计）
#   平时的量：自己每天记下来（vol_hist.json）；刚开始没有记录的，用雅虎补一次最近两个月的日线
#   每个工作日只扫两次：开盘 9:50 后第一次运行（看早盘特别异常的），收盘 16:20 后第一次运行（全天的量，并记下来）
import json
import pandas as pd
import requests
import yfinance as yf
from earnings import load, tracked, growth_list, us_list, BIG, TZ

MIN_MID = 2e9            # 中大盘：市值下限 20 亿美元
X_MIN = 3                # 成交量 ≥ 平时 3 倍才列出
MIN_AVG_DOLLAR = 5e6     # 平时每天成交额至少 500 万美元（太冷门的不看）
MIN_DOLLAR = 2e7         # 今天成交额至少 2000 万美元
DAYS = 20                # 平时 = 前 20 个交易日平均
VER = 1

def fnum(s):
    try:
        return float(str(s).replace("$", "").replace(",", "").replace("%", "").strip())
    except Exception:
        return None

def universe(today):
    sp = {m["ticker"]: m for m in load("sp500.json", [])}
    names = {t: m.get("name", t) for t, m in sp.items()}
    cats = {}
    for r in load("screen.json", {}).get("rows", []): cats.setdefault(r["ticker"], []).append("优质")
    for t in BIG: cats.setdefault(t, []).append("龙头")
    for t, m in growth_list(sp, today).items():
        cats.setdefault(t, []).append("成长"); names[t] = m.get("name", t)
    for t in sp:
        if t not in cats: cats[t] = ["标普500"]
    for t in set(us_list(sp, MIN_MID)) - set(cats): cats[t] = ["中大盘"]
    for t in tracked(): cats.setdefault(t, []).append("持仓/关注")
    return cats, names

def screener():
    """Nasdaq 筛选器：全部美股的现价、涨跌%、成交量、名称"""
    r = requests.get("https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&download=true",
                     headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, timeout=30)
    out = {}
    for x in r.json()["data"]["rows"]:
        t = x["symbol"].strip().upper().replace("/", "-")
        out[t] = {"name": (x.get("name") or "").strip(), "last": fnum(x.get("lastsale")), "pct": fnum(x.get("pctchange")),
                  "vol": fnum(x.get("volume"))}
    return out

def seed(tickers, hist, today):
    """没有足够记录的股票：用雅虎补最近两个月的日线成交量（只在缺的时候做一次）"""
    for i in range(0, len(tickers), 200):
        part = tickers[i:i + 200]
        try:
            df = yf.download(part, period="2mo", interval="1d", group_by="ticker", progress=False, threads=True, auto_adjust=False)
        except Exception as e:
            print("成交量：雅虎补数据失败", type(e).__name__); continue
        for t in part:
            try:
                v = (df[t] if t in df.columns.get_level_values(0) else df)["Volume"].dropna()
            except Exception:
                continue
            h = hist.setdefault(t, {})
            for d, x in v.items():
                ds = d.strftime("%Y-%m-%d")
                if ds < today and x > 0: h.setdefault(ds, int(x))

def add_bbi(rows, today):
    """只给列出来的股票算日线 BBI（用今天的现价当今天的收盘）"""
    tk = [r["t"] for r in rows]
    if not tk: return
    try:
        df = yf.download(tk, period="3mo", interval="1d", group_by="ticker", progress=False, threads=True, auto_adjust=False)
    except Exception as e:
        print("成交量：BBI 数据失败", type(e).__name__); return
    for r in rows:
        try:
            c = (df[r["t"]] if r["t"] in df.columns.get_level_values(0) else df)["Close"].dropna()
            c = c[[d.strftime("%Y-%m-%d") < today for d in c.index]]
            c = pd.concat([c, pd.Series([r["last"]])], ignore_index=True)
            if len(c) < 24: continue
            bbi = sum(c.tail(n).mean() for n in (3, 6, 12, 24)) / 4
            r["bbi"] = {"bull": bool(r["last"] > bbi), "pct": round((r["last"] / bbi - 1) * 100, 1)}
        except Exception:
            continue

def main():
    now = pd.Timestamp.now(tz=TZ)
    today, hm = now.strftime("%Y-%m-%d"), now.hour * 60 + now.minute
    prev = load("vol.json", {})
    done = prev.get("scan", "") if prev.get("ver") == VER and prev.get("date") == today else ""
    slot = "" if now.weekday() >= 5 else "close" if hm >= 16 * 60 + 20 else "open" if hm >= 9 * 60 + 50 else ""
    if prev.get("ver") == VER and (not slot or done == slot or (slot == "open" and done == "close")):
        print("成交量异常：这次不需要更新"); return
    cats, names = universe(today)
    q = screener()
    hist = load("vol_hist.json", {})
    need = sorted(t for t in cats if len([d for d in hist.get(t, {}) if d < today]) < 10)
    if need:
        print(f"成交量：{len(need)} 只没有足够记录，用雅虎补一次")
        seed(need, hist, today)
    trading = slot == "close"                                    # 只在收盘后那次记今天的量（全天的量）
    rows = []
    for t, c in cats.items():
        x = q.get(t)
        if not x or not x["vol"] or not x["last"]: continue
        h = hist.setdefault(t, {})
        past = [v for d, v in sorted(h.items()) if d < today][-DAYS:]
        if len(past) < 10 or int(x["vol"]) == past[-1]: continue  # 和上一个交易日的量一模一样 = 今天休市（筛选器还是上一天的数据）
        if trading: h[today] = int(x["vol"])
        avg = sum(past) / len(past)
        if avg <= 0: continue
        r = x["vol"] / avg
        if r >= X_MIN and avg * x["last"] >= MIN_AVG_DOLLAR and x["vol"] * x["last"] >= MIN_DOLLAR:
            rows.append({"t": t, "name": names.get(t) or x["name"] or t, "cats": c, "last": x["last"], "pct": x["pct"],
                         "vol": int(x["vol"]), "avg": round(avg), "x": round(r, 1), "dollar": round(x["vol"] * x["last"])})
    for t in list(hist): hist[t] = dict(sorted(hist[t].items())[-(DAYS + 5):])
    with open("vol_hist.json", "w", encoding="utf-8") as f: json.dump(hist, f)
    rows.sort(key=lambda r: -r["x"])
    rows = rows[:200]
    add_bbi(rows, today)
    out = {"ver": VER, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "n": len(cats),
           "intraday": slot != "close", "date": today, "scan": slot or done, "rows": rows}
    with open("vol.json", "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False)
    print(f"成交量异常完成：检查 {len(cats)} 家，放量 {len(rows)} 家")

if __name__ == "__main__":
    main()
