# 优质公司 + BBI 选股，写入 screen.json。每个交易日运行两次：
#   美东 12:30 以后一次 = 盘中预览（今天的日线还没收盘，结果是临时的）
#   美东 17:00 以后一次 = 收盘数据（正式）
#   基本面（缓存在 fundamentals.json，都在凌晨 3–6 点刷新）：每家公司财报日后第 1 天、第 3 天各刷新一次（雅虎有时慢一两天）；
#     交了 10-Q / 10-K 后再刷新一次（reports.json，内部交易读 SEC 目录时顺便记下）；另外每 15 天全部刷新一次兜底
#     营收增长：最近一季同比 > 5%，且最近一个财年同比 > 0%，营业利润率 > 15%，自由现金流/营收 > 10%，净负债/EBITDA < 2；排除金融板块
#   技术面：日线 BBI = (MA3 + MA6 + MA12 + MA24) / 4，收盘价 > BBI 为站上
import io, json, os, time
import pandas as pd
import requests
import yfinance as yf

TZ = "America/New_York"
RULES = {"rev_growth": 0.05, "rev_year": 0.0, "op_margin": 0.15, "fcf_margin": 0.10, "nd_ebitda": 2.0}
EXCLUDE_SECTORS = {"Financials"}
FUND_DAYS = 15        # 每 15 天全部刷新一次（兜底）
FUND_VER = 2          # 基本面口径版本：改了口径就提高版本号，下次运行会自动重新下载

def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

def save(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)

def sp500():
    """从维基百科读取标普500 成分股：代码、名称、板块。
       读取成功就存一份到 sp500.json；读取失败或数量不对（不在 495–510 之间），改用上一次存的名单"""
    try:
        html = requests.get("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                            headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
        t = pd.read_html(io.StringIO(html))[0]
        members = [{"ticker": str(r["Symbol"]).replace(".", "-"), "name": r["Security"], "sector": r["GICS Sector"]}
                   for _, r in t.iterrows()]
        if not 495 <= len(members) <= 510:
            raise ValueError(f"数量不对：{len(members)}")
        save("sp500.json", members)
        return members
    except Exception as e:
        old = load("sp500.json")
        if not old:
            raise
        print("维基百科读取失败，改用上一次的名单:", e)
        return old

def fundamentals(t):
    i = yf.Ticker(t).info
    rev, fcf, ebitda = i.get("totalRevenue"), i.get("freeCashflow"), i.get("ebitda")
    debt, cash = i.get("totalDebt") or 0, i.get("totalCash") or 0
    rq, ry = i.get("revenueGrowth"), None                        # rq：最近一季同比
    try:
        r = yf.Ticker(t).income_stmt.loc["Total Revenue"].dropna().sort_index(ascending=False)
        if len(r) >= 2 and r.iloc[1] > 0:
            ry = float(r.iloc[0] / r.iloc[1] - 1)                    # ry：最近一个财年同比
    except Exception:
        pass
    f = {"rev_growth": rq,
         "rev_q": rq, "rev_y": ry, "op_margin": i.get("operatingMargins"),
         "fcf_margin": fcf / rev if fcf is not None and rev else None,
         "nd_ebitda": (debt - cash) / ebitda if ebitda and ebitda > 0 else None,
         "net_cash": debt - cash < 0}
    ts = i.get("earningsTimestamp") or i.get("earningsTimestampStart")    # 下一次（或刚过的）财报日
    if ts: f["earn"] = pd.Timestamp(int(ts), unit="s", tz="UTC").tz_convert(TZ).strftime("%Y-%m-%d")
    return f

def passes(f):
    if any(f.get(k) is None for k in ("rev_q", "rev_y", "op_margin", "fcf_margin")):
        return False
    debt_ok = f["net_cash"] or (f["nd_ebitda"] is not None and f["nd_ebitda"] < RULES["nd_ebitda"])
    return (f["rev_q"] > RULES["rev_growth"] and f["rev_y"] > RULES["rev_year"] and f["op_margin"] > RULES["op_margin"]
            and f["fcf_margin"] > RULES["fcf_margin"] and debt_ok)

def bbi_table(close):
    """close: 行=日期，列=代码。返回每只股票的最新状态"""
    bbi = (close.rolling(3).mean() + close.rolling(6).mean()
           + close.rolling(12).mean() + close.rolling(24).mean()) / 4
    out = {}
    for t in close.columns:
        c, b = close[t], bbi[t]
        ok = c.notna() & b.notna()
        c, b = c[ok], b[ok]
        if len(c) < 2:
            continue
        above = (c > b).tolist()
        days = 1
        for v in reversed(above[:-1]):
            if v != above[-1]: break
            days += 1
        out[t] = {"close": round(float(c.iloc[-1]), 2), "pct": round(float(c.iloc[-1] / b.iloc[-1] - 1) * 100, 2),
                  "bull": above[-1], "days": days, "new": above[-1] and days == 1}
    return out

def ha_signal(k, look=3):
    """日线买卖信号（最近 look 个交易日内最近的一次）：
       买入 = 平均K线绿 且 收盘 > BBI，两者首次同日成立；卖出 = 平均K线红 且 收盘 < BBI，两者首次同日成立。
       买卖必须交替出现：卖出之后，只有先出现买入，才会再出现卖出（反之亦然），
       避免中间某一天条件短暂中断（比如平均K线闪一根绿）又重复发出同一个信号。
       返回 (信号, 几天前)，例如 ("buy", 0) 表示今天出现买入信号；没有信号返回 ("", None)"""
    o, h, l, c = (k[x].to_numpy() for x in ("Open", "High", "Low", "Close"))
    if len(c) < 26: return "", None
    hc = (o + h + l + c) / 4                      # 平均K线 收 = (开+高+低+收)/4
    ho = hc.copy(); ho[0] = (o[0] + c[0]) / 2
    for i in range(1, len(c)):                    # 平均K线 开 = (前一根开 + 前一根收)/2
        ho[i] = (ho[i - 1] + hc[i - 1]) / 2
    green = hc > ho
    cs = k["Close"]
    b = ((cs.rolling(3).mean() + cs.rolling(6).mean() + cs.rolling(12).mean() + cs.rolling(24).mean()) / 4).to_numpy()
    up, dn = green & (c > b), ~green & (c < b)
    last, last_i = "", None                       # 上一个信号及其位置
    for i in range(24, len(c)):
        if up[i] and not up[i - 1] and last != "buy":   last, last_i = "buy", i
        elif dn[i] and not dn[i - 1] and last != "sell": last, last_i = "sell", i
    if last and len(c) - 1 - last_i < look:
        return last, len(c) - 1 - last_i
    return "", None

def main():
    now = pd.Timestamp.now(tz=TZ)
    today = now.strftime("%Y-%m-%d")
    prev = load("screen.json") or {}
    force = os.environ.get("FORCE") == "true"
    hm = now.hour * 60 + now.minute
    final = hm >= 17 * 60 or hm < 9 * 60 + 30 or now.weekday() >= 5   # 收盘后 / 开盘前 / 周末 = 收盘数据
    # 今天已跑过的时段：盘中 = 12:30 以后跑过；收盘 = 17:00 以后跑过（开盘前手动跑的那次用的是昨天收盘数据，不算今天）
    run_hm = prev.get("run_hm", 0) if prev.get("run_date") == today else -1
    ran = run_hm >= 17 * 60 if hm >= 17 * 60 else run_hm >= 12 * 60 + 30

    # 基本面：凌晨 3–6 点刷新（最重的任务，错开交易时段）
    #   全部刷新：没有数据、口径版本变了、手动要求、或距上次全部刷新 ≥ 15 天
    #   单家刷新：财报日后第 1 天 / 第 3 天还没刷新过的，或交了新的 10-Q / 10-K 之后还没刷新过的
    fund = load("fundamentals.json") or {}
    full_date = fund.get("full") or fund.get("date")
    age = (now - pd.Timestamp(full_date).tz_localize(TZ)).days if full_date else 999
    urgent = not fund.get("data") or fund.get("ver") != FUND_VER or force and os.environ.get("REFRESH_FUND") == "true"
    night = 3 * 60 <= hm < 6 * 60
    members_f = [m["ticker"] for m in sp500() if m["sector"] not in EXCLUDE_SECTORS]
    if urgent or (age >= FUND_DAYS and night):
        todo, full = members_f, True
    elif night:
        reports, data = load("reports.json") or {}, fund.get("data", {})
        def due(t):
            f = data.get(t) or {}
            got = f.get("fetched") or full_date or ""
            e = f.get("earn")
            for k in (1, 3):                                 # 财报日后第 1、3 天
                if e and today >= (pd.Timestamp(e) + pd.Timedelta(days=k)).strftime("%Y-%m-%d") > got: return True
            return (reports.get(t) or "") > got              # 交了新的季报 / 年报
        todo, full = [t for t in members_f if due(t)], False
    else:
        todo, full = [], False
    if todo:
        data = {} if full else dict(fund.get("data", {}))
        for t in todo:
            try:
                data[t] = {**fundamentals(t), "fetched": today}
            except Exception as e:
                print("基本面失败:", t, e)
            time.sleep(0.3)
        if full: data = {t: data[t] for t in members_f if t in data}
        fund = {"date": today, "full": today if full else full_date, "ver": FUND_VER, "data": data}
        save("fundamentals.json", fund)
        print("基本面已刷新:", len(todo), "家", "（全部）" if full else "（财报后 / 新季报）")

    if not force:
        if now.weekday() >= 5 or hm < 12 * 60 + 30:   # 周末、中午 12:30 以前不跑
            print("选股：现在不需要运行"); return
        if ran:
            print("选股：这一次已经运行过了"); return

    members = sp500()
    tickers = [m["ticker"] for m in members]


    # 日线：批量下载全部成分股
    px = yf.download(tickers, period="1y", interval="1d", auto_adjust=False, progress=False, threads=True)
    close = px["Close"] if isinstance(px.columns, pd.MultiIndex) else px[["Close"]].rename(columns={"Close": tickers[0]})
    # 雅虎偶尔在收盘后几个小时里缺了最新一天的数据：最后一行大部分是空值时，不用这次的结果
    last_day = close.index[-1].strftime("%Y-%m-%d")
    if close.iloc[-1].notna().mean() < 0.8:
        if prev.get("asof", "") >= last_day:
            print(f"选股：{last_day} 的数据不完整，保留上一次的结果"); return
        px, close = px.iloc[:-1], close.iloc[:-1]
    tech = bbi_table(close)

    rows = []
    for m in members:
        t = m["ticker"]
        f = fund["data"].get(t)
        if not f or t not in tech or not passes(f):
            continue
        hi_s, lo_s = px["High"][t].dropna().tail(252), px["Low"][t].dropna().tail(252)   # 最近 52 周
        c = tech[t]["close"]
        w52 = {"hi52": round(float(hi_s.max()), 2), "lo52": round(float(lo_s.min()), 2),
               "from_hi": round((c / float(hi_s.max()) - 1) * 100, 2),
               "nh": bool(hi_s.iloc[-1] >= hi_s.iloc[:-1].max()),    # 今天创 52 周新高
               "nl": bool(lo_s.iloc[-1] <= lo_s.iloc[:-1].min())}    # 今天创 52 周新低
        k = pd.DataFrame({"Open": px["Open"][t], "High": px["High"][t], "Low": px["Low"][t], "Close": close[t]}).dropna()
        w52["sig"], w52["sig_age"] = ha_signal(k)
        rows.append({**m, **tech[t], **w52, **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in f.items()}, "rev_growth": f["rev_q"]})

    # 为清单里的每只股票保存 K 线数据（网页画 BBI + MACD 图用）
    os.makedirs("charts", exist_ok=True)
    keep = {r["ticker"] for r in rows}
    try:
        with open("tracked.txt", encoding="utf-8") as f:
            keep |= {l.strip().upper() for l in f if l.strip() and not l.startswith("#")}
    except FileNotFoundError:
        pass
    for t in {r["ticker"] for r in prev.get("rows", [])} - keep:   # 只删掉已经不在清单里的股票（板块 ETF 的图不动）
        try: os.remove(os.path.join("charts", f"{t}.json"))
        except FileNotFoundError: pass
    for r in rows:
        t = r["ticker"]
        k = pd.DataFrame({"o": px["Open"][t], "h": px["High"][t], "l": px["Low"][t], "c": close[t]}).dropna().tail(252)
        k = k.assign(h=k[["h", "o", "c"]].max(axis=1), l=k[["l", "o", "c"]].min(axis=1))   # 雅虎盘中日线偶尔开盘价在高低点外面：放宽高低点包住开盘价和收盘价
        vol = px["Volume"][t].reindex(k.index).fillna(0) if "Volume" in px else None   # 成交量（网页 K 线下方可选显示）
        save(f"charts/{t}.json", {"t": t, "name": r["name"], "d": [x.strftime("%Y-%m-%d") for x in k.index],
                                  **{c: [round(float(v), 2) for v in k[c]] for c in "ohlc"},
                                  **({"v": [int(v) for v in vol]} if vol is not None and vol.sum() > 0 else {})})

    n_above = sum(1 for v in tech.values() if v["bull"])
    if close.index[-1].strftime("%Y-%m-%d") < today: final = True   # 休市日（没有今天的数据）：用的是上个交易日收盘，算收盘数据
    out = {"run_date": today, "run_hm": hm, "final": final, "asof": close.index[-1].strftime("%Y-%m-%d"),
           "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "fund_date": fund["date"],
           "breadth": {"above": n_above, "total": len(tech), "pct": round(n_above / max(len(tech), 1) * 100, 1)},
           "rules": RULES, "rows": rows}
    save("screen.json", out)
    print(f"选股完成：宽度 {out['breadth']}，优质公司 {len(rows)} 家，其中站上 BBI {sum(r['bull'] for r in rows)} 家")

if __name__ == "__main__":
    import status
    status.run("选股", main)
