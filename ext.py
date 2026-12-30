# 盘前 / 盘后异动：写入 ext.json，由 bbi.py 调用
#   盘前（主名单）：每个交易日 9:00 以后第一次运行，看 4:00–9:00；夜里 20:00 以后到凌晨 4:00 的反应 Yahoo 抓不到，只能靠盘前累计量和跳空兜底
#   盘后（预警）：每个交易日 20:00 以后第一次运行，看 16:00–20:00；量小、价格不可靠，只当"今晚谁出事了"的提醒
#   范围 = 放量异动的名单（标普 1500 + 其他市值 ≥ 20 亿美国公司 + 持仓/关注）
#   条件（同时满足）：
#     量：这段时间成交 ≥ 自己前几天同一时段平均的 3 倍，或 ≥ 20 日平均全天成交的 5%
#     价：这段时间的成交量加权均价（VWAP）比参考收盘价涨跌 ≥ 3%（不用最后一笔：盘后一笔 100 股就能把现价打出 3%）
#     至少 10 根有成交的 5 分钟线（防止单笔拉价）
#     成交额 ≥ 200 万美元（标普 600、中大盘 ≥ 100 万美元）
#   放量原因线索同放量异动（why.py），另外把"财报"单独标出来（入指、并购、指引这类非财报消息才是稀缺信号）
#   每次扫描都往 ext_log.jsonl 追加记录（零信号也记一行），一个月后对账调门槛
#   ext_diag.json：AVAH、IONQ 最近几天各时段的量和价，用来检查 Yahoo 盘前盘后数据的质量
import json
import re
import pandas as pd
import yfinance as yf
from earnings import load, TZ

OWN_X, SHARE, PCT, MIN_BARS = 3.0, 0.05, 3.0, 10
MIN_DOLLAR, MIN_DOLLAR_SMALL = 2e6, 1e6
SMALL = {"标普600", "中大盘"}
WIN = {"pre": ("04:00", "09:00"), "post": ("16:05", "20:00")}   # 盘后从 16:05 起：16:00 那根是收盘集合竞价，量很大但不是盘后交易
EARN_RE = re.compile(r"\b(earnings|results|quarter|Q[1-4]|EPS|revenue|guidance)\b", re.I)
DIAG = ["AVAH", "IONQ", "NVDA"]
VER = 3                        # 改了代码就加 1：今天这个时段会重新扫一次

def save(path, obj):
    with open(path, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False)

def frames(tickers, **kw):
    """分批下载，返回 {代码: DataFrame}"""
    out = {}
    for i in range(0, len(tickers), 200):
        part = tickers[i:i + 200]
        try:
            df = yf.download(part, group_by="ticker", progress=False, threads=True, auto_adjust=False, **kw)
        except Exception as e:
            print("盘前盘后：雅虎下载失败", type(e).__name__); continue
        lv0 = set(df.columns.get_level_values(0)) if isinstance(df.columns, pd.MultiIndex) else set()
        for t in part:
            try:
                k = (df[t] if t in lv0 else df)[["Close", "Volume"]].dropna()
                if len(k): out[t] = k
            except Exception:
                pass
    return out

def window(k, day, sess):
    """某一天某个时段（盘前 / 盘后）的 5 分钟线"""
    a, b = WIN[sess]
    idx = k.index.tz_convert(TZ) if k.index.tzinfo else k.index.tz_localize(TZ)
    k = k.set_axis(idx)
    k = k[k.index.strftime("%Y-%m-%d") == day]
    return k.between_time(a, b, inclusive="left")

def stats(w):
    v = float(w["Volume"].sum())
    bars = int((w["Volume"] > 0).sum())
    vwap = float((w["Close"] * w["Volume"]).sum() / v) if v > 0 else None
    return v, bars, vwap

def scan(sess, today):
    import vol
    cats, names = vol.universe(today)
    tks = sorted(set(cats) | {"SPY"})
    intr = frames(tks, period="5d", interval="5m", prepost=True)
    spy = window(intr["SPY"], today, sess) if "SPY" in intr else None
    if spy is None or not len(spy):                          # 今天这个时段 SPY 一根线都没有：休市（或 Yahoo 没数据）
        return {"date": today, "closed": True, "rows": [], "n": len(tks) - 1}
    daily = frames(tks, period="2mo", interval="1d")
    rows, diag = [], {}
    cnt = {"intr": len(intr), "daily": len(daily), "bars_today": 0, "passed_vol": 0, "passed_pct": 0}   # 诊断：每一步还剩多少家
    for t in DIAG:
        k = intr.get(t)
        diag[t] = {"has_intr": k is not None, "has_daily": t in daily,
                   "first": str(k.index[0]) if k is not None and len(k) else None, "last": str(k.index[-1]) if k is not None and len(k) else None,
                   "daily_last": str(daily[t].index[-1])[:10] if t in daily else None}
        if k is not None:
            for x in sorted({y for y in k.index.tz_convert(TZ).strftime("%Y-%m-%d")}):
                w = window(k, x, sess)
                diag[t][x] = {**dict(zip(("vol", "bars", "vwap"), stats(w))), "price_bars": int(w["Close"].notna().sum())}
        try:                                                  # 对照：1 分钟线（雅虎 5 分钟线的盘前盘后成交量可能是 0）
            m = yf.Ticker(t).history(period="5d", interval="1m", prepost=True)[["Close", "Volume"]].dropna()
            diag[t]["1m"] = {x: {**dict(zip(("vol", "bars", "vwap"), stats(window(m, x, sess)))), "price_bars": len(window(m, x, sess))}
                             for x in sorted({y for y in m.index.tz_convert(TZ).strftime("%Y-%m-%d")})}
        except Exception as e:
            diag[t]["1m"] = "失败 " + type(e).__name__
    for t in tks:
        if t == "SPY" or t not in intr or t not in daily: continue
        k, d = intr[t], daily[t]
        ds = [x.strftime("%Y-%m-%d") for x in d.index]
        if sess == "post":
            if not ds or ds[-1] != today: continue
            ref, past_d = float(d["Close"].iloc[-1]), d["Volume"].iloc[-21:-1]   # 参考价 = 今天收盘
        else:
            j = len(ds) - (1 if ds and ds[-1] == today else 0)
            if j < 2: continue
            ref, past_d = float(d["Close"].iloc[j - 1]), d["Volume"].iloc[max(0, j - 20):j]   # 参考价 = 前一天收盘
        avg20 = float(past_d.mean()) if len(past_d) else 0
        days = sorted({x for x in k.index.tz_convert(TZ).strftime("%Y-%m-%d")} - {today})
        prev = [stats(window(k, x, sess))[0] for x in days]
        v, bars, vwap = stats(window(k, today, sess))
        if bars: cnt["bars_today"] += 1
        if not v or not vwap or not ref or not avg20: continue
        own = v / (sum(prev) / len(prev)) if len(prev) >= 3 and sum(prev) > 0 else None
        share, pct, dollar = v / avg20, (vwap / ref - 1) * 100, v * vwap
        ok_vol = (own is not None and own >= OWN_X) or share >= SHARE
        if ok_vol: cnt["passed_vol"] += 1
        if ok_vol and abs(pct) >= PCT: cnt["passed_pct"] += 1
        floor = MIN_DOLLAR_SMALL if cats.get(t) and set(cats[t]) & SMALL else MIN_DOLLAR
        if ok_vol and abs(pct) >= PCT and bars >= MIN_BARS and dollar >= floor:
            rows.append({"t": t, "name": names.get(t, t), "cats": cats[t], "vwap": round(vwap, 2), "ref": round(ref, 2),
                         "pct": round(pct, 2), "vol": int(v), "share": round(share * 100, 1),
                         "own": round(own, 1) if own else None, "dollar": round(dollar), "bars": bars})
    rows.sort(key=lambda r: -r["dollar"])
    save("ext_diag.json", {"sess": sess, "date": today, "count": cnt, **diag})
    return {"date": today, "closed": False, "rows": rows, "n": len(tks) - 1, "count": cnt}

def reasons(rows, sess, today):
    """放量原因线索（why.py）+ 单独标出"财报"""
    if not rows: return
    try:
        import why, cross
        tds = sorted(cross.trade_days())
        prev = max([x for x in tds if x < today] or [today])
        w = why.annotate(rows, today, today if sess == "post" else prev)
        for r in rows:
            x = w.get(r["t"])
            if not x: continue
            if any(re.search(r"业绩", g) for g in x["tags"]) or any(EARN_RE.search(n["title"]) for n in x.get("news", [])):
                x["tags"].insert(0, "财报")
            r["why"] = x
    except Exception as e:
        print("盘前盘后：原因失败", type(e).__name__, e)

def main():
    now = pd.Timestamp.now(tz=TZ)
    today, hm = now.strftime("%Y-%m-%d"), now.hour * 60 + now.minute
    st = load("ext.json", {})
    if now.weekday() >= 5: print("盘前盘后：周末不扫描"); return
    sess = "post" if hm >= 20 * 60 else "pre" if 9 * 60 <= hm < 16 * 60 else ""
    if not sess or ((st.get(sess) or {}).get("date") == today and (st.get(sess) or {}).get("ver") == VER):
        print("盘前盘后：这次不需要扫描"); return
    out = scan(sess, today)
    reasons(out["rows"], sess, today)
    out["updated"] = now.strftime("%Y-%m-%d %H:%M") + " 美东"; out["ts"] = now.isoformat(); out["ver"] = VER
    st[sess] = out
    save("ext.json", st)
    with open("ext_log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"date": today, "sess": sess, "time": now.strftime("%H:%M"), "n": out["n"], "closed": out["closed"],
                            "hits": len(out["rows"]), "rule": f"own{OWN_X}/share{SHARE}/pct{PCT}/bars{MIN_BARS}"}, ensure_ascii=False) + "\n")
        for r in out["rows"]:
            f.write(json.dumps({"date": today, "sess": sess, "t": r["t"], "share": r["share"], "own": r["own"], "pct": r["pct"],
                                "dollar": r["dollar"], "bars": r["bars"]}, ensure_ascii=False) + "\n")
    print(f"盘前盘后完成：{sess} 扫描 {out['n']} 家，异动 {len(out['rows'])} 只" + ("（休市）" if out["closed"] else ""))

if __name__ == "__main__":
    main()
