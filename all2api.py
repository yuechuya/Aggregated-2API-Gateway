# -*- coding: utf-8 -*-
"""
all2api —— 全套服务并到同一个终端窗口里跑，输出带 [tag] 前缀区分。

  gw      :7863  Aggregated 2API Gateway.exe（网关，统一入口，cn:/global: 原生模型）
  trae    :7867  trae2api.exe
  loomy   :7870  loomy2api-next
  hub     :7871  汇总台页面

对外使用方式不变且唯一：
  API 入口 = http://127.0.0.1:7863（key 用网关自己的 api_key）
  模型前缀 = cn:/global: 原生 + trae:/loomy: 旁路
           + sili:/ali:/ms:/nvidia:/or: 云端免费通道（forward 转发）
  （doubao 通道已移除：豆包反代必须常开 chromium 才能用，且上游频繁人机验证/超时，按需求下线）

特性：
  - 单终端 + 彩色前缀，Ctrl+C 或直接关掉终端窗口 = 一次收掉全部服务
  - 子进程全部挂进 Windows Job Object：无论怎么退出（Ctrl+C / 关窗 / 强杀）内核都保证不留孤儿进程
  - 启动后等端口就绪并打印汇总表，就绪后自动打开汇总页（设 ALL2API_NO_BROWSER=1 不开）
  - 子进程意外退出自动重启（默认最多 3 次，间隔 3s；退出时不再重启）
  - 某服务端口已被占用（可能已在跑）则跳过，不重复拉起
"""
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
VENV = os.path.join(ROOT, "forward-venv", "Scripts")
PY = os.path.join(VENV, "python.exe")

GATEWAY_PORT = 7863
RESTART_COOLDOWN = 3.0
MAX_RESTARTS = 3
READY_WAIT = 60  # 全部服务端口就绪的等待上限（秒）

C = "\033[0m"  # reset

def _trae_key() -> str:
    """trae2api 的入站 API key：读 trae2api-src/trae.key（setup/provision 首启生成），
    没有就现场生成一个并落盘——保证重启不变、网关 forward 与 trae 互信，且不进 git。"""
    kf = os.path.join(ROOT, "trae2api-src", "trae.key")
    try:
        if os.path.exists(kf):
            k = open(kf, encoding="utf-8").read().strip()
            if k:
                return k
        import secrets
        k = "sk-" + secrets.token_urlsafe(24)
        with open(kf, "w", encoding="utf-8") as f:
            f.write(k)
        return k
    except Exception:
        return "sk-local-trae"


def _preflight():
    """启动前友好提示：二进制缺失时直接说明去哪拿，而不是让看门狗白跑 3 次。"""
    missing = []
    gw_exe = os.path.join(ROOT, "wb2api-gateway", "Aggregated 2API Gateway.exe")
    trae_exe = os.path.join(ROOT, "trae2api-src", "trae2api.exe")
    if not os.path.exists(gw_exe):
        missing.append("wb2api-gateway\\Aggregated 2API Gateway.exe  (download from this repo's Releases, or build: go build ./cmd/server)")
    if not os.path.exists(trae_exe):
        missing.append("trae2api-src\\trae2api.exe  (download from this repo's Releases, or build trae2api source)")
    for m in missing:
        print("[preflight] missing binary: " + m, flush=True)
        _file_write("[preflight] missing binary: " + m)
    return not missing


SERVICES = [
    {
        "tag": "gw", "color": "\033[91m", "port": 7863,
        "cmd": [os.path.join(ROOT, "wb2api-gateway", "Aggregated 2API Gateway.exe"),
                "-config", "config.json"],
        "cwd": os.path.join(ROOT, "wb2api-gateway"),
        "env": {},
    },
    {
        "tag": "trae", "color": "\033[36m", "port": 7867,
        "cmd": [os.path.join(ROOT, "trae2api-src", "trae2api.exe")],
        "cwd": os.path.join(ROOT, "trae2api-src"),
        "env": {"TW2A_API_KEY": _trae_key()},
    },
    {
        "tag": "loomy", "color": "\033[35m", "port": 7870,
        "cmd": [PY, "-u", "app.py"],
        "cwd": os.path.join(ROOT, "upstream-src", "loomy2api-next"),
        "env": {"LOOMY2API_CONFIG": os.path.join(ROOT, "upstream-src", "loomy2api-next", "config.json")},
    },
    {
        "tag": "hub", "color": "\033[90m", "port": 7871,
        "cmd": [PY, "-u", "summary_server.py"],
        "cwd": os.path.join(ROOT, "forward-hub"),
        "env": {},
    },
]

procs = {}          # tag -> Popen
restarts = {}       # tag -> 已重启次数
started_at = {}     # tag -> 本次实例启动时间（稳定运行后重置重启计数）
skipped = set()     # 启动时端口被占而跳过的服务（端口释放后自动补位）
stop_event = threading.Event()
lock = threading.Lock()

LOG_DIR = os.path.join(ROOT, "logs")
LOG_FILE = os.path.join(LOG_DIR, "all2api.log")
LOG_MAX = 2 * 1024 * 1024  # 超过 2MB 轮转为 .old
_file_lock = threading.Lock()


def _make_kill_on_close_job():
    """Windows Job Object (KILL_ON_JOB_CLOSE)：句柄关闭(=本进程以任何方式退出)时，
    内核自动终止 job 内全部进程，包括子进程再生的孙进程（如 chromium）。"""
    try:
        import ctypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC_LIMIT(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", ctypes.c_uint32),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", ctypes.c_uint32),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", ctypes.c_uint32),
                        ("SchedulingClass", ctypes.c_uint32)]

        class EXT_LIMIT(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC_LIMIT),
                        ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.windll.kernel32
        hJob = k32.CreateJobObjectW(None, None)
        info = EXT_LIMIT()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not hJob or not k32.SetInformationJobObject(
                hJob, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return None
        return hJob
    except Exception:
        return None


JOB_HANDLE = _make_kill_on_close_job()


def _file_write(line):
    """合并日志落盘（去 ANSI 色码），供汇总页 /api/logs 读取。"""
    import re
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with _file_lock:
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX:
                old = LOG_FILE + ".old"
                if os.path.exists(old):
                    os.remove(old)
                os.replace(LOG_FILE, old)
            with open(LOG_FILE, "a", encoding="utf-8", errors="replace") as f:
                f.write(re.sub(r"\x1b\[[0-9;]*m", "", line) + "\n")
    except OSError:
        pass


def log(msg):
    print(msg, flush=True)
    _file_write(msg)


def tag_of(svc):
    return "%s[%s]%s" % (svc["color"], svc["tag"], C)


def port_in_use(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    ok = s.connect_ex(("127.0.0.1", port)) == 0
    s.close()
    return ok


def pump(svc, stream):
    """子进程输出行 → 加 [tag] 前缀打印到本终端。"""
    tag = tag_of(svc)
    try:
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            log("%s %s" % (tag, line))
    except (ValueError, OSError):
        pass


def spawn(svc):
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(svc["env"])
    try:
        p = subprocess.Popen(
            svc["cmd"], cwd=svc["cwd"], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        log("%s 启动失败：找不到 %s" % (tag_of(svc), svc["cmd"][0]))
        log("%s   源码方式运行请下载本仓库 Release 的 win64.zip（带 exe），或按 README 自行编译；"
            "其余服务照常启动。" % tag_of(svc))
        return
    except OSError as e:
        log("%s 启动失败：%s" % (tag_of(svc), e))
        return
    if JOB_HANDLE:
        import ctypes
        try:
            ctypes.windll.kernel32.AssignProcessToJobObject(JOB_HANDLE, int(p._handle))
        except Exception:
            pass
    with lock:
        procs[svc["tag"]] = p
        started_at[svc["tag"]] = time.time()
    threading.Thread(target=pump, args=(svc, p.stdout), daemon=True).start()
    log("%s 已启动 (pid %s, 端口 %d)" % (tag_of(svc), p.pid, svc["port"]))


def start_service(svc):
    if port_in_use(svc["port"]):
        skipped.add(svc["tag"])
        log("%s 端口 %d 已被占用，跳过启动（占用的可能是没关干净的旧实例：关掉旧的终端窗口再启动本脚本即可；该端口释放后我会自动补位）"
            % (tag_of(svc), svc["port"]))
        return False
    spawn(svc)
    return True


def supervisor():
    """看门狗：意外退出的服务自动重启（受 MAX_RESTARTS 限制）；
    启动时因端口被占而跳过的服务，端口一释放自动补位拉起（旧实例退场即接管）。"""
    while not stop_event.wait(timeout=2.0):
        with lock:
            snapshot = [(svc, procs.get(svc["tag"])) for svc in SERVICES]
        for svc, p in snapshot:
            tag = svc["tag"]
            if p is not None:
                if p.poll() is None:
                    # 稳定跑满 60s 就把重启计数清零：面板里手动重启网关、或偶发崩溃
                    # 只要之后恢复正常，就不会耗尽 MAX_RESTARTS 配额
                    if restarts.get(tag) and time.time() - started_at.get(tag, 0) > 60:
                        restarts[tag] = 0
                    continue
                if stop_event.is_set():
                    continue
                n = restarts.get(tag, 0)
                if n >= MAX_RESTARTS:
                    log("%s 已退出且重试次数用尽（%d 次），不再拉起" % (tag_of(svc), n))
                    with lock:
                        procs[tag] = None
                    continue
                restarts[tag] = n + 1
                log("%s 意外退出，%ds 后第 %d 次自动重启 ..." % (tag_of(svc), int(RESTART_COOLDOWN), n + 1))
                time.sleep(RESTART_COOLDOWN)
                if not stop_event.is_set():
                    start_service(svc)
            elif tag in skipped and not stop_event.is_set():
                if not port_in_use(svc["port"]):
                    skipped.discard(tag)
                    log("%s 端口 %d 已释放，自动补位拉起新实例" % (tag_of(svc), svc["port"]))
                    start_service(svc)


def readiness_report():
    """后台等端口就绪，汇总打印一次。"""
    pending = {s["tag"]: s for s in SERVICES if s["tag"] in procs}
    deadline = time.time() + READY_WAIT
    up = set()
    while time.time() < deadline and len(up) < len(pending):
        for tag, svc in list(pending.items()):
            if tag not in up and port_in_use(svc["port"]):
                up.add(tag)
        if len(up) >= len(pending):
            break
        time.sleep(2)
    lines = []
    for svc in SERVICES:
        if svc["tag"] in pending:
            state = "就绪" if svc["tag"] in up else "未就绪(查日志)"
        else:
            state = "外部运行中/跳过"
        lines.append("  %-8s :%d  %s" % (svc["tag"], svc["port"], state))
    log("\n──── 就绪状态 ────\n" + "\n".join(lines) +
        "\n汇总页: http://127.0.0.1:7871/  （对外调用统一走网关 :7863 + wb2api key）\n"
        "关闭方式：Ctrl+C 或直接关掉本终端窗口，全部服务一起退出。\n")
    if os.environ.get("ALL2API_NO_BROWSER") != "1":
        threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:7871/")).start()


def shutdown():
    stop_event.set()
    with lock:
        plist = [p for p in procs.values() if p is not None]
    for p in plist:
        try:
            p.terminate()
        except OSError:
            pass
    deadline = time.time() + 8
    for p in plist:
        while p.poll() is None and time.time() < deadline:
            time.sleep(0.2)
        if p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass


def main():
    os.system("")  # 让 Windows 控制台启用 ANSI 颜色
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    _preflight()

    log("=" * 62)
    log("  Aggregated 2API Gateway - all services (one terminal)")
    log("   服务     : gw(网关:7863) / trae / loomy / hub")
    log("   API 入口 : http://127.0.0.1:7863  + 网关自己的 api_key")
    log("   模型前缀 : cn:/global: 原生 + trae:/loomy: 旁路")
    log("              + sili:/ali:/ms:/nvidia:/or: 云端")
    log("   汇总页面 : http://127.0.0.1:7871/")
    log("=" * 62)

    for svc in SERVICES:
        start_service(svc)

    threading.Thread(target=supervisor, daemon=True).start()
    threading.Thread(target=readiness_report, daemon=True).start()

    try:
        while True:
            time.sleep(1)
            with lock:
                alive = [p for p in procs.values() if p is not None and p.poll() is None]
            if procs and not alive:
                log("全部服务已退出。")
                break
    except KeyboardInterrupt:
        log("\n收到 Ctrl+C，正在收掉全部服务 ...")
        shutdown()


if __name__ == "__main__":
    main()
