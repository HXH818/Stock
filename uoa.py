# 期权异动扫描：写入 uoa.json，由 bbi.py 调用；盘中约每小时一次，收盘后再一次
#   名单 = 固定大盘股 + tracked.txt（持仓、关注）
#   异动条件（同时满足）：
#     成交量 ≥ 5 × 未平仓量，或 未平仓量 < 100 且 成交量 ≥ 500
#     金额（成交量 × 最新价 × 100）≥ 25 万美元
#     虚值 ≥ 2%（看涨：行权价 > 现价 × 1.02；看跌：行权价 < 现价 × 0.98）
#     期权价格 ≥ 0.10 美元，60 天内到期
#   排除明显错误的报价：成交 < 100 张、行权价离现价 > 50%、虚值期权价格超过 现价（看涨）或 行权价（看跌）的一半
#   买卖推测：最新成交价在 买价—卖价 之间的位置，≥ 70% 偏买入，≤ 30% 偏卖出（只根据最后一笔，仅供参考）
import json, math
import pandas as pd
import yfinance as yf
from bbi import summarize, ha_signal

TZ = "America/New_York"
CORE = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "AMD", "TSM", "NFLX", "ORCL", "PLTR",
        "MU", "INTC", "QCOM", "CRM", "COIN", "MSTR", "JPM", "LLY", "UNH", "XOM", "WMT"]
MAX_DAYS, MAX_EXP = 60, 6
RATIO, NEW_OI, NEW_VOL, MIN_PREM, OTM, MIN_PX = 5, 100, 500, 2.5e5, 0.02, 0.10
MIN_VOL, MAX_OTM = 100, 0.5   # 排除雅虎的错误报价：成交不足 100 张、或行权价离现价超过 50% 的合约

def load(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception: return default

def tracked():
    try:
        with open("tracked.txt", encoding="utf-8") as f:
            return [l.strip().upper() for l in f if l.strip() and not l.startswith("#")]
    except FileNotFoundError:
        return []

def num(v):
    try:
        v = float(v)
        return 0.0 if math.isnan(v) else v
    except Exception:
        return 0.0

def side_guess(last, bid, ask):
    if bid <= 0 or ask <= bid: return ""
    pos = (last - bid) / (ask - bid)
    return "buy" if pos >= 0.7 else "sell" if pos <= 0.3 else ""

def scan(t, today):
    tk = yf.Ticker(t)
    h = tk.history(period="6mo", interval="1d")[["Open", "High", "Low", "Close"]].dropna()
    if len(h) < 30: return [], None
    spot = float(h["Close"].iloc[-1])
    st = summarize(h["Close"]); sig, age = ha_signal(h)
    info = {"t": t, "spot": round(spot, 2), "bull": st["bull"], "pct": st["pct"], "sig": sig, "sig_age": age, "call": 0, "put": 0, "tot": 0}
    rows = []
    # 一周有好几个到期日的（SPY、QQQ 等几乎天天到期）：每周只取最后一个（通常是周五），否则最近 6 个只覆盖一个多星期
    wk = {}
    for e in tk.options: wk[pd.Timestamp(e).isocalendar()[:2]] = e
    exps = sorted(wk.values()) if len(wk) < len(tk.options) else list(tk.options)
    for e in exps[:MAX_EXP]:
        dte = (pd.Timestamp(e) - pd.Timestamp(today)).days
        if dte > MAX_DAYS: break
        ch = tk.option_chain(e)
        for kind, df in (("call", ch.calls), ("put", ch.puts)):
            info["tot"] += int(sum(num(v) for v in df["volume"]))         # 这几个到期日的期权总成交（看“成交暴增”用）
            for r in df.itertuples():
                k, vol, oi, last = num(r.strike), num(r.volume), num(r.openInterest), num(r.lastPrice)
                prem = vol * last * 100
                otm = k / spot - 1
                if not (vol >= RATIO * oi or (oi < NEW_OI and vol >= NEW_VOL)): continue
                if prem < MIN_PREM or last < MIN_PX: continue
                if (kind == "call" and otm < OTM) or (kind == "put" and otm > -OTM): continue
                if vol < MIN_VOL or abs(otm) > MAX_OTM: continue
                if last > (spot if kind == "call" else k) * 0.5: continue          # 虚值期权的价格不可能这么高：报价有误
                rows.append({"t": t, "type": kind, "strike": k, "exp": e, "dte": dte, "vol": int(vol), "oi": int(oi),
                             "x": round(vol / max(oi, 1), 1), "prem": round(prem), "otm": round(otm * 100, 1),
                             "side": side_guess(last, num(r.bid), num(r.ask)), "iv": round(num(r.impliedVolatility) * 100)})
                info[kind] += int(vol)
    return rows, info

def due(now, prev):
    """工作日 9:45–17:30 之间：距上次 ≥ 55 分钟就跑；16:15 以后再补一次收盘后的；从没跑过就立即跑"""
    if not prev.get("ts"): return True
    hm, wd = now.hour * 60 + now.minute, now.weekday()
    if wd >= 5 or not (9 * 60 + 45 <= hm <= 17 * 60 + 30): return False
    last = pd.Timestamp(prev["ts"]).tz_convert(TZ)
    if (now - last).total_seconds() >= 55 * 60: return True
    return hm >= 16 * 60 + 15 and (last.date() < now.date() or last.hour * 60 + last.minute < 16 * 60 + 15)

def main():
    now = pd.Timestamp.now(tz=TZ)
    prev = load("uoa.json", {})
    if not due(now, prev):
        print("期权异动：这次不需要扫描"); return
    today = now.strftime("%Y-%m-%d")
    import cross
    td = set(cross.trade_days())                # 交易日 = 板块 ETF 日线的日期（行情已在本模块之前更新）
    if td and today not in td:                  # 工作日休市（如圣诞节）：拿到的还是上一个交易日的数据，不扫，免得同一批异动记成两天
        print("期权异动：今天休市，不扫描"); return
    names = list(dict.fromkeys(CORE + tracked()))
    rows, summ, tots = [], [], {}
    for t in names:
        try:
            r, info = scan(t, today)
        except Exception as e:
            print("期权异动失败:", t, type(e).__name__); continue
        rows += r
        if info: tots[t] = info["tot"]
        if r: summ.append(info)
    # 期权成交暴增：今天（到目前为止）的期权总成交 ≥ 平时（前 20 个扫描日的平均）3 倍，且 ≥ 2 万张；至少要有 5 天记录才判断
    vh = load("uoa_vol.json", {})
    if td: vh = {t: {d: x for d, x in m.items() if d in td} for t, m in vh.items()}   # 清掉以前休市日留下的记录
    surge = []
    for t, v in tots.items():
        past = [x for d, x in sorted(vh.get(t, {}).items()) if d < today][-20:]
        if len(past) >= 5 and v >= 20000:
            avg = sum(past) / len(past)
            if avg > 0 and v >= 3 * avg: surge.append({"t": t, "vol": v, "avg": round(avg), "x": round(v / avg, 1)})
        vh.setdefault(t, {})[today] = v
        vh[t] = dict(sorted(vh[t].items())[-25:])
    with open("uoa_vol.json", "w", encoding="utf-8") as f: json.dump(vh, f)
    surge.sort(key=lambda x: -x["x"])
    # 连续出现：最近 3 个扫描日里出现过 ≥ 2 天
    hist = load("uoa_hist.json", {})
    if td: hist = {d: x for d, x in hist.items() if d in td}
    hist[today] = sorted({x["t"] for x in rows})
    hist = dict(sorted(hist.items())[-10:])
    days = list(hist)[-3:]
    for s in summ:
        s["rep"] = sum(s["t"] in hist[d] for d in days) >= 2
    with open("uoa_hist.json", "w", encoding="utf-8") as f: json.dump(hist, f)
    rows.sort(key=lambda x: -x["x"])
    summ.sort(key=lambda s: -(s["call"] + s["put"]))
    out = {"updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "ts": now.isoformat(), "n": len(names), "summary": summ, "surge": surge, "rows": rows[:150]}
    with open("uoa.json", "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False)
    print(f"期权异动完成：扫描 {len(names)} 只，异动合约 {len(rows)} 个")

if __name__ == "__main__":
    main()
