# 成交量异常：今天的股票成交量是平时（前 20 个交易日平均）的几倍
#   范围 = 和内部交易一样：优质 + 龙头 + 成长 + 标普500 + 标普400 + 标普600 + 中大盘（其他市值 ≥ 20 亿的美国公司）+ 持仓/关注
#   数据：雅虎日线（最近一年，52 周位置要用），分批下载；今天那根日线的成交量就是开盘到现在的累计
#   每个工作日只扫两次：开盘 10:00 后第一次运行（看早盘特别异常的），收盘 16:20 后第一次运行（全天的量）
import json
import os
import re
import pandas as pd
import requests
import yfinance as yf
from earnings import load, tracked, growth_list, us_list, sp1000, BIG, TZ

MIN_MID = 2e9            # 中大盘：市值下限 20 亿美元
X_MIN = 2.5              # 成交量 ≥ 平时 2.5 倍才列出
MIN_AVG_DOLLAR = 5e6     # 平时每天成交额至少 500 万美元（太冷门的不看）
MIN_DOLLAR = 2e7         # 今天成交额至少 2000 万美元（只用于收盘扫描）
# 开盘扫描（10:00 左右，只有开盘约半小时的量）：另一套门槛，回测（38 个交易日、1754 家）每天约 7–8 只，约 85% 当天走出大行情
OPEN_X = 0.75            # 半小时的量 ≥ 过去 20 天全天平均量的 0.75 倍
OPEN_PCT = 2.5           # 并且现价相对昨收涨跌 ≥ 2.5%（含隔夜跳空）
DAYS = 20                # 平时 = 前 20 个交易日平均
KEEP = 5                 # 另外列出之前 5 个交易日（全天的量）
VER = 6
# 杠杆 / 反向 ETF、个股 ETF 不扫（放量只说明它跟踪的东西在动，没有额外信息）；综合、行业、主题、商品 ETF 照常
LEV_RE = re.compile(r"\b[23]x\b|\bultra|leveraged|inverse|\bbull\b|\bbear\b|daily target|yieldmax|option income|single stock", re.I)

def etp_skip(ts):
    """查雅虎的证券类型（结果永久存 vol_etp.json，一只只查一次）：ETF 且属于杠杆 / 反向 / 个股类 → 不要"""
    c = load("vol_etp.json", {})
    for t in ts:
        if t in c: continue
        try:
            i = yf.Ticker(t).info or {}
        except Exception:
            continue                                         # 查不到下次再查，这次先保留
        q, cat, nm = i.get("quoteType", ""), i.get("category") or "", f'{i.get("longName") or ""} {i.get("shortName") or ""}'
        c[t] = {"q": q, "cat": cat, "name": nm.strip()[:80],
                "skip": q in ("ETF", "MUTUALFUND") and (cat.startswith("Trading--") or bool(LEV_RE.search(nm)))}
    with open("vol_etp.json", "w", encoding="utf-8") as f: json.dump(c, f, ensure_ascii=False)
    return {t for t in ts if c.get(t, {}).get("skip")}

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
    for k, ms in sp1000(today).items():          # 标普 400 / 600（中盘、小盘）
        if k == "date": continue
        for m in ms:
            if m["ticker"] not in cats: cats[m["ticker"]] = ["标普" + k]; names.setdefault(m["ticker"], m.get("name") or m["ticker"])
    for t in set(us_list(sp, MIN_MID)) - set(cats): cats[t] = ["中大盘"]
    for t in tracked(): cats.setdefault(t, []).append("持仓/关注")
    return cats, names

SMALL = {"INC": "Inc", "CO": "Co", "LTD": "Ltd", "THE": "The", "AND": "and", "OF": "of", "PLC": "plc", "NEW": "New", "ONE": "One",
         "OIL": "Oil", "GAS": "Gas", "AIR": "Air", "BIO": "Bio", "CAR": "Car", "SKY": "Sky", "SUN": "Sun", "BAY": "Bay", "NV": "NV"}

def tidy(n):
    """SEC 名称整理：去掉末尾的州名（如 / DE、/MD/）；全大写的改成首字母大写（3 个字母以内的当缩写保留大写）"""
    n = re.sub(r"\s*/\s*[A-Z]{2,3}\s*/?\s*$", "", n.strip())
    if n.upper() != n: return n
    def word(w):
        core = w.rstrip(",.")
        return SMALL.get(core, core if len(core) <= 3 or not core.isalpha() else core.capitalize()) + w[len(core):]
    return " ".join(word(w) for w in n.split())

def sec_names(names):
    """其余公司的名称：SEC 的公司名单（失败就只显示代码）"""
    email = os.environ.get("SEC_EMAIL", "").strip()
    if not email: return
    try:
        r = requests.get("https://www.sec.gov/files/company_tickers.json",
                         headers={"User-Agent": f"HXH818-Stock {email}"}, timeout=30)
        for v in r.json().values():
            names.setdefault(v["ticker"].upper().replace(".", "-"), tidy(v["title"]))
    except Exception as e:
        print("成交量：SEC 公司名单失败", type(e).__name__)

def bbi_of(c):
    if len(c) < 24: return None
    b = sum(c.tail(n).mean() for n in (3, 6, 12, 24)) / 4
    last = float(c.iloc[-1])
    return {"bull": bool(last > b), "pct": round((last / b - 1) * 100, 1)}

def check(t, k, j, names, cats, opening=False):
    """k = 日线（收盘价、成交量）；看第 j 根日线是不是放量（跟它前面 20 根比）"""
    k = k.iloc[:len(k) + j + 1] if j < -1 else k
    if len(k) < 12: return None
    v, c = float(k["Volume"].iloc[-1]), float(k["Close"].iloc[-1])
    avg, pc = float(k["Volume"].iloc[:-1].tail(DAYS).mean()), float(k["Close"].iloc[-2])
    if avg <= 0 or v <= 0 or not c: return None
    x = v / avg
    pct = (c / pc - 1) * 100
    ok = (x >= OPEN_X and abs(pct) >= OPEN_PCT) if opening else (x >= X_MIN and v * c >= MIN_DOLLAR)
    if ok and avg * c >= MIN_AVG_DOLLAR:
        return {"t": t, "name": names.get(t, t), "cats": cats[t], "last": round(c, 2), "prev": round(pc, 4), "pct": round((c / pc - 1) * 100, 2),
                "vol": int(v), "avg": round(avg), "x": round(x, 1), "dollar": round(v * c), "bbi": bbi_of(k["Close"]),
                "hi52": round(float(k["High"].tail(252).max()), 2), "lo52": round(float(k["Low"].tail(252).min()), 2)}

LOG = "vol_open_log.jsonl"    # 开盘扫描日志（一个月后对账用）：每行一条 JSON，只追加不重写

def log_open(today, now, rows, n):
    """每天第一次开盘扫描：先写一行汇总（扫描了几家、列出几只），再每只一行（代码、倍数、涨跌、现价、昨收）"""
    try:
        with open(LOG, encoding="utf-8") as f:
            if any(json.loads(l).get("date") == today for l in f.readlines()[-500:] if l.strip()): return   # 今天已经记过
    except FileNotFoundError:
        pass
    tm = now.strftime("%H:%M")
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"date": today, "time": tm, "type": "scan", "n": n, "count": len(rows)}, ensure_ascii=False) + "\n")
        for r in rows:
            f.write(json.dumps({"date": today, "time": tm, "type": "sig", "t": r["t"], "x": r["x"], "pct": r["pct"],
                                "px": r["last"], "prev": r["prev"], "n": n}, ensure_ascii=False) + "\n")

def main():
    now = pd.Timestamp.now(tz=TZ)
    today, hm = now.strftime("%Y-%m-%d"), now.hour * 60 + now.minute
    prev = load("vol.json", {})
    done = prev.get("scan", "") if prev.get("ver") == VER and prev.get("date") == today else ""
    slot = "" if now.weekday() >= 5 else "close" if hm >= 16 * 60 + 20 else "open" if hm >= 10 * 60 else ""   # 开盘扫描从 10:00 起（备用定时有时 9:5x 就跑，量太少）
    if prev.get("ver") == VER and (not slot or done == slot or (slot == "open" and done == "close")):
        print("成交量异常：这次不需要更新"); return
    cats, names = universe(today)
    sec_names(names)
    tk = sorted(cats)
    rows, past, got, last_day = [], {}, 0, ""
    for i in range(0, len(tk), 200):
        part = tk[i:i + 200]
        try:
            df = yf.download(part, period="1y", interval="1d", group_by="ticker", progress=False, threads=True, auto_adjust=False)
        except Exception as e:
            print("成交量：雅虎下载失败", type(e).__name__); continue
        lv0 = set(df.columns.get_level_values(0)) if isinstance(df.columns, pd.MultiIndex) else set()
        for t in part:
            try:
                k = (df[t] if t in lv0 else df)[["Close", "Volume", "High", "Low"]].dropna()
            except Exception:
                continue
            if len(k) < 12: continue
            got += 1
            d = k.index[-1].strftime("%Y-%m-%d")
            last_day = max(last_day, d)
            first = -2 if d == today else -1                     # 之前的交易日 = 今天之前的最后 5 根日线
            for j in range(first, first - KEEP, -1):
                if len(k) + j < 12: break
                r = check(t, k, j, names, cats)
                past.setdefault(k.index[j].strftime("%Y-%m-%d"), [])
                if r: past[k.index[j].strftime("%Y-%m-%d")].append(r)
            if d != today: continue                              # 今天没有日线 = 休市或还没数据
            r = check(t, k, -1, names, cats, opening=slot != "close")
            if r: rows.append(r)
    if got < len(tk) * 0.5:
        raise RuntimeError(f"雅虎只拿到 {got}/{len(tk)} 只，这次不保存")
    drop = etp_skip(sorted({r["t"] for r in rows} | {r["t"] for v in past.values() for r in v}))
    if drop:
        print("不扫杠杆 / 反向 / 个股 ETF:", sorted(drop))
        rows = [r for r in rows if r["t"] not in drop]
        past = {d: [r for r in v if r["t"] not in drop] for d, v in past.items()}
    rows.sort(key=lambda r: -r["x"])
    if slot == "open" and last_day == today:
        try: log_open(today, now, rows, got)
        except Exception as e: print("开盘扫描日志失败:", type(e).__name__, e)
    days = [{"date": d, "rows": sorted(past[d], key=lambda r: -r["x"])[:200]} for d in sorted(past, reverse=True)[:KEEP]]
    # 放量原因线索（why.py）：今天扫描时查一次，结果按日期存 vol_why.json，之前几天的表格也带上
    wc = load("vol_why.json", {})
    if slot and last_day == today:
        try:
            import why
            why.index_changes(today)                         # 每天记一次标普名单（没有放量也要记，第二天才能比较）
            if rows: wc[today] = why.annotate(rows, today, max(days[0]["date"], "") if days else "")
        except Exception as e:
            print("放量原因失败:", type(e).__name__, e)
        try:                                                 # 补查之前几天还没有原因的（每次最多 3 天，新的先查）
            import why, cross
            tds = sorted(cross.trade_days())
            sec = None
            for x in [x for x in days if (wc.get(x["date"]) or {}).get("_v") != why.VER and x["rows"]][:3]:   # 没查过、或用旧查法查的
                i = tds.index(x["date"]) if x["date"] in tds else -1
                sec = sec or why.Sec()
                wc[x["date"]] = why.annotate(x["rows"], x["date"], tds[i - 1] if i > 0 else "", past=True, sec=sec)
                print("放量原因：补查", x["date"])
        except Exception as e:
            print("放量原因补查失败:", type(e).__name__, e)
    wc = {d: w for d, w in wc.items() if d in {today, *(x["date"] for x in days)}}
    with open("vol_why.json", "w", encoding="utf-8") as f: json.dump(wc, f, ensure_ascii=False)
    for r in rows:
        if r["t"] in wc.get(today, {}): r["why"] = wc[today][r["t"]]
    for x in days:
        for r in x["rows"]:
            if r["t"] in wc.get(x["date"], {}): r["why"] = wc[x["date"]][r["t"]]
    out = {"ver": VER, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "n": got, "intraday": slot == "open",
           "date": today, "scan": slot or done, "closed": last_day != today, "rows": rows[:200], "days": days}
    with open("vol.json", "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False)
    print(f"成交量异常完成：检查 {got} 家，放量 {len(rows)} 家")

if __name__ == "__main__":
    main()
