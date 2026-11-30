import json
import os
import secrets

"""provision.py - 首启配置生成（纯标准库，可用任意 Python 3.8+ 运行）。

首次运行时把 example 配置落地为真实配置，并自动生成全部互信凭据：
  - wb2api-gateway/config.json      网关入站 api_key（随机 sk-）
  - trae2api-src/trae.key           trae2api 入站 key（随机 sk-，all2api 启动时读同一文件）
  - upstream-src/loomy2api-next/config.json   loomy api_keys[0]（随机 sk-）+ 面板密码
  - forward-hub/hub.json            汇总台：把上面三个 key 同步进去 + 面板免密 URL
所有 key 只落盘不进 git（.gitignore 已排除）。已存在的配置一律不动（幂等）。
"""

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

GW_EXAMPLE = os.path.join(ROOT, "wb2api-gateway", "config.example.json")
GW_CONFIG = os.path.join(ROOT, "wb2api-gateway", "config.json")
TRAE_KEY_FILE = os.path.join(ROOT, "trae2api-src", "trae.key")
TRAE_EXAMPLE = os.path.join(ROOT, "trae2api-src", "config.example.json")
TRAE_CONFIG = os.path.join(ROOT, "trae2api-src", "config.json")
LOOMY_EXAMPLE = os.path.join(ROOT, "upstream-src", "loomy2api-next", "config.example.json")
LOOMY_CONFIG = os.path.join(ROOT, "upstream-src", "loomy2api-next", "config.json")
HUB_EXAMPLE = os.path.join(ROOT, "forward-hub", "hub.example.json")
HUB_CONFIG = os.path.join(ROOT, "forward-hub", "hub.json")

LOOMY_PORT = 7870
TRAE_PORT = 7867


def _sk() -> str:
    return "sk-" + secrets.token_urlsafe(24)


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _mask(k: str) -> str:
    return (k[:6] + "..." + k[-4:]) if len(k) > 14 else "***"


def main():
    # 1) trae.key：trae2api 的入站 key，all2api.py 启动时也读这一个文件
    if os.path.exists(TRAE_KEY_FILE):
        trae_key = open(TRAE_KEY_FILE, encoding="utf-8").read().strip()
    else:
        trae_key = _sk()
        with open(TRAE_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(trae_key)
    if not trae_key:
        trae_key = _sk()
        with open(TRAE_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(trae_key)

    # 2) loomy key + 面板密码（先生成，后面 gw/hub/loomy 三处共用）
    loomy_key = _sk()
    panel_pwd = secrets.token_urlsafe(9)

    # 3) 网关 config.json
    if not os.path.exists(GW_CONFIG):
        gw = _load(GW_EXAMPLE)
        gw["api_key"] = _sk()
        fw = gw.setdefault("forward", {})
        if isinstance(fw.get("trae"), dict):
            fw["trae"]["api_key"] = trae_key
        if isinstance(fw.get("loomy"), dict):
            fw["loomy"]["api_key"] = loomy_key
        _save(GW_CONFIG, gw)
        print("[provision] wb2api-gateway/config.json  created  api_key=%s" % _mask(gw["api_key"]))
    else:
        gw = _load(GW_CONFIG)
        print("[provision] wb2api-gateway/config.json  exists (untouched)  api_key=%s" % _mask(gw.get("api_key") or ""))

    # 4) trae2api config.json：不生成的话 trae2api 会用内置默认端口 7864，
    #    与网关 forward / hub / all2api 约定的 7867 对不上，trae 通道会整体 502
    if not os.path.exists(TRAE_CONFIG):
        tr = _load(TRAE_EXAMPLE)
        tr["listen"] = ":%d" % TRAE_PORT
        _save(TRAE_CONFIG, tr)
        print("[provision] trae2api-src/config.json  created  listen=:%d" % TRAE_PORT)
    else:
        print("[provision] trae2api-src/config.json  exists (untouched)")

    # 5) loomy config.json（example 默认端口 4556 -> 聚合环境统一 7870）
    if not os.path.exists(LOOMY_CONFIG):
        lo = _load(LOOMY_EXAMPLE)
        lo.setdefault("listen", {})["host"] = "127.0.0.1"
        lo["listen"]["port"] = LOOMY_PORT
        lo["api_keys"] = [loomy_key]
        lo["panel_password"] = panel_pwd
        _save(LOOMY_CONFIG, lo)
        print("[provision] loomy2api-next/config.json  created  api_key=%s  panel=%s" % (_mask(loomy_key), panel_pwd))
    else:
        lo = _load(LOOMY_CONFIG)
        # 已有配置：确保 api_keys 与网关 forward 对齐（空则补）
        if not lo.get("api_keys"):
            lo["api_keys"] = [loomy_key]
            _save(LOOMY_CONFIG, lo)
        panel_pwd = lo.get("panel_password") or panel_pwd
        loomy_key = lo["api_keys"][0] if lo.get("api_keys") else loomy_key
        print("[provision] loomy2api-next/config.json  exists (kept)  api_keys=%d 条" % len(lo.get("api_keys") or []))

    # 6) hub.json：把三个互信 key 同步进汇总台配置
    if not os.path.exists(HUB_CONFIG):
        hub = _load(HUB_EXAMPLE)
        hub.setdefault("gateway", {})["api_key"] = gw.get("api_key") or ""
        for svc in hub.get("services", []):
            if svc.get("id") == "gateway":
                svc["api_key"] = gw.get("api_key") or ""
            elif svc.get("id") == "trae":
                svc["api_key"] = trae_key
            elif svc.get("id") == "loomy":
                svc["api_key"] = loomy_key
                svc["panel"] = "/?k=" + panel_pwd
        _save(HUB_CONFIG, hub)
        print("[provision] forward-hub/hub.json  created (keys synced)")
    else:
        print("[provision] forward-hub/hub.json  exists (untouched)")

    print("[provision] done. 全部互信 key 已生成（只落盘，不进 git）。")


if __name__ == "__main__":
    main()
