# 价格背离（MACD）扫描：把已保存的日线（charts/*.json）逐个检查，写入 div.json
#   范围：ES/NQ、行业ETF、主题ETF、持仓/关注（tracked.txt）、智能选股；只看日线
#   只用已经收盘的日线：工作日 16:10 以前，当天那根还没收完，先去掉（盘中不会出现又消失）
#
#   背离（按 MACD 柱的红绿段，跟上一段比；和网页 K 线图上的标记一样）：
#     底背离 = 这一段红柱（柱 < 0）的最低价比上一段红柱更低，但 DIF 最低点比上一段高，且 DIF 在零轴下方
#     顶背离 = 这一段绿柱（柱 > 0）的最高价比上一段绿柱更高，但 DIF 最高点比上一段低，且 DIF 在零轴上方
#   两个状态：
#     待金叉 / 待死叉 = 这一段还没走完（创新低那天或之后出现阳线的显示“阳线·待金叉”，日期 = 那根阳线；顶背离同理“阴线·待死叉”），背离条件已经满足，并且有转向迹象（任意一个）：
#                       创新低那天收阳线（顶背离：创新高那天收阴线），或者 MACD 柱已经从最长开始缩短
#                       → 一直显示，直到金叉 / 死叉（变成确认），或者条件不成立（自动消失）
#     确认            = 已经金叉（底背离）/ 死叉（顶背离）；只列最近 5 个交易日内确认的
#   由 bbi.py 每次运行时调用
import json, os
import pandas as pd

TZ = "America/New_York"
S = 34                                                       # 前 34 根 MACD 不稳定，不用
RECENT = 5                                                   # 只保留最近 5 个交易日（确认 / 待金叉待死叉的标记日）

def ema(a, n):
    k, e, out = 2 / (n + 1), a[0], []
    for i, x in enumerate(a):
        e = x * k + e * (1 - k) if i else x
        out.append(e)
    return out

def macd(c):
    dif = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    dea = ema(dif, 9)
    return dif, dea

def divs(fr):
    """返回 [{bottom, pa, pb, conf}]：pa / pb = 上一段 / 这一段的最低（高）价那根；conf = 金叉 / 死叉那根，None = 还在等"""
    c, h, l, o = fr["c"], fr["h"], fr["l"], fr["o"]
    n = len(c)
    if n < S + 10: return []
    dif, dea = macd(c)
    hist = [x - y for x, y in zip(dif, dea)]
    segs = []
    for i in range(S, n):
        neg = hist[i] < 0
        if segs and segs[-1]["neg"] == neg: segs[-1]["e"] = i
        else: segs.append({"neg": neg, "s": i, "e": i})
    out = []
    for neg in (True, False):
        price = l if neg else h
        def ext(x, arr):
            rng = range(x["s"], x["e"] + 1)
            return min(rng, key=lambda i: arr[i]) if neg else max(rng, key=lambda i: arr[i])
        def check(A, B):
            pa, pb, a, b = ext(A, price), ext(B, price), ext(A, dif), ext(B, dif)
            ok = (l[pb] < l[pa] and dif[b] > dif[a] and dif[b] < 0) if neg else (h[pb] > h[pa] and dif[b] < dif[a] and dif[b] > 0)
            return ok, pa, pb
        ss = [x for x in segs if x["neg"] == neg and x["e"] - x["s"] >= 2]
        # 已确认：相邻两段，后一段已经走完
        for k in range(1, len(ss)):
            A, B = ss[k - 1], ss[k]
            if B is segs[-1]: continue
            ok, pa, pb = check(A, B)
            if ok: out.append({"bottom": neg, "pa": pa, "pb": pb, "conf": B["e"] + 1})
        # 待金叉 / 待死叉：最后一段还没走完
        B = segs[-1] if segs else None
        prev = [x for x in ss if x is not B]
        if B and B["neg"] == neg and B["e"] - B["s"] >= 1 and prev:
            ok, pa, pb = check(prev[-1], B)
            hb = ext(B, hist)
            # 创新低（新高）那天或之后第一根阳线（阴线）：这一天就是标记的日期（标记跟着日期走）
            kd = next((i for i in range(pb, n) if (c[i] > o[i] if neg else c[i] < o[i])), None)
            shrink = hb < n - 1 and abs(hist[n - 1]) < abs(hist[hb]) and abs(hist[n - 1]) < abs(hist[n - 2])   # 柱子在缩短
            if ok and (kd is not None or shrink):
                out.append({"bottom": neg, "pa": pa, "pb": pb, "conf": None, "candle": kd is not None, "kd": kd if kd is not None else pb})
    return out

def state(fr):
    """日线现状：收盘价相对 BBI、距 52 周高 / 低点、MACD 金叉 / 死叉几天"""
    c, h, l = fr["c"], fr["h"], fr["l"]
    if len(c) < 24: return None
    b = sum(sum(c[-k:]) / k for k in (3, 6, 12, 24)) / 4
    out = {"bull": c[-1] > b, "pct": round((c[-1] / b - 1) * 100, 2),
           "hi52": round((c[-1] / max(h[-252:]) - 1) * 100, 1),
           "lo52": round((c[-1] / min((x for x in l[-252:] if x > 0), default=c[-1]) - 1) * 100, 1)}   # 低点跳过 0（坏数据）
    if len(c) >= S:
        dif, dea = macd(c)
        up, k = dif[-1] > dea[-1], 0
        while k < len(c) - 1 and (dif[-1 - k] > dea[-1 - k]) == up: k += 1
        out["macd"] = {"gold": up, "days": k}
    # 平均K线（Heikin-Ashi）：现在是绿（平均收 > 平均开）还是红，已经连续几天
    o = fr["o"]; ho, hc, g = (o[0] + c[0]) / 2, (o[0] + h[0] + l[0] + c[0]) / 4, []
    for i in range(len(c)):
        if i: ho, hc = (ho + hc) / 2, (o[i] + h[i] + l[i] + c[i]) / 4
        g.append(hc > ho)
    k = 0
    while k < len(g) and g[-1 - k] == g[-1]: k += 1
    out["ha"] = {"green": g[-1], "days": k}
    return out

def day(t):
    return str(t)[:10] if isinstance(t, str) else pd.Timestamp(t, unit="s").strftime("%Y-%m-%d")

def main():
    now = pd.Timestamp.now(tz=TZ)
    today = now.strftime("%Y-%m-%d")
    closed = now.weekday() >= 5 or now.hour * 60 + now.minute >= 16 * 60 + 10
    try:
        with open("data.json", encoding="utf-8") as f: d = json.load(f)
    except Exception:
        d = {}
    cat = {"ES": "指数", "NQ": "指数"}
    for x in d.get("sectors", []): cat[x["ticker"]] = "行业ETF"
    for x in d.get("themes", []): cat[x["ticker"]] = "主题ETF"
    try:
        with open("tracked.txt", encoding="utf-8") as f:
            for t in (l.strip().upper() for l in f if l.strip() and not l.startswith("#")): cat.setdefault(t, "持仓/关注")
    except FileNotFoundError:
        pass
    try:                                                     # 智能选股的股票（screen.py 每天收盘后保存日线）
        with open("screen.json", encoding="utf-8") as f:
            for r in json.load(f).get("rows", []): cat.setdefault(r["ticker"], "智能选股")
    except Exception:
        pass
    rows = []
    for t, c in cat.items():
        p = f"charts/{t}.json"
        if not os.path.exists(p): continue
        try:
            with open(p, encoding="utf-8") as f: j = json.load(f)
        except Exception:
            continue
        if j.get("nobbi"): continue
        fr = j["frames"]["日线"] if "frames" in j else j
        if not closed and fr["d"] and day(fr["d"][-1]) == today:          # 盘中：去掉还没收完的今天
            fr = {k: fr[k][:-1] for k in ("d", "o", "h", "l", "c")}
        n = len(fr["c"])
        st = state(fr)
        h4 = None                                                          # 4H：收盘价在 BBI 上 / 下（只有带 4H 的图表才有）
        f4 = j.get("frames", {}).get("4H")
        if f4 and len(f4["c"]) >= 24:
            b4 = sum(sum(f4["c"][-k:]) / k for k in (3, 6, 12, 24)) / 4
            h4 = {"bull": f4["c"][-1] > b4, "pct": round((f4["c"][-1] / b4 - 1) * 100, 2)}
        for x in divs(fr):
            wait = x["conf"] is None
            if (x["kd"] if wait else x["conf"]) < n - RECENT: continue          # 只留最近 5 个交易日（待金叉 / 待死叉看标记那天）
            rows.append({"t": t, "name": j.get("name", t), "cat": c, "bottom": x["bottom"], "bbi": st, "h4": h4, "wait": wait,
                         "date": day(fr["d"][x["kd"] if wait else x["conf"]]), "ago": None if wait else n - 1 - x["conf"],
                         "new": wait and x["kd"] == n - 1,                  # 待金叉 / 待死叉的标记就出在最近这一根
                         "candle": x.get("candle", False),                  # 创新低那天收阳线 / 创新高那天收阴线
                         "last": fr["c"][-1]})
    rows.sort(key=lambda r: r["t"]); rows.sort(key=lambda r: r["date"], reverse=True)   # 按日期从新到旧
    with open("div.json", "w", encoding="utf-8") as f:
        json.dump({"updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "rows": rows}, f, ensure_ascii=False)
    print(f"背离：{len(rows)} 条（待金叉 / 待死叉 {sum(r['wait'] for r in rows)}）")

if __name__ == "__main__":
    main()
