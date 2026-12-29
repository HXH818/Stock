# 内部交易：高管、董事、大股东在公开市场自掏腰包买入自家股票（只看买入，不看卖出），写入 insider.json
#   数据：美国证监会 SEC 官网（EDGAR）的 Form 4 原始申报。内部人交易后 2 个工作日内必须申报
#   做法：每天读 SEC 当天的申报目录，挑出好公司的 Form 4，逐份下载解析；结果缓存在 insider_cache.json，
#         以后每天只下载新的申报（第一次要补 90 天，约十几分钟）
#   范围：优质 + 龙头 + 成长 + 标普500（其余成分股） + 标普400 + 标普600 + 中大盘（市值 ≥ 20 亿的其他美国公司） + 你的全部持仓/关注（不限市值）
#     中大盘、标普400/600 质量参差，只列 ≥ 100 万美元的买入，或 90 天内 ≥ 3 位内部人买入的公司
#   只算交易代码 P（公开市场或私下认购买入）；期权行权、股票奖励、赠与都不算
#   大额：金额 ≥ 100 万美元，或者金额 ≥ 10 万美元且占他原有持股 ≥ 10%（或者新建仓）
#   集体：同一家公司 90 天内 ≥ 2 位内部人买入（每笔 ≥ 5 万美元）
#   另外：90 天内 ≥ 3 位内部人买入的公司，每笔都列出来，金额小也列（多人同时出手本身就是信号）
#   SEC 要求请求里带联系方式：GitHub Secret SEC_EMAIL；每秒最多 10 个请求
#   由 bbi.py 调用：每天凌晨 3 点以后读一遍前一天的完整目录；
#   另外工作日 6:00–22:30（SEC 收申报的时间）每次运行都读 SEC“最新申报”列表，当天刚交的 Form 4 半小时内就能出现
import json, os, re, time
import xml.etree.ElementTree as ET
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar
import requests
import yfinance as yf
from earnings import load, tracked, growth_list, us_list, sp1000, BIG, TZ

VER = 17                                                      # 输出格式版本：改了就重新生成 insider.json
CACHE_VER = 2                                                # 缓存版本：改了才重新下载 90 天的申报
DAYS = 90
MIN_VALUE, MIN_PCT, MIN_PCT_VALUE = 1e6, 0.10, 1e5
MIN_MID = 2e9                                                # 中大盘：市值下限 20 亿美元
TIME_LIMIT = 15 * 60                                         # 每次运行最多下载 15 分钟，没补完的下次接着补
MIN_CLUSTER_VALUE = 5e4                                      # 每笔至少 5 万美元：更小的买入不列出、也不算集体
POS = [("chief executive", "CEO"), ("ceo", "CEO"), ("chief financial", "CFO"), ("cfo", "CFO"), ("chief operating", "COO"),
       ("coo", "COO"), ("chief technology", "CTO"), ("cto", "CTO"), ("vice president", "副总裁"), ("evp", "副总裁"), ("svp", "副总裁"),
       ("president", "总裁"), ("chairman", "董事长"), ("chair", "董事长"), ("general counsel", "法务总监"), ("chief legal", "法务总监"), ("chief accounting", "首席会计官"), ("founder", "创始人")]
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

def get_idx(url):
    """读 SEC 目录文件：不存在的文件 SEC 有时回 403 而不是 404，都当作“没有”，好让后面的备用目录接着试"""
    try:
        return get(url)
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code in (403, 404): return None
        raise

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

# 增发认购：买入那几笔的脚注提到增发 / 配售（认购公司新发的股票，不是在二级市场主动买）→ 不列
OFFER_RE = re.compile(r"offering|underwrit|private placement|\bPIPE\b|subscription agreement|securities purchase agreement", re.I)
# 私下协议转让：脚注提到私下谈好的交易（整笔从某个人手里买，不是在公开市场买）→ 不列
PRIVATE_RE = re.compile(r"privately[- ]negotiated|private transaction|private purchase|private sale", re.I)

def parse(txt, url):
    """一份 Form 4 → 一条汇总后的买入（同一份申报里的多笔买入合并）；没有买入返回 None"""
    m = re.search(r"<XML>(.*?)</XML>", txt, re.S)
    if not m: return None
    doc = ET.fromstring(m.group(1).strip())
    if doc.findtext("documentType", "").strip() != "4": return None
    t = (doc.findtext("issuer/issuerTradingSymbol") or "").strip().upper()
    icik = (doc.findtext("issuer/issuerCik") or "").strip().lstrip("0")   # 发行公司（不是申报人）
    owner = doc.find("reportingOwner")
    who = (owner.findtext("reportingOwnerId/rptOwnerName") or "").strip()
    r = owner.find("reportingOwnerRelationship")
    flag = lambda k: (r.findtext(k) or "").strip().lower() in ("1", "true")
    rel = {"dir": flag("isDirector"), "off": flag("isOfficer"), "ten": flag("isTenPercentOwner"),
           "title": (r.findtext("officerTitle") or "").strip()}
    if "remark" in rel["title"].lower():                     # 职务写 "See Remarks"：真正的职务写在申报末尾的备注里
        rel["title"] = re.sub(r"\s+", " ", (doc.findtext("remarks") or "").strip())[:80]
    plan = (doc.findtext("aff10b5One") or "").strip().lower() in ("1", "true")
    hold = {}                                               # 每种持有方式交易后的持股（用来算原有持股）
    sh = value = 0; date = None; ind = set(); refs = set()
    buy_days = set()
    sold = {}                                               # 同一份申报里每天卖出（代码 S）的股数：用来识别"同日自买自卖"的账户重组
    for x in doc.findall("nonDerivativeTable/*"):
        key = (val(x, "securityTitle"), val(x, "ownershipNature/directOrIndirectOwnership"), val(x, "ownershipNature/natureOfOwnership"))
        after = fnum(val(x, "postTransactionAmounts/sharesOwnedFollowingTransaction"))
        if after is not None: hold[key] = after
        if x.tag != "nonDerivativeTransaction": continue
        code = (x.findtext("transactionCoding/transactionCode") or "").strip()
        if code == "S" and val(x, "transactionAmounts/transactionAcquiredDisposedCode") == "D":
            d = (val(x, "transactionDate") or "")[:10]; sold[d] = sold.get(d, 0) + (fnum(val(x, "transactionAmounts/transactionShares")) or 0)
            continue
        if code != "P": continue
        if val(x, "transactionAmounts/transactionAcquiredDisposedCode") != "A": continue
        n, px = fnum(val(x, "transactionAmounts/transactionShares")), fnum(val(x, "transactionAmounts/transactionPricePerShare"))
        if not n or not px: continue
        sh += n; value += n * px
        refs |= {f.get("id") for f in x.iter("footnoteId")}
        d = val(x, "transactionDate"); date = max(date or d, d); buy_days.add(d[:10])
        if key[1] == "I": ind.add(key[2] or "间接")
    if not sh: return None
    fn = {f.get("id"): " ".join(f.itertext()) for f in doc.findall("footnotes/footnote")}
    offer = any(OFFER_RE.search(fn.get(i) or "") for i in refs)
    private = any(PRIVATE_RE.search(fn.get(i) or "") for i in refs)
    swap = sum(sold.get(d, 0) for d in buy_days) >= 0.9 * sh   # 买入的那几天又卖出了 ≥ 90% 的股数：账户之间腾挪（如家族信托互转），不是真增持
    total = sum(hold.values())
    before = total - sh
    return {"t": t, "icik": icik, "date": date[:10], "who": who.title(), "pos": position(rel), "shares": int(sh), "price": round(value / sh, 2),
            "value": round(value), "pct": round(sh / before, 4) if before > 0 else None, "new": before <= 0,
            "indirect": sorted(ind), "plan": plan, "offer": offer, "private": private, "swap": swap, "url": url}

def flags_of(url):
    """以前缓存的申报没有"增发认购 / 私下转让 / 同日自买自卖"标记：按网址重新下载这一份再判断"""
    m = re.search(r"/data/\d+/(\d{10})(\d{2})(\d{6})/$", url or "")
    if not m: return None
    r = parse(get(url + "-".join(m.groups()) + ".txt") or "", "")
    return {"offer": bool(r and r.get("offer")), "private": bool(r and r.get("private")), "swap": bool(r and r.get("swap"))}

LIVE_URL = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&company=&dateb=&owner=include&count=100&output=atom&start={}"

def live_filings(cik, seen):
    """SEC“最新申报”列表（从新到旧，每页 100 条）：找出范围内公司（发行方）新交的 Form 4，返回 [(发行方 CIK, 申报号, 提交时间)]。
       读到上次读过的时间就停；最多读 10 页"""
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out, newest = [], seen
    for page in range(10):
        xml = get(LIVE_URL.format(page * 100))
        if not xml: break
        es = ET.fromstring(xml).findall("a:entry", ns)
        if not es: break
        stop = False
        for e in es:
            upd = (e.findtext("a:updated", "", ns) or "")[:19]
            if seen and upd and upd <= seen: stop = True; break
            newest = max(newest or "", upd)
            title = e.findtext("a:title", "", ns) or ""
            m = re.search(r"^4 - .*\((\d{10})\) \(Issuer\)", title)
            href = (e.find("a:link", ns).get("href") if e.find("a:link", ns) is not None else "") or ""
            a = re.search(r"/(\d{10}-\d{2}-\d{6})-index\.htm", href)
            if m and a and str(int(m.group(1))) in cik:
                out.append((str(int(m.group(1))), a.group(1), upd))
        if stop: break
    return out, newest

def main():
    now = pd.Timestamp.now(tz=TZ)
    today = now.strftime("%Y-%m-%d")
    prev = load("insider.json", {})
    pc = load("insider_cache.json", {})
    pending = bool(pc.get("backfills") or pc.get("backfill"))   # 新加的公司还没补完：每次运行都接着补
    # 什么时候查：工作日 6:00（按 SEC 前一天的完整目录补全）、12:30（中午）、17:30（收盘后）、22:30（SEC 22:00 停止受理后收齐当晚的）；
    #   周末只在 6:00 补一次目录；每个时段第一次运行时查，同一时段不重复（新加的公司还没补完时每次都接着补）
    hm = now.hour * 60 + now.minute
    slots = [(6, 0), (12, 30), (17, 30), (22, 30)] if now.weekday() < 5 else [(6, 0)]
    cur = None
    for h, m in slots:
        if hm >= h * 60 + m: cur = f"{today} {h:02d}:{m:02d}"
    live = now.weekday() < 5 and cur is not None              # 工作日：顺便看 SEC 最新申报列表（当天刚交的）
    if prev and prev.get("ver") == VER and not pending and (cur is None or prev.get("slot") == cur):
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
    for t in sp:
        if t not in cats: cats[t] = ["标普500"]
    for k, ms in sp1000(today).items():          # 标普 400 / 600（中盘、小盘）
        if k == "date": continue
        for m in ms:
            if m["ticker"] not in cats: cats[m["ticker"]] = ["标普" + k]; names.setdefault(m["ticker"], {"name": m.get("name") or m["ticker"], "sector": m.get("sector", "")})
    mid = set(us_list(sp, MIN_MID)) - set(cats)
    for t in mid: cats[t] = ["中大盘"]
    for t in tracked(): cats.setdefault(t, []).append("持仓/关注")
    tick = json.loads(get("https://www.sec.gov/files/company_tickers.json"))
    cik = {}                                                 # CIK → 代码
    for v in tick.values():
        tk = v["ticker"].upper().replace(".", "-")
        if tk in cats:
            cik.setdefault(str(v["cik_str"]), tk)
            names.setdefault(tk, {"name": v["title"], "sector": ""})

    # 缓存：
    #   days = 已经为"全部老公司"读过的日期；ciks = 老公司
    #   backfill = 新加进范围的公司还在补读 90 天：{"ciks": [...], "days": [已经为它们读过的日期]}
    #   rows = 所有买入记录（没筛选）；同一份申报重复下载时按网址去重
    c = load("insider_cache.json", {})
    if c.get("ver") != CACHE_VER: c = {}
    done, rows = set(c.get("days", [])), c.get("rows", [])
    got = set()
    fixed = []                                               # 旧缓存的记录没存发行公司、或职务是 "See Remarks"：重新下载这几份申报再解析
    for r in rows:
        if "icik" in r and "remark" not in r["pos"].lower(): fixed.append(r); continue
        m = re.search(r"/data/(\d+)/(\d{10})(\d{2})(\d{6})/", r["url"])
        if not m: continue
        acc = f"{m.group(2)}-{m.group(3)}-{m.group(4)}"
        try:
            x = parse(get(f"https://www.sec.gov/Archives/edgar/data/{m.group(1)}/{acc}.txt"), "")
        except Exception as e:
            print("Form 4 失败:", acc, type(e).__name__); continue
        if x and x["icik"] in cik:
            x.update({"t": cik[x["icik"]], "filed": r.get("filed"),
                      "url": f"https://www.sec.gov/Archives/edgar/data/{x['icik']}/{m.group(2)}{m.group(3)}{m.group(4)}/"})
            if all(x["url"] != y["url"] for y in fixed): fixed.append(x)
    rows = fixed
    have = {r["url"] for r in rows}
    old = set(c.get("ciks", [])) & set(cik)
    # 补读：每批新加的公司单独记进度（以前新加一家会让正在补的全部从头再来）
    groups = [{"ciks": (set(g["ciks"]) & set(cik)) - old, "days": set(g["days"])}
              for g in (c.get("backfills") or ([c["backfill"]] if c.get("backfill") else []))]
    groups = [g for g in groups if g["ciks"]]
    new = set(cik) - old - set().union(*[g["ciks"] for g in groups])
    if new: groups.append({"ciks": new, "days": set()})
    start = (now - pd.Timedelta(days=DAYS + 3)).normalize().tz_localize(None)
    end = now.normalize().tz_localize(None) - pd.Timedelta(days=1)
    hol = USFederalHolidayCalendar().holidays(start, end)    # 联邦假日 SEC 不开门，没有当天的目录（以前会一直卡在补读）
    window = list(pd.bdate_range(start, end, freq="C", holidays=hol))
    todo = [d for d in window if d.strftime("%Y-%m-%d") not in done or any(d.strftime("%Y-%m-%d") not in g["days"] for g in groups)]
    todo.sort(key=lambda d: d.strftime("%Y-%m-%d") in done)  # 先读新日期（所有公司），再补读老日期（新公司）
    t0, n_files, n_days, missing, qidx = time.time(), 0, 0, [], {}
    reports = load("reports.json", {})                       # 顺便记下谁交了季报 / 年报（10-Q / 10-K）：代码 → 最近一次的申报日，给智能选股更新基本面用
    for d in todo:
        if time.time() - t0 > TIME_LIMIT:
            print("内部交易：这次下载时间到了，剩下的下次接着补"); break
        ds, key = d.strftime("%Y%m%d"), d.strftime("%Y-%m-%d")
        want = old.union(*[g["ciks"] for g in groups]) if key not in done else \
               set().union(*[g["ciks"] for g in groups if key not in g["days"]])
        base = f"https://www.sec.gov/Archives/edgar/daily-index/{d.year}/QTR{(d.month - 1) // 3 + 1}/"
        try:
            idx = get_idx(base + f"form.{ds}.idx")
            if idx is None:                                  # form 目录没有时，改读同一天的 master 目录（格式：CIK|公司|表格|日期|文件），转成同样的行
                m = get_idx(base + f"master.{ds}.idx")
                if m is not None:
                    idx = "\n".join(f"{q[2]} x {q[0]} {q[3]} {q[4]}" for q in (l.split("|") for l in m.splitlines()) if len(q) == 5 and q[2] == "4")
            if idx is None and d < now.normalize().tz_localize(None):
                # 每日目录都没有（12-07 起 SEC 的每日目录一直读不到）：改读本季度的总目录（每晚更新，包含本季度每一天），只取这一天的 Form 4
                qk = (d.year, (d.month - 1) // 3 + 1)
                if qk not in qidx:
                    r = S.get(f"https://www.sec.gov/Archives/edgar/full-index/{qk[0]}/QTR{qk[1]}/form.idx", timeout=120)
                    lines = r.text.splitlines() if r.ok else []
                    qidx[qk] = [l for l in lines if l.startswith("4 ")]
                    for l in lines:                          # 季度总目录里的季报 / 年报也记下（每日目录读不到时 reports.json 一直是空的）
                        if l.startswith(("10-Q ", "10-K ")):
                            q = l.split()
                            if len(q) >= 4 and q[-3] in cik: reports[cik[q[-3]]] = max(reports.get(cik[q[-3]], ""), q[-2])
                    print(f"SEC 季度总目录 {qk[0]} Q{qk[1]}：{'读到 %d 份 Form 4' % len(qidx[qk]) if r.ok else '失败 %d' % r.status_code}")
                day = [l for l in qidx[qk] if l.split()[-2:-1] == [key]]
                if day: idx = "\n".join(day)
        except Exception as e:
            print("SEC 目录失败:", ds, type(e).__name__, getattr(getattr(e, "response", None), "status_code", ""))
            missing.append(key); continue
        if idx is None and d >= now.normalize().tz_localize(None) - pd.Timedelta(days=3):
            print("SEC 还没发布这天的目录:", ds); missing.append(key)
            continue                                         # 最近几天的目录可能还没发布：下次再读
        for line in (idx or "").splitlines():
            if line.startswith(("10-Q ", "10-K ")):
                q = line.split()
                if len(q) >= 4 and q[-3] in cik: reports[cik[q[-3]]] = max(reports.get(cik[q[-3]], ""), key)
                continue
            if not line.startswith("4 "): continue              # 只要 Form 4（不含修正版 4/A）
            p = line.split()
            if len(p) < 4 or p[-3] not in want: continue
            acc = p[-1].rsplit("/", 1)[-1][:-4]
            if acc in got: continue                          # 同一份申报在目录里按发行公司、申报人各列一次
            got.add(acc)
            try:
                txt = get("https://www.sec.gov/Archives/" + p[-1]); n_files += 1
                r = parse(txt, "")
            except Exception as e:
                print("Form 4 失败:", p[-1], type(e).__name__); continue
            if r and r["icik"] in cik:                       # 只要发行公司在范围里的（如巴菲特买 LEN，算 LEN，不算 BRK-B）
                r["url"] = f"https://www.sec.gov/Archives/edgar/data/{r['icik']}/{acc.replace('-', '')}/"
                if r["url"] not in have:
                    r["t"] = cik[r["icik"]]; r["filed"] = key; rows.append(r); have.add(r["url"])
        n_days += 1
        done.add(key)
        for g in groups: g["days"].add(key)
    # 当天刚交的申报：读 SEC“最新申报”列表（每日目录要第二天才有），已经读过的按网址去重
    seen = c.get("live_seen")
    if live and time.time() - t0 < TIME_LIMIT:
        try:
            lf, seen = live_filings(cik, seen)
        except Exception as e:
            print("SEC 最新申报列表失败:", type(e).__name__); lf = []
        n_live = 0
        for icik, acc, upd in lf:
            url = f"https://www.sec.gov/Archives/edgar/data/{icik}/{acc.replace('-', '')}/"
            if url in have or acc in got: continue
            got.add(acc)
            try:
                r = parse(get(url + acc + ".txt"), ""); n_files += 1
            except Exception as e:
                print("Form 4 失败:", acc, type(e).__name__); continue
            if r and r["icik"] in cik:
                r.update({"url": url, "t": cik[r["icik"]], "filed": upd[:10]}); rows.append(r); have.add(url); n_live += 1
        print(f"内部交易：最新申报列表里有 {len(lf)} 份范围内的 Form 4，新增买入 {n_live} 笔")
    for g in groups:
        if all(d.strftime("%Y-%m-%d") in g["days"] for d in window):
            old |= g["ciks"]; g["ciks"] = set()              # 这批补完了：并进老公司
    groups = [g for g in groups if g["ciks"]]
    bf_ciks = set().union(*[g["ciks"] for g in groups])
    cut = (now - pd.Timedelta(days=DAYS)).strftime("%Y-%m-%d")
    rows = [r for r in rows if r["date"] >= cut]
    keep = (now - pd.Timedelta(days=DAYS + 10)).strftime("%Y-%m-%d")
    old_r = (now - pd.Timedelta(days=200)).strftime("%Y-%m-%d")
    with open("reports.json", "w", encoding="utf-8") as f: json.dump({t: d for t, d in sorted(reports.items()) if d >= old_r}, f)
    with open("insider_cache.json", "w", encoding="utf-8") as f:
        json.dump({"ver": CACHE_VER, "live_seen": seen, "ciks": sorted(old), "days": sorted(x for x in done if x >= keep),
                   "backfills": [{"ciks": sorted(g["ciks"]), "days": sorted(x for x in g["days"] if x >= keep)} for g in groups] or None,
                   "rows": rows}, f, ensure_ascii=False)

    # 大额筛选 + 集体 + 现价
    # 同一个人同一天的几份申报（用不同账户分别买，各报一份）合并成一笔：股数、金额相加，成交价取加权平均
    sd = {}
    for r in rows:
        if r["t"] in cats: sd.setdefault((r["t"], r["who"], r["date"]), []).append(r)
    def one(rs):
        if len(rs) == 1: return rs[0]
        sh, val = sum(r["shares"] for r in rs), sum(r["value"] for r in rs)
        holds = [round(r["shares"] / r["pct"] + r["shares"]) if r.get("pct") else (r["shares"] if r.get("new") else None) for r in rs]
        if None in holds: hold = None
        else:
            # 两种情况：①同一批账户分几份接着报（下一份的“买前”= 上一份的“买后”，如 KOD 的 Baker Bros）→ 买后持股取最后一份；
            #          ②不同账户各报一份（如 NNI 董事长的不同信托）→ 各账户相加
            pairs = sorted((h - r["shares"], h) for h, r in zip(holds, rs))
            chain = all(abs(pairs[k + 1][0] - pairs[k][1]) <= 0.01 * pairs[k][1] for k in range(len(pairs) - 1))
            hold = pairs[-1][1] if chain else sum(holds)
        top = max(rs, key=lambda r: r["value"])
        return {**top, "shares": sh, "value": val, "price": round(val / sh, 2) if sh else top["price"],
                "pct": (sh / (hold - sh)) if hold and hold > sh else None, "new": bool(hold) and hold == sh,
                "indirect": sorted({x for r in rs for x in r["indirect"]}), "plan": any(r["plan"] for r in rs),
                **{k: (any(r.get(k) for r in rs) if all(k in r for r in rs) else top.get(k)) for k in ("offer", "private", "swap")},
                "filed": max(r.get("filed") or "" for r in rs), "merged": len(rs)}
    mine = [m for m in (one(rs) for rs in sd.values()) if m["value"] >= MIN_CLUSTER_VALUE]
    people = {}                                              # 每家公司 90 天内买入的内部人
    for r in mine: people.setdefault(r["t"], set()).add(r["who"])
    midonly = lambda t: cats[t] in (["中大盘"], ["标普400"], ["标普600"])   # 中大盘、标普400/600：只看 ≥ 100 万美元或 ≥ 3 人买入
    big = [dict(r) for r in mine if len(people[r["t"]]) >= 3 or r["value"] >= MIN_VALUE or
           (not midonly(r["t"]) and r["value"] >= MIN_PCT_VALUE and (r["new"] or (r["pct"] or 0) >= MIN_PCT))]
    uniq = {}                                                # 同一笔买入由几个关联大股东主体分别申报（如家族信托 + 控股公司）：只留一条
    for r in big:                                            # （几位董事各自买了同样股数的不合并）
        k = (r["t"], r["date"], r["shares"], r["price"]) if r["pos"] == "大股东(≥10%)" else id(r)
        uniq.setdefault(k, r)
    big = list(uniq.values())
    for r in big:                                            # 通过新账户间接买入：申报里只列这个账户，不代表他以前没有股票
        if r["indirect"] and r["new"]: r["new"] = False
    # 统一购买：同一家公司同一天、≥ 2 人买入完全相同的股数和价格（多半是公司统一安排的董事购股）→ 合并成一行，不算集体
    grp = {}
    for r in big: grp.setdefault((r["t"], r["date"], r["shares"], r["price"]), []).append(r)
    big = []
    for rs in grp.values():
        if len(rs) == 1: big.append(rs[0]); continue
        pos = {r["pos"] for r in rs}
        big.append({**rs[0], "who": f"{len(rs)} 位{pos.pop() if len(pos) == 1 else '内部人'}", "group": len(rs),
                    "members": [r["who"] for r in rs], "value": sum(r["value"] for r in rs), "pct": None, "new": False,
                    "indirect": sorted({x for r in rs for x in r["indirect"]}), "plan": any(r["plan"] for r in rs)})
    # 每一笔买入单独列（不再把同一人的多次买入合并）；买后总持股 = 这份申报里各个账户（直接 + 间接）买后持股之和
    for r in big:
        r["hold"] = None if r.get("group") else (round(r["shares"] / r["pct"] + r["shares"]) if r.get("pct") else (r["shares"] if r.get("new") else None))
    # 只留"内部人在公开市场自己主动买"的：认购增发、私下协议转让、10b5-1 计划内的买入、同日自买自卖（账户重组）都不列，也不算进"N人买"
    #   增发 / 私下转让看申报脚注：新申报解析时就有；以前缓存的按网址补查一次（结果存 insider_flags.json，每次最多补 40 份）
    fc, n_chk = load("insider_flags.json", {}), 0
    old_offer = load("insider_offer.json", {})              # 之前只查过"增发"的结果，查出是增发的直接用
    for r in sorted(big, key=lambda r: r["date"], reverse=True):   # 先查最近的（页面最先看到的）
        if r.get("group") or all(r.get(k) is not None for k in ("offer", "private", "swap")): continue   # 三个标记都已知（None = 还没查过）
        if "swap" in fc.get(r["url"], {}): r.update(fc[r["url"]]); continue   # 以前缓存的没有 swap：重新查一次
        if old_offer.get(r["url"]): r.update(offer=True, private=False, swap=False); continue
        if n_chk >= 40 or time.time() - t0 > TIME_LIMIT: continue
        try:
            fc[r["url"]] = f = flags_of(r["url"]); r.update(f); n_chk += 1
        except Exception as e:
            print("脚注补查失败:", r["url"], type(e).__name__)
    with open("insider_flags.json", "w", encoding="utf-8") as f: json.dump(fc, f)
    big = [r for r in big if not (r.get("offer") or r.get("private") or r.get("plan") or r.get("swap"))]
    people = {}                                              # 集体：不同内部人主动买入（统一购买不算）
    for r in big:
        if not r.get("group"): people.setdefault(r["t"], set()).add(r["who"])
    last, y52 = {}, {}                                       # 现价、52 周高低：当天已经查过的沿用（白天每半小时运行，不必每次都查一遍）
    if prev.get("run_date") == today and prev.get("ver") == VER:
        last = {r["t"]: r["last"] for r in prev.get("buys", []) if r.get("last") is not None}
        y52 = {r["t"]: (r["hi52"], r["lo52"]) for r in prev.get("buys", []) if r.get("hi52")}
    for t in {r["t"] for r in big} - (set(last) & set(y52)):
        try:
            fi = yf.Ticker(t).fast_info
            last[t] = round(float(fi["lastPrice"]), 2)
            y52[t] = (round(float(fi["yearHigh"]), 2), round(float(fi["yearLow"]), 2))
        except Exception: pass
    for r in big:
        r.update({**names.get(r["t"], {"name": r["t"], "sector": ""}), "cats": cats[r["t"]], "last": last.get(r["t"]),
                  "hi52": (y52.get(r["t"]) or (None, None))[0], "lo52": (y52.get(r["t"]) or (None, None))[1],
                  "cluster": len(people.get(r["t"], ())) if len(people.get(r["t"], ())) >= 2 else 0})   # 90 天内几位内部人买入（≥ 2 才标）
    big.sort(key=lambda r: (r["date"], r["value"]), reverse=True)
    out = {"ver": VER, "run_date": today, "slot": cur, "pending": len(bf_ciks), "missing": sorted(set(missing)), "updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "n": len(cats), "days": DAYS, "buys": big}
    with open("insider.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"内部交易完成：检查 {len(cats)} 家（还在补读 {len(bf_ciks)} 家），读 {n_days} 天目录、{n_files} 份申报，列出买入 {len(big)} 笔")

if __name__ == "__main__":
    main()
