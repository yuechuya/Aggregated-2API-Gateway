# -*- coding: utf-8 -*-
"""forward-hub 汇总服务：把网关 + 旁路反代服务（trae/loomy）+ 云端免费通道
（国内 sili/ali/ms/scnet/zhipu/qianfan/volc/hunyuan/xh/moonshot/minimax/deepseek，
海外 cf/github/nvidia/or，key 读自网关 config.json forward 段）
的状态、面板、模型列表汇总到一个页面。怎么简单怎么来：FastAPI + httpx，无数据库。

端点：
  GET  /                    汇总页（index.html）
  GET  /api/status          各服务探活 + 模型列表（聚合自网关 /v1/models，单一事实来源）
  GET  /api/models          已验证模型清单（只含真能调通的）+ 验证进度
  POST /api/models/verify   触发全量/单通道重新验证
  GET  /hub.json            服务表（前端用）
  *    /panel/*             网关控制台同源代理（剥掉 X-Frame-Options 等禁止内嵌的头）
  GET  /api/keys            云端通道 key 配置列表（读网关 config.json forward 段，key 脱敏）
  POST /api/keys            保存某前缀的 key：原子写 config.json（留 .bak 备份）
  POST /api/keys/restart    重启网关进程使新 key 生效（看门狗自愈；无看门狗则自拉起）
"""
from __future__ import annotations
import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "hub.json"), encoding="utf-8"))

# 网关 config.json 的 forward 段是云端通道 key/proxy 的单一事实来源：
# 用户在网关配置里填好 key，汇总页无需任何改动即可探测/展示。
GW_CONFIG = os.path.join(os.path.dirname(HERE), "wb2api-gateway", "config.json")
_fw_cache = {"until": 0.0, "data": {}}


def _forward_cfg() -> dict:
    now = time.time()
    if now < _fw_cache["until"]:
        return _fw_cache["data"]
    try:
        c = json.load(open(GW_CONFIG, encoding="utf-8"))
        data = c.get("forward", {}) or {}
    except Exception:
        data = {}
    _fw_cache["until"] = now + 30.0
    _fw_cache["data"] = data
    return data


def _gw_api_key() -> str:
    """网关统一入口的 api_key（config.json 顶层）。用于给内嵌面板的请求补鉴权。"""
    now = time.time()
    if now < _gwkey_cache["until"]:
        return _gwkey_cache["key"]
    key = ""
    try:
        key = (json.load(open(GW_CONFIG, encoding="utf-8")).get("api_key") or "").strip()
    except Exception:
        key = ""
    _gwkey_cache["until"] = now + 30.0
    _gwkey_cache["key"] = key
    return key


_gwkey_cache = {"until": 0.0, "key": ""}


app = FastAPI(docs_url=None, redoc_url=None)

# 探活结果短缓存（面板轮询别把一堆服务打爆）
_cache = {"until": 0.0, "data": None}


PROXY_PORTS = (7897, 7890, 7891, 10808, 1080, 20171)


def _fw_proxy(fw: dict) -> str:
    """forward.proxy 解析：auto = 探测本机可用代理端口；其它原样；空 = 直连。"""
    p = (fw.get("proxy") or "").strip()
    if not p:
        return ""
    if p.lower() != "auto":
        return p
    for port in PROXY_PORTS:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.25)
        try:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return "http://127.0.0.1:%d" % port
        finally:
            s.close()
    return ""


def _fw_key(fw: dict, svc: dict = None) -> str:
    """取某前缀的 key：api_key 优先，其次 api_key_file（如 opencode 的 auth.json）。"""
    key = (fw.get("api_key") or "").strip()
    if key:
        return key
    path = (fw.get("api_key_file") or "").strip()
    if path:
        path = os.path.expandvars(os.path.expanduser(path))
        try:
            raw = open(path, encoding="utf-8").read()
        except OSError:
            raw = ""
        jpath = (fw.get("api_key_json_path") or "").strip()
        if raw and jpath:
            try:
                cur = json.loads(raw)
                for seg in jpath.split("."):
                    cur = (cur or {}).get(seg)
                key = (cur or "").strip() if isinstance(cur, str) else ""
            except Exception:
                key = ""
        elif raw:
            key = raw.strip()
        if key:
            return key
    return ((svc or {}).get("api_key") or "").strip()


_chat_probe_cache = {}


def _chat_probe(prefix: str, model: str) -> dict:
    """真发一条最小对话请求，判断「今天到底能不能用」。
    只走网关统一入口，因此鉴权、路径、代理全都按用户真实调用链路走。
    结果缓存 5 分钟：页面刷新不会反复打上游。"""
    now = time.time()
    hit = _chat_probe_cache.get(prefix)
    if hit and now < hit[0]:
        return hit[1]
    gw = CFG["gateway"]
    headers = {"Authorization": "Bearer " + gw["api_key"], "Content-Type": "application/json"}
    res = {"ok": False, "error": ""}
    try:
        r = httpx.post(gw["base"] + "/v1/chat/completions", headers=headers,
                       json={"model": model, "messages": [{"role": "user", "content": "hi"}],
                             "max_tokens": 8, "stream": False}, timeout=15)
        if r.status_code == 200:
            try:
                r.json()
                res = {"ok": True, "error": ""}
            except Exception:
                res = {"ok": False, "error": "上游返回非 JSON（疑似 DNS 劫持/网关拦截）：" + r.text[:40]}
        else:
            msg = ""
            try:
                d = r.json()
                e = d.get("error")
                msg = (e.get("message") if isinstance(e, dict) else str(e)) or ""
            except Exception:
                msg = r.text[:80]
            msg = re.sub(r"(sk-|nvapi-|cfat_|ms-|ghp_|bce-v3/)[A-Za-z0-9_\-*/.]{4,}", r"\1***", msg)
            low = msg.lower()
            if any(k in low for k in ("balance", "quota", "余额", "积分不足", "欠费")):
                res = {"ok": False, "error": "额度/余额不足：" + msg[:50]}
            elif "not activated" in low or "not open" in low:
                res = {"ok": False, "error": "模型未开通：" + msg[:50]}
            else:
                res = {"ok": False, "error": "HTTP %d %s" % (r.status_code, msg[:60])}
    except Exception as e:
        res = {"ok": False, "error": type(e).__name__}
    _chat_probe_cache[prefix] = (now + 300.0, res)
    return res


def _probe_external(client: httpx.Client, svc: dict) -> dict:
    """云端通道：key 读网关 config.json；有 key 就真发一条对话，直接看今天能不能用。"""
    out = {"id": svc["id"], "title": svc["title"], "external": True,
           "prefix": svc.get("prefix", ""), "console": svc.get("console", ""),
           "ok": False, "models_n": 0, "no_key": False, "error": ""}
    fw = _forward_cfg().get(svc.get("prefix", ""), {})
    key = _fw_key(fw, svc)
    if not key:
        out["no_key"] = True
        return out
    if "ACCOUNT_ID" in (svc.get("base") or ""):
        out["error"] = "base_url 里的 ACCOUNT_ID 尚未替换"
        return out
    model = PROBE_MODEL.get(svc.get("id")) or svc.get("probe_model") or ""
    if not model:
        out["error"] = "没有可用的探活模型"
        return out
    res = _chat_probe(svc["id"], model)
    out["ok"], out["error"] = res["ok"], res["error"]
    return out


def _probe_service(client: httpx.Client, svc: dict) -> dict:
    if svc.get("external"):
        return _probe_external(client, svc)
    out = {"id": svc["id"], "title": svc["title"], "base": svc["base"],
           "panel": svc["panel"], "ok": False, "models": [], "error": ""}
    headers = {}
    if svc.get("api_key"):
        headers["Authorization"] = "Bearer " + svc["api_key"]
    try:
        r = client.get(svc["base"] + svc["probe"], headers=headers, timeout=6)
        if r.status_code == 200:
            out["ok"] = True
            try:
                data = r.json().get("data", [])
                out["models"] = [m.get("id", "") for m in data if isinstance(m, dict)]
            except Exception:
                pass  # 探针不是 JSON（如 /health）也能算存活
        else:
            out["error"] = f"HTTP {r.status_code}"
    except Exception as e:
        out["error"] = type(e).__name__
    # 登录态：旁路服务要各自的账号才能真正出模型，这里探明后由前端直接标出来，
    # 免得用户以为"服务坏了"——实际只是池里还没登录账号。
    try:
        sid = svc.get("id")
        if sid == "trae" and out["ok"]:
            ra = client.get(svc["base"] + "/admin/api/accounts", timeout=8)
            if ra.status_code == 200:
                accts = [a for a in (ra.json().get("accounts") or [])
                         if a.get("enabled", True)]
                out["login"] = ({"state": "ready", "detail": "%d 个账号可用" % len(accts)}
                                if accts else
                                {"state": "need_login", "detail": "待添加 TRAE 账号"})
        elif out["ok"] and sid != "gateway":
            out["login"] = {"state": "ready", "detail": "就绪"}
    except Exception:
        pass
    return out


_gw_models_cache = {"until": 0.0, "models": [], "busy": False}


def _gw_models_bg():
    """后台拉网关模型目录（20 个前缀可能要十几秒），不阻塞 /api/status。"""
    if _gw_models_cache["busy"]:
        return
    _gw_models_cache["busy"] = True
    try:
        gw = CFG["gateway"]
        headers = {}
        if gw.get("api_key"):
            headers["Authorization"] = "Bearer " + gw["api_key"]
        with httpx.Client() as c:
            r = c.get(gw["base"] + "/v1/models", headers=headers, timeout=60)
            if r.status_code == 200:
                _gw_models_cache["models"] = [m.get("id", "") for m in r.json().get("data", [])]
                _gw_models_cache["until"] = time.time() + 300
    except Exception:
        pass
    finally:
        _gw_models_cache["busy"] = False


def _gateway_models(client: httpx.Client) -> dict:
    gw = CFG["gateway"]
    # 在线判定只看 /healthz（毫秒级）：模型目录由后台线程补，不拖首屏。
    try:
        h = client.get(gw["base"] + "/healthz", timeout=5)
        if h.status_code != 200:
            return {"ok": False, "error": f"HTTP {h.status_code}", "models": []}
    except Exception as e:
        # healthz 不通时退回旧缓存，避免一次抖动就报离线
        if _gw_models_cache["models"]:
            return {"ok": True, "models": _gw_models_cache["models"]}
        return {"ok": False, "error": type(e).__name__, "models": []}
    if time.time() >= _gw_models_cache["until"]:
        threading.Thread(target=_gw_models_bg, daemon=True).start()
    return {"ok": True, "models": _gw_models_cache["models"]}


@app.get("/api/status")
def status():
    now = time.time()
    if _cache["data"] is not None and now < _cache["until"]:
        return JSONResponse(_cache["data"])
    out = {"ts": int(now), "services": [], "gateway": None}
    with httpx.Client() as client:
        # 并发探活：串行时任一海外通道超时都会把首屏拖到 10 秒以上（页面一片空白）
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(_probe_service, client, svc) for svc in CFG["services"]]
            gwh = ex.submit(_gateway_models, client)
            for svc, f in zip(CFG["services"], futs):
                try:
                    out["services"].append(f.result(timeout=20))
                except Exception as e:
                    out["services"].append({"id": svc["id"], "title": svc["title"],
                                            "ok": False, "models": [], "error": "探活超时"})
            try:
                out["gateway"] = gwh.result(timeout=60)
            except Exception:
                out["gateway"] = None
    _cache["until"] = now + 15.0
    _cache["data"] = out
    return JSONResponse(out)


# ---------- 通道实测：每个前缀真发一次极小请求（prompt 'ok' + max_tokens 8），确认到底能不能出字 ----------
# 为什么不能只看 /v1/models：模型列表由上游决定，key 无效、无订阅、免费额度耗尽、
# 账号等级不达标时列表照样有，只有真发一次才知道。每次只花 8 token，十几家一起测也就几十 token。
_verify_cache = {"until": 0.0, "data": None}
VERIFY_TTL = 600.0     # 10 分钟内复用结果；进程重启后缓存为空 → 首次打开模型页自动实测

# 每个通道挑一个「最便宜/免费」的代表模型：能过就说明这条通道通了
PROBE_MODEL = {
    "cn": "cn:deepseek-v4.1-flash",
    "global": "global:glm-5.3-flash",
    "trae": "trae:Doubao-Seed-2.1-Turbo",
    "loomy": "loomy:imodel/spark-x2.6",
    "sili": "sili:deepseek-ai/DeepSeek-V4.1-Flash",
    "ali": "ali:qwen-flash-2025-07-28",
    "ms": "ms:deepseek-ai/DeepSeek-V4.1-Flash-1017",
    "ncc": "ncc:cyber-model-1",
    "or": "or:nvidia/nemotron-3.5-lightning:free",
    "nvidia": "nvidia:nvidia/nemotron-3.5-bolt-e4b",
    "cf": "cf:@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "scnet": "scnet:SCNet-Max",
    "zhipu": "zhipu:glm-5.3-flash",
    "qianfan": "qianfan:qwen3.5-35b-a3b",
    "volc": "volc:deepseek-v4-1-flash-261017",
    "hunyuan": "hunyuan:hunyuan-lite",
    "xh": "xh:x1",
    "moonshot": "moonshot:kimi-k3",
    "minimax": "minimax:MiniMax-M3.1-Flash",
    "deepseek": "deepseek:deepseek-flash",
    "github": "github:openai/gpt-4.1-mini",
}

# 上游报错 → 一句人话 + 该怎么办（前端直接展示，省得用户对着英文乱猜）
_HINTS = [
    ("not allowed for user type", "免费账号无此模型权限：换 global:glm-5.3-flash / global:auto / global:deepseek-v4.1-flash"),
    ("bind your alibaba cloud", "魔搭要在 modelscope.cn 先绑定阿里云账号并实名，才允许调 API-Inference"),
    ("no provider supported", "魔搭没有该模型的推理提供方（模型已下线或未开通），换同通道别的模型"),
    ("subscription", "该 key 没有可用订阅/额度，需充值或换 key"),
    ("invalid jwt", "key 格式不对（不是这个平台的 key），去控制台重新拿"),
    ("invalid api key", "key 无效或已吊销"),
    ("unauthorized", "key 无效（401），去控制台重新拿"),
    ("insufficient", "余额/额度不足"),
    ("quota", "额度用尽"),
    ("rate limit", "被限流，稍后再试"),
]


def _hint(err: str) -> str:
    e = (err or "").lower()
    for k, v in _HINTS:
        if k in e:
            return v
    return ""


def _verify_targets() -> list[tuple[str, str]]:
    """返回 [(prefix, 代表模型)]：本地四家 + 云端通道 + 网关自带的 cn/global 两个域。"""
    out: list[tuple[str, str]] = []
    fw = _forward_cfg()
    for svc in CFG["services"]:
        p = (svc.get("prefix") or "").strip()
        if not p:
            continue
        m = svc.get("probe_model") or PROBE_MODEL.get(p)
        if not m:
            continue
        # 云端通道：网关 config.json 里没 key 就不用发了，直接判「未配置」
        if svc.get("external") and not (fw.get(p) or {}).get("api_key"):
            continue
        out.append((p, m))
    for p in ("cn", "global"):
        if p not in [x[0] for x in out]:
            out.append((p, PROBE_MODEL[p]))
    return out


async def _verify_one(client: httpx.AsyncClient, bucket: dict, prefix: str, model: str, need_key: bool):
    t0 = time.time()
    if need_key:
        bucket[prefix] = {"ok": False, "model": model, "code": 0, "ms": 0,
                          "err": "网关 config.json 里没有这个通道的 api_key", "hint": "去「Key 配置」页填上"}
        return
    try:
        r = await client.post(
            CFG["gateway"]["base"] + "/v1/chat/completions",
            headers={"Authorization": "Bearer " + (CFG["gateway"].get("api_key") or "")},
            json={"model": model, "messages": [{"role": "user", "content": "ok"}],
                  "max_tokens": 8, "stream": False},
            timeout=70.0,
        )
        code, err, text = r.status_code, "", ""
        try:
            d = r.json()
        except Exception:
            d = {}
        if code == 200 and d.get("choices"):
            text = ((d["choices"][0].get("message") or {}).get("content") or "")[:40]
            bucket[prefix] = {"ok": True, "model": model, "code": code, "ms": int((time.time() - t0) * 1000),
                              "reply": text.replace("\n", " "), "err": "", "hint": ""}
            return
        e = d.get("error") or {}
        err = (e.get("message") if isinstance(e, dict) else str(e)) or (r.text or "")[:200]
        bucket[prefix] = {"ok": False, "model": model, "code": code, "ms": int((time.time() - t0) * 1000),
                          "err": str(err).replace("\n", " ")[:200], "hint": _hint(str(err))}
    except Exception as e:
        bucket[prefix] = {"ok": False, "model": model, "code": 0, "ms": int((time.time() - t0) * 1000),
                          "err": type(e).__name__ + ": " + str(e)[:120],
                          "hint": "网关没响应或上游超时，稍后重试"}


@app.get("/api/verify")
async def verify(force: int = 0):
    import asyncio

    now = time.time()
    if not force and _verify_cache["data"] is not None and now < _verify_cache["until"]:
        return JSONResponse(_verify_cache["data"])
    fw = _forward_cfg()
    targets = _verify_targets()
    bucket: dict = {}
    sem = asyncio.Semaphore(4)   # 别把网关打满

    async def run(prefix: str, model: str):
        need_key = bool(fw.get(prefix)) and not (fw.get(prefix) or {}).get("api_key")
        async with sem:
            await _verify_one(client, bucket, prefix, model, need_key)

    async with httpx.AsyncClient(trust_env=False) as client:
        await asyncio.gather(*[run(p, m) for p, m in targets])

    # 未出现在 targets 里的通道（没配 key 的 external）补一条「未配置」
    for svc in CFG["services"]:
        p = (svc.get("prefix") or "").strip()
        if p and svc.get("external") and p not in bucket:
            bucket[p] = {"ok": False, "model": PROBE_MODEL.get(p, ""), "code": 0, "ms": 0,
                         "err": "未配置 api_key", "hint": "点这个卡片去控制台拿 key，回来在「Key 配置」页粘贴保存"}

    out = {"ts": int(time.time()), "ttl": int(VERIFY_TTL), "channels": bucket}
    _verify_cache["data"] = out
    _verify_cache["until"] = time.time() + VERIFY_TTL
    return JSONResponse(out)


# 单通道「逐个模型筛一遍」：想知道这条通道到底哪些模型能用时点一下。
# 每个模型发一句 ok（8 token），并发 4，结果缓存 10 分钟。
_model_probe_cache: dict[str, dict] = {}


@app.get("/api/verify/models")
async def verify_models(prefix: str, force: int = 0):
    import asyncio

    key = prefix.strip()
    if not key:
        return JSONResponse({"ok": False, "error": "缺少 prefix"}, status_code=400)
    cached = _model_probe_cache.get(key)
    if cached and not force and time.time() - cached["ts"] < 600:
        return JSONResponse(cached)

    gw = CFG["gateway"]
    headers = {"Authorization": "Bearer " + (gw.get("api_key") or "")}
    client = httpx.AsyncClient(trust_env=False, timeout=25.0)
    try:
        try:
            r = await client.get(gw["base"] + "/v1/models", headers=headers)
            ids = [m.get("id", "") for m in (r.json().get("data") or [])]
        except Exception as e:
            return JSONResponse({"ok": False, "error": "拉模型列表失败：" + str(e)[:80]}, status_code=502)

        todo = [m for m in ids if m.startswith(key + ":")]
        if not todo:
            return JSONResponse({"ok": False, "error": "该前缀没有模型"}, status_code=404)
        todo = todo[:160]      # 再多的通道（or 433 个）不整条跑，避免烧 token 和等太久
        good: list[str] = []
        bad: list[dict] = []
        sem = asyncio.Semaphore(4)

        async def one(m: str):
            async with sem:
                try:
                    rr = await client.post(
                        gw["base"] + "/v1/chat/completions", headers=headers,
                        json={"model": m, "messages": [{"role": "user", "content": "ok"}],
                              "max_tokens": 8, "stream": False}, timeout=45.0)
                    if rr.status_code == 200:
                        d = rr.json()
                        if d.get("choices"):
                            good.append(m)
                            return
                        bad.append({"model": m, "err": "空响应"})
                        return
                    try:
                        e = rr.json().get("error") or {}
                        msg = e.get("message") if isinstance(e, dict) else str(e)
                    except Exception:
                        msg = (rr.text or "")[:100]
                    bad.append({"model": m, "code": rr.status_code, "err": str(msg or "")[:120]})
                except Exception as e:
                    bad.append({"model": m, "err": type(e).__name__ + ": " + str(e)[:60]})

        await asyncio.gather(*[one(m) for m in todo])
        out = {"ok": True, "prefix": key, "ts": int(time.time()), "total": len(todo),
               "good": sorted(good), "bad": bad}
        _model_probe_cache[key] = out
        return JSONResponse(out)
    finally:
        await client.aclose()


# ---------- 全量模型验证：只有「真能调通」的模型才会出现在汇总页 ----------
# 为什么要逐模型验证：/v1/models 是上游自报的目录，key 无效、无订阅、免费额度耗尽、
# 模型已下线、账号等级不够时列表里照样有；只有真发一次才知道能不能用。
# 规则：不自动验证——只有点击页面上的「验证全部模型」按钮（POST /api/models/verify）
# 才发请求。每个模型只发 1 个 token 的 "1"，单通道并发 6，结果落盘 verified.json；
# 页面只渲染通过项，未通过/未验证一律不列出。启动时仅读上次结果兜底首屏，不发任何请求。
VERIFY_FILE = os.path.join(HERE, "verified.json")
VERIFY_CONCURRENCY = 6
VERIFY_TIMEOUT = 40.0
VERIFY_PROMPT = "1"
ADAPT_ABORT = 6      # 同一通道连续 N 次「额度/限流」类失败就停掉剩余模型，避免继续烧额度
QUOTA_MARKS = ("http 429", "rate limit exceeded", "too many requests",
               "insufficient_quota", "free usage limit reached", "余额不足", "额度已用", "额度用尽")
# 池级故障：账号池整体冷却/限流，不是「这个模型不能用」，不能记成模型失败，要等池子恢复再试
POOL_MARKS = ("all accounts unavailable", "no healthy account", "no_healthy_account",
              "all accounts are temporarily", "cooling", "temporarily unavailable",
              "账号冷却", "服务暂时不可用")
# 每个通道的验证强度：本地反代账号池小、冷却阈值低（trae 3 个错就锁 10 分钟），
# 只能一次一个 + 留间隔；云端通道可以并发高一点。
CHANNEL_PROFILE = {"trae": (1, 0.8), "loomy": (1, 0.4), "cn": (1, 0.4), "global": (1, 2.5)}
DEFAULT_PROFILE = (VERIFY_CONCURRENCY, 0.0)
# 确定性失败（没权限/模型下线/不存在）：短期内不会变，缓存 6 小时内不再重复试探，
# 免得反复验证时把上游账号池打到断路器（一烧额度、二把自己锁 30 分钟）
PERMANENT_MARKS = ("not allowed for user type", "does not exist", "no provider supported",
                   "unsupported model", "invalid model", "model_not_found", "unknown model",
                   "no such model", "model not found", "无此模型", "模型不存在",
                   "insufficient credit", "http 402")
PERMANENT_TTL = 6 * 3600
POOL_RETRY_WAITS = (10, 20, 30)   # 池子不可用时的等待序列（秒），全部试完还不行就记「未验证」

V = {
    "running": False, "phase": "", "started": 0, "finished": 0,
    "total": 0, "done": 0,
    "live": {},      # prefix -> {ok, models, failed, skipped, total} 本次进度
    "result": {},    # {"ts", "total", "ok", "channels": {...}} 上一次完整结果
}
_V_LOCK = threading.Lock()


def _verify_path() -> dict:
    """验证顺序：网关两个域 → 本地反代 → 云端通道（同顺序展示，避免页面跳来跳去）。"""
    order = ["cn", "global", "trae", "loomy", "sili", "ali", "ms", "nvidia", "or"]
    rank = {p: i for i, p in enumerate(order)}
    return rank


def _save_verified():
    with _V_LOCK:
        snap = V["result"]
    if not snap:
        return
    try:
        tmp = VERIFY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False)
        os.replace(tmp, VERIFY_FILE)
    except Exception:
        pass


def _load_verified() -> bool:
    try:
        with open(VERIFY_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d.get("channels"), dict):
            V["result"] = d
            V["finished"] = int(d.get("ts") or 0)
            return True
    except Exception:
        pass
    return False


async def _probe_model(client: httpx.AsyncClient, base: str, headers: dict, model: str):
    """真发一条 1 token 的请求，返回 (ok, err, ms)。"""
    t0 = time.time()
    try:
        r = await client.post(
            base + "/v1/chat/completions", headers=headers,
            json={"model": model, "messages": [{"role": "user", "content": VERIFY_PROMPT}],
                  "max_tokens": 1, "stream": False},
            timeout=VERIFY_TIMEOUT)
        ms = int((time.time() - t0) * 1000)
        if r.status_code == 200:
            try:
                d = r.json()
            except Exception:
                return False, "响应不是 JSON", ms
            if d.get("choices"):
                return True, "", ms
            return False, "空响应（没有 choices）", ms
        try:
            e = r.json().get("error") or {}
            msg = e.get("message") if isinstance(e, dict) else str(e)
        except Exception:
            msg = (r.text or "")[:120]
        return False, ("HTTP %d %s" % (r.status_code, str(msg or ""))).strip()[:200], ms
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, str(e)[:80]), int((time.time() - t0) * 1000)


async def _verify_prefix(client, base: str, headers: dict, prefix: str, models: list[str],
                         cached_bad: dict | None = None) -> dict:
    conc, gap = CHANNEL_PROFILE.get(prefix, DEFAULT_PROFILE)
    ch = {"ok": False, "models": [], "failed": [], "skipped": 0, "total": len(models),
          "hint": "", "ms": 0}
    V["live"][prefix] = ch
    cached_bad = cached_bad or {}
    sem = asyncio.Semaphore(conc)
    lock = asyncio.Lock()
    st = {"quota": 0, "abort": False}
    t0 = time.time()
    todo = []
    for m in models:
        if m in cached_bad:      # 上次已确认「确定性不可用」，这次不再发请求
            ch["failed"].append({"model": m, "err": cached_bad[m]})
            V["done"] += 1
        else:
            todo.append(m)

    async def one(m: str):
        async with sem:
            for wait in (0,) + POOL_RETRY_WAITS:
                if wait:
                    await asyncio.sleep(wait)
                async with lock:
                    if st["abort"]:
                        ch["skipped"] += 1
                        V["done"] += 1
                        return
                if gap:
                    await asyncio.sleep(gap)
                ok, err, ms = await _probe_model(client, base, headers, m)
                low = err.lower()
                pool = any(k in low for k in POOL_MARKS)
                async with lock:
                    if ok:
                        ch["models"].append(m)
                        ch["ok"] = True
                        st["quota"] = 0
                        V["done"] += 1
                        return
                    if not pool:
                        ch["failed"].append({"model": m, "err": err})
                        V["done"] += 1
                        if any(k in low for k in QUOTA_MARKS):
                            st["quota"] += 1
                            if st["quota"] >= ADAPT_ABORT and not st["abort"]:
                                st["abort"] = True
                                ch["hint"] = ("连续 %d 个模型都是额度/限流错误，已停止本通道剩余模型"
                                              "（避免继续烧额度）；额度恢复后点「重测这条通道」" % ADAPT_ABORT)
                        return
                # 池级故障：不记成模型失败，等池子恢复后重试同一个模型
            async with lock:
                ch["skipped"] += 1
                V["done"] += 1
                st["abort"] = True          # 池子确实起不来：剩余模型直接跳过，不再逐个等
                ch["hint"] = ("账号池冷却/限流中（%s），剩余模型这次未验证；"
                              "恢复后点「重测这条通道」" % (err[:70] or "池不可用"))

    await asyncio.gather(*[one(m) for m in todo])
    ch["ms"] = int(time.time() - t0)
    if not ch["models"] and not ch["hint"] and ch["failed"]:
        ch["hint"] = _hint(ch["failed"][0]["err"])
    return ch


async def _verify_all():
    gw = CFG["gateway"]
    base = gw["base"].rstrip("/")
    headers = {"Authorization": "Bearer " + (gw.get("api_key") or ""),
               "Content-Type": "application/json"}
    V.update({"phase": "等待网关就绪", "total": 0, "done": 0, "live": {}})
    ids: list[str] = []
    async with httpx.AsyncClient(trust_env=False, timeout=VERIFY_TIMEOUT) as client:
        for _ in range(45):                       # 网关刚重启时等一下，别一上来就判死
            try:
                r = await client.get(base + "/v1/models", headers=headers, timeout=8)
                if r.status_code == 200:
                    ids = [m.get("id", "") for m in (r.json().get("data") or [])]
                    break
            except Exception:
                pass
            await asyncio.sleep(2)
        if not ids:
            V["phase"] = "网关不可达，本次未验证（保留上次结果）"
            return

        groups: dict[str, list[str]] = {}
        for mid in ids:
            if not mid:
                continue
            p = mid.split(":", 1)[0] if ":" in mid else ""
            groups.setdefault(p, []).append(mid)
        rank = _verify_path()
        order = sorted(groups, key=lambda p: (rank.get(p, 99), p))
        V["total"] = sum(len(groups[p]) for p in order)

        # 上一轮结果里「确定性失败」的模型：6 小时内直接复用结论，不再发请求
        prev = (V["result"] or {}).get("channels") or {}
        prev_ts = int((V["result"] or {}).get("ts") or 0)
        bad_cache: dict[str, dict] = {}
        if prev_ts and time.time() - prev_ts < PERMANENT_TTL:
            for _p, _c in prev.items():
                for f in (_c.get("failed") or []):
                    if any(k in (f.get("err") or "").lower() for k in PERMANENT_MARKS):
                        bad_cache.setdefault(_p, {})[f["model"]] = f["err"] + "（6 小时内不重复试）"

        channels = {}
        for p in order:
            V["phase"] = "验证 %s（%d 个模型）" % (p or "默认", len(groups[p]))
            # 先发一条代表模型探池子：池子整体不可用（冷却/无账号）就不逐个试了
            probe = PROBE_MODEL.get(p)
            if probe in groups[p] and probe not in (bad_cache.get(p) or {}):
                ok0, err0, _ms0 = await _probe_model(client, base, headers, probe)
                if not ok0 and any(k in err0.lower() for k in POOL_MARKS):
                    ch = {"ok": False, "models": [], "failed": [], "skipped": len(groups[p]),
                          "total": len(groups[p]), "hint": "账号池不可用：%s（恢复后点「重测这条通道」）"
                          % err0[:90], "ms": 0}
                    V["live"][p] = ch
                    V["done"] += len(groups[p])
                    channels[p] = ch
                    continue
            channels[p] = await _verify_prefix(client, base, headers, p, groups[p],
                                               bad_cache.get(p))

    V["result"] = {
        "ts": int(time.time()),
        "total": V["total"],
        "ok": sum(len(c["models"]) for c in channels.values()),
        "channels": channels,
        "elapsed": int(time.time() - V["started"]),
    }
    V["phase"] = "验证完成"
    return channels


async def _retry_prefixes(prefixes: list[str]):
    """池子冷却导致没验到的通道：等恢复后再补一轮，只重验这些通道。"""
    gw = CFG["gateway"]
    base = gw["base"].rstrip("/")
    headers = {"Authorization": "Bearer " + (gw.get("api_key") or ""),
               "Content-Type": "application/json"}
    async with httpx.AsyncClient(trust_env=False, timeout=VERIFY_TIMEOUT) as client:
        try:
            r = await client.get(base + "/v1/models", headers=headers, timeout=15)
            ids = [m.get("id", "") for m in (r.json().get("data") or [])]
        except Exception:
            return
        chans = dict((V["result"] or {}).get("channels") or {})
        V["live"] = {}
        V["total"] = sum(len([m for m in ids if m.startswith(p + ":")]) for p in prefixes)
        V["done"] = 0
        for p in prefixes:
            models = [m for m in ids if m.startswith(p + ":")]
            if not models:
                continue
            V["phase"] = "补验 %s（%d 个）" % (p, len(models))
            chans[p] = await _verify_prefix(client, base, headers, p, models)
    V["result"] = {"ts": int(time.time()), "total": (V["result"] or {}).get("total") or len(ids),
                   "ok": sum(len(c.get("models") or []) for c in chans.values()),
                   "channels": chans, "elapsed": int(time.time() - V["started"])}


async def _slow_fill(prefixes: list[str], budget_sec: int = 900, gap: float = 10.0):
    """慢速补齐：对没验证到的模型，一次一个、间隔 gap 秒，避免触发上游限流/断路器。
    结果实时合并进已有结论并随时落盘，页面上的可用清单会逐步变长。"""
    gw = CFG["gateway"]
    base = gw["base"].rstrip("/")
    headers = {"Authorization": "Bearer " + (gw.get("api_key") or ""),
               "Content-Type": "application/json"}
    t0 = time.time()
    async with httpx.AsyncClient(trust_env=False, timeout=VERIFY_TIMEOUT) as client:
        try:
            r = await client.get(base + "/v1/models", headers=headers, timeout=15)
            ids = [m.get("id", "") for m in (r.json().get("data") or [])]
        except Exception:
            return
        chans = dict((V["result"] or {}).get("channels") or {})
        for p in prefixes:
            ch = chans.get(p)
            if not ch:
                continue
            models = [m for m in ids if m.startswith(p + ":")]
            known = set(ch.get("models") or []) | {f["model"] for f in (ch.get("failed") or [])}
            missing = [m for m in models if m not in known]
            if not missing:
                ch["skipped"] = 0
                continue
            V["total"] = len(missing)
            V["done"] = 0
            for m in missing:
                if time.time() - t0 > budget_sec:
                    V["phase"] = "补齐超时，剩余模型下次启动再验"
                    break
                V["phase"] = "慢速补齐 %s（剩 %d 个）" % (p, len(missing) - V["done"])
                ok, err, ms = await _probe_model(client, base, headers, m)
                if not ok and any(k in err.lower() for k in POOL_MARKS):
                    await asyncio.sleep(30)      # 池子紧：歇一会儿再试同一个
                    ok, err, ms = await _probe_model(client, base, headers, m)
                V["done"] += 1
                if ok:
                    if m not in ch["models"]:
                        ch["models"].append(m)
                    ch["ok"] = True
                    ch["skipped"] = max(0, ch.get("skipped", 0) - 1)
                elif any(k in err.lower() for k in POOL_MARKS):
                    pass                          # 池子还不行：留到下次，不算模型失败
                else:
                    ch["failed"].append({"model": m, "err": err})
                    ch["skipped"] = max(0, ch.get("skipped", 0) - 1)
                V["result"] = {"ts": int(time.time()),
                               "total": (V["result"] or {}).get("total") or len(ids),
                               "ok": sum(len(c.get("models") or []) for c in chans.values()),
                               "channels": chans, "elapsed": int(time.time() - V["started"])}
                _save_verified()
                await asyncio.sleep(gap)


def _verify_claim() -> bool:
    """原子占坑：没有验证在跑就置 running=True 并返回 True。
    检查+置位在锁内一次完成，连点按钮/并发触发不会叠出两个验证线程同时打上游。"""
    with _V_LOCK:
        if V["running"]:
            return False
        V.update({"running": True, "started": int(time.time()),
                  "finished": 0, "phase": "准备中"})
        return True


def _run_verify(prefix: str = "") -> bool:
    """后台线程入口：全量验证，或只验证某个前缀。
    防重入占坑已由 /api/models/verify 经 _verify_claim() 在锁内原子完成。"""
    try:
        if prefix:
            async def one_prefix():
                gw = CFG["gateway"]
                base = gw["base"].rstrip("/")
                headers = {"Authorization": "Bearer " + (gw.get("api_key") or ""),
                           "Content-Type": "application/json"}
                V.update({"live": {}, "done": 0})
                async with httpx.AsyncClient(trust_env=False, timeout=VERIFY_TIMEOUT) as client:
                    r = await client.get(base + "/v1/models", headers=headers, timeout=15)
                    ids = [m.get("id", "") for m in (r.json().get("data") or [])]
                    models = [m for m in ids if m.startswith(prefix + ":")]
                    V["total"] = len(models)
                    V["phase"] = "验证 %s" % prefix
                    ch = await _verify_prefix(client, base, headers, prefix, models)
                # 只更新这条通道，其余沿用上次结果
                prev = dict(V["result"]) if V["result"] else {"ts": 0, "total": 0, "ok": 0, "channels": {}}
                chans = dict(prev.get("channels") or {})
                chans[prefix] = ch
                V["result"] = {"ts": int(time.time()), "total": prev.get("total") or len(ids),
                               "ok": sum(len(c["models"]) for c in chans.values()),
                               "channels": chans}
                V["phase"] = "验证完成"
            asyncio.run(one_prefix())
        else:
            chans = asyncio.run(_verify_all())
            # 被限流/池子冷却跳过的通道：不硬等，改成「慢速补齐」——
            # 一次只发一个模型、间隔 10 秒，边补边落盘，页面上的可用清单会一个个长出来
            fill = [p for p, c in (chans or {}).items()
                    if c.get("skipped") and c["skipped"] < c.get("total", 0)]
            if fill:
                V["running"] = True
                asyncio.run(_slow_fill(fill))
    except Exception as e:
        V["phase"] = "验证异常：%s: %s" % (type(e).__name__, str(e)[:80])
    finally:
        V["running"] = False
        V["finished"] = int(time.time())
        _save_verified()
    return True


@app.get("/api/models")
def models_verified():
    res = V["result"] or {}
    chans = res.get("channels") or {}
    return JSONResponse({
        "running": V["running"], "phase": V["phase"], "started": V["started"],
        "finished": V["finished"], "total": V["total"], "done": V["done"],
        "live": V["live"],
        "ts": res.get("ts", 0), "ok": res.get("ok", 0), "catalog": res.get("total", 0),
        "channels": chans,
        "elapsed": res.get("elapsed", 0),
    })


@app.post("/api/models/verify")
def start_models_verify(prefix: str = ""):
    if not _verify_claim():
        return JSONResponse({"ok": False, "error": "已有验证在跑", "phase": V["phase"]},
                            status_code=409)
    threading.Thread(target=_run_verify, args=(prefix.strip(),), daemon=True).start()
    time.sleep(0.2)
    return JSONResponse({"ok": True, "prefix": prefix.strip(), "total": V["total"]})


@app.on_event("startup")
def _startup_verify():
    """启动只读上次落盘的验证结果兜底首屏，不自动发任何验证请求。
    想重新验证：打开模型汇总页，点「重新验证全部模型」按钮。"""
    _load_verified()


# ---------- 数据总览：聚合各服务面板里的关键指标（账号池 / 积分 / 登录态 / 运行时长） ----------

_stats_cache = {"until": 0.0, "data": None}


def _get(client: httpx.Client, url: str, headers: dict | None = None, timeout: float = 6):
    r = client.get(url, headers=headers or {}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _stats_gateway(client: httpx.Client) -> dict:
    gw = CFG["gateway"]
    headers = {}
    if gw.get("api_key"):
        headers["Authorization"] = "Bearer " + gw["api_key"]
    d = _get(client, gw["base"] + "/status", headers, timeout=10)
    accts = [a for a in (d.get("accounts") or []) if isinstance(a, dict)]
    credits = sum(int(a.get("credits") or 0) for a in accts)
    credits_total = sum(int(a.get("credits_total") or 0) for a in accts)
    return {
        "ok": True,
        "pool": {"total": d.get("total", 0), "healthy": d.get("healthy", 0),
                 "cooling": d.get("cooling", 0), "disabled": d.get("disabled", 0)},
        "realm": d.get("realm_totals", {}),
        "credits": {"remain": credits, "total": credits_total},
    }


def _stats_trae(client: httpx.Client, svc: dict) -> dict:
    credits = _get(client, svc["base"] + "/admin/api/credits")
    rows = credits if isinstance(credits, list) else credits.get("data", credits.get("accounts", []))
    remain = used = limit = 0
    n = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        n += 1
        remain += int(row.get("remain") or 0)
        used += int(row.get("used") or 0)
        limit += int(row.get("limit") or 0)
    return {"ok": True, "accounts": n, "credits": {"remain": remain, "used": used, "limit": limit}}


def _stats_loomy(client: httpx.Client, svc: dict) -> dict:
    d = _get(client, svc["base"] + "/healthz")
    return {"ok": True, "accounts": int(d.get("accounts") or 0), "usable": int(d.get("usable") or 0)}


@app.get("/api/stats")
def stats():
    now = time.time()
    if _stats_cache["data"] is not None and now < _stats_cache["until"]:
        return JSONResponse(_stats_cache["data"])
    by_id = {s["id"]: s for s in CFG["services"]}
    out = {"ts": int(now), "rows": []}
    with httpx.Client() as client:
        # 网关账号池
        try:
            out["rows"].append({"id": "gateway", "title": "wb2api 网关", **_stats_gateway(client)})
        except Exception as e:
            out["rows"].append({"id": "gateway", "title": "wb2api 网关", "ok": False, "error": type(e).__name__})
        # 各旁路服务
        for sid, fn in (("trae", _stats_trae), ("loomy", _stats_loomy)):
            svc = by_id.get(sid)
            if not svc:
                continue
            try:
                out["rows"].append({"id": sid, "title": svc["title"], **fn(client, svc)})
            except Exception as e:
                out["rows"].append({"id": sid, "title": svc["title"], "ok": False, "error": type(e).__name__})
        # 云端免费通道：只报 key 配置状态（key 是否已填进网关 config.json）
        for svc in CFG["services"]:
            if svc.get("external"):
                fw = _forward_cfg().get(svc.get("prefix", ""), {})
                out["rows"].append({"id": svc["id"], "title": svc["title"], "external": True,
                                    "key": bool(fw.get("api_key") or svc.get("api_key"))})
    _stats_cache["until"] = now + 10.0
    _stats_cache["data"] = out
    return JSONResponse(out)


# ---------- Token 用量：透传网关 /panel/api/usage（统一入口的逐桶用量聚合） ----------
# 网关侧按 (小时桶, realm, 账号, 模型) 记录请求数/token/积分/缓存命中/延迟，
# 这里只做鉴权转发 + 60s 缓存，聚合口径全部由网关给出（单一事实来源）。
# 注意：只有网关原生通道（cn:/global:）记录用量；旁路/云端通道不经过该记录器。
_usage_cache = {"key": None, "until": 0.0, "data": None}


@app.get("/api/usage")
def api_usage(request: Request):
    q = {k: v for k, v in request.query_params.items() if k in ("hours", "from", "to")}
    now = time.time()
    ck = json.dumps(q, sort_keys=True)
    if _usage_cache["key"] == ck and now < _usage_cache["until"]:
        return JSONResponse(_usage_cache["data"])
    gw = CFG["gateway"]
    headers = {"Authorization": "Bearer " + gw["api_key"]} if gw.get("api_key") else {}
    try:
        r = httpx.get(gw["base"].rstrip("/") + "/panel/api/usage", params=q,
                      headers=headers, timeout=15)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        return JSONResponse({"ok": False, "error": type(e).__name__ + ": " + str(e)[:120]},
                            status_code=502)
    _usage_cache["key"] = ck
    _usage_cache["until"] = now + 60.0
    _usage_cache["data"] = data
    return JSONResponse(data)


# ---------- 运行日志：读 all2api.py 落盘的合并日志尾部 ----------

LOG_PATH = os.path.join(os.path.dirname(HERE), "logs", "all2api.log")


@app.get("/api/logs")
def logs(lines: int = 150):
    lines = max(10, min(lines, 500))
    try:
        with open(LOG_PATH, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 200 * 1024))  # 最多回读 200KB，够 500 行
            chunks = f.read().decode("utf-8", "replace").splitlines()
        return JSONResponse({"ok": True, "lines": chunks[-lines:], "size": size})
    except FileNotFoundError:
        return JSONResponse({"ok": False, "lines": [], "reason": "日志文件不存在（服务可能不是经 all2api 启动的）"})
    except Exception as e:
        return JSONResponse({"ok": False, "lines": [], "reason": type(e).__name__})


@app.get("/hub.json")
def hubcfg():
    return JSONResponse(CFG)


# ---------- 网关控制台同源代理 ----------
# 网关 /panel/ 故意带 X-Frame-Options: DENY + CSP frame-ancestors 'none'（防点击劫持）。
# 汇总页要内嵌它，就在本机 7871 上做一层透传代理：路径原样转发 /panel/* → 网关 /panel/*，
# 只剥掉限制内嵌的那几个响应头。面板前端全用 /panel/api/... 绝对路径，无需改写。
GW_BASE = CFG["gateway"]["base"].rstrip("/")
_PROXY_DROP = {
    "x-frame-options", "content-security-policy", "cross-origin-opener-policy",
    "cross-origin-resource-policy", "content-length", "content-encoding",
    "transfer-encoding", "connection", "content-type",
}


# ---------- 云端通道 key 配置：前端直接填写，写回网关 config.json ----------
# 网关的热应用清单不含 forward（装配期语义），所以保存后需重启网关进程一次；
# 网关由 all2api 看门狗托管时会自动拉起，否则本接口自己 spawn 兜底。

KEY_ORDER = ["ms", "ncc", "zhipu", "qianfan", "volc", "hunyuan", "xh",
             "cf", "github", "nvidia", "or",
             "sili", "ali", "scnet", "moonshot", "minimax", "deepseek"]
GW_DIR = os.path.dirname(GW_CONFIG)
GW_EXE = os.path.join(GW_DIR, "Aggregated 2API Gateway.exe")


def _gw_port() -> int:
    return urlparse(CFG["gateway"]["base"]).port or 7863


def _mask_tail(key: str) -> str:
    return key[-4:] if len(key) >= 8 else ""


def _drop_stale_failures(prefix: str):
    """换 key 后作废旧结论：清掉该前缀失败列表里的「确定性失败」条目
    （它们正是全量验证 6h 缓存 bad_cache 的数据源），下次验证这些模型会重新发请求。
    不清的话，换了新 key 也可能被旧 key 时代的结论压制最多 6 小时。"""
    changed = False
    with _V_LOCK:
        ch = ((V["result"] or {}).get("channels") or {}).get(prefix)
        if ch is not None:
            failed = ch.get("failed") or []
            kept = [f for f in failed
                    if not any(k in (f.get("err") or "").lower() for k in PERMANENT_MARKS)]
            if len(kept) != len(failed):
                ch["failed"] = kept
                ch["hint"] = "刚换过 key，旧的确定性失败结论已作废；点「重测这条通道」重新验证"
                changed = True
    if changed:
        _save_verified()


@app.get("/api/keys")
def list_keys():
    fw = _forward_cfg()
    by_prefix = {s.get("prefix"): s for s in CFG["services"] if s.get("external")}
    rows = []
    for prefix in KEY_ORDER:
        item = fw.get(prefix)
        if not isinstance(item, dict):
            continue
        ext = by_prefix.get(prefix, {})
        key = _fw_key(item, ext)
        rows.append({
            "prefix": prefix,
            "title": ext.get("title", prefix),
            "base_url": item.get("base_url", ""),
            "proxy": item.get("proxy", ""),
            "has_key": bool(key),
            "tail": _mask_tail(key),
            "console": ext.get("console", ""),
        })
    return JSONResponse({"ok": True, "config_path": GW_CONFIG, "rows": rows})


@app.post("/api/keys")
async def save_key(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    prefix = (payload.get("prefix") or "").strip()
    value = (payload.get("api_key") or "").strip()
    if prefix not in KEY_ORDER:
        return JSONResponse({"ok": False, "error": "未知前缀 " + prefix}, status_code=400)
    try:
        with open(GW_CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        fw = cfg.get("forward") or {}
        if prefix not in fw:
            return JSONResponse({"ok": False, "error": "config.json 里没有 forward." + prefix},
                                status_code=400)
        fw[prefix]["api_key"] = value
        cfg["forward"] = fw
        shutil.copy2(GW_CONFIG, GW_CONFIG + ".bak")   # 每次保存前留一份备份
        tmp = GW_CONFIG + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, GW_CONFIG)                     # 原子替换，避免半写
    except Exception as e:
        return JSONResponse({"ok": False, "error": type(e).__name__ + ": " + str(e)},
                            status_code=500)
    _fw_cache["until"] = 0.0
    _cache["data"] = None
    _stats_cache["data"] = None
    _drop_stale_failures(prefix)   # 换 key = 旧失败结论作废，下次验证重新试探
    return JSONResponse({"ok": True, "prefix": prefix, "has_key": bool(value),
                         "restart_required": True})


def _port_pid(port: int):
    """从 netstat 找监听该端口的 pid（不引入 psutil 依赖）。"""
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             timeout=10, errors="replace").stdout
    except Exception:
        return None
    suffix = ":%d" % port
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(suffix) and parts[3].upper() == "LISTENING":
            try:
                return int(parts[4])
            except ValueError:
                continue
    return None


def _gw_alive() -> bool:
    try:
        return httpx.get(CFG["gateway"]["base"].rstrip("/") + "/healthz",
                         timeout=1.5).status_code == 200
    except Exception:
        return False


@app.post("/api/keys/restart")
def restart_gateway():
    t0 = time.time()
    pid = _port_pid(_gw_port())
    killed = bool(pid)
    if pid:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                       capture_output=True, text=True, errors="replace")
    mode = "watchdog"
    for _ in range(30):            # 等看门狗自动拉起（最多 15s）
        time.sleep(0.5)
        if _gw_alive():
            _cache["data"] = None
            _stats_cache["data"] = None
            return JSONResponse({"ok": True, "killed": killed, "mode": mode,
                                 "took_ms": int((time.time() - t0) * 1000)})
    # 兜底：没有看门狗（单独启动的网关），本服务自己拉起
    if os.path.exists(GW_EXE):
        mode = "self-spawn"
        try:
            subprocess.Popen([GW_EXE, "-config", "config.json"], cwd=GW_DIR,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x00000008)  # DETACHED_PROCESS
        except Exception as e:
            return JSONResponse({"ok": False, "error": "spawn failed: " + str(e)},
                                status_code=500)
        for _ in range(40):
            time.sleep(0.5)
            if _gw_alive():
                _cache["data"] = None
                _stats_cache["data"] = None
                return JSONResponse({"ok": True, "killed": killed, "mode": mode,
                                     "took_ms": int((time.time() - t0) * 1000)})
    return JSONResponse({"ok": False, "error": "网关 20s 内没有恢复，请手动重启"},
                        status_code=500)


async def _proxy_to(request: Request, base: str, upstream_path: str, referer: str = "",
                    auth_key: str = "", inject_head: str = ""):
    """把请求原样透传到指定上游，剥掉禁止内嵌/压缩协商相关的响应头。

    auth_key    : 客户端没带 Authorization 时由代理补上 Bearer（面板写操作免手动填 key）
    inject_head : 仅对 GET 的 HTML 响应注入到 </head> 之前的脚本（用于把 key 预置进 localStorage）
    """
    url = base + upstream_path
    skip = {"host", "connection", "accept-encoding", "content-length", "origin", "referer"}
    headers = {k: v for k, v in request.headers.items() if k.lower() not in skip}
    headers["origin"] = base
    headers["referer"] = referer or (base + "/")
    if auth_key and not any(k.lower() == "authorization" for k in headers):
        headers["authorization"] = "Bearer " + auth_key
    body = await request.body()
    client = httpx.AsyncClient(timeout=60, follow_redirects=False)
    try:
        req = client.build_request(request.method, url, headers=headers,
                                   content=body if body else None,
                                   params=request.query_params)
        r = await client.send(req, stream=True)
    except Exception as e:
        await client.aclose()
        return JSONResponse({"ok": False, "error": type(e).__name__,
                             "hint": "网关没起来？先看汇总页服务状态"},
                            status_code=502)

    out_headers = {}
    for k, v in r.headers.items():
        if k.lower() in _PROXY_DROP:
            continue
        if k.lower() == "location" and v.startswith(base):
            v = v[len(base):] or "/"
        out_headers[k] = v

    # HTML 页注入（改造 header 里的 content-length 必须去掉，否则长度不符）
    ctype = r.headers.get("content-type", "")
    if inject_head and request.method == "GET" and "text/html" in ctype:
        raw = await r.aread()
        await r.aclose()
        await client.aclose()
        text = raw.decode("utf-8", "replace")
        if "</head>" in text:
            text = text.replace("</head>", inject_head + "\n</head>", 1)
        else:
            text = inject_head + text
        out_headers.pop("content-length", None)
        out_headers.pop("Content-Length", None)
        return Response(content=text.encode("utf-8"), status_code=r.status_code,
                        headers=out_headers, media_type="text/html; charset=utf-8")

    async def body_iter():
        try:
            async for chunk in r.aiter_bytes():
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()

    return StreamingResponse(body_iter(), status_code=r.status_code,
                             headers=out_headers,
                             media_type=r.headers.get("content-type"))


_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


@app.api_route("/panel/{path:path}", methods=_METHODS)
async def gw_panel(path: str, request: Request):
    # 网关面板所有 /panel/api/* 都要鉴权；内嵌时前端还没走登录流程，
    # 由代理补上网关 key，首屏就不会先吃一串 401 再重试。
    return await _proxy_to(request, GW_BASE, "/panel/" + path, GW_BASE + "/panel/",
                           auth_key=_gw_api_key())


# trae 面板的所有接口都是绝对路径 /admin/api/*，这里把 /admin 整段反代给 :7867，
# 页面零改写即可同源内嵌 —— 同源后前端就能量内容高度，实现和网关面板一样的自适应滚动。
TRAE_BASE = ""
TRAE_KEY = ""
for _s in CFG["services"]:
    if _s.get("id") == "trae":
        TRAE_BASE = (_s.get("base") or "").rstrip("/")
        TRAE_KEY = _s.get("api_key") or ""

# trae 面板把 key 存在 localStorage('tw2a_admin_key')，为空时前端直接报
# 「需要有效 API Key」并不发请求。这里在页面 head 里预置好，开页即带 key（无需手点「记忆」）。
_TRAE_INJECT = (
    "<script>(function(){try{localStorage.setItem('tw2a_admin_key',"
    + json.dumps(TRAE_KEY)
    + ");}catch(e){}})();</script>"
)


@app.api_route("/admin", methods=_METHODS)
@app.api_route("/admin/{path:path}", methods=_METHODS)
async def trae_admin(path: str = "", request: Request = None):
    if not TRAE_BASE:
        return JSONResponse({"ok": False, "error": "hub.json 里没有 trae 服务"}, status_code=500)
    up = "/admin" + ("/" + path if path else "")
    # 写操作即使前端没带上 key，代理也补 Bearer 兜底
    return await _proxy_to(request, TRAE_BASE, up, TRAE_BASE + "/admin",
                           auth_key=TRAE_KEY, inject_head=_TRAE_INJECT)


# 面板会把接入地址渲染成 location.origin（代理后是 7871），这里让 /v1/* 也通到网关，
# 面板里复制的 URL 直接可用；顺带 7871 本身也能当 API 入口使（流式原样透传）。
@app.api_route("/v1/{path:path}", methods=_METHODS)
async def gw_v1(path: str, request: Request):
    return await _proxy_to(request, GW_BASE, "/v1/" + path, GW_BASE + "/panel/")


@app.get("/")
def index():
    return FileResponse(os.path.join(HERE, "index.html"), media_type="text/html")


@app.get("/logo.jpg")
def logo():
    return FileResponse(os.path.join(HERE, "logo.jpg"), media_type="image/jpeg")


# ---------- 免费额度（魔搭每日 200 魔粒 / 其它平台） ----------
# 魔搭没有签到按钮：调一次 login/info 就完成当日签领（幂等）。token 复用 forward.ms.api_key。
import free_quota  # noqa: E402  (放在末尾，避免影响上面的路由定义顺序)


def _ms_token() -> str:
    return _fw_key(_forward_cfg().get("ms", {}))


@app.get("/api/free-quota/status")
def free_quota_status():
    return JSONResponse({"ok": True, "modelscope": free_quota.modelscope_status(_ms_token()),
                         "auto": free_quota.auto_state()})


@app.post("/api/free-quota/checkin")
def free_quota_checkin():
    return JSONResponse(free_quota.modelscope_checkin(_ms_token()))


# ---------- WorkBuddy（wb2api 网关）账号池签到 ----------
# 网关自带签到体系：cn 域账号每天 09:00 / 21:00 自动签（看门狗在跑就会执行），
# 面板接口 /panel/api/accounts/{uid}/checkin 与 /panel/api/checkin_all 可手动补签。
# 这里只做只读聚合 + 转发「全部签到」，不重复实现上游逻辑。
_wb_cache = {"until": 0.0, "data": None}


def _wb_schedule_hint() -> str:
    try:
        c = json.load(open(GW_CONFIG, encoding="utf-8"))
        sch = c.get("schedule") or {}
        if sch.get("checkin_enabled") is False:
            return "自动签到已关闭（config.schedule.checkin_enabled=false）"
        hrs = sch.get("checkin_hours") or [9, 21]
        if not isinstance(hrs, list) or not hrs:
            hrs = [9, 21]
        return " / ".join("%02d:00" % int(h) for h in hrs)
    except Exception:
        return "09:00 / 21:00"


def _wb_overview(force: bool = False) -> dict:
    now = time.time()
    if not force and _wb_cache["data"] is not None and now < _wb_cache["until"]:
        return _wb_cache["data"]
    gw = CFG["gateway"]
    headers = {"Authorization": "Bearer " + gw["api_key"]} if gw.get("api_key") else {}
    r = httpx.get(gw["base"].rstrip("/") + "/panel/api/overview",
                  headers=headers, timeout=12)
    r.raise_for_status()
    d = r.json()
    accts = [a for a in (d.get("accounts") or []) if isinstance(a, dict)]
    out_accts = []
    credits = credits_total = expiring = 0
    signable = signed = 0
    soon = now + 7 * 86400
    for a in accts:
        cr = int(a.get("credits") or 0)
        ct = int(a.get("credits_total") or 0)
        credits += cr
        credits_total += ct
        realm = (a.get("realm") or "cn").lower()
        ent = bool(a.get("enterprise"))
        disabled = bool(a.get("disabled"))
        # 只有 cn 域的个人号有签到体系；global 域 / 企业号 / 已禁用号不参与统计
        can = (realm != "global") and not ent and not disabled
        if can:
            signable += 1
            if a.get("checkin_done"):
                signed += 1
        try:
            exp = a.get("credits_earliest_expiry") or ""
            if exp and not exp.startswith("0001-"):
                from datetime import datetime
                ts = datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp()
                if now < ts <= soon:
                    expiring += int(a.get("credits_earliest_remaining") or 0)
        except Exception:
            pass
        out_accts.append({
            "uid": a.get("uid", ""),
            "nickname": a.get("nickname", ""),
            "realm": realm,
            "credits": cr,
            "credits_total": ct,
            "checkin_done": bool(a.get("checkin_done")),
            "can_checkin": can,
            "enterprise": ent,
            "cooling": bool(a.get("cooling")),
            "paused": bool(a.get("paused")),
            "disabled": disabled,
            "last_success": a.get("last_success") or "",
        })
    out_accts.sort(key=lambda x: (x["realm"], -x["credits"]))
    data = {
        "ok": True,
        "ts": int(now),
        "summary": {
            "total": int(d.get("total") or len(accts)),
            "healthy": int(d.get("healthy") or 0),
            "cooling": int(d.get("cooling") or 0),
            "disabled": int(d.get("disabled") or 0),
            "paused": int(d.get("paused") or 0),
            "signable": signable,
            "signed": signed,
            "credits": credits,
            "credits_total": credits_total,
            "expiring_7d": expiring,
        },
        "schedule": _wb_schedule_hint(),
        "accounts": out_accts,
    }
    _wb_cache.update({"until": now + 15.0, "data": data})
    return data


@app.get("/api/workbuddy/checkin")
def workbuddy_checkin_status(force: int = 0):
    try:
        return JSONResponse(_wb_overview(bool(force)))
    except Exception as e:
        return JSONResponse({"ok": False, "error": type(e).__name__ + ": " + str(e)[:160]},
                            status_code=502)


_ncc_cache = {"until": 0.0, "data": None}


@app.get("/api/ncc/probe")
def ncc_probe(force: int = 0):
    """发一条最小请求，确认 NCC 今天的 50 积分到没到（1 次调用只花几十个 token）。
    结果缓存 10 分钟，页面刷新/多人打开不会反复打上游。"""
    now = time.time()
    if not force and _ncc_cache["data"] is not None and now < _ncc_cache["until"]:
        return JSONResponse(_ncc_cache["data"])
    fw = _forward_cfg().get("ncc") or {}
    key = _fw_key(fw)
    if not key:
        return JSONResponse({"ok": False, "error": "网关 config.json 的 forward.ncc.api_key 没填"})
    base = (fw.get("base_url") or "https://ai.nccsec.cn").rstrip("/")
    model = fw.get("probe_model") or "cyber-model-1"
    try:
        r = httpx.post(base + "/v1/chat/completions",
                       headers={"Authorization": "Bearer " + key,
                                "Content-Type": "application/json"},
                       json={"model": model,
                             "messages": [{"role": "user", "content": "只回复两个字：可用"}],
                             "max_tokens": 48, "stream": False},
                       timeout=75)
        try:
            d = r.json()
        except Exception:
            d = {}
        if r.status_code == 200 and d.get("choices"):
            txt = ((d["choices"][0].get("message") or {}).get("content") or "").strip()
            data = {"ok": True, "model": model, "reply": txt[:40], "ts": int(time.time())}
            _ncc_cache.update({"until": now + 600.0, "data": data})
            return JSONResponse(data)
        e = d.get("error") or {}
        msg = (e.get("message") if isinstance(e, dict) else str(e)) or (r.text or "")[:200]
        low = str(msg).lower()
        if r.status_code == 402 or "insufficient" in low:
            msg = "今天的 50 积分还没到账：去 nccsec.cn 退出再重新登录一次"
        elif r.status_code in (401, 403):
            msg = "key 失效或被拒（HTTP %d）" % r.status_code
        data = {"ok": False, "model": model, "error": str(msg)[:160],
                "code": r.status_code, "ts": int(time.time())}
        _ncc_cache.update({"until": now + 120.0, "data": data})
        return JSONResponse(data)
    except Exception as e:
        return JSONResponse({"ok": False, "model": model,
                             "error": type(e).__name__ + ": " + str(e)[:120]})


@app.post("/api/workbuddy/checkin")
def workbuddy_checkin_all():
    """触发网关全量签到（异步）。签到结果回面板/本页刷新可见。"""
    gw = CFG["gateway"]
    headers = {"Authorization": "Bearer " + gw["api_key"]} if gw.get("api_key") else {}
    try:
        r = httpx.post(gw["base"].rstrip("/") + "/panel/api/checkin_all",
                       headers=headers, timeout=15)
        r.raise_for_status()
        _wb_cache["until"] = 0.0
        return JSONResponse({"ok": True, "started": True,
                             "hint": "已在后台开始签到，约 5~20 秒后点「刷新」看结果"})
    except Exception as e:
        return JSONResponse({"ok": False, "error": type(e).__name__ + ": " + str(e)[:160]},
                            status_code=502)


def _start_free_quota_jobs():
    """每天 00:05 自动领一次（幂等，失败不影响服务）。"""
    try:
        started = free_quota.start_daily(_ms_token, at="00:05",
                                         log=lambda m: print(m, flush=True))
        if started:
            print("[free-quota] 魔搭每日自动领取已启用（00:05，幂等）", flush=True)
    except Exception as e:
        print("[free-quota] 自动领取启动失败：%s" % e, flush=True)


_start_free_quota_jobs()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(CFG.get("listen", 7871)),
                log_level="warning")
