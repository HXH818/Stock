# 由 GitHub Actions 定时运行：计算 ES/NQ 的日线和 4H BBI、行业板块和热点赛道 ETF 的日线 + 4H BBI（4H 含早盘和盘后）、VIX，写入 data.json
# 同时保存 K 线数据到 charts/，供网页画 K 线 + BBI + MACD 图
# BBI = (MA3 + MA6 + MA12 + MA24) / 4；价格 > BBI 为偏多，< BBI 为偏空
import json, re, os
import pandas as pd
import yfinance as yf

TZ = "America/New_York"

# (代码, 图表文件名, 显示名, 4H 切分起点) —— 与 TradingView 一致：期货 18:00 开盘起，每 4 小时一根
SYMBOLS = [
    ("ES=F", "ES", "标普500期货", (18, 0)),
    ("NQ=F", "NQ", "纳指100期货", (18, 0)),
]
# 11 个板块 ETF（只看日线）
SECTORS = [("XLK", "科技"), ("XLC", "通信"), ("XLY", "可选消费"), ("XLP", "必需消费"), ("XLV", "医疗"),
           ("XLF", "金融"), ("XLI", "工业"), ("XLE", "能源"), ("XLB", "原材料"), ("XLU", "公用事业"), ("XLRE", "房地产")]
# 热点赛道（主题 ETF，只看日线）
THEMES = [("SOXX", "半导体"), ("DRAM", "存储"), ("LYTE", "光通信"), ("NCLD", "新云服务"), ("NLR", "核能"),
          ("ICLN", "清洁能源"), ("BUG", "网络安全"), ("WQTM", "量子"), ("JEDI", "无人机"), ("REMX", "稀土"), ("UFO", "航天"), ("SHLD", "国防"),
          ("JETS", "航空"), ("MAGS", "七巨头"), ("GLD", "黄金"), ("IBIT", "比特币")]
N_CHART = 252   # 每张图保存的 K 线根数（一年，价格背离页面要算 52 周高低点）

def h4_status(tk, now):
    """4H：1 小时线（含早盘 4:00–9:30、盘后 16:00–20:00）从 4:00 起每 4 小时一根：4–8、8–12、12–16、16–20。
       返回 (4H K 线, 状态)；状态里的 done = 只用已走完的 K 线算的结果（给 Telegram 提醒用）"""
    try:
        h4 = to_4h(ohlc(tk, "60d", "1h", prepost=True), (4, 0))
        if len(h4) < 30: return None, None
        r4 = summarize(h4["Close"])
        t0 = h4.index.normalize() + pd.Timedelta(hours=4)
        end = t0 + ((h4.index - t0) // pd.Timedelta(hours=4) + 1) * pd.Timedelta(hours=4)
        done = h4[end <= now]
        if len(done) >= 30:
            r4["done"] = {**summarize(done["Close"]), "end": end[end <= now][-1].strftime("%Y-%m-%d %H:%M")}
        return h4, r4
    except Exception as e:
        print("4H 失败:", tk, e)
        return None, None

def aum_map(tickers, today):
    """ETF 资产规模（美元），每天只从雅虎读一次，缓存在 aum.json"""
    try:
        with open("aum.json", encoding="utf-8") as f: cache = json.load(f)
    except Exception: cache = {}
    if cache.get("date") != today: cache = {"date": today, "data": {}}
    for tk in tickers:
        if tk in cache["data"]: continue
        try:
            i = yf.Ticker(tk).info
            v = i.get("totalAssets") or i.get("netAssets")
            cache["data"][tk] = float(v) if v else None
        except Exception as e:
            print("规模失败:", tk, e)
    with open("aum.json", "w", encoding="utf-8") as f: json.dump(cache, f)
    return cache["data"]

def bbi(c):
    return (c.rolling(3).mean() + c.rolling(6).mean()
            + c.rolling(12).mean() + c.rolling(24).mean()) / 4

def summarize(c):
    b = bbi(c)
    c, b = c[b.notna()], b.dropna()
    above = (c > b).tolist()
    bars = 1
    for v in reversed(above[:-1]):
        if v != above[-1]: break
        bars += 1
    return {"bull": above[-1], "close": round(float(c.iloc[-1]), 2),
            "bbi": round(float(b.iloc[-1]), 2),
            "pct": round(float(c.iloc[-1] / b.iloc[-1] - 1) * 100, 2), "bars": bars}

def ha_signal(k, look=3):
    """日线买卖信号（最近 look 个交易日内最近的一次）：
       买入 = 平均K线绿 且 收盘 > BBI，两者首次同日成立；卖出 = 平均K线红 且 收盘 < BBI，两者首次同日成立。
       买卖必须交替出现：卖出之后，只有先出现买入，才会再出现卖出（反之亦然），
       避免中间某一天条件短暂中断（比如平均K线闪一根绿）又重复发出同一个信号。
       返回 (信号, 几天前)，例如 ("buy", 0) 表示今天出现买入信号；没有信号返回 ("", None)"""
    o, h, l, c = (k[x].to_numpy() for x in ("Open", "High", "Low", "Close"))
    if len(c) < 26: return "", None
    hc = (o + h + l + c) / 4                      # 平均K线 收 = (开+高+低+收)/4
    ho = hc.copy(); ho[0] = (o[0] + c[0]) / 2
    for i in range(1, len(c)):                    # 平均K线 开 = (前一根开 + 前一根收)/2
        ho[i] = (ho[i - 1] + hc[i - 1]) / 2
    green = hc > ho
    cs = k["Close"]
    b = ((cs.rolling(3).mean() + cs.rolling(6).mean() + cs.rolling(12).mean() + cs.rolling(24).mean()) / 4).to_numpy()
    up, dn = green & (c > b), ~green & (c < b)
    last, last_i = "", None                       # 上一个信号及其位置
    for i in range(24, len(c)):
        if up[i] and not up[i - 1] and last != "buy":   last, last_i = "buy", i
        elif dn[i] and not dn[i - 1] and last != "sell": last, last_i = "sell", i
    if last and len(c) - 1 - last_i < look:
        return last, len(c) - 1 - last_i
    return "", None

def ohlc(tk, period, interval, key=None, prepost=False):
    if interval == "1d" and period == "1y":
        period = "2y"          # 雅虎的 "1y" 有时只给 10 个多月（例如从 1/22 开始，只有 220 根）；多取一些，保存时只留最近 252 根
    k = yf.Ticker(tk).history(period=period, interval=interval, prepost=prepost)
    k = k[["Open", "High", "Low", "Close"] + (["Volume"] if "Volume" in k else [])].dropna(subset=["Open", "High", "Low", "Close"])   # 成交量一起保存（网页 K 线下方可选显示）
    if k.index.tz is not None:
        k.index = k.index.tz_convert(TZ)
    bad = (k[["Open", "High", "Low"]] <= 0).any(axis=1)   # 雅虎偶尔给期货当天的日线开 / 高 / 低 = 0（只有收盘价）：用收盘价补，避免画出到 0 的长影线、算 52 周低点时除以 0
    if bad.any():
        print("开高低为 0，用收盘价补:", key or tk, list(k.index[bad].strftime("%Y-%m-%d %H:%M")))
        k = k.copy()
        o = k["Open"].where(k["Open"] > 0, k["Close"])
        k.loc[bad, "High"] = pd.concat([k["High"].where(k["High"] > 0), o, k["Close"]], axis=1).max(axis=1)[bad]
        k.loc[bad, "Low"] = pd.concat([k["Low"].where(k["Low"] > 0), o, k["Close"]], axis=1).min(axis=1)[bad]
        k.loc[bad, "Open"] = o[bad]
    # 雅虎盘中的当天日线偶尔开盘价不在高低点之间（比如开 82.42、低 82.62）：把高低点放宽到包住开盘价和收盘价
    k = k.assign(High=k[["High", "Open", "Close"]].max(axis=1), Low=k[["Low", "Open", "Close"]].min(axis=1))
    if interval == "1d" and tk.endswith("=F"):
        # 期货周日晚上就开盘：周日晚运行时雅虎会给一根“周日”的日线（成交量 0），周一又并进周一那根；去掉周末的日线
        k = k[k.index.weekday < 5]
    if interval == "1d" and key:
        k = patch_daily(k, key)
        k = fill_from_hourly(tk, k, key)
    return k

def fill_from_hourly(tk, k, key):
    """日线中间还缺一段（上次保存的也没有，例如 SNDK 11/20–12/2）：用 1 小时 K 线（正常交易时段）合成缺的日线。
       判断缺口：最近 60 天里相邻两根日线隔了 4 天以上（节假日最多隔 4 天）"""
    recent = k[k.index >= k.index[-1] - pd.Timedelta(days=60)] if not k.empty else k
    if len(recent) < 2 or not (recent.index.to_series().diff() > pd.Timedelta(days=4)).any():
        return k
    try:
        h = yf.Ticker(tk).history(period="60d", interval="1h", prepost=False)
        h = h[["Open", "High", "Low", "Close"] + (["Volume"] if "Volume" in h else [])].dropna(subset=["Open", "High", "Low", "Close"])
    except Exception:
        return k
    if h.empty: return k
    h.index = h.index.tz_convert(TZ)
    have = set(k.index.strftime("%Y-%m-%d"))
    g = h.groupby(h.index.strftime("%Y-%m-%d"))
    day = g.agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", **({"Volume": "sum"} if "Volume" in h else {})})
    miss = [d for d in day.index if d not in have and d < k.index[-1].strftime("%Y-%m-%d")]
    if not miss: return k
    print("用 1 小时线补日线:", key, miss)
    rows = day.loc[miss]
    rows.index = pd.DatetimeIndex([pd.Timestamp(d, tz=TZ) for d in miss])
    return pd.concat([k, rows]).sort_index()

def patch_daily(k, key):
    """雅虎偶尔返回不完整的日线：缺了最新一天（数据"倒退"），或者中间少了一段。
       这时用上次保存在 charts/ 里的 K 线把缺的日子补回来（最新的最多补 3 天，中间的看最近 40 根），避免把正确的数据覆盖掉"""
    try:
        with open(f"charts/{key}.json", encoding="utf-8") as f: old = json.load(f)
    except Exception:
        return k
    if "frames" in old: old = old["frames"].get("日线", {})
    if k.empty or not old.get("d"): return k
    have = set(k.index.strftime("%Y-%m-%d"))
    first, last = k.index[0].strftime("%Y-%m-%d"), k.index[-1].strftime("%Y-%m-%d")
    wd = lambda d: pd.Timestamp(d).weekday() < 5                                # 旧文件里周末的日线（期货周日那根）不补回来
    tail = [i for i, d in enumerate(old["d"]) if d > last and wd(d)]            # 最新几天缺了（最多补 3 天）
    hole = [i for i, d in enumerate(old["d"][-40:], len(old["d"]) - min(40, len(old["d"])))
            if first <= d <= last and d not in have and wd(d)]                   # 中间缺了几天（例如 SNDK 偶尔少一段）
    add = hole + (tail if len(tail) <= 3 else [])
    if not add: return k
    print("补回缺失的日线:", key, [old["d"][i] for i in add])
    cols = ["Open", "High", "Low", "Close"] + (["Volume"] if "Volume" in k else [])
    rows = pd.DataFrame({c: [(old.get(c.lower()[0]) or [0] * len(old["d"]))[i] for i in add] for c in cols},   # 旧文件没有成交量时补 0
                        index=pd.DatetimeIndex([pd.Timestamp(old["d"][i], tz=TZ) for i in add]))
    return pd.concat([k, rows]).sort_index()

def to_4h(k1, anchor):
    """把 1 小时 K 线合成 4 小时：从 anchor 起每 4 小时一组（开=首、高=最高、低=最低、收=末）"""
    h, m = anchor
    shifted = k1.index - pd.Timedelta(hours=h, minutes=m)
    key = shifted.normalize() + ((shifted - shifted.normalize()) // pd.Timedelta(hours=4)) * pd.Timedelta(hours=4)
    g = k1.groupby(key)
    k4 = g.agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", **({"Volume": "sum"} if "Volume" in k1 else {})})
    k4.index = g.apply(lambda x: x.index[0])          # 每根 4H 线的开始时间
    return k4

def pack(k, intraday=False):
    """K 线打包成网页用的格式；日内图的时间用“美东时间当作 UTC”的秒数，网页上直接显示美东时间"""
    k = k.tail(N_CHART)
    d = ([int(x.tz_localize(None).timestamp()) for x in k.index] if intraday
         else [x.strftime("%Y-%m-%d") for x in k.index])
    out = {"d": d, **{c.lower()[0]: [round(float(v), 2) for v in k[c]] for c in ["Open", "High", "Low", "Close"]}}
    if "Volume" in k and k["Volume"].fillna(0).sum() > 0:  # 成交量（整数）；VIX 这类没有成交量的不存
        out["v"] = [int(v) for v in k["Volume"].fillna(0)]
    return out

_SP = None
def company_name(tk, cached):
    """持仓/关注的公司名：先用标普 500 名单（sp500.json），没有再问雅虎一次；之后存在图表文件里，不再重复查"""
    global _SP
    if cached and cached != tk: return cached
    if _SP is None:
        try:
            with open("sp500.json", encoding="utf-8") as f: _SP = {x["ticker"]: x["name"] for x in json.load(f)}
        except Exception: _SP = {}
    if tk in _SP: return _SP[tk]
    try:
        info = yf.Ticker(tk).info
        n = (info.get("shortName") or info.get("longName") or "").strip()
    except Exception:
        return tk
    n = re.sub(r"[,.]?\s+(Inc|Corp|Corporation|Co|Ltd|Limited|plc|PLC|N\.V|S\.A|Holdings?|Group|Class [A-C].*|Common Stock.*)\.?$", "", n).strip()
    n = re.sub(r"[,.]?\s+(Inc|Corp|Corporation|Ltd|Holdings?)\.?$", "", n).strip()   # 有时有两层，如 "XX Holdings, Inc."
    return n or tk

def read_tracked():
    """tracked.txt：持仓页需要跟踪的股票代码，一行一个（由网页"添加持仓"自动维护）"""
    try:
        with open("tracked.txt", encoding="utf-8") as f:
            return [l.strip().upper() for l in f if l.strip() and not l.startswith("#")]
    except FileNotFoundError:
        return []

def save_chart(key, obj):
    with open(f"charts/{key}.json", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)

DIX_URL = "https://squeezemetrics.com/monitor/static/DIX.csv"

def dix():
    """SqueezeMetrics 公开的 DIX（暗池指数）/ GEX（期权伽马敞口）日数据：每 3 小时最多下载一次，存 dix.json
       DIX = 标普 500 成分股场外成交里被标为卖空的比例（按成交额加权）；做市商常先卖空来接散户买单，所以 DIX 高 = 买盘多"""
    import io, requests
    now = pd.Timestamp.now(tz=TZ)
    old = {}
    try:
        with open("dix.json", encoding="utf-8") as f: old = json.load(f)
    except Exception: pass
    if old.get("fetched") and (now - pd.Timestamp(old["fetched"])).total_seconds() < 2.5 * 3600: return old
    r = requests.get(DIX_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = [str(c).strip().lower() for c in df.columns]
    if "dix" not in df.columns or "date" not in df.columns: raise ValueError("DIX 文件格式变了：" + ",".join(df.columns))
    df = df.dropna(subset=["dix"]).tail(260)
    x = df["dix"].astype(float); x = x * 100 if x.max() <= 1.5 else x      # 文件里是小数（0.47）就换成百分比
    g = df["gex"].astype(float) if "gex" in df.columns else None
    out = {"fetched": now.isoformat(), "date": str(df["date"].iloc[-1])[:10], "dix": round(float(x.iloc[-1]), 1),
           "avg20": round(float(x.tail(20).mean()), 1), "chg": round(float(x.iloc[-1] - x.iloc[-2]), 1),
           "gex": round(float(g.iloc[-1]) / 1e9, 2) if g is not None else None,
           # 过去一年（约 252 个交易日）：[日期, DIX %, GEX 十亿美元, 标普 500]，网页画图用
           "hist": [[str(d)[:10], round(float(v), 2), None if g is None or pd.isna(gv) else round(float(gv) / 1e9, 2),
                     None if "price" not in df.columns or pd.isna(p) else round(float(p), 2)]
                    for d, v, gv, p in zip(df["date"].tail(252), x.tail(252), (g if g is not None else x * 0).tail(252),
                                           (df["price"] if "price" in df.columns else x * 0).tail(252))]}
    with open("dix.json", "w", encoding="utf-8") as f: json.dump(out, f)
    return out

if __name__ == "__main__":
    os.makedirs("charts", exist_ok=True)
    now = pd.Timestamp.now(tz=TZ)
    out = {"updated": now.strftime("%Y-%m-%d %H:%M") + " 美东", "items": []}

    # ES / NQ：日线 + 4H
    for tk, key, name, anchor in SYMBOLS:
        try:
            d1 = ohlc(tk, "1y", "1d", key)
            h4 = to_4h(ohlc(tk, "60d", "1h"), anchor)
            out["items"].append({"name": name, "symbol": tk, "key": key,
                                 "d1": summarize(d1["Close"]), "h4": summarize(h4["Close"])})
            save_chart(key, {"t": key, "name": name, "frames": {"日线": pack(d1), "4H": pack(h4, intraday=True)}})
        except Exception as e:
            print("失败:", tk, e)

    # 晚上 20:30 到凌晨 3:30、周末：美股（含盘前盘后）不交易，价格不会变，沿用上次的数据
    #   （ES/NQ 期货有夜盘，照常更新；持仓/关注里新加的代码照常下载）
    try:
        with open("data.json", encoding="utf-8") as f: old = json.load(f)
    except Exception:
        old = {}
    hm = now.hour * 60 + now.minute
    quiet = bool(old.get("sectors")) and (now.weekday() >= 5 or hm < 3 * 60 + 30 or hm > 20 * 60 + 30)
    if quiet:
        print("美股休市时段：板块、持仓、VIX 沿用上次的数据")
        for k in ("sectors", "themes", "vix"):
            if k in old: out[k] = old[k]

    if not quiet:
        # 行业板块 + 热点赛道：日线 BBI + 52 周位置
        out["sectors"], out["themes"] = [], []
        aum = aum_map([t for t, _ in SECTORS + THEMES], now.strftime("%Y-%m-%d"))
        for group, lst, suffix in (("sectors", SECTORS, "板块 ETF"), ("themes", THEMES, " ETF")):
          for tk, name in lst:
            try:
                h = ohlc(tk, "1y", "1d", tk)
                if len(h) < 30:                                   # 数据太少（新上市或代码无效）就跳过
                    print("数据不足:", tk, len(h)); continue
                r = summarize(h["Close"])
                y = h.tail(252)                                   # 最近 52 周
                hi, lo, c = float(y["High"].max()), float(y["Low"].min()), float(y["Close"].iloc[-1])
                w52 = {"hi52": round(hi, 2), "lo52": round(lo, 2),
                       "pos": round((c - lo) / (hi - lo), 4) if hi > lo else 0.5,
                       "from_hi": round((c / hi - 1) * 100, 2), "from_lo": round((c / lo - 1) * 100, 2),
                       "nh": bool(y["High"].iloc[-1] >= y["High"].iloc[:-1].max()),   # 今天创 52 周新高
                       "nl": bool(y["Low"].iloc[-1] <= y["Low"].iloc[:-1].min())}     # 今天创 52 周新低
                w52["young"] = len(h) < 240                       # 上市不足一年：52 周位置按上市以来计算
                sig, age = ha_signal(h)
                # 4H：1 小时线（含早盘 4:00–9:30、盘后 16:00–20:00）从 4:00 起每 4 小时一根：4–8、8–12、12–16、16–20
                h4, r4 = h4_status(tk, now)
                out[group].append({"ticker": tk, "name": name, **r, **w52, "new": r["bull"] and r["bars"] == 1, "sig": sig, "sig_age": age,
                                   "aum": aum.get(tk), "h4": r4})
                save_chart(tk, {"t": tk, "name": name + suffix, "frames": {"日线": pack(h), "4H": pack(h4, intraday=True)}} if r4
                           else {"t": tk, "name": name + suffix, **pack(h)})
            except Exception as e:
                print("失败:", tk, e)

    # 持仓 / 关注：为 tracked.txt 里的代码保存日线 + 4H K 线（持仓页据此计算盈亏、BBI、MACD），
    # 并把日线和 4H 状态写进 data.json 的 tracked，给 Telegram 的 4H 提醒用
    covered = {t for t, _ in SECTORS + THEMES}
    out["tracked"] = {}
    for tk in read_tracked():
        if tk in covered: continue                    # 板块/赛道已经保存过
        if quiet and tk in old.get("tracked", {}):    # 休市时段：沿用上次的数据
            out["tracked"][tk] = old["tracked"][tk]; continue
        try:
            name = tk
            try:
                with open(f"charts/{tk}.json", encoding="utf-8") as f: name = json.load(f).get("name", tk)
            except Exception: pass
            name = company_name(tk, name)
            h = ohlc(tk, "1y", "1d", tk)
            if h.empty: continue
            if len(h) < 30:                           # 新上市不到 30 天（如 ANT）：先保存 K 线（网页能显示价格和图），BBI 等指标等数据够了再算
                save_chart(tk, {"t": tk, "name": name, **pack(h)}); continue
            h4, r4 = h4_status(tk, now)
            save_chart(tk, {"t": tk, "name": name, "frames": {"日线": pack(h), "4H": pack(h4, intraday=True)}} if r4
                       else {"t": tk, "name": name, **pack(h)})
            out["tracked"][tk] = {"name": name, "d1": summarize(h["Close"]), "h4": r4}
        except Exception as e:
            print("失败:", tk, e)

    if not quiet:
        # VIX：最新值和涨跌；图表只画 K 线 + MACD（不画 BBI）
        try:
            v = ohlc("^VIX", "1y", "1d", "VIX")
            c = v["Close"]
            out["vix"] = {"value": round(float(c.iloc[-1]), 2),
                          "chg": round(float(c.iloc[-1] - c.iloc[-2]), 2),
                          "pct": round(float(c.iloc[-1] / c.iloc[-2] - 1) * 100, 2)}
            save_chart("VIX", {"t": "VIX", "name": "VIX恐慌指数", "nobbi": True, **pack(v)})
        except Exception as e:
            print("失败: ^VIX", e)

    # DIX / GEX：休市时段也照常读（SqueezeMetrics 晚上才更新，dix() 自己每 3 小时最多下载一次）；读不到就沿用上次的
    try:
        dx = dix()
        if dx: out["dix"] = {k: v for k, v in dx.items() if k != "hist"}   # 历史只放 dix.json，data.json 保持小
    except Exception as e:
        print("失败: DIX", type(e).__name__, e)
        if "dix" in old: out["dix"] = old["dix"]

    # 清理过期的 K 线文件：从关注 / 选股里移除的股票，旧文件还留在 charts/，网页点代码会打开这份旧数据（如停在 12-08 的 TSLA）
    #   最后一根日线早于 10 天前的删掉；删掉后点代码会改为打开 TradingView 的实时图
    cut10 = (pd.Timestamp.now(tz=TZ) - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
    for fn in os.listdir("charts"):
        if not fn.endswith(".json"): continue                # charts/opt 是期权图的文件夹，不动
        try:
            with open(f"charts/{fn}", encoding="utf-8") as f: j = json.load(f)
            fr = j["frames"]["日线"] if "frames" in j else j
            if fr.get("d") and str(fr["d"][-1])[:10] < cut10:
                os.remove(f"charts/{fn}"); print("删除过期 K 线:", fn)
        except Exception as e:
            print("检查 K 线文件失败:", fn, type(e).__name__)
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)

    # 各模块的运行状态记在 status.json（连续失败会发 Telegram 提醒，网页顶部也会显示）
    import status
    status.mark("行情", bool(out["items"]), None if out["items"] else "没有拿到数据")
    def mod(name):
        return lambda: __import__(name).main()
    status.run("背离", mod("div"))               # MACD 背离扫描（读刚保存的 K 线，写入 div.json）
    status.run("期权", mod("options"))           # 指数期权仓位（SPX/SPY、NDX/QQQ），写入 options.json
    status.run("期权异动", mod("uoa"))           # 期权异动扫描，写入 uoa.json
    status.run("放量异动", mod("vol"))           # 成交量异常（每个工作日开盘后、收盘后各扫一次），写入 vol.json
    for f in ("ext.py", "ext.json", "ext_log.jsonl", "ext_diag.json"):   # 盘前盘后异动已停用（雅虎不给盘前盘后成交量）：清掉留下的文件
        if os.path.exists(f): os.remove(f)
    status.drop("盘前盘后")
    status.run("财经日历", mod("econ"))         # 美国重要经济数据（CPI、非农、美联储等），写入 econ.json
    status.run("财报", mod("earnings"))          # 财报日历（每天一次），写入 earnings.json
    status.run("内部交易", mod("insider"))       # 内部交易，写入 insider.json
    status.run("信号共振", mod("cross"))         # 把上面各页面的结果合起来（最后运行），写入 cross.json
    print(json.dumps({k: out[k] for k in ("updated", "items")}, ensure_ascii=False, indent=1))
