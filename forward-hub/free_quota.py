# -*- coding: utf-8 -*-
"""free_quota.py —— 各免费平台的「每日额度」领取 / 查询。

目前支持：
  ModelScope（魔搭）
    · 没有独立签到按钮：调用一次 GET /api/v1/users/login/info 就触发当日签到（幂等）。
    · 每日基础 200 魔粒 + 绑阿里云再 50，短期魔粒 24 小时有效 —— 所以「每天点一次」才有意义。
    · 到账核对：GET /openapi/v1/magicubes/transactions 里找当天 EARN 记录（daily_active 等）。

设计：纯标准库、不依赖 requests；token 直接复用网关 config.json 的 forward.ms.api_key
（同一个 ms- 令牌既是推理 Bearer，也是网页站 Cookie m_session_id），不额外存密钥。

失败语义要分清（都返回给前端展示，不静默）：
  401 = 令牌失效（去魔搭控制台重新建 ms- 令牌，填到「密钥」页）
  403 = 风控拦截（浏览器里手动打开一次魔搭页面即可）
"""
from __future__ import annotations
import datetime as _dt
import json
import os
import threading
import time
import urllib.error
import urllib.request

MS_BASE = "https://www.modelscope.cn"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"

# 每日自动签到线程状态（进程内）
_auto_lock = threading.Lock()
_auto_thread = None
_auto_state = {"last_run": "", "last_result": "", "last_day": ""}


def _now_cn():
    """北京时间（不依赖系统时区）。"""
    return _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=8)


def _http_json(url, token, timeout=20):
    req = urllib.request.Request(url)
    req.add_header("Cookie", "m_session_id=" + token)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        return e.code, {"_raw": body}
    except Exception as e:  # 网络错误/超时
        return 0, {"_raw": str(e)}


def _records(payload):
    """兼容大小写两套信封：{"success":true,"data":{"records":[...]}}。"""
    d = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(d, dict):
        recs = d.get("records") or d.get("Records") or []
        if isinstance(recs, list):
            return recs
    if isinstance(payload, dict):
        recs = payload.get("Data")
        if isinstance(recs, dict):
            recs = recs.get("records") or recs.get("Records") or []
        if isinstance(recs, list):
            return recs
    return []


def _field(rec, *names):
    for n in names:
        if n in rec and rec[n] not in (None, ""):
            return rec[n]
        low = n.lower()
        for k, v in rec.items():
            if k.lower() == low and v not in (None, ""):
                return v
    return None


def modelscope_status(token):
    """查魔粒：总额/可用/今日已领明细/今日 EARN 合计。不触发签到之外的动作。"""
    out = {"ok": False, "platform": "modelscope", "have_token": bool(token)}
    if not token:
        out["error"] = "没有 ms- 令牌：请到「密钥」页填 ModelScope 的 ms- 令牌"
        return out

    code, payload = _http_json(MS_BASE + "/api/v1/users/login/info", token)
    if code == 401:
        out["error"] = "令牌失效（401）：去 modelscope.cn 重新创建 ms- 访问令牌后填回「密钥」页"
        out["need_login"] = True
        return out
    if code == 403:
        out["error"] = "被风控拦截（403）：浏览器登录一次 modelscope.cn 再回来点领取"
        return out
    if code != 200:
        out["error"] = "登录接口异常：HTTP %s %s" % (code, str(payload)[:180])
        return out

    out["ok"] = True
    out["user"] = _field(((payload.get("Data") or {}) if isinstance(payload, dict) else {}), "Name") or ""

    # 账单（当天 EARN）
    today = _now_cn().strftime("%Y-%m-%d")
    code2, pay2 = _http_json(MS_BASE + "/openapi/v1/magicubes/transactions?PageNumber=1&PageSize=50", token)
    earned_today = 0
    spend_today = 0
    calls_today = 0
    items = []
    if code2 == 200:
        for rec in _records(pay2):
            day = str(_field(rec, "gmt_created") or "")[:10]
            if day != today:
                continue
            typ = str(_field(rec, "type") or "").upper()
            amt = _field(rec, "total_amount", "amount") or 0
            try:
                amt = int(float(amt))
            except (TypeError, ValueError):
                amt = 0
            if typ.startswith("EARN") and amt:
                earned_today += amt
                items.append({
                    "rule": _field(rec, "rule_key") or "",
                    "title": _field(rec, "title") or "",
                    "amount": amt,
                })
            elif typ.startswith("SPEND") and amt:
                spend_today += amt
                if str(_field(rec, "rule_key") or "") == "api_inference":
                    calls_today += 1
    out["today"] = today
    out["earned_today"] = earned_today
    out["spend_today"] = spend_today
    out["calls_today"] = calls_today
    out["today_items"] = items
    out["checked_in"] = any(i["rule"] in ("daily_active",) for i in items) or earned_today > 0

    # 余额
    code3, pay3 = _http_json(MS_BASE + "/openapi/v1/magicubes/balance", token)
    if code3 == 200 and isinstance(pay3, dict):
        d = pay3.get("data") or pay3.get("Data") or {}
        for k, key in (("total", "total_balance"), ("available", "available_balance"),
                       ("frozen", "frozen_amount")):
            try:
                out[k] = int(float(d.get(key) or 0))
            except (TypeError, ValueError):
                out[k] = 0
    return out


def modelscope_checkin(token):
    """触发签到 = 调一次 login/info（幂等），随后回读账单确认到账。"""
    if not token:
        return {"ok": False, "error": "没有 ms- 令牌"}
    code, payload = _http_json(MS_BASE + "/api/v1/users/login/info", token)
    if code == 401:
        return {"ok": False, "error": "令牌失效（401）：请重新创建 ms- 令牌"}
    if code == 403:
        return {"ok": False, "error": "被风控拦截（403）：浏览器登录一次 modelscope.cn 再回来"}
    if code != 200:
        return {"ok": False, "error": "HTTP %s %s" % (code, str(payload)[:180])}
    st = modelscope_status(token)
    st["triggered"] = True
    return st


# ---------- 每日自动签到 ----------

def start_daily(token_provider, at="00:05", log=None):
    """每天 00:05（北京时间）自动领一次魔粒；幂等，重复调用不会多领。

    token_provider: 无参可调用对象，返回当前 ms- 令牌（每次现读 config，换 key 免重启）。
    """
    global _auto_thread
    with _auto_lock:
        if _auto_thread and _auto_thread.is_alive():
            return False

        def loop():
            while True:
                now = _now_cn()
                hh, mm = (at.split(":") + ["0"])[:2]
                target = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
                if target <= now:
                    target += _dt.timedelta(days=1)
                wait = (target - now).total_seconds()
                time.sleep(max(30, wait))
                day = _now_cn().strftime("%Y-%m-%d")
                if _auto_state.get("last_day") == day:
                    continue
                try:
                    tok = token_provider()
                    r = modelscope_checkin(tok)
                    _auto_state["last_run"] = _now_cn().strftime("%Y-%m-%d %H:%M:%S")
                    _auto_state["last_day"] = day
                    _auto_state["last_result"] = (
                        "已到账 +%d 魔粒" % r.get("earned_today", 0) if r.get("ok")
                        else ("失败：" + str(r.get("error"))))
                    if log:
                        log("[ms] 每日签到：%s" % _auto_state["last_result"])
                except Exception as e:  # 不让线程死掉
                    _auto_state["last_result"] = "异常：" + str(e)
                    if log:
                        log("[ms] 每日签到异常：%s" % e)
                time.sleep(60)

        _auto_thread = threading.Thread(target=loop, daemon=True, name="ms-daily")
        _auto_thread.start()
        return True


def auto_state():
    return dict(_auto_state)
