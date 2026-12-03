# 内部交易：高管、董事、大股东在公开市场自掏腰包买入自家股票（只看买入，不看卖出），写入 insider.json
#   数据：美国证监会 SEC 官网（EDGAR）的 Form 4 原始申报。内部人交易后 2 个工作日内必须申报
#   做法：每天读 SEC 当天的申报目录，挑出好公司的 Form 4，逐份下载解析；结果缓存在 insider_cache.json，
#         以后每天只下载新的申报（第一次要补 90 天，约十几分钟）
#   范围：优质 + 龙头 + 成长 + 你的全部持仓/关注（持仓/关注不限市值，只要在美国证监会申报 Form 4）
#   只算交易代码 P（公开市场或私下认购买入）；期权行权、股票奖励、赠与都不算
#   大额：金额 ≥ 100 万美元，或者金额 ≥ 10 万美元且占他原有持股 ≥ 10%（或者新建仓）
#   集体：同一家公司 90 天内 ≥ 2 位内部人买入（每笔 ≥ 1 万美元）
#   另外：90 天内 ≥ 3 位内部人买入的公司，每笔都列出来，金额小也列（多人同时出手本身就是信号）
#   SEC 要求请求里带联系方式：GitHub Secret SEC_EMAIL；每秒最多 10 个请求
#   由 bbi.py 调用，每天凌晨 3 点以后运行一次
import json, os, re, time
import xml.etree.ElementTree as ET
import pandas as pd
import requests
import yfinance as yf
from earnings import load, tracked, growth_list, BIG, TZ

VER = 6                                                      # 输出格式版本：改了就重新生成 insider.json
CACHE_VER = 2                                                # 缓存版本：改了才重新下载 90 天的申报
DAYS = 90
MIN_VALUE, MIN_PCT, MIN_PCT_VALUE = 1e6, 0.10, 1e5
MIN_CLUSTER_VALUE = 1e4                                      # 算集体买入时，每笔至少 1 万美元
POS = [("chief executive", "CEO"), ("ceo", "CEO"), ("chief financial", "CFO"), ("cfo", "CFO"), ("chief operating", "COO"),
       ("coo", "COO"), ("chief technology", "CTO"), ("cto", "CTO"), ("vice president", "副总裁"), ("evp", "副总裁"), ("svp", "副总裁"),
       ("president", "总裁"), ("chairman", "董事长"), ("chair", "董事长"), ("general counsel", "法务总监"), ("founder", "创始人")]
S = requests.Session()
_last = [0.0]

def get(url):
    wait = 0.12 - (time.time() - _last[0])                   # 每秒不超过 ~8 个请求
    if wait > 0: time.sleep(wait)
    _last[0] = time.time()
    r = S.get(url, timeout=30)
    if r.status_code == 404: return None
    r.raise_for_status()
    return r.text

def position(rel):
    t = (rel.get("title") or "").lower()
    for k, v in POS:
        if k in t: return v
    if rel.get("title"): return rel["title"]
    if rel.get("dir"): return "董事"
    if rel.get("ten"): return "大股东(≥10%)"
    return "高管" if rel.get("off") else "—"

def val(el, path):
    x = el.find(path)
    if x is None: return None
    v = x.find("value")
    return (v.text if v is not None else x.text or "").strip() or None

def fnum(s):
    try: return float(s)
    except Exception: return None

def parse(txt, url):
    """一份 Form 4 → 一条汇总后的买入（同一份申报里的多笔买入合并）；没有买入返回 None"""
    m = re.search(r"<XML>(.*?)</XML>", txt, re.S)
    if not m: return None
    doc = ET.fromstring(m.group(1).strip())
    if doc.findtext("documentType", "").strip() != "4": return None
    t = (doc.findtext("issuer/issuerTradingSymbol") or "").strip().upper()
    owner = doc.find("reportingOwner")
    who = (owner.findtext("reportingOwnerId/rptOwnerName") or "").strip()
    r = owner.find("reportingOwnerRelationship")
    flag = lambda k: (r.findtext(k) or "").strip().lower() in ("1", "true")
    rel = {"dir": flag("isDirector"), "off": flag("isOfficer"), "ten": flag("isTenPercentOwner"),
           "title": (r.findtext("officerTitle") or "").strip()}
    plan = (doc.findtext("aff10b5One") or "").strip().lower() in ("1", "true")
    hold = {}                                               # 每种持有方式交易后的持股（用来算原有持股）
    sh = value = 0; date = None; ind = set()
    for x in doc.findall("nonDerivativeTable/*"):
        key = (val(x, "securityTitle"), val(x, "ownershipNature/directOrIndirectOwnership"), val(x, "ownershipNature/natureOfOwnership"))
        after = fnum(val(x, "postTransactionAmounts/sharesOwnedFollowingTransaction"))
        if after is not None: hold[key] = after
        if x.tag != "nonDerivativeTransaction": continue
        if (x.findtext("transactionCoding/transactionCode") or "").strip() != "P": continue
        if val(x, "transactionAmounts/transactionAcquiredDisposedCode") != "A": continue
        n, px = fnum(val(x, "transactionAmounts/transactionShares")), fnum(val(x, "transactionAmounts/transactionPricePerShare"))
        if not n or not px: continue
        sh += n; value += n * px
        d = val(x, "transactionDate"); date = max(date or d, d)
        if key[1] == "I": ind.add(key[2] or "间接")
    if not sh: return None
    total = sum(hold.values())
    before = total - sh
    return {"t": t, "date": date[:10], "who": who.title(), "pos": position(rel), "shares": int(sh), "price": round(value / sh, 2),
            "value": round(value), "pct": round(sh / before, 4) if before > 0 else None, "new": before <= 0,
            "indirect": sorted(ind), "plan": plan, "url": url}

def main():
    now = pd.Timestamp.now(tz=TZ)
    today = now.strftime("%Y-%m-%d")
    prev = load("insider.json", {})
    if prev and prev.get("ver") == VER and (prev.get("run_date") == today or now.hour < 3):
        print("内部交易：这次不需要更新"); return
    email = os.environ.get("SEC_EMAIL", "").strip()
    if not email:
        print("内部交易：没有设置 SEC_EMAIL，跳过"); return
    S.headers.update({"User-Agent": f"HXH818-Stock {email}", "Accept-Encoding": "gzip, deflate"})

    # 范围：好公司（和财报前瞻一样）
    sp = {m["ticker"]: m for m in load("sp500.json", [])}
    names = {t: {"name": m.get("name", t), "sector": m.get("sector", "")} for t, m in sp.items()}
    cats = {}
    for r in load("screen.json", {}).get("rows", []): cats.setdefault(r["ticker"], []).append("优质")
    for t in BIG: cats.setdefault(t, []).append("龙头")
    for t, m in growth_list(sp, today).items():
        cats.setdefault(t, []).append("成长"); names[t] = m
    base = set(cats) | {t for t in tracked() if t in names}   # 以前的范围（缓存是按它下载的）
    for t in tracked(): cats.setdefault(t, []).append("持仓/关注")
    tick = json.loads(get("https://www.sec.gov/files/company_tickers.json"))
    cik = {}                                                 # CIK → 代码
    for v in tick.values():
        tk = v["ticker"].upper().replace(".", "-")
        if tk in cats:
            cik.setdefault(str(v["cik_str"]), tk)
            names.setdefault(tk, {"name": v["title"], "sector": ""})

    # 缓存：已经读过的日期、已经解析过的申报、买入记录
    c = load("insider_cache.json", {})
    if c.get("ver") != CACHE_VER: c = {}
    done, rows, seen = set(c.get("days", [])), c.get("rows", []), set(c.get("seen", []))
    old = set(c["ciks"]) if "ciks" in c else {k for k, t in cik.items() if t in base}
    new = set(cik) - old                                     # 新加进范围的公司：已经读过的日期也要为它们补读
    start = (now - pd.Timedelta(days=DAYS + 3)).normalize().tz_localize(None)
    days = [d for d in pd.bdate_range(start, now.normalize().tz_localize(None) - pd.Timedelta(days=1))
            if d.strftime("%Y-%m-%d") not in done or new]
    n_files = 0
    for d in days:
        ds = d.strftime("%Y%m%d")
        want = cik if d.strftime("%Y-%m-%d") not in done else new
        try:
            idx = get(f"https://www.sec.gov/Archives/edgar/daily-index/{d.year}/QTR{(d.month - 1) // 3 + 1}/form.{ds}.idx")
        except Exception as e:
            print("SEC 目录失败:", ds, type(e).__name__); continue
        if idx is None and d >= now.normalize().tz_localize(None) - pd.Timedelta(days=3):
            continue                                         # 最近几天的目录可能还没发布：下次再读
        if idx is not None:
            for line in idx.splitlines():
                if not line.startswith("4 "): continue          # 只要 Form 4（不含修正版 4/A）
                p = line.split()
                if len(p) < 4 or p[-3] not in want: continue
                acc = p[-1].rsplit("/", 1)[-1][:-4]
                if acc in seen: continue
                seen.add(acc)
                try:
                    txt = get("https://www.sec.gov/Archives/" + p[-1]); n_files += 1
                    r = parse(txt, f"https://www.sec.gov/Archives/edgar/data/{p[-3]}/{acc.replace('-', '')}/")
                except Exception as e:
                    print("Form 4 失败:", p[-1], type(e).__name__); continue
                if r:
                    r["t"] = cik[p[-3]]; r["filed"] = d.strftime("%Y-%m-%d"); rows.append(r)
        done.add(d.strftime("%Y-%m-%d"))
    cut = (now - pd.Timedelta(days=DAYS)).strftime("%Y-%m-%d")
    rows = [r for r in rows if r["date"] >= cut]
    keep = (now - pd.Timedelta(days=DAYS + 10)).strftime("%Y-%m-%d")
    with open("insider_cache.json", "w", encoding="utf-8") as f:
        json.dump({"ver": CACHE_VER, "ciks": sorted(set(cik) | old), "days": sorted(x for x in done if x >= keep), "seen": sorted(seen)[-20000:], "rows": rows}, f, ensure_ascii=False)

    # 大额筛选 + 集体 + 现价
    mine = [r for r in rows if r["t"] in cats and r["value"] >= MIN_CLUSTER_VALUE]
    people = {}                                              # 每家公司 90 天内买入的内部人
    for r in mine: people.setdefault(r["t"], set()).add(r["who"])
    big = [dict(r) for r in mine if len(people[r["t"]]) >= 3 or
           r["value"] >= MIN_VALUE or (r["value"] >= MIN_PCT_VALUE and (r["new"] or (r["pct"] or 0) >= MIN_PCT))]
    uniq = {}                                                # 同一笔买入由几个关联大股东主体分别申报（如家族信托 + 控股公司）：只留一条
    for r in big:                                            # （几位董事各自买了同样股数的不合并）
        k = (r["t"], r["date"], r["shares"], r["price"]) if r["pos"] == "大股东(≥10%)" else id(r)
        uniq.setdefault(k, r)
    big = list(uniq.values())
    for r in big:                                            # 通过新账户间接买入：申报里只列这个账户，不代表他以前没有股票
        if r["indirect"] and r["new"]: r["new"] = False
    last = {}
    for t in {r["t"] for r in big}:
        try: last[t] = round(float(yf.Ticker(t).fast_info["lastPrice"]), 2)
        except Exception: pass
    for r in big:
        r.update({**names.get(r["t"], {"name": r["t"], "sector": ""}), "cats": cats[r["t"]], "last": last.get(r["t"]),
                  "cluster": len(people[r["t"]]) >= 2})
    big.sort(key=lambda r: (r["date"], r["value"]), reverse=True)
    out = {"ver": VER, "run_date": today, "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "n": len(cats), "days": DAYS, "buys": big}
    with open("insider.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"内部交易完成：检查 {len(cats)} 家（新加 {len(new)} 家），读 {len(days)} 天目录、{n_files} 份申报，大额买入 {len(big)} 笔")

if __name__ == "__main__":
    main()
