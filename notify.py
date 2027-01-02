# Telegram 提醒：在 bbi.py / screen.py 之后运行
#   盘中（美东 9:30–16:30，工作日）：持仓触发 止损 / 止盈 / 信号平仓 → 立即推送；同一只、同一提醒当天只发一次
#   收盘后（美东 17:00 以后，工作日）：每天一条总结（大盘、今日信号、持仓）
#   后台出错：某个模块连续失败 3 次 → 提醒一次；恢复正常后再发一条"已恢复"（读 status.json）
# 需要的 Secrets：TELEGRAM_TOKEN、TELEGRAM_CHAT_ID；持仓来自 HOLDINGS（网页自动加密上传）
# 注意：仓库是公开的，Actions 日志也公开，所以这里绝不打印持仓内容
import glob, hashlib, json, math, os, re
import numpy as np
import pandas as pd
import requests

TZ = "America/New_York"
STOP, TAKE = -5.0, 10.0
SITE = "https://hxh818.github.io/Stock/"
STATE = "notify_state.json"

def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def send(text):
    tok, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        print("没有设置 TELEGRAM_TOKEN / TELEGRAM_CHAT_ID，跳过"); return False
    r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", timeout=20,
                      json={"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
    print("Telegram 发送:", r.status_code)
    return r.ok

def ema(a, n):
    return pd.Series(a).ewm(span=n, adjust=False).mean().to_numpy()   # 与网页一致：首值为种子

def analyze(h, d, short):
    """与网页持仓页的规则完全一致（日线收盘）"""
    o, hi, lo, c = (np.array(d[k], float) for k in "ohlc")
    n = len(c)
    s = pd.Series(c)
    bbi = ((s.rolling(3).mean() + s.rolling(6).mean() + s.rolling(12).mean() + s.rolling(24).mean()) / 4).to_numpy()
    hc = (o + hi + lo + c) / 4
    ho = np.empty(n); ho[0] = (o[0] + c[0]) / 2
    for i in range(1, n): ho[i] = (ho[i - 1] + hc[i - 1]) / 2
    dif = ema(c, 12) - ema(c, 26); dea = ema(dif, 9)
    last, price = c[-1], float(h["price"])
    pnl = (1 - last / price) * 100 if short else (last / price - 1) * 100
    red, below, dead = hc[-1] <= ho[-1], last < bbi[-1], dif[-1] < dea[-1]
    exit_ = (not red and not below and not dead) if short else (red and below and dead)
    w = "平仓" if short else "清仓"
    act = ("⚠ 止损" + w) if pnl <= STOP else ("✓ 止盈" + w) if pnl >= TAKE else ("⚠ 信号" + w) if exit_ else "持有"
    amt = (price - last if short else last - price) * float(h["shares"])
    return {"last": last, "day": (c[-1] / c[-2] - 1) * 100, "pnl": pnl, "amt": amt, "act": act, "date": d["d"][-1]}

def chart(t):
    d = load(f"charts/{t}.json")
    if d and d.get("frames"): d = d["frames"]["日线"]
    return d

def stale(d):
    """日线最后一天和今天之间隔了 2 个以上工作日 = 旧数据（这只股票不在 tracked.txt，后台已停止更新），不能拿来算盈亏、发提醒"""
    last, today = pd.Timestamp(d["d"][-1]), pd.Timestamp.now(tz=TZ).normalize().tz_localize(None)
    return len(pd.bdate_range(last + pd.Timedelta(days=1), today - pd.Timedelta(days=1))) >= 2

# ===== 机构控盘（与网页 K 线图的“机构控盘”副图同一公式，N = 34，M = 55，加仓过滤 50） =====
def jg_calc(f, N=34, M=55, lvl=50):
    c, h, l = f["c"], f["h"], f["l"]
    n = len(c)
    def hl(k, i): return max(h[i - k + 1:i + 1]), min(l[i - k + 1:i + 1])
    sanhu, rsv = [None] * n, [None] * n
    for i in range(n):
        if i >= M - 1:
            H, L = hl(M, i); sanhu[i] = 100 * (H - c[i]) / (H - L) if H > L else 50.0
        if i >= N - 1:
            H, L = hl(N, i); rsv[i] = (c[i] - L) / (H - L) * 100 if H > L else 50.0
    def sma(a, k):
        out = [None] * len(a)
        for i in range(k - 1, len(a)):
            w = a[i - k + 1:i + 1]
            if None not in w: out[i] = sum(w) / k
        return out
    K = sma(rsv, 3); D = sma(K, 3)
    J = [None if k is None or d is None else 3 * k - 2 * d for k, d in zip(K, D)]
    J6, zj, e = sma(J, 6), [None] * n, None
    for i, x in enumerate(J):
        if x is None: continue
        if e is None:
            if J6[i] is None: continue
            e = J6[i]
        else:
            e = x * 2 / 7 + e * 5 / 7
        zj[i] = e
    sig = [None] * n
    for i in range(1, n):
        a, b, a0, b0 = zj[i], sanhu[i], zj[i - 1], sanhu[i - 1]
        if None in (a, b, a0, b0): continue
        if a > b and a0 <= b0 and a < lvl: sig[i] = "加仓"
        elif b > a and b0 <= a0: sig[i] = "清仓"
    return sig, zj, sanhu

# ===== 期权：与网页规则一致 =====
OT = {"C": ("看涨期权", True, True, 1), "P": ("看跌期权", False, True, 1),
      "SC": ("卖出看涨", False, False, 1), "SP": ("卖出看跌", True, False, 1),
      "BC": ("牛市看涨价差", True, True, 2), "BP": ("熊市看跌价差", False, True, 2),
      "BuP": ("牛市看跌价差", True, False, 2), "BeC": ("熊市看涨价差", False, False, 2)}   # 名称, 看涨?, 借方?, 腿数
RULE = {"single": (1.0, -0.5, 7), "debit": (0.5, -0.5, 7), "credit": (0.5, -2.0, 21)}   # 止盈, 止损, 到期提醒天数

def kkey(k): return ("%f" % float(k)).rstrip("0").rstrip(".")   # 与网页 String(数字) 一致，如 680、682.5

def fetch_chains(opts, today):
    """把持仓用到的 标的 + 到期日 的期权链存到 charts/opt/（全部行权价），不需要的旧文件删掉"""
    import yfinance as yf
    os.makedirs("charts/opt", exist_ok=True)
    need = {(o["t"], o["exp"]) for o in opts}
    for f in glob.glob("charts/opt/*.json"):
        if tuple(os.path.basename(f)[:-5].split("_", 1)) not in need: os.remove(f)
    for t, exp in need:
        if exp < today: continue                                  # 已到期：保留最后一次的报价
        try:
            tk = yf.Ticker(t)
            if exp not in tk.options: print("期权到期日不存在（请检查日期）"); continue
            spot = float(tk.history(period="5d")["Close"].dropna().iloc[-1])
            ch = tk.option_chain(exp)
            def pack(df):
                return {kkey(r.strike): [float(r.bid or 0), float(r.ask or 0), float(r.lastPrice or 0)] for r in df.itertuples()}
            with open(f"charts/opt/{t}_{exp}.json", "w", encoding="utf-8") as f:
                json.dump({"t": t, "exp": exp, "spot": round(spot, 2), "c": pack(ch.calls), "p": pack(ch.puts)}, f)
        except Exception as e:
            print("期权链失败:", type(e).__name__)                  # 不打印代码和日期，避免在公开日志里暴露持仓

def exit_sig(d, bull):
    o, hi, lo, c = (np.array(d[k], float) for k in "ohlc")
    n, s = len(c), pd.Series(c)
    bbi = ((s.rolling(3).mean() + s.rolling(6).mean() + s.rolling(12).mean() + s.rolling(24).mean()) / 4).to_numpy()
    hc = (o + hi + lo + c) / 4
    ho = np.empty(n); ho[0] = (o[0] + c[0]) / 2
    for i in range(1, n): ho[i] = (ho[i - 1] + hc[i - 1]) / 2
    dif = ema(c, 12) - ema(c, 26); dea = ema(dif, 9)
    red, below, dead = hc[-1] <= ho[-1], c[-1] < bbi[-1], dif[-1] < dea[-1]
    return (red and below and dead) if bull else (not red and not below and not dead)

# 报价缺失时的估算：用同一到期日其他有买卖报价的合约反推隐含波动率，插值后按 Black-Scholes 计算（与网页一致）
R = 0.04
def ncdf(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))
def bs(cp, S, K, T, v):
    if T <= 0 or v <= 0: return max(0.0, S - K if cp == "c" else K - S)
    d1 = (math.log(S / K) + (R + v * v / 2) * T) / (v * math.sqrt(T)); d2 = d1 - v * math.sqrt(T)
    return S * ncdf(d1) - K * math.exp(-R * T) * ncdf(d2) if cp == "c" else K * math.exp(-R * T) * ncdf(-d2) - S * ncdf(-d1)
def iv_of(cp, S, K, T, p):
    lo, hi = 0.01, 5.0
    if not (bs(cp, S, K, T, lo) < p < bs(cp, S, K, T, hi)): return None
    for _ in range(60):
        m = (lo + hi) / 2
        if bs(cp, S, K, T, m) > p: hi = m
        else: lo = m
    return (lo + hi) / 2
def iv_curve(q, T):
    """每个行权价取虚值那一边（K>现价用 Call，K<现价用 Put）有买卖报价的合约，反推隐含波动率"""
    S, pts = q["spot"], {}
    for side in ("c", "p"):
        for k, x in q[side].items():
            K = float(k)
            if x[0] > 0 and x[1] > 0 and ((side == "c") == (K >= S)):
                v = iv_of(side, S, K, T, (x[0] + x[1]) / 2)
                if v: pts[K] = v
    return sorted(pts.items())
def quote(q, side, K, T, curve):
    x = q[side].get(("%f" % K).rstrip("0").rstrip("."))
    if x and x[0] > 0 and x[1] > 0: return (x[0] + x[1]) / 2, False
    if not curve: return (x[2], True) if x else (None, True)
    lo = [p for p in curve if p[0] <= K]; hi = [p for p in curve if p[0] >= K]
    if lo and hi and hi[0][0] != lo[-1][0]:
        (k1, v1), (k2, v2) = lo[-1], hi[0]; v = v1 + (v2 - v1) * (K - k1) / (k2 - k1)
    else: v = (lo[-1] if lo else hi[0])[1]
    return bs(side, q["spot"], K, T, v), True

def analyze_opt(o, today):
    q = load(f"charts/opt/{o['t']}_{o['exp']}.json")
    if not q: return None
    name, bull, debit, legs = OT[o["type"]]
    dte0 = (pd.Timestamp(o["exp"]) - pd.Timestamp(today)).days
    T = max(dte0, 1) / 365
    curve = iv_curve(q, T)
    def px(side, k):
        return quote(q, side, k, T, curve)[0]
    lo, hi = float(o["k1"]), float(o["k2"] or 0)
    t = o["type"]
    legs_px = {"C": (("c", lo),), "P": (("p", lo),), "SC": (("c", lo),), "SP": (("p", lo),), "BC": (("c", lo), ("c", hi)), "BP": (("p", hi), ("p", lo)),
               "BuP": (("p", hi), ("p", lo)), "BeC": (("c", lo), ("c", hi))}[t]
    vals = [px(*l) for l in legs_px]
    if any(v is None for v in vals): return None
    val = vals[0] - (vals[1] if len(vals) > 1 else 0)
    price, qty = float(o["price"]), int(o["qty"])
    pl = val - price if debit else price - val
    max_p = None if legs == 1 else ((hi - lo) - price if debit else price)
    take, stop, dte_warn = RULE["single" if legs == 1 and debit else "debit" if debit else "credit"]   # 卖单腿按收钱类规则
    dte = (pd.Timestamp(o["exp"]) - pd.Timestamp(today)).days
    d = chart(o["t"])
    if dte < 0: act = "⚠ 已到期"
    elif pl <= stop * price: act = "⚠ 止损平仓"
    elif pl >= take * (max_p if legs == 2 and debit else price): act = "✓ 止盈平仓"
    elif t in ("SC", "SP") and dte <= 7 and d and (d["c"][-1] > lo if t == "SC" else d["c"][-1] < lo):
        act = "⚠ 价内，可能被行权"                                   # 卖出的期权价内、剩 7 天以内
    elif d and len(d["c"]) >= 30 and exit_sig(d, bull): act = "⚠ 信号平仓"
    elif dte <= dte_warn: act = f"⏰ 剩 {dte} 天"
    else: act = "持有"
    L, H = kkey(lo), kkey(hi)
    legs_txt = {"C": f"买{L}Call", "P": f"买{L}Put", "SC": f"卖{L}Call", "SP": f"卖{L}Put", "BC": f"买{L}Call/卖{H}Call", "BP": f"买{H}Put/卖{L}Put",
                "BuP": f"卖{H}Put/买{L}Put", "BeC": f"卖{L}Call/买{H}Call"}[t]
    nm = f"{o['t']} {'做多' if bull else '做空'}：{legs_txt} {o['exp']}"
    return {"side": "O", "t": nm, "last": val, "day": None, "pnl": pl / price * 100, "amt": pl * qty * 100, "act": act, "dte": dte}

def keep_tracked(hd):
    """加密持仓里的代码（多仓、空仓、期权、关注）如果不在 tracked.txt，就补进去，下一次运行就会开始更新它的 K 线。
       这样即使网页那边没填令牌、或者浏览器数据被清掉，后台也不会漏掉持仓；日志里不写代码（仓库是公开的）"""
    want = {str(x.get("t", "")).strip().upper() for k in ("L", "S", "O") for x in hd.get(k, [])} | {str(t).strip().upper() for t in hd.get("W", [])}
    want = {t for t in want if re.fullmatch(r"[A-Z0-9.\-^=]{1,12}", t)}
    try:
        with open("tracked.txt", encoding="utf-8") as f: lines = f.read().split()
    except FileNotFoundError: lines = []
    have = {l.strip().upper() for l in lines if l.strip() and not l.startswith("#")}
    add = want - have
    if add:
        with open("tracked.txt", "w", encoding="utf-8") as f: f.write("\n".join(sorted(have | add)) + "\n")
        print(f"tracked.txt 补进 {len(add)} 个持仓 / 关注代码")

def positions():
    raw = os.environ.get("HOLDINGS", "").strip()
    if not raw: return None
    try: hd = json.loads(raw)
    except Exception: return None
    keep_tracked(hd)
    out = []
    for side in ("L", "S"):
        for h in hd.get(side, []):
            d = chart(h["t"])
            if d and len(d["c"]) >= 30 and not stale(d):       # 旧数据跳过（日志里不写代码：仓库是公开的）
                out.append({"side": side, "t": h["t"], **analyze(h, d, side == "S")})
            elif d: print("有持仓的 K 线是旧数据，这次跳过（等网页把它加回 tracked.txt）")
    opts = hd.get("O", [])
    if opts:
        today = pd.Timestamp.now(tz=TZ).strftime("%Y-%m-%d")
        fetch_chains(opts, today)
        for o in opts:
            try:
                r = analyze_opt(o, today)
                if r: out.append(r)
            except Exception as e:
                print("期权计算失败:", type(e).__name__)
    return out

def money(v): return ("-$" if v < 0 else "$") + f"{abs(v):,.0f}"
def pct(v): return f"{'+' if v > 0 else ''}{v:.2f}%"
def tag(side): return {"L": "🟢多", "S": "🔴空", "O": "🟣权"}[side]

def summary(pos):
    d, sc = load("data.json", {}), load("screen.json", {})
    lines = [f"<b>📊 美股信号塔 · 收盘总结</b>  {d.get('updated', '')}", ""]
    for it in d.get("items", []):
        x = it["d1"]
        lines.append(f"{it['name']}：<b>{'偏多' if x['bull'] else '偏空'} {pct(x['pct'])}</b>（{x['bars']} 天）")
    v = d.get("vix")
    if v: lines.append(f"VIX：<b>{v['value']}</b>（{pct(v['pct'])}）")
    pool = [x for x in d.get("sectors", []) + d.get("themes", []) + sc.get("rows", []) if x.get("sig") and x.get("sig_age") == 0]
    for k, nm in (("buy", "买入"), ("sell", "卖出")):
        ts = list(dict.fromkeys(x["ticker"] for x in pool if x["sig"] == k))
        lines.append(f"今日{nm}信号：{('、'.join(ts)) if ts else '无'}")
    lines.append("")
    if pos is None:
        lines.append("持仓：还没有同步（打开网页的持仓页一次即可）")
    elif not pos:
        lines.append("持仓：无")
    else:
        lines.append("<b>持仓</b>")
        for p in sorted(pos, key=lambda p: (p["act"] == "持有", p["side"], -p["pnl"])):
            a = p["act"] if p["act"] == "持有" else f"<b>{p['act']}</b>"
            day = f"今日 {pct(p['day'])}  " if p["day"] is not None else f"剩 {p['dte']} 天  "
            lines.append(f"{tag(p['side'])} {p['t']}  {day}累计 {pct(p['pnl'])}（{money(p['amt'])}）→ {a}")
        todo = sum(p["act"] != "持有" for p in pos)
        lines.append(f"总盈亏 <b>{money(sum(p['amt'] for p in pos))}</b> ｜ 今日需处理 <b>{todo}</b> 只")
    lines += ["", f'<a href="{SITE}">打开网站</a>']
    return "\n".join(lines)

FAILS = 3                                                    # 连续失败几次才提醒

def health():
    s = load("status.json", {})
    bad, back = [], []
    for name, m in (s.get("mods") or {}).items():
        if m.get("fails", 0) >= FAILS and not m.get("alerted"):
            bad.append(f"• {name}：连续失败 {m['fails']} 次（{m.get('err') or '未知错误'}），上次成功 {m.get('ok') or '无'}")
            m["alerted"] = True
        elif m.get("fails", 0) == 0 and m.get("alerted"):
            back.append(f"• {name}")
            m["alerted"] = False
    if not bad and not back: return
    msg = ""
    if bad: msg += "<b>⚠️ 后台出错</b>\n" + "\n".join(bad) + "\n网页上这部分会一直显示旧数据。详情看 GitHub Actions 日志\n"
    if back: msg += ("\n" if bad else "") + "<b>✅ 已恢复正常</b>\n" + "\n".join(back) + "\n"
    if send(msg + f'<a href="{SITE}">打开网站</a>'):
        with open("status.json", "w", encoding="utf-8") as f: json.dump(s, f, ensure_ascii=False, indent=1)

def main():
    try: health()
    except Exception as e: print("出错提醒失败:", type(e).__name__)
    now = pd.Timestamp.now(tz=TZ)
    today, hm, wd = now.strftime("%Y-%m-%d"), now.hour * 60 + now.minute, now.weekday()
    st = load(STATE, {})
    if st.get("date") != today: st = {"date": today, "sent": [], "summary": st.get("summary"), "div": st.get("div", [])}
    force = os.environ.get("NOTIFY_NOW") == "true"
    try:
        import cross; td = set(cross.trade_days())
    except Exception: td = set()
    trading = today in td if td else wd < 5     # 交易日：工作日休市（如圣诞节）不发盘中提醒和收盘总结（数据还是上一个交易日的）
    pos = positions()

    # 盘中即时提醒（记录只存哈希，不在公开仓库里留下代码和价格）
    if trading and 9 * 60 + 30 <= hm <= 16 * 60 + 30 and pos:
        for p in pos:
            if p["act"] == "持有": continue
            key = hashlib.sha256(f"{today}|{p['side']}|{p['t']}|{p['act']}".encode()).hexdigest()[:16]
            if key in st["sent"]: continue
            msg = (f"<b>{p['act']}</b>  {tag(p['side'])} {p['t']}\n现价 {p['last']:.2f}　累计 {pct(p['pnl'])}（{money(p['amt'])}）\n"
                   f"盘中数据，按日线收盘确认\n<a href=\"{SITE}\">打开网站</a>")
            if send(msg): st["sent"].append(key)

    # 4H 翻转提醒：只看已走完的 4H K 线，只提醒 2 小时内刚走完、且是翻转后第 1 根的；同一根只推一次
    #   持仓：4H 翻到和仓位相反的方向（做多 / 看涨期权 → 4H 翻空；做空 / 看跌期权 → 4H 翻多），不管日线
    #   行业板块、热点赛道、关注列表：4H 和日线方向相反（由弱转强 / 由强转弱）
    d = load("data.json", {})
    info = {x["ticker"]: {"name": x["name"], "bull": x["bull"], "bars": x["bars"], "h4": x.get("h4")} for x in d.get("sectors", []) + d.get("themes", [])}
    for t, x in (d.get("tracked") or {}).items():
        info[t] = {"name": x["name"], "bull": x["d1"]["bull"], "bars": x["d1"]["bars"], "h4": x.get("h4")}
    try: hd = json.loads(os.environ.get("HOLDINGS", "") or "{}")
    except Exception: hd = {}
    dirs = {}                                                          # 代码 → {True 看多, False 看空}
    for h in hd.get("L", []): dirs.setdefault(h["t"], set()).add(True)
    for h in hd.get("S", []): dirs.setdefault(h["t"], set()).add(False)
    for o in hd.get("O", []): dirs.setdefault(o["t"], set()).add(OT[o["type"]][1])
    watch = set(hd.get("W", []))
    def fresh(t):
        r = ((info.get(t) or {}).get("h4") or {}).get("done")
        if not r or r["bars"] != 1: return None
        if (now - pd.Timestamp(r["end"], tz=TZ)).total_seconds() > 2 * 3600: return None
        if f"h4|{t}|{r['end']}" in st["sent"]: return None
        return r
    held, other = [], []
    for t, ds in dirs.items():
        r = fresh(t)
        if r and (len(ds) > 1 or r["bull"] not in ds): held.append((t, r, ds))
    for t in [x["ticker"] for x in d.get("sectors", []) + d.get("themes", [])] + sorted(watch):
        if t in dirs or any(t == o[0] for o in other): continue
        r = fresh(t)
        if r and r["bull"] != info[t]["bull"]: other.append((t, r))
    def label(t): return t if info[t]["name"] in ("", t) else f"{t} {info[t]['name']}"
    if held or other:
        end = (held or other)[0][1]["end"]
        lines = [f"<b>⏱ 4H 翻转提醒</b>（{end[5:]} 收的这根 4H）"]
        if held:
            lines += ["", "📌 <b>持仓预警</b>（4H 转向和仓位方向相反）"]
            for t, r, ds in held:
                pos_txt = "多空都有" if len(ds) > 1 else ("做多" if True in ds else "做空")
                lines.append(f"{label(t)}（{pos_txt}）：4H {'翻多' if r['bull'] else '翻空'} {pct(r['pct'])}，日线{'偏多' if info[t]['bull'] else '偏空'}")
        for bull, title in ((True, "🟢 <b>由弱转强</b>（4H 偏多，日线偏空）"), (False, "🔴 <b>由强转弱</b>（4H 偏空，日线偏多）")):
            grp = [(t, r) for t, r in other if r["bull"] == bull]
            if not grp: continue
            lines += ["", title] + [f"{label(t)}{'（关注）' if t in watch else ''}：4H {pct(r['pct'])}，日线{'偏多' if info[t]['bull'] else '偏空'}已 {info[t]['bars']} 天" for t, r in grp]
        lines += ["", f'<a href="{SITE}">打开网站</a>']
        if send("\n".join(lines)):
            st["sent"] += [f"h4|{t}|{r['end']}" for t, r, *_ in held + other]

    # 机构控盘 4H 提醒：持仓、关注、行业板块、热点赛道；只看已走完的 4H K 线，2 小时内刚走完的那根出现 加仓 / 清仓 就推送；同一根只推一次
    jg = []
    naive = now.tz_localize(None)
    grp = {x["ticker"]: "板块" for x in d.get("sectors", [])}
    grp.update({x["ticker"]: "赛道" for x in d.get("themes", [])})
    for t in list(dict.fromkeys(list(dirs) + sorted(watch) + list(grp))):
        c = load(f"charts/{t}.json") or {}
        f = (c.get("frames") or {}).get("4H")
        if not f or len(f.get("c", [])) < 60: continue
        start = [pd.Timestamp(x, unit="s") for x in f["d"]]          # 每根 4H 的开始时间（美东）
        k = max((i for i, x in enumerate(start) if x + pd.Timedelta(hours=4) <= naive), default=None)
        if k is None or (naive - start[k] - pd.Timedelta(hours=4)).total_seconds() > 2 * 3600: continue
        sig, zj, sh = jg_calc({x: f[x][:k + 1] for x in ("c", "h", "l")})
        key = hashlib.sha256(f"jg|{t}|{f['d'][k]}".encode()).hexdigest()[:16]   # 只存哈希，不在公开仓库里留下代码
        if sig[k] and key not in st["sent"]:
            jg.append((t, sig[k], zj[k], sh[k], start[k], key))
    if jg:
        lines = [f"<b>⏱ 机构控盘 4H 提醒</b>（{(jg[0][4] + pd.Timedelta(hours=4)).strftime('%m-%d %H:%M')} 收的这根 4H）"]
        for t, sg, z, h_, _, _ in jg:
            ds = dirs.get(t, set())
            who = ("多空都有" if len(ds) > 1 else "做多" if True in ds else "做空") if ds else "关注" if t in watch else grp.get(t, "")
            warn = (sg == "清仓" and True in ds) or (sg == "加仓" and False in ds)      # 信号和仓位方向相反
            nm = t if (info.get(t) or {}).get("name") in (None, "", t) else f"{t} {info[t]['name']}"
            lines.append(f"{'⚠ ' if warn else ''}{'🟢' if sg == '加仓' else '🔴'} {nm}（{who}）：<b>{sg}</b>　庄家 {z:.0f} / 散户 {h_:.0f}")
        if send("\n".join(lines)):
            st["sent"] += [x[5] for x in jg]

    # MACD 背离提醒：只看持仓和关注；已确认的（确认那根 K 线已收完）才发；同一条只发一次
    #   记录跨天保存（只存哈希，不在公开仓库里留下代码），最多保留最近 500 条
    done = set(st.get("div", []))
    new = []
    DIV_ALERT = False                                        # 先关掉：网页上的价格背离逻辑理清楚以后再开
    for r in (load("div.json", {}).get("rows", []) if DIV_ALERT else []):
        if not r.get("confirmed") or r["ago"] > 2 or (r["t"] not in dirs and r["t"] not in watch): continue   # 只发最近 2 根内确认的
        key = hashlib.sha256(f"div|{r['t']}|{r['tf']}|{r['bottom']}|{r['date']}".encode()).hexdigest()[:16]
        if key not in done: new.append((r, key))
    if new:
        lines = ["<b>📐 价格背离提醒</b>（MACD）"]
        for r, _ in new:
            ds = dirs.get(r["t"], set())
            who = ("多空都有" if len(ds) > 1 else "做多" if True in ds else "做空") if ds else "关注"
            warn = ds and ((r["bottom"] and False in ds) or (not r["bottom"] and True in ds))   # 背离方向和仓位方向相反
            nm = r["t"] if r["name"] in ("", r["t"]) else f"{r['t']} {r['name']}"
            lines.append(f"{'⚠ ' if warn else ''}{nm}（{who}）：{r['tf']} <b>{'底背离' if r['bottom'] else '顶背离'}</b>，" +
                         (f"今天{'收阳线' if r['bottom'] else '收阴线'}提示（还没{'金叉' if r['bottom'] else '死叉'}）" if r.get("kline") else f"{r['date'][5:]} 确认") +
                         f"｜{'低点' if r['bottom'] else '高点'} {r['p1'][1]} → {r['p2'][1]}")
        lines += ["", "底背离 = 价格创新低但 MACD 没有（跌势减弱）；顶背离 = 价格创新高但 MACD 没有（涨势减弱）。只是提示，不是买卖信号",
                  f'<a href="{SITE}">打开网站</a>']
        if send("\n".join(lines)):
            st["div"] = (st.get("div", []) + [k for _, k in new])[-500:]

    # 收盘总结：工作日 17:00 以后一次；手动运行时勾选“立即发送”可随时发
    if force or (trading and hm >= 17 * 60 and st.get("summary") != today):
        if send(summary(pos)) and not force: st["summary"] = today

    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f)

if __name__ == "__main__":
    main()
