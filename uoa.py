# 期权异动扫描：写入 uoa.json，由 bbi.py 调用；盘中约每小时一次，收盘后再一次
#   名单 = 固定大盘股 + tracked.txt（持仓、关注）
#   异动条件（同时满足）：
#     成交量 ≥ 5 × 未平仓量，或 未平仓量 < 100 且 成交量 ≥ 500
#     金额（成交量 × 最新价 × 100）≥ 25 万美元
#     行权价在"预期波动"以内：平值隐含波动率 × √(剩余天数 ÷ 365)，最少 5%、最多 20%（深度虚值多是买彩票）
#     股价 ≥ 20 美元的只看整数行权价
#     期权价格 ≥ 0.10 美元，30–120 天到期（一个月以内的太便宜、多是对冲或买彩票；愿意付时间价值的才有真观点）
#   排除明显错误的报价：成交 < 100 张、行权价离现价 > 50%、虚值期权价格超过 现价（看涨）或 行权价（看跌）的一半
#   主动买入：最新成交价在卖价附近（买卖价差靠上 90% 以上，或 ≥ 卖价）；只有主动买入才算方向（买 Call 偏多、买 Put 偏空）
#   🔁：最近 3 个扫描日里至少 2 天同一方向；⚡：股票当天也同方向放量（放量异动名单里）
import json, math
import pandas as pd
import yfinance as yf
from bbi import summarize, ha_signal

TZ = "America/New_York"
CORE = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "AMD", "TSM", "NFLX", "ORCL", "PLTR",
        "MU", "INTC", "QCOM", "CRM", "COIN", "MSTR", "JPM", "LLY", "UNH", "XOM", "WMT"]
MAX_DAYS, MAX_EXP = 120, 8
MIN_DAYS = 30                  # 一个月以内到期的不看：太便宜，多是对冲或买彩票，代表不了方向
RATIO, NEW_OI, NEW_VOL, MIN_PREM, MIN_PX = 5, 100, 500, 2.5e5, 0.10
MIN_VOL = 100                  # 成交不足 100 张的不看
NEAR_MIN, NEAR_MAX = 0.05, 0.20   # 行权价离现价的范围 = 平值隐含波动率 × √(剩余天数 ÷ 365)，限制在 5%–20%
LOW_PX = 20                    # 股价 ≥ 20 美元的只看整数行权价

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
    return "buy" if pos >= 0.9 else "sell" if pos <= 0.1 else ""     # 贴近卖价成交 = 主动买入；贴近买价 = 主动卖出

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
    exps = [e for e in exps if (pd.Timestamp(e) - pd.Timestamp(today)).days >= MIN_DAYS]
    for e in exps[:MAX_EXP]:
        dte = (pd.Timestamp(e) - pd.Timestamp(today)).days
        if dte > MAX_DAYS: break
        ch = tk.option_chain(e)
        # 这个到期日的"预期波动"：用最接近现价的看涨期权的隐含波动率；雅虎数据异常（< 5% 或 > 300%）时按 40% 算
        try:
            iv = num(ch.calls.iloc[(ch.calls["strike"] - spot).abs().argsort().iloc[0]]["impliedVolatility"])
        except Exception:
            iv = 0
        iv = iv if 0.05 <= iv <= 3 else 0.4
        near = min(NEAR_MAX, max(NEAR_MIN, iv * math.sqrt(dte / 365)))
        for kind, df in (("call", ch.calls), ("put", ch.puts)):
            info["tot"] += int(sum(num(v) for v in df["volume"]))         # 这几个到期日的期权总成交（看“成交暴增”用）
            for r in df.itertuples():
                k, vol, oi, last = num(r.strike), num(r.volume), num(r.openInterest), num(r.lastPrice)
                prem = vol * last * 100
                otm = k / spot - 1
                if not (vol >= RATIO * oi or (oi < NEW_OI and vol >= NEW_VOL)): continue
                if prem < MIN_PREM or last < MIN_PX: continue
                if vol < MIN_VOL or abs(otm) > near: continue
                if spot >= LOW_PX and k != int(k): continue                   # 只看整数行权价（如 150，不看 152.5）；低价股行权价间隔小，不限
                if last > (spot if kind == "call" else k) * 0.5: continue          # 虚值期权的价格不可能这么高：报价有误
                rows.append({"t": t, "type": kind, "strike": k, "exp": e, "dte": dte, "vol": int(vol), "oi": int(oi), "near": round(near * 100, 1),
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
    if vh.pop("_min", None) != MIN_DAYS: vh = {}          # 统计口径变了（不再算一周内到期的）：以前的成交记录作废，重新累计
    if td: vh = {t: {d: x for d, x in m.items() if d in td} for t, m in vh.items()}   # 清掉以前休市日留下的记录
    surge = []
    for t, v in tots.items():
        past = [x for d, x in sorted(vh.get(t, {}).items()) if d < today][-20:]
        if len(past) >= 5 and v >= 20000:
            avg = sum(past) / len(past)
            if avg > 0 and v >= 3 * avg: surge.append({"t": t, "vol": v, "avg": round(avg), "x": round(v / avg, 1)})
        vh.setdefault(t, {})[today] = v
        vh[t] = dict(sorted(vh[t].items())[-25:])
    with open("uoa_vol.json", "w", encoding="utf-8") as f: json.dump({**vh, "_min": MIN_DAYS}, f)
    surge.sort(key=lambda x: -x["x"])
    # 连续出现：最近 3 个扫描日里出现过 ≥ 2 天
    hist = load("uoa_hist.json", {})
    if td: hist = {d: x for d, x in hist.items() if d in td}
    lean = {}                                               # 今天每只股票的方向：主动买 Call 的金额 − 主动买 Put 的金额
    for x in rows:
        if x["side"] == "buy": lean[x["t"]] = lean.get(x["t"], 0) + (x["prem"] if x["type"] == "call" else -x["prem"])
    hist[today] = {t: ("多" if v > 0 else "空") for t, v in lean.items() if v}
    hist = dict(sorted(hist.items())[-10:])
    days = list(hist)[-3:]
    v = load("vol.json", {})
    vdir = {r["t"]: ("多" if r["pct"] > 0 else "空") for r in (v.get("rows") or []) if v.get("date") == today and r.get("pct")}
    for s in summ:
        d = hist[today].get(s["t"]); s["dir"] = d or ""
        s["rep"] = bool(d) and sum(isinstance(hist[x], dict) and hist[x].get(s["t"]) == d for x in days) >= 2   # 同一方向（以前只记代码的旧记录不算）
        s["volsame"] = bool(d) and vdir.get(s["t"]) == d
    with open("uoa_hist.json", "w", encoding="utf-8") as f: json.dump(hist, f)
    rows.sort(key=lambda x: -x["x"])
    summ.sort(key=lambda s: -(s["call"] + s["put"]))
    out = {"updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "ts": now.isoformat(), "n": len(names), "summary": summ, "surge": surge, "rows": rows[:150]}
    with open("uoa.json", "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False)
    print(f"期权异动完成：扫描 {len(names)} 只，异动合约 {len(rows)} 个")

if __name__ == "__main__":
    main()
