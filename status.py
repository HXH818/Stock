# 后台各模块的运行状态，写入 status.json（网页顶部的提醒、Telegram 出错提醒都读它）
#   每个模块：ok = 最近一次成功的时间；fails = 连续失败次数；err = 出错类型（只记类型名，不记内容，仓库是公开的）
#   alerted = 已经发过 Telegram 提醒（notify.py 设置；恢复正常后再发一条"已恢复"）
import json
import pandas as pd

TZ = "America/New_York"
FILE = "status.json"

def _load():
    try:
        with open(FILE, encoding="utf-8") as f: return json.load(f)
    except Exception: return {}

def mark(name, ok, err=None):
    s = _load()
    now = pd.Timestamp.now(tz=TZ).strftime("%Y-%m-%d %H:%M")
    m = s.setdefault("mods", {}).setdefault(name, {})
    if ok:
        m.update(ok=now, fails=0, err="")
    else:
        m["fails"] = m.get("fails", 0) + 1
        m["err"] = type(err).__name__ if isinstance(err, BaseException) else str(err or "")[:60]
        m["fail_at"] = now
    s["run"] = now
    with open(FILE, "w", encoding="utf-8") as f: json.dump(s, f, ensure_ascii=False, indent=1)

def drop(name):
    """删掉已经停用的模块的状态"""
    s = _load()
    if name in s.get("mods", {}):
        del s["mods"][name]
        with open(FILE, "w", encoding="utf-8") as f: json.dump(s, f, ensure_ascii=False, indent=1)

def run(name, fn):
    """运行一个模块：成功记 ok，出错记失败（不影响后面的模块）"""
    try:
        fn()
        mark(name, True)
    except Exception as e:
        print(f"失败: {name}", type(e).__name__, e)
        mark(name, False, e)
