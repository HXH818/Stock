# 内部交易：高管、董事、大股东在公开市场的大额买入 / 卖出（Form 4 申报，雅虎财经整理），写入 insider.json
#   由 bbi.py 调用，每天凌晨 3 点以后更新一次（申报本身就晚 2 个工作日，一天一次足够）
#   范围（和财报前瞻一样的好公司）：优质 + 龙头 + 成长 + 持仓/关注；台积电、阿斯麦是外国公司，不用申报 Form 4
#   只算公开市场的真金白银：买入（Purchase）、卖出（Sale）；期权行权、股票奖励、赠与都不算
#   大额：金额 ≥ 100 万美元，或者金额 ≥ 10 万美元且占他原有持股 ≥ 10%
#   集体：同一家公司最近 30 天里 ≥ 2 位内部人买入（卖出要 ≥ 3 位）
import json, re, time
import pandas as pd
import yfinance as yf
from earnings import load, tracked, num, us_big, growth_list, BIG, TZ

VER = 1
DAYS = 30
MIN_VALUE, MIN_PCT, MIN_PCT_VALUE = 1e6, 0.10, 1e5
POS = {"Chief Executive Officer": "CEO", "Chief Financial Officer": "CFO", "Chief Operating Officer": "COO",
       "Chief Technology Officer": "CTO", "President": "总裁", "Director": "董事", "Officer": "高管",
       "General Counsel": "法务总监", "Beneficial Owner (10% or more)": "大股东(≥10%)", "Chairman": "董事长"}

def position(p):
    p = (p or "").strip()
    return POS.get(p) or next((v for k, v in POS.items() if k.lower() in p.lower()), p or "—")

def price_of(text):
    """从 "Sale at price 180.50 - 185.20 per share." 里取均价"""
    xs = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", (text or "").split("per share")[0])]
    return sum(xs) / len(xs) if xs else None

def one(t, since):
    tk = yf.Ticker(t)
    df = tk.insider_transactions
    if df is None or df.empty: return []
    owned = {}
    try:                                                     # 每位内部人现在直接持有多少股（用来算占持股的比例）
        r = tk.insider_roster_holders
        owned = {str(n).upper().strip(): num(v) for n, v in zip(r["Name"], r["Shares Owned Directly"])}
    except Exception:
        pass
    out = []
    for _, x in df.iterrows():
        text = str(x.get("Text") or "")
        side = "buy" if text.lower().startswith("purchase") else "sell" if text.lower().startswith("sale") else None
        if not side: continue
        d = pd.Timestamp(x["Start Date"])
        if d < since: continue
        sh = num(x.get("Shares")) or 0
        px = price_of(text)
        val = num(x.get("Value")) or (sh * px if px else None)
        if not sh or not val: continue
        who = str(x.get("Insider") or "").strip()
        after = owned.get(who.upper())
        before = (after - sh if side == "buy" else after + sh) if after is not None else None
        pct = sh / before if before and before > 0 else None
        new = side == "buy" and after is not None and before == 0    # 以前一股都没有：新建仓
        if not (val >= MIN_VALUE or (val >= MIN_PCT_VALUE and (new or (pct or 0) >= MIN_PCT))):
            continue
        out.append({"t": t, "side": side, "date": d.strftime("%Y-%m-%d"), "who": who.title(), "pos": position(x.get("Position")),
                    "shares": int(sh), "price": round(px if px else val / sh, 2), "value": round(val),
                    "pct": round(pct, 4) if pct is not None else None, "new": new})
    return out

def main():
    now = pd.Timestamp.now(tz=TZ)
    today = now.strftime("%Y-%m-%d")
    prev = load("insider.json", {})
    if prev and prev.get("ver") == VER and (prev.get("run_date") == today or now.hour < 3):
        print("内部交易：这次不需要更新"); return
    sp = {m["ticker"]: m for m in load("sp500.json", [])}
    names = {t: {"name": m.get("name", t), "sector": m.get("sector", "")} for t, m in sp.items()}
    cats = {}
    for r in load("screen.json", {}).get("rows", []): cats.setdefault(r["ticker"], []).append("优质")
    for t in BIG: cats.setdefault(t, []).append("龙头")
    for t, m in growth_list(sp, today).items():
        cats.setdefault(t, []).append("成长"); names[t] = m
    for t in tracked():
        if t in sp or t in names: cats.setdefault(t, []).append("持仓/关注")
    since = pd.Timestamp(today) - pd.Timedelta(days=DAYS)
    rows = []
    for t in sorted(cats):
        try:
            rows += one(t, since)
        except Exception as e:
            print("内部交易失败:", t, type(e).__name__)
        time.sleep(0.3)
    # 集体买入 / 卖出：同一家公司 30 天内不同内部人的人数（含小额的不算，只看筛出来的大额）
    for side, need in (("buy", 2), ("sell", 3)):
        people = {}
        for r in rows:
            if r["side"] == side: people.setdefault(r["t"], set()).add(r["who"])
        for r in rows:
            if r["side"] == side: r["cluster"] = len(people[r["t"]]) >= need
    last = {}
    for t in {r["t"] for r in rows}:                         # 现价：和成交价比一比
        try:
            last[t] = round(float(yf.Ticker(t).fast_info["lastPrice"]), 2)
        except Exception:
            pass
    for r in rows:
        r.update({**names.get(r["t"], {"name": r["t"], "sector": ""}), "cats": cats[r["t"]], "last": last.get(r["t"])})
    rows.sort(key=lambda r: (r["date"], r["value"]), reverse=True)
    out = {"ver": VER, "run_date": today, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "n": len(cats), "days": DAYS,
           "buys": [r for r in rows if r["side"] == "buy"], "sells": [r for r in rows if r["side"] == "sell"]}
    with open("insider.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"内部交易完成：检查 {len(cats)} 家，大额买入 {len(out['buys'])} 笔，大额卖出 {len(out['sells'])} 笔")

if __name__ == "__main__":
    main()
