"""财经日历：从雅虎读美国的重要经济数据（只留会影响大盘的几项），写入 econ.json
   美联储利率决议 / 会议纪要另外按官网日期补上（雅虎不一定列出）"""
import json, re
import pandas as pd
import yfinance as yf

TZ = "America/New_York"
BACK, AHEAD = 0, 31      # 只读今天起的一个月
VER = 2

# 只保留这些（按雅虎的英文名匹配，名字里的 * 和多余空格先去掉）→ 中文名、单位
RULES = [
    (r"^core cpi (mm|yy)\b", "核心 CPI", "%"), (r"^cpi (mm|yy)\b", "CPI", "%"),
    (r"^ppi exfood/energy (mm|yy)$", "核心 PPI", "%"), (r"^ppi final demand (mm|yy)$", "PPI", "%"),
    (r"^core pce price index (mm|yy)$", "核心 PCE", "%"), (r"^pce price index (mm|yy)$", "PCE", "%"),
    (r"^non-?farm payrolls$", "非农就业", "K"), (r"^unemployment rate$", "失业率", "%"),
    (r"^initial jobless cl", "初请失业金", "K"),
    (r"^gdp( advance| prelim\w*| second| third| final)?$", "GDP", "%"),
    (r"^retail sales mm$", "零售销售", "%"),
    (r"fomc minutes", "美联储会议纪要", ""), (r"fed (funds|interest rate)|interest rate decision", "美联储利率决议", "%"),
]
# 美联储议息决议日（官网日历，每年底更新）；纪要 = 决议日后第 21 天 14:00
FOMC = ["2026-12-09", "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-10-27", "2027-11-17"]


def clean(name):
    return re.sub(r"\s+", " ", name.replace("*", "")).strip()


def label(name):
    n = clean(name).lower()
    for pat, cn, unit in RULES:
        if re.search(pat, n): return cn, unit
    return None, None


def num(x):
    try:
        x = float(x)
        return None if pd.isna(x) else round(x, 2)
    except Exception:
        return None


def main():
    now = pd.Timestamp.now(tz=TZ)
    hm = now.hour * 60 + now.minute
    try:
        with open("econ.json", encoding="utf-8") as f: old = json.load(f)
        last = pd.Timestamp(old["updated"].replace(" 美东", "")).tz_localize(TZ)
    except Exception:
        old, last = None, None
    # 每天收盘后（17:00 以后）更新一次；没有数据或筛选规则改了就马上更新
    if old and old.get("ver") == VER and (hm < 17 * 60 or (last.date() == now.date() and last.hour >= 17)):
        print("财经日历：今天收盘后已更新 / 还没到收盘后"); return
    start, end = (now - pd.Timedelta(days=BACK)).strftime("%Y-%m-%d"), (now + pd.Timedelta(days=AHEAD)).strftime("%Y-%m-%d")
    cal, frames = yf.Calendars(start=start, end=end), []
    for off in range(0, 3000, 100):                     # 全球的事件都在里面，分页读完
        df = cal.get_economic_events_calendar(limit=100, offset=off, force=True)
        if df is None or df.empty: break
        frames.append(df.reset_index())
        if len(df) < 100: break
    if not frames: raise RuntimeError("雅虎财经日历没有返回数据")
    df = pd.concat(frames, ignore_index=True)
    us = df[df["Region"].astype(str).str.upper() == "US"]
    rows, seen, names = [], set(), sorted(set(us["Event"].astype(str)))
    for _, r in us.iterrows():
        cn, unit = label(str(r["Event"]))
        if not cn: continue
        t = pd.Timestamp(r["Event Time"])
        t = (t.tz_localize("UTC") if t.tzinfo is None else t).tz_convert(TZ)
        key = (t.strftime("%Y-%m-%d"), str(r["Event"]))
        if key in seen: continue
        seen.add(key)
        rows.append({"d": key[0], "tm": t.strftime("%H:%M"), "cn": cn, "u": unit, "en": clean(str(r["Event"])), "p": str(r.get("Period") or "").strip(),
                     "exp": num(r.get("Expected")), "last": num(r.get("Last")), "act": num(r.get("Actual"))})
    got = {(x["d"], x["cn"]) for x in rows}
    for d in FOMC:                                       # 雅虎没列出的美联储事件按官网日期补上
        m = (pd.Timestamp(d) + pd.Timedelta(days=21)).strftime("%Y-%m-%d")
        for day, cn in ((d, "美联储利率决议"), (m, "美联储会议纪要")):
            if start <= day <= end and (day, cn) not in got:
                rows.append({"d": day, "tm": "14:00", "cn": cn, "u": "", "en": "", "p": "", "exp": None, "last": None, "act": None})
    rows.sort(key=lambda x: (x["d"], x["tm"], x["cn"]))
    out = {"ver": VER, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "rows": rows,
           "n_us": len(us), "names": names[:400]}         # names：雅虎的美国事件原名，调整筛选用
    with open("econ.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print("财经日历:", len(df), "条（美国", len(us), "条）→ 保留", len(rows), "条")


if __name__ == "__main__":
    main()
