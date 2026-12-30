# 放量原因线索：给放量异动的股票找"为什么"（只是线索，不是结论）
#   新闻标题（雅虎）· SEC 8-K 重大事项公告 · 板块联动（同行业 ETF 同向大动 / 名单里同行业多只）
#   · 指数调整（标普 500/400/600 名单变动）· 网站其他信号（内部人买入、期权异动）
#   每次扫描只查成交额最大的 20 只；结果存 vol_why.json（按日期，保留 7 天），之前几天的表格也能显示
import json
import os
import re
import time
import pandas as pd
import requests
import yfinance as yf
from earnings import load, ndx100, TZ

TOP = 20
SECTOR_ETF = {"Information Technology": "XLK", "Health Care": "XLV", "Financials": "XLF", "Consumer Discretionary": "XLY",
              "Consumer Staples": "XLP", "Energy": "XLE", "Industrials": "XLI", "Materials": "XLB", "Utilities": "XLU",
              "Real Estate": "XLRE", "Communication Services": "XLC"}
SECTOR_CN = {"Information Technology": "科技", "Health Care": "医疗", "Financials": "金融", "Consumer Discretionary": "可选消费",
             "Consumer Staples": "必需消费", "Energy": "能源", "Industrials": "工业", "Materials": "原材料", "Utilities": "公用事业",
             "Real Estate": "地产", "Communication Services": "通信"}
ITEMS = {"1.01": "重大协议", "1.02": "终止协议", "1.03": "破产", "2.01": "收购/出售资产", "2.02": "业绩", "2.03": "新增债务",
         "2.05": "重组裁员", "2.06": "资产减值", "3.01": "退市警告", "3.02": "私募发行股票", "3.03": "股东权利变更",
         "4.01": "更换审计师", "4.02": "财报需重述", "5.01": "控制权变更", "5.02": "高管变动", "5.03": "章程修改",
         "5.07": "股东大会投票", "7.01": "公告", "8.01": "其他事项"}
MINOR = {"9.01", "7.01", "8.01", "5.03", "5.07"}            # 次要事项：只有它们时才显示"公告"/"其他事项"

def save(path, obj):
    with open(path, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False)

def sectors():
    m = {x["ticker"]: x.get("sector", "") for x in load("sp500.json", [])}
    for k, xs in load("sp1000.json", {}).items():
        if k != "date":
            for x in xs: m.setdefault(x["ticker"], x.get("sector", ""))
    return m

def etf_pct(etf, day=None):
    """行业 ETF 当天的涨跌（charts/ 里的日线；day 不给 = 最后一根）"""
    d = load(f"charts/{etf}.json", {})
    x = (d.get("frames") or {}).get("日线") or d
    c, ds = x.get("c") or [], x.get("d") or []
    i = len(c) - 1 if day is None else (ds.index(day) if day in ds else -1)
    return round((c[i] / c[i - 1] - 1) * 100, 2) if i >= 1 else None

VER = 3                                                     # 改了查法就加 1：以前存的原因会重新补查

GENERIC = {"the", "first", "american", "united", "general", "national", "international", "global", "new", "group", "holdings",
           "inc", "corp", "corporation", "company", "co", "ltd", "plc", "trust", "bancorp", "financial", "energy", "capital"}

def keys(t, name):
    """判断"这条新闻是不是讲这家公司"用的关键词：代码 + 公司名的第一个有意义的词（如 Aveanna Healthcare → aveanna）"""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z&'-]+", name or "") if w.lower() not in GENERIC]
    return t.upper(), (words[0].lower() if words and len(words[0]) >= 4 else "")

def about(text, t, kw):
    """标题或摘要里提到代码（独立的词，大写）或公司名关键词"""
    return bool(re.search(r"(?<![A-Za-z])\$?" + re.escape(t) + r"(?![A-Za-z])", text or "")) or bool(kw and kw in (text or "").lower())

IDX_RE = [(re.compile(r"S&P\s*500", re.I), "标普500"), (re.compile(r"MidCap\s*400|S&P\s*400", re.I), "标普400"),
          (re.compile(r"SmallCap\s*600|S&P\s*600", re.I), "标普600"), (re.compile(r"Nasdaq[-\s]?100", re.I), "纳指100")]
ADD_RE = re.compile(r"\b(join|joins|joining|added|add|addition|inclusion|included|include|enter|enters|replace|replaces)\b", re.I)
DEL_RE = re.compile(r"\b(remove|removed|removal|deletion|deleted|drop|dropped|leave|leaves|exit|exits)\b", re.I)

def index_news(texts, t="", kw=""):
    """资讯里宣布的指数调整（比维基百科名单更新早：名单要等生效日才改）：返回如"宣布加入标普600"，没有返回空
       一条标题讲好几家（"Flex Set to Join S&P 500; IonQ to Join S&P MidCap 400"）：只看提到这家公司的那一段"""
    for x in texts:
        segs = [g for g in re.split(r"[;；]", x) if not t or about(g, t, kw)]
        x = segs[0] if segs else x
        idx = next((n for r, n in IDX_RE if r.search(x)), None)
        if not idx: continue
        if ADD_RE.search(x): return "宣布加入" + idx
        if DEL_RE.search(x): return "宣布移出" + idx
    return ""

def news(t, since, until=None, name=""):
    """雅虎新闻标题：since ~ until（时间戳）之间、并且标题或摘要里提到这家公司的，最多 3 条。新旧两种返回格式都认
       雅虎会混进"相关报道"（比如别家公司的新闻），所以要求提到代码或公司名
       雅虎只给最近十几条：补查以前的日子时，新闻多的股票可能已经找不到当天的标题"""
    tk, kw = keys(t, name)
    out = []
    news.idx = ""
    for n in (yf.Ticker(t).news or [])[:15]:
        c = n.get("content") or n
        title = c.get("title")
        url = (c.get("canonicalUrl") or {}).get("url") or (c.get("clickThroughUrl") or {}).get("url") or c.get("link")
        ts = c.get("providerPublishTime")
        if ts is None and c.get("pubDate"):
            try: ts = pd.Timestamp(c["pubDate"]).timestamp()
            except Exception: ts = None
        src = (c.get("provider") or {}).get("displayName") or c.get("publisher") or ""
        if title and url and ts and ts >= since and (until is None or ts <= until) and about(title + " " + (c.get("summary") or ""), tk, kw):
            out.append({"title": title, "url": url, "src": src, "ts": int(ts)})
            if not news.idx: news.idx = index_news([title], tk, kw)        # 提到这家公司、又提到指数加入/移出的标题
    return sorted(out, key=lambda x: -x["ts"])[:3]

class Sec:
    """SEC：代码 → CIK，再读公司最近的申报（只取 8-K）"""
    def __init__(self):
        email = os.environ.get("SEC_EMAIL", "").strip()
        self.s = requests.Session(); self.cik = {}
        if not email: return
        self.s.headers.update({"User-Agent": f"HXH818-Stock {email}"})
        try:
            for v in self.s.get("https://www.sec.gov/files/company_tickers.json", timeout=30).json().values():
                self.cik.setdefault(v["ticker"].upper().replace(".", "-"), int(v["cik_str"]))
        except Exception as e:
            print("放量原因：SEC 公司名单失败", type(e).__name__)
    def eightk(self, t, since_day, until_day="9999"):
        if t not in self.cik: return []
        r = self.s.get(f"https://data.sec.gov/submissions/CIK{self.cik[t]:010d}.json", timeout=30).json()["filings"]["recent"]
        out = []
        for form, d, items, acc, doc in zip(r["form"], r["filingDate"], r.get("items", [""] * len(r["form"])),
                                            r["accessionNumber"], r["primaryDocument"]):
            if d < since_day: break
            if form not in ("8-K", "8-K/A") or d > until_day: continue
            its = [i.strip() for i in (items or "").split(",") if i.strip()]
            main = [i for i in its if i not in MINOR] or [i for i in its if i != "9.01"]
            out.append({"date": d, "items": [ITEMS.get(i, i) for i in main][:3],
                        "url": f"https://www.sec.gov/Archives/edgar/data/{self.cik[t]}/{acc.replace('-', '')}/{doc}"})
        time.sleep(0.15)                                     # SEC 限速：每秒最多 10 次
        return out[:3]

def index_changes(today):
    """标普 500/400/600、纳斯达克 100 名单每天对比一次：有股票加入、剔除或换档就记下来（保留 10 天）"""
    now = {x["ticker"]: "500" for x in load("sp500.json", [])}
    for k, xs in load("sp1000.json", {}).items():
        if k != "date":
            for x in xs: now.setdefault(x["ticker"], k)
    st = load("index_members.json", {})
    old, ch = st.get("members") or {}, st.get("changes") or {}
    if old and now and st.get("date") != today and len(now) > 0.9 * len(old):   # 名单读取异常（数量骤减）时不比较
        for t in set(old) | set(now):
            if old.get(t) != now.get(t):
                ch[t] = {"date": today, "from": old.get(t), "to": now.get(t)}
    nd, nd_old, nch = set(ndx100(today).get("members") or []), set(st.get("ndx") or []), st.get("ndx_changes") or {}
    if nd_old and nd and st.get("date") != today and len(nd) > 0.9 * len(nd_old):
        for t in nd - nd_old: nch[t] = {"date": today, "in": True}
        for t in nd_old - nd: nch[t] = {"date": today, "in": False}
    cut = (pd.Timestamp(today) - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
    ch = {t: v for t, v in ch.items() if v["date"] >= cut}
    nch = {t: v for t, v in nch.items() if v["date"] >= cut}
    if now: save("index_members.json", {"date": today, "members": now, "changes": ch, "ndx": sorted(nd or nd_old), "ndx_changes": nch})
    for t, v in nch.items(): ch.setdefault(t, {})["ndx"] = v["in"]   # 合在一起返回：标普的 from/to + 纳指的 ndx（True 加入 / False 移出）
    return ch

def others(today, since_day):
    """网站其他页面的信号：最近几天的内部人买入、今天的期权异动"""
    ins = {}
    for r in load("insider.json", {}).get("buys", []):
        if since_day <= r.get("date", "") <= today and "大股东" not in str(r.get("pos", "")):   # 大股东（机构）不算
            ins.setdefault(r["t"], []).append(r.get("who", ""))
    u = load("uoa.json", {})
    uoa = {r["t"]: r for r in (u.get("rows") or []) if isinstance(r, dict) and str(u.get("updated", ""))[:10] == today}
    return ins, uoa

def annotate(rows, today, prev_day, past=False, sec=None):
    """给放量的股票加上 why 字段（成交额最大的 TOP 只）
       past=True：补查以前某一天（today = 那一天）：新闻、公告只看那天前后，不看指数调整和期权异动"""
    if not rows: return {}
    since_day = prev_day or today
    since = pd.Timestamp(since_day + " 16:00", tz=TZ).timestamp()   # 前一个交易日收盘后的新闻
    until = pd.Timestamp(today + " 16:00", tz=TZ).timestamp() if past else None
    sec, sect = sec or Sec(), sectors()
    chg = {} if past else index_changes(today)
    ins, uoa = others(today, (pd.Timestamp(today) - pd.Timedelta(days=5)).strftime("%Y-%m-%d"))
    if past: uoa = {}                                       # 期权异动只有今天的，补查以前的日子不看
    by_sector = {}
    for r in rows: by_sector.setdefault(sect.get(r["t"], ""), []).append(r)
    etf = {}
    out = {}
    for r in sorted(rows, key=lambda r: -r["dollar"])[:TOP]:
        t, w = r["t"], {"tags": []}
        try:
            w["news"] = news(t, since, until, r.get("name", ""))
            if news.idx: w["tags"].insert(0, news.idx)
            if w["news"]: w["tags"].append(f"新闻 {len(w['news'])} 条")
        except Exception as e: print("放量原因：新闻失败", t, type(e).__name__)
        try:
            w["sec"] = sec.eightk(t, since_day, today if past else "9999")
            for f in w["sec"][:1]: w["tags"].append("8-K：" + ("、".join(f["items"]) or "公告"))
        except Exception as e: print("放量原因：8-K 失败", t, type(e).__name__)
        s = sect.get(t, "")
        if s in SECTOR_ETF:
            e = SECTOR_ETF[s]
            if e not in etf: etf[e] = etf_pct(e, today if past else None)
            p = etf[e]
            if p is not None and abs(p) >= 1.5 and (p > 0) == (r["pct"] > 0):
                w["tags"].append(f"{SECTOR_CN[s]}板块{'同涨' if p > 0 else '同跌'} {e} {p:+.1f}%")
            elif len(by_sector.get(s, [])) >= 3:
                w["tags"].append(f"{SECTOR_CN[s]}股多只放量（{len(by_sector[s])}）")
        if t in chg:
            c = chg[t]
            if c.get("date"):                                # 标普 500/400/600 的变动
                w["tags"].append(f"加入标普{c['to']}" if c["to"] and not c["from"] else f"移出标普{c['from']}" if not c["to"]
                                 else f"标普{c['from']}→{c['to']}")
            if "ndx" in c: w["tags"].append("加入纳指100" if c["ndx"] else "移出纳指100")
        if t in ins: w["tags"].append(f"内部人买入 {len(ins[t])}")
        if t in uoa: w["tags"].append("期权异动")
        out[t] = w
    out["_v"] = VER
    return out
