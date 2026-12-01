<div align="center">

# 🛰️ Aggregated 2API Gateway

**一个文件夹 = 完整的多模型 API 网关。双击启动，一个入口，23 个模型前缀。**

[![Platform](https://img.shields.io/badge/platform-Windows%2010%2B-blue)](#开箱即用)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%2B-informational)](https://www.python.org/)
[![Go](https://img.shields.io/badge/go-1.22%2B-informational)](wb2api-gateway)

*OpenAI 兼容 · 账号池调度 · 本地反代 · 19 家云端免费通道聚合 · 每日签到台 · 模型实测验证 · 单终端看门狗*

</div>

---

## 这是什么

把 4 个服务（Go 网关 / TRAE 反代 / Loomy 反代 / 汇总台）并进**同一个终端窗口**跑起来，
对外只暴露**一个 OpenAI 兼容入口**：

```
POST http://127.0.0.1:7863/v1/chat/completions
Authorization: Bearer <网关 api_key>

{ "model": "cn:glm-5.3-flash", "messages": [...] }
```

`model` 一律 `前缀:模型名`，23 个前缀对应 23 条通道，网关统一调度、统一鉴权、统一计费口径：

| 前缀 | 通道 | 类型 |
|---|---|---|
| `cn:` `global:` | wb2api 账号池（多账号轮询 / 冷却 / 断路器 / 自动签到） | 网关原生 |
| `trae:` | TRAE SOLO 反代（Go） | 本地旁路 |
| `loomy:` | 讯飞 Loomy 反代（Python） | 本地旁路 |
| `sili:` `ali:` `ms:` `ncc:` `scnet:` | 硅基流动 / 阿里百炼 / 魔搭 / NCC 云社区 / 超算互联网 | 云端免费 key（国内直连） |
| `zhipu:` `qianfan:` `volc:` `hunyuan:` `xh:` | 智谱 / 百度千帆 / 火山方舟 / 腾讯混元 / 讯飞星火 | 云端免费 key（国内直连） |
| `moonshot:` `minimax:` `deepseek:` | Kimi / MiniMax / DeepSeek 官方 | 云端免费 key（一次性额度，默认收起） |
| `cerebras:` `gemini:` `cf:` | Cerebras / Google AI Studio / Cloudflare Workers AI | 云端免费 key（cf 可直连） |
| `github:` `nvidia:` `or:` | GitHub Models / NVIDIA NIM / OpenRouter | 云端免费 key（**自动代理**） |

配套一个**汇总台**（`http://127.0.0.1:7871/`），9 个页签：

- **服务状态**：网关 / 本地反代 / 国内云端 / 国外云端四组卡片，按「每日回血 → 永久免费 → 一次性」排序，点卡片直达控制台或原版面板
- **数据总览**：账号池健康度、积分余量、**7 天积分到期提醒**、**账号明细表**（昵称已脱敏）、trae/loomy 指标
- **Token 用量**：今天 / 24h / 7 天 / 30 天 / 全部五个窗口，按模型、按通道、按小时看 token 与积分
- **免费额度**：**每日签到台**（WorkBuddy 账号池 + 魔搭 + NCC 三张卡）+ 三档额度清单
- **统一调用**：三种协议的 URL + API Key 一键复制 + 全部前缀速查
- **模型汇总**：只列出「真发过 1 token 请求且能出字」的模型；底部单独列出「没出现在上面的通道」及下一步
- **Key 配置**：19 家云端通道 key 网页直填，原子写 + 自动 `.bak`，一键重启网关生效
- **管理面板**：网关 / TRAE 原版面板 iframe 内嵌，自动带 key，不用再输密码
- **运行日志**：按 `[gw]/[trae]/[loomy]/[hub]` 前缀过滤的合并日志

![汇总页](screenshots/hub-status.png)

![模型汇总页](screenshots/hub-models.png)

---

## 开箱即用

**方式一（推荐）：下载 Release**

1. 到 [Releases](../../releases) 下载 `Aggregated-2API-Gateway-...-win64.zip`，解压到任意目录
2. 双击 **`setup.bat`**（首次约 1 分钟：建 venv + 装依赖 + 自动生成全部配置与互信 key）
3. 双击 **`Aggregated 2API Gateway.bat`** —— 4 个服务并进一个终端
4. 打开 `http://127.0.0.1:7871/` → 「🔑 Key 配置」粘贴各家免费 key → 点「⟳ 重启网关生效」→ 完成

**方式二：源码运行**

```bat
git clone https://github.com/yuechuya/Aggregated-2API-Gateway.git
cd Aggregated-2API-Gateway
setup.bat
```

源码方式没有编译好的 exe，`all2api.py` 启动时会明确提示缺哪些二进制：
网关用 `go build ./cmd/server`（见 [wb2api-gateway/README](wb2api-gateway/README.md)）、trae2api 同理；
Loomy 与汇总台是纯 Python 源码直接跑。

> 环境要求：Windows 10/11、[Python 3.9+](https://www.python.org/downloads/)（勾选 Add to PATH）。
> 海外五条通道（`cerebras:` `gemini:` `github:` `nvidia:` `or:`）用 `"proxy": "auto"`：启动时自动探测本机 Clash 端口（7897/7890/7891/10808/1080/20171），
> 探到就走、探不到就直连，**只影响这几条前缀**，不写系统代理、不影响其它通道与其它软件。

---

## 每日签到台（免费额度能不能持续，全看这里）

「免费额度」页顶部并排三张卡，把每天要拿的额度一次说清：

| 卡 | 谁在签 | 怎么签 | 看什么 |
|---|---|---|---|
| **WorkBuddy 账号池** | 网关 cn 域账号 | 看门狗在跑就 **09:00 / 21:00 自动签**；漏了可点「一键全部签到」 | 今日已签 X/Y、账号可用、总积分、7 天内到期、9 个账号明细 |
| **魔搭 ModelScope** | ms- 令牌 | **00:05 自动领** + 页面「立即领取」（幂等） | 今日到账 / 可用余额 / 今日消耗 / 今日明细 |
| **NCC 云社区** | 手动 | **必须退出再重新登录** nccsec.cn 才发 50 积分 | 「检测今日是否到账」按钮（真发一条小请求确认） |

- 三档额度清单：**⏱ 每日回血 9 家** / **♾ 永久免费 4 家** / **⏳ 一次性**（默认只显示已配 key 的，未配的收起）
- WorkBuddy 卡片与「数据总览」都提供账号明细：域 / 积分 / 今日签到 / 状态 / 最近成功；`global` 域、企业版、禁用号会标「不参与」
- 7 天内有积分到期时，「数据总览」会橙色提醒——优先消耗快到期的号，别让它白过期

---

## 模型实测验证（为什么列表里的名字都能直接调）

上游 `/v1/models` 是自报目录——key 无效、无权限、模型下线、免费额度耗尽时列表照样有它。
本项目的汇总页只信实测：

- **逐模型真发 1 个 token** 的请求，能出字才进「可用」清单；未通过 / 未验证一律不列出
- **点击才验证**：不点按钮就零请求，只显示上次落盘结果；顶部会标「结果距今几小时」，超过 12 小时提醒刷新
- **没出现的通道单独列表**：是「没填 key」还是「填了但没验证」写得很清楚，后者直接给「验证这条通道」按钮
- **确定性失败缓存 6h**：没权限 / 下线 / 欠费这类结论短期复用，不重复烧额度、不触发上游断路器
- **池级故障识别**：账号池整体冷却时不算模型失败，等 10/20/30s 重试，不行就整通道跳过
- **慢速补齐**：被限流跳过的模型以「一次一个、间隔 10s」的节奏后台补验，清单实时变长
- **换 key 自动作废旧结论**：Key 配置页保存新 key 后，该通道旧的失败缓存立即失效

> 所以「模型汇总页没更新」通常只有两种原因：① 该通道没填 key（不会出现在 `/v1/models`）；② 填了 key 但没跑验证。页面底部现在会直接指出来。

---

## 特性

- **单终端全家桶**：彩色前缀区分 `[gw]/[trae]/[loomy]/[hub]`，Ctrl+C 或关窗一次收干净
- **不残留进程**：子进程全部挂进 Windows Job Object（KILL_ON_JOB_CLOSE），内核保证无孤儿
- **看门狗自愈**：服务崩溃自动重启（稳定 60s 后计数清零）；端口被占自动补位
- **首启零配置**：`provision.py` 自动生成网关 api_key、trae 互信 key、loomy key 与面板密码（只落盘，不进 git）
- **统一调度**：所有前缀共用一个入口一把 key；`/v1/chat/completions`、`/v1/messages`、`/v1/responses` 三协议
- **账号池工程**：多账号轮询、冷却/断路器/降级、自动签到与余额刷新、积分到期优先路由
- **key 网页直填**：云端通道 key 在汇总页粘贴保存（原子写 + 自动 .bak），一键重启网关生效
- **非标路径适配**：`api_path` 支持 Gemini `/v1beta/openai`、智谱 `/api/paas/v4`、千帆 `/v2`、火山 `/api/v3`、GitHub `/`
- **日志轮转**：合并日志 2MB 自动归档 `.old`，不撑爆磁盘

## 统一调用示例

```bash
curl http://127.0.0.1:7863/v1/chat/completions \
  -H "Authorization: Bearer <网关 api_key>" \
  -H "Content-Type: application/json" \
  -d '{"model": "ms:deepseek-ai/DeepSeek-V4.1-Flash-1017", "messages": [{"role": "user", "content": "你好"}]}'
```

```python
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:7863/v1", api_key="<网关 api_key>")
resp = client.chat.completions.create(
    model="sili:deepseek-ai/DeepSeek-V4",
    messages=[{"role": "user", "content": "你好"}],
)
print(resp.choices[0].message.content)
```

模型名从汇总页「模型汇总」区点名字即可复制完整 `前缀:模型名`。

---

## 目录结构

```
Aggregated-2API-Gateway/
├─ setup.bat                  首次准备（venv + 依赖 + provision）
├─ Aggregated 2API Gateway.bat   双击启动 / Ctrl+C 停止
├─ all2api.py                 单终端合并启动器 + 看门狗
├─ requirements.txt           Python 依赖（共 4 个包）
├─ scripts/provision.py       首启配置与互信 key 生成
├─ wb2api-gateway/            Go 网关（统一入口 :7863，账号池 + forward 转发）
├─ trae2api-src/              TRAE 反代（:7867，Go）
├─ upstream-src/loomy2api-next/  Loomy 反代（:7870，Python）
├─ forward-hub/               汇总台（:7871，FastAPI + 单页前端）
└─ screenshots/               页面截图
```

**哪些文件含 key、不进 git**：`config.json`、`hub.json`、`trae.key`、两个反代的运行配置、
所有 `auths/`（账号登录态）、`verified.json`（含模型验证缓存）——`.gitignore` 已全部排除，仓库里只有 `*.example.json`。

## 文档

- [使用说明.md](使用说明.md) —— 完整上手手册（前缀表 / 面板 / 签到台 / 日常操作 / 排障速查）
- [免费平台接入指南.md](免费平台接入指南.md) —— 19 家云端通道的注册地址、key 位置、额度与模型名
- [wb2api-gateway/README.md](wb2api-gateway/README.md) —— 网关本体细节（账号池机制、配置项）

## FAQ

<details>
<summary><b>cn:/global: 的模型列表是空的？</b></summary>

网关账号池还没有账号。打开汇总页 → 网关面板 → 登录 wb2api 账号（支持多账号，自动签到/保活）。
</details>

<details>
<summary><b>trae: 返回 no_healthy_account？</b></summary>

trae 池里没账号：汇总页 → trae 面板 →「添加账号（TRAE 登录）」手机号登录一次。API Key 已由汇总台自动注入。
</details>

<details>
<summary><b>nvidia:/or:/cerebras:/gemini:/github: 全部 502？</b></summary>

这几家用 `proxy: auto`：本机没探到 Clash（7897/7890/7891/10808/1080/20171 都不通）会直连，
直连被墙就是 502。要么开 Clash，要么把 `proxy` 写成固定地址如 `http://127.0.0.1:7897`。
</details>

<details>
<summary><b>模型汇总里没看到某家通道？</b></summary>

先看页面底部「没出现在上面的通道」表：
- 写「网关里没填 key」→ 去「Key 配置」页填；
- 写「已配 key，但还没跑过验证」→ 点旁边的「验证这条通道」；
- 已经在上面的通道但 0 个可用 → 展开「未通过」看原因（key 无效 / 无权限 / 额度用完 / 模型下线）。
</details>

<details>
<summary><b>NCC 调不通、报 402 insufficient_quota？</b></summary>

不是 key 失效，是当天 50 积分还没领。去 nccsec.cn **退出再重新登录**一次，积分自动到账；
也可以在「免费额度」页点「检测今日是否到账」确认。
</details>

<details>
<summary><b>端口被占用？</b></summary>

四个端口：7863（网关）/ 7867（trae）/ 7870（loomy）/ 7871（汇总台）。启动时被占的服务会跳过并提示；
关掉占用进程后看门狗会自动补位。要改端口：改 `all2api.py` 的 SERVICES、`hub.json` 的 base/listen、
`wb2api-gateway/config.json` 的 listen 三处保持一致。
</details>

## 免责声明

本项目仅为**个人本地自动化与协议学习**用途的聚合工具，不内置任何账号与凭据；
TRAE / 讯飞 Loomy / wb2api / 各云端平台均为其所有方的服务，请遵守对应平台的服务条款，
账号风险与使用后果自负。请勿用于任何商业或违法用途。

## 许可证与致谢

[MIT](LICENSE)。聚合本体之外，以下上游项目让这个聚合成为可能，各自在其目录内保留 MIT LICENSE：

- [wb2api-gateway](wb2api-gateway/) —— Sliverkiss 原版 workbuddy2api → linguo2625469 panel fork → 多协议网关 fork
- [Trae2API](trae2api-src/) —— connectedGraph
- [Loomy2API](upstream-src/loomy2api-next/) —— Loomy2API contributors
