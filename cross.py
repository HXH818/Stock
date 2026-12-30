# 信号共振：同一只股票最近 5 个交易日在几个页面都出现，写入 cross.json（显示在「今日大盘」的今日要点）
#   内部人买入（内部交易，只算高管、董事；只是持股 ≥10% 的大股东不算，和网页默认一样）= 多 ｜ 放量上涨 / 放量下跌（放量异动）= 多 / 空
#   期权异动：买入 Call、卖出 Put = 多；买入 Put、卖出 Call = 空（按金额多的一边）
#   背离：底背离 = 多、顶背离 = 空
#   同一种信号多次只算一种；≥ 2 种才列出；方向一致的排前面
#   期权异动只保存最新一次扫描，所以每天的方向记在 cross_hist.json（保留 10 天）
#   季度到期 / 指数调整日的放量不算（那天很多股票一起放量，和个股无关）
# 另外：EMA5 上穿 BBI（日线，最近 1 个交易日），范围和价格背离一样（已保存日线的：指数、板块、赛道、持仓/关注、智能选股）
import json
import os
import pandas as pd

TZ = "America/New_York"
WIN = 5                                       # 最近几个交易日
VER = 1

def load(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception: return default

def usd(v):
    """金额：万 / 亿（和网页其他地方一样）"""
    return f"${v / 1e8:.1f}亿" if v >= 1e8 else f"${round(v / 1e4)}万" if v >= 1e6 else f"${v / 1e4:.1f}万".replace(".0万", "万")

def special(ds):
    """季度期权到期（3/6/9/12 月第三个周五）、罗素调整（6 月最后一个周五、12 月第二个周五）"""
    x = pd.Timestamp(ds)
    if x.weekday() != 4: return False
    nth, last = (x.day - 1) // 7 + 1, x.day + 7 > x.days_in_month
    return (nth == 3 and x.month % 3 == 0) or (x.month == 12 and nth == 2) or (x.month == 6 and last)

UP_DAYS = 1                                   # EMA5 上穿 BBI：只列最近 1 个交易日（最新收完的那根日线）

def ema_up(now):
    import div
    today = now.strftime("%Y-%m-%d")
    closed = now.weekday() >= 5 or now.hour * 60 + now.minute >= 16 * 60 + 10
    d = load("data.json", {})
    cat = {"ES": "指数", "NQ": "指数"}
    for x in d.get("sectors", []): cat[x["ticker"]] = "行业ETF"
    for x in d.get("themes", []): cat[x["ticker"]] = "主题ETF"
    try:
        with open("tracked.txt", encoding="utf-8") as f:
            for t in (l.strip().upper() for l in f if l.strip() and not l.startswith("#")): cat.setdefault(t, "持仓/关注")
    except FileNotFoundError:
        pass
    for r in load("screen.json", {}).get("rows", []): cat.setdefault(r["ticker"], "智能选股")
    out = []
    for t, c in cat.items():
        j = load(f"charts/{t}.json", None)
        if not j or j.get("nobbi"): continue
        fr = j["frames"]["日线"] if "frames" in j else j
        ds, cl = [div.day(x) for x in fr["d"]], fr["c"]
        if not closed and ds and ds[-1] == today: ds, cl = ds[:-1], cl[:-1]   # 盘中：今天那根还没收完
        if len(cl) < 30: continue
        e = div.ema(cl, 5)
        bbi = [None if i < 23 else (sum(cl[i - 2:i + 1]) / 3 + sum(cl[i - 5:i + 1]) / 6 + sum(cl[i - 11:i + 1]) / 12 + sum(cl[i - 23:i + 1]) / 24) / 4
               for i in range(len(cl))]
        for i in range(len(cl) - 1, max(len(cl) - 1 - UP_DAYS, 24), -1):
            if e[i - 1] <= bbi[i - 1] and e[i] > bbi[i]:
                out.append({"t": t, "name": j.get("name") or t, "cat": c, "date": ds[i],
                            "pct": round((cl[-1] / bbi[-1] - 1) * 100, 1), "still": e[-1] > bbi[-1]})
                break
    out.sort(key=lambda r: (r["date"], r["pct"]), reverse=True)
    return out

def trade_days():
    """最近的交易日列表 = 板块 ETF 日线的日期（含今天，盘中也算）"""
    import div
    for x in load("data.json", {}).get("sectors", [])[:3]:
        j = load(f"charts/{x['ticker']}.json", None)
        if j:
            fr = j["frames"]["日线"] if "frames" in j else j
            if fr.get("d"): return [div.day(t) for t in fr["d"]]
    return []

def last_day():
    """最近一个交易日 = 板块 ETF 日线的最后一根（休市日后台照样运行，期权异动拿到的还是上一个交易日的数据）"""
    import div
    for x in load("data.json", {}).get("sectors", [])[:3]:
        j = load(f"charts/{x['ticker']}.json", None)
        if j:
            fr = j["frames"]["日线"] if "frames" in j else j
            if fr.get("d"): return div.day(fr["d"][-1])
    return ""

def main():
    now = pd.Timestamp.now(tz=TZ)
    today = now.strftime("%Y-%m-%d")
    td = trade_days()
    start = td[-WIN] if len(td) >= WIN else (now - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    sig, info = {}, {}                        # 代码 → {信号种类: {d 方向, date, txt}}；代码 → 名称、类别、BBI

    def add(t, kind, d, date, txt, **kw):
        if date < start: return
        old = sig.setdefault(t, {}).get(kind)
        if not old or date > old["date"]: sig[t][kind] = {"d": d, "date": date, "txt": txt}
        m = info.setdefault(t, {})
        for k, v in kw.items():
            if v and not m.get(k): m[k] = v

    # 内部人买入（只算高管、董事，不算只是持股 ≥10% 的大股东）
    for b in load("insider.json", {}).get("buys", []):
        if b.get("pos") == "大股东(≥10%)": continue
        v = b.get("value") or 0
        add(b["t"], "内部人买入", "多", b["date"], f"{b.get('pos', '')} {usd(v)}",
            name=b.get("name"), cats=b.get("cats"))
    # 放量
    v = load("vol.json", {})
    days = [{"date": v.get("date", ""), "rows": v.get("rows", [])}] + v.get("days", [])
    for day in days:
        if not day["date"] or special(day["date"]): continue
        for r in day["rows"]:
            if not r.get("pct"): continue
            add(r["t"], "放量", "多" if r["pct"] > 0 else "空", day["date"], f"{r['x']}倍 {'+' if r['pct'] > 0 else ''}{r['pct']}%",
                name=r.get("name"), cats=r.get("cats"), bbi=r.get("bbi"))
    # 期权异动：记下今天各代码的方向（按金额多的一边），再从记录里取最近 7 天
    hist = load("cross_hist.json", {})
    u = load("uoa.json", {})
    ud, ld = (u.get("updated") or "")[:10], last_day()
    if ld and ud > ld: ud = ld                  # 休市日：算到上一个交易日
    if ud and pd.Timestamp(ud).weekday() < 5:
        score = {}
        for r in u.get("rows", []):
            if r.get("side") != "buy": continue          # 只有主动买入才算方向：买 Call 偏多、买 Put 偏空
            bull = r["type"] == "call"
            score.setdefault(r["t"], [0, 0])[0 if bull else 1] += r.get("prem") or 0
        hist.setdefault("uoa", {})[ud] = {t: ("多" if a > b else "空", round(max(a, b))) for t, (a, b) in score.items() if a != b}
    td = set(trade_days())                      # 只留真正的交易日（以前留下的 12-25 圣诞节这类休市日记录会把同一笔异动算两天）
    hist["uoa"] = dict(sorted((d, m) for d, m in hist.get("uoa", {}).items() if (not ld or d <= ld) and (not td or d in td))[-10:])
    with open("cross_hist.json", "w", encoding="utf-8") as f: json.dump(hist, f, ensure_ascii=False)
    for d, m in hist["uoa"].items():
        for t, (dr, amt) in m.items():
            add(t, "期权异动", dr, d, f"偏{dr} {usd(amt)}")
    # 背离
    for r in load("div.json", {}).get("rows", []):
        if not r.get("date"): continue
        add(r["t"], "背离", "多" if r.get("bottom") else "空", r["date"], "底背离" if r.get("bottom") else "顶背离",
            name=r.get("name"), cats=[r["cat"]] if r.get("cat") else None, bbi=r.get("bbi") and {"bull": r["bbi"].get("bull"), "pct": r["bbi"].get("pct")})

    rows = []
    for t, s in sig.items():
        if len(s) < 2: continue
        ds = {x["d"] for x in s.values()}
        m = info.get(t, {})
        rows.append({"t": t, "name": m.get("name") or t, "cats": m.get("cats") or [], "bbi": m.get("bbi"),
                     "dir": ds.pop() if len(ds) == 1 else "分歧", "n": len(s), "last": max(x["date"] for x in s.values()),
                     "sigs": [{"k": k, **x} for k, x in sorted(s.items(), key=lambda kv: kv[1]["date"], reverse=True)]})
    rows.sort(key=lambda r: r["last"], reverse=True)
    rows.sort(key=lambda r: (r["dir"] == "分歧", -r["n"]))   # 先方向一致、再信号多；同样的按最新日期
    try: up = ema_up(now)
    except Exception as e: print("EMA5 上穿 BBI 失败:", type(e).__name__, e); up = []
    out = {"ver": VER, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "from": start, "rows": rows, "ema_up": up}
    with open("cross.json", "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False)
    print(f"信号共振：{len(rows)} 只")

if __name__ == "__main__":
    main()
