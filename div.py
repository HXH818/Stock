# MACD 背离扫描：把已保存的 K 线（charts/*.json）逐个检查，最近出现的底背离 / 顶背离写入 div.json
#   范围：ES/NQ、行业板块、热点赛道、持仓/关注（tracked.txt）、智能选股；只查日线（4H 太杂，网页 K 线图上 4H 仍有标记）
#   判断（和网页图表上的标记完全一样，按 MACD 柱的红绿段来比）：
#     底背离 = 相邻两段红柱（柱 < 0）：后一段最低价更低，但 DIF 最低点更高，且 DIF 在 零轴下方
#     顶背离 = 相邻两段绿柱（柱 > 0）：后一段最高价更高，但 DIF 最高点更低，且 DIF 在 零轴上方
#     后一段走完（出现金叉 / 死叉）那根 K 线 = 确认；只列最近 5 个交易日（一周）内确认的
#   确认那根 K 线还没收完（日线盘中、4H 最后一根）时标"待确认"，不发通知
#   K 线提示 = 今天创出新低（新高）、DIF 没跟着创新低（新高），且今天收阳线（阴线）；收盘后才算数，会发通知
#   形成中 = 最后一段还没走完，但已经满足背离条件、MACD 柱也开始缩短；可能因为继续下跌（上涨）而消失，不发通知
#   由 bbi.py 每次运行时调用
import glob, json, os
import pandas as pd

TZ = "America/New_York"
S = 34                                                       # 前 34 根 MACD 不稳定，不用
RECENT = {"日线": 5}                                         # 只看日线（4H 太杂），只列最近 5 个交易日（一周）内确认的

def ema(a, n):
    k, e, out = 2 / (n + 1), a[0], []
    for i, x in enumerate(a):
        e = x * k + e * (1 - k) if i else x
        out.append(e)
    return out

def divs(fr):
    c, h, l, o = fr["c"], fr["h"], fr["l"], fr["o"]
    n = len(c)
    if n < S + 10: return []
    e12, e26 = ema(c, 12), ema(c, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    dea = ema(dif, 9)
    segs = []
    for i in range(S, n):
        neg = dif[i] - dea[i] < 0
        if segs and segs[-1]["neg"] == neg: segs[-1]["e"] = i
        else: segs.append({"neg": neg, "s": i, "e": i})
    out = []
    for neg in (True, False):
        ss = [x for k, x in enumerate(segs) if x["neg"] == neg and x["e"] - x["s"] >= 2 and k < len(segs) - 1]
        for k in range(1, len(ss)):
            A, B = ss[k - 1], ss[k]
            def ext(x, arr):
                rng = range(x["s"], x["e"] + 1)
                return min(rng, key=lambda i: arr[i]) if neg else max(rng, key=lambda i: arr[i])
            pa, pb, a, b = ext(A, l if neg else h), ext(B, l if neg else h), ext(A, dif), ext(B, dif)
            ok = (l[pb] < l[pa] and dif[b] > dif[a] and dif[b] < 0) if neg else (h[pb] > h[pa] and dif[b] < dif[a] and dif[b] > 0)
            if ok: out.append({"bottom": neg, "pa": pa, "pb": pb, "conf": B["e"] + 1})
        # 形成中：最后一段还没走完，但价格已经比上一段更低（高）、DIF 没有，而且 MACD 柱已经开始缩短（跌势 / 涨势在减弱）
        B = segs[-1] if segs else None
        prev = [x for x in segs[:-1] if x["neg"] == neg and x["e"] - x["s"] >= 2]
        if B and B["neg"] == neg and B["e"] - B["s"] >= 2 and prev:
            A, hist = prev[-1], [2 * (dif[i] - dea[i]) for i in range(n)]
            def ext(x, arr):
                rng = range(x["s"], x["e"] + 1)
                return min(rng, key=lambda i: arr[i]) if neg else max(rng, key=lambda i: arr[i])
            pa, pb, a, b, hb = ext(A, l if neg else h), ext(B, l if neg else h), ext(A, dif), ext(B, dif), ext(B, hist)
            ok = (l[pb] < l[pa] and dif[b] > dif[a] and dif[b] < 0) if neg else (h[pb] > h[pa] and dif[b] < dif[a] and dif[b] > 0)
            shrink = hb < n - 1 and abs(hist[n - 1]) < abs(hist[hb]) and abs(hist[n - 1]) < abs(hist[n - 2])
            # K 线提示（更早）：今天正好创出这一段的新低（新高），比上一段更低（高），DIF 没跟着创新低（新高），
            #   而且今天收阳线（底背离）/ 阴线（顶背离）——当天就提示，不等 MACD 柱缩短、也不等金叉 / 死叉
            kl = pb == n - 1 and ok and (c[n - 1] > o[n - 1] if neg else c[n - 1] < o[n - 1])
            if kl: out.append({"bottom": neg, "pa": pa, "pb": pb, "conf": None, "kline": True})
            elif ok and shrink: out.append({"bottom": neg, "pa": pa, "pb": pb, "conf": None})
    return out

def bbi_state(fr):
    """日线：收盘价相对 BBI（偏多 / 偏空、偏离%）、距 52 周新高 / 新低、MACD 现状（金叉 / 死叉几天、在 零轴上 / 下）"""
    c, h, l = fr["c"], fr["h"], fr["l"]
    if len(c) < 24: return None
    b = sum(sum(c[-k:]) / k for k in (3, 6, 12, 24)) / 4
    out = {"bull": c[-1] > b, "pct": round((c[-1] / b - 1) * 100, 2),
           "hi52": round((c[-1] / max(h[-252:]) - 1) * 100, 1), "lo52": round((c[-1] / min(l[-252:]) - 1) * 100, 1)}
    if len(c) >= S:
        dif = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
        dea = ema(dif, 9)
        up, k = dif[-1] > dea[-1], 0
        while k < len(c) - 1 and (dif[-1 - k] > dea[-1 - k]) == up: k += 1
        out["macd"] = {"gold": up, "days": k, "above0": dif[-1] > 0}
    return out

def fmt_t(t):
    return t if isinstance(t, str) else pd.Timestamp(t, unit="s").strftime("%Y-%m-%d %H:%M")

def main():
    now = pd.Timestamp.now(tz=TZ)
    try:
        with open("data.json", encoding="utf-8") as f: d = json.load(f)
    except Exception:
        d = {}
    cat = {"ES": "指数", "NQ": "指数"}
    for x in d.get("sectors", []): cat[x["ticker"]] = "行业板块"
    for x in d.get("themes", []): cat[x["ticker"]] = "热点赛道"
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
    # 日线最后一根：工作日 16:10 以前算盘中（没收完）；4H 最后一根一律算没收完
    day_closed = now.weekday() >= 5 or now.hour * 60 + now.minute >= 16 * 60 + 10
    rows = []
    for t, c in cat.items():
        p = f"charts/{t}.json"
        if not os.path.exists(p): continue
        try:
            with open(p, encoding="utf-8") as f: j = json.load(f)
        except Exception:
            continue
        if j.get("nobbi"): continue
        frames = j["frames"] if "frames" in j else {"日线": j}
        bs = bbi_state(frames["日线"]) if "日线" in frames else None
        for tf, fr in frames.items():
            if tf != "日线": continue
            n = len(fr["c"])
            for x in divs(fr):
                if x["conf"] is None:                        # 形成中 / K 线提示：日期用这一段的低点 / 高点那天
                    kl = x.get("kline", False)
                    rows.append({"t": t, "name": j.get("name", t), "cat": c, "tf": tf, "bottom": x["bottom"], "bbi": bs,
                                 "date": fmt_t(fr["d"][x["pb"]]), "ago": 0 if kl else -1, "kline": kl,
                                 "confirmed": kl and day_closed, "forming": not kl,
                                 "p1": [fmt_t(fr["d"][x["pa"]]), fr["l" if x["bottom"] else "h"][x["pa"]]],
                                 "p2": [fmt_t(fr["d"][x["pb"]]), fr["l" if x["bottom"] else "h"][x["pb"]]], "last": fr["c"][-1]})
                    continue
                if x["conf"] < n - RECENT.get(tf, 10): continue
                last = x["conf"] == n - 1
                rows.append({"t": t, "name": j.get("name", t), "cat": c, "tf": tf, "bottom": x["bottom"], "bbi": bs,
                             "date": fmt_t(fr["d"][x["conf"]]), "ago": n - 1 - x["conf"],
                             "confirmed": not last or (tf == "日线" and day_closed),
                             "p1": [fmt_t(fr["d"][x["pa"]]), fr["l" if x["bottom"] else "h"][x["pa"]]],
                             "p2": [fmt_t(fr["d"][x["pb"]]), fr["l" if x["bottom"] else "h"][x["pb"]]],
                             "last": fr["c"][-1]})
    rows.sort(key=lambda r: (r["ago"], r["t"]))
    with open("div.json", "w", encoding="utf-8") as f:
        json.dump({"updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "rows": rows}, f, ensure_ascii=False)
    print(f"背离：{len(rows)} 条（底 {sum(r['bottom'] for r in rows)}，顶 {sum(not r['bottom'] for r in rows)}）")

if __name__ == "__main__":
    main()
