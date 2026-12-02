package server

// forward.go 通用前缀反代通道（2026-11 合入）。
//
// 设计：trae2api / doubao2api / chat2api / loomy2api 等旁路反代服务都是 OpenAI
// 兼容端点，但各自绑定不同上游、账号池互不相通，代码级合并等于重写；故采用
// 「独立进程 + 网关按模型前缀转发」的合并方式：model 带 "<prefix>:" 的
// /v1/chat/completions 请求整体转交给对应服务实例，其余零改动。
//
// 与既有 cn:/global: realm 前缀体系同构：<prefix>: 不进本网关的选号/冷却/记账
// 管线（各服务自带账号池与治理）。/v1/messages（anthropic）入站不支持前缀
// 转发（旁路服务只认 OpenAI 协议）。前缀表来自 config.forward，键即前缀名
//（小写字母/数字/连字符，不得为 cn/global，改动需重启）。

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/yuechuya/WorkBuddy2API-Gateway/internal/usage"
)

// ForwardTarget 一个旁路反代服务的描述（config.forward 的值）。
type ForwardTarget struct {
	// Prefix 转发表键（trae/loomy/sili/...），用量账本按它记 realm；空 = 旧装配，不记账。
	Prefix string
	// BaseURL 服务实例地址，形如 "http://127.0.0.1:7867"（无尾斜杠）。
	BaseURL string
	// APIKey 服务的 API key；空 = 不带 Authorization（服务未设 key 时）。
	APIKey string
	// APIKeyFile 从文件动态读 key（如 opencode 的 auth.json）。非空时优先于 APIKey：
	// 每次出站读一次（带 mtime 缓存），用户在上游客户端重新登录后网关无需重启。
	APIKeyFile string
	// APIKeyJSONPath APIKeyFile 是 JSON 时的取值路径，点号分隔（如 "opencode.key"）；
	// 空 = 整个文件内容（去首尾空白）就是 key。
	APIKeyJSONPath string
	// PathPrefix URL 路径密钥前缀（chat2api 的 API_PREFIX 模式）：非空时出站路径
	// 变为 "/<path_prefix>/v1/..."。适合用路径段做鉴权的服务；普通 Bearer 服务留空。
	PathPrefix string
	// APIPath OpenAI 兼容段的路径（默认 "/v1"）。用于非标兼容端点：
	// Google AI Studio 是 "/v1beta/openai"，Cloudflare Workers AI 用 "/v1"（base 到 /ai）。
	APIPath string
	// Models 静态模型名（不带前缀）。给没有 /v1/models 的上游兜底：
	// 讯飞 Spark X 只有 /x2/chat/completions、GitHub Models 的目录不是 JSON，
	// 拉不到目录时用这份清单让 /v1/models 里能看到可调的模型。
	Models []string
	// UserAgent 出站 User-Agent；空 = 交给 Go 默认（Go-http-client/1.1）。
	// 有些上游（OpenCode Zen 走 Cloudflare）会对非客户端 UA 直接回 403 1010，
	// 这时把这里写成官方客户端的 UA 即可稳定通过。
	UserAgent string
	// Client 出站 HTTP 客户端；SSE 场景不得设整体 Timeout（流由请求 ctx 生命周期控制）。
	// 配置了 proxy 的目标在装配期（main.go）持有带代理 Transport 的专属 Client。
	Client *http.Client
}

// ResolveAPIKey 返回出站 Authorization 用的 key。
//
// 手填的 api_key 优先：写了就用写的，不再被文件里的旧 key 盖掉。
// api_key 为空时才读 api_key_file，并按 (path, mtime, size) 缓存解析结果，
// 文件变了立即重读——opencode 这类客户端把 key 写在 ~/.local/share/opencode/auth.json，
// 用户在客户端重新登录后网关不用重启也能用上新 key。
func (t *ForwardTarget) ResolveAPIKey() string {
	static := strings.TrimSpace(t.APIKey)
	if t.APIKeyFile == "" || static != "" {
		return static
	}
	p := expandHome(t.APIKeyFile)
	st, err := os.Stat(p)
	if err != nil {
		return static
	}
	apiKeyCacheMu.Lock()
	defer apiKeyCacheMu.Unlock()
	if e, ok := apiKeyCache[p]; ok && e.mod.Equal(st.ModTime()) && e.size == st.Size() {
		if e.key != "" {
			return e.key
		}
		return static
	}
	key := readKeyFromFile(p, t.APIKeyJSONPath)
	apiKeyCache[p] = apiKeyEntry{key: key, mod: st.ModTime(), size: st.Size()}
	if key == "" {
		return static
	}
	return key
}

type apiKeyEntry struct {
	key  string
	mod  time.Time
	size int64
}

var (
	apiKeyCacheMu sync.Mutex
	apiKeyCache   = map[string]apiKeyEntry{}
)

// expandHome 展开 ~ 与 ~/ 前缀（Windows 下用 USERPROFILE）。
func expandHome(p string) string {
	p = strings.TrimSpace(p)
	if p == "~" {
		if h, err := os.UserHomeDir(); err == nil {
			return h
		}
		return p
	}
	if strings.HasPrefix(p, "~/") || strings.HasPrefix(p, `~\`) {
		if h, err := os.UserHomeDir(); err == nil {
			return filepath.Join(h, p[2:])
		}
	}
	return os.ExpandEnv(p)
}

// readKeyFromFile 读 key 文件；jsonPath 非空时按点号路径取字符串字段。
func readKeyFromFile(p, jsonPath string) string {
	raw, err := os.ReadFile(p)
	if err != nil {
		return ""
	}
	if jsonPath == "" {
		return strings.TrimSpace(string(raw))
	}
	var v any
	if json.Unmarshal(raw, &v) != nil {
		return ""
	}
	cur := v
	for _, seg := range strings.Split(jsonPath, ".") {
		m, ok := cur.(map[string]any)
		if !ok {
			return ""
		}
		cur, ok = m[seg]
		if !ok {
			return ""
		}
	}
	s, _ := cur.(string)
	return strings.TrimSpace(s)
}

// joinForwardPath 拼 BaseURL + [PathPrefix] + path。
func joinForwardPath(t *ForwardTarget, path string) string {
	base := strings.TrimRight(t.BaseURL, "/")
	if t.PathPrefix != "" {
		base += "/" + strings.Trim(t.PathPrefix, "/")
	}
	return base + path
}

// apiBase 返回 OpenAI 兼容段前缀（默认 /v1，可被 config.forward.<prefix>.api_path 覆盖）。
// 配成 "/" 表示兼容段直接在 base 根上（如 GitHub Models 的 /inference/chat/completions）。
func apiBase(t *ForwardTarget) string {
	p := strings.TrimSpace(t.APIPath)
	if p == "" {
		return "/v1"
	}
	if p == "/" {
		return ""
	}
	p = strings.TrimRight(p, "/")
	if !strings.HasPrefix(p, "/") {
		p = "/" + p
	}
	return p
}

// forwardModelName 解析 "<prefix>:<bare>"；前缀在转发表中时返回 (target, bare, true)。
// 前缀匹配全表精确键（大小写敏感，与 cn:/global: 同风格）。
func (h *Handler) forwardModelName(model string) (*ForwardTarget, string, bool) {
	idx := strings.IndexByte(model, ':')
	if idx < 0 {
		return nil, model, false
	}
	prefix, bare := model[:idx], model[idx+1:]
	if h.cfg.Forwards == nil {
		return nil, model, false
	}
	if t, ok := h.cfg.Forwards[prefix]; ok {
		return t, bare, true
	}
	return nil, model, false
}

// forwardPrefixes 返回当前转发表键的稳定排序（/v1/models 合并顺序可复现）。
func (h *Handler) forwardPrefixes() []string {
	if h.cfg.Forwards == nil {
		return nil
	}
	out := make([]string, 0, len(h.cfg.Forwards))
	for k := range h.cfg.Forwards {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// forwardChat 把 OpenAI chat/completions 请求体转发给旁路服务，响应全量透传
// （含 SSE 流式：按块 flush）。model 字段重写为剥掉前缀的裸名——前缀是网关侧
// 路由协议，旁路服务只认裸名。
func (h *Handler) forwardChat(w http.ResponseWriter, r *http.Request, body []byte, t *ForwardTarget, bareModel string) {
	if t == nil || t.BaseURL == "" {
		writeOpenAIError(w, http.StatusNotImplemented, "forward_disabled",
			"forward target has no base_url (check config.forward)")
		return
	}

	// 重写 body.model 为裸名；其余字段（messages/stream/tools/temperature…）逐字保留。
	var payload map[string]any
	if err := json.Unmarshal(body, &payload); err != nil {
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "body is not valid JSON: "+err.Error())
		return
	}
	payload["model"] = bareModel
	out, err := json.Marshal(payload)
	if err != nil {
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "re-encode body: "+err.Error())
		return
	}

	target := joinForwardPath(t, apiBase(t)+"/chat/completions")
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, target, bytes.NewReader(out))
	if err != nil {
		writeOpenAIError(w, http.StatusBadGateway, "forward_request", "build request: "+err.Error())
		return
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", r.Header.Get("Accept"))
	if t.UserAgent != "" {
		req.Header.Set("User-Agent", t.UserAgent)
	}
	if k := t.ResolveAPIKey(); k != "" {
		req.Header.Set("Authorization", "Bearer "+k)
	}

	client := t.Client
	if client == nil {
		client = http.DefaultClient
	}
	resp, err := client.Do(req)
	if err != nil {
		writeOpenAIError(w, http.StatusBadGateway, "forward_unreachable",
			"service at "+t.BaseURL+" unreachable: "+err.Error())
		return
	}
	defer resp.Body.Close()

	// 响应透传：状态码 + Content-Type 原样回写；SSE 按块 flush 保证流式语义。
	for k, vs := range resp.Header {
		if strings.EqualFold(k, "Content-Length") || strings.EqualFold(k, "Connection") {
			continue // 长度由透传过程自然决定；连接语义由本网关接管
		}
		for _, v := range vs {
			w.Header().Add(k, v)
		}
	}
	w.WriteHeader(resp.StatusCode)
	flusher, _ := w.(http.Flusher)
	started := time.Now()
	isSSE := strings.Contains(strings.ToLower(resp.Header.Get("Content-Type")), "text/event-stream")
	var lastUsageChunk []byte // 流式：最后一个含 "usage" 的完整 SSE 行；非流式：整个响应体
	if isSSE {
		buf := make([]byte, 32*1024)
		var lineBuf []byte // 行重组缓冲：usage 帧可能被读块边界切开，按 \n 拼出完整行再解析
		var lastUsageLine []byte
		for {
			n, rerr := resp.Body.Read(buf)
			if n > 0 {
				chunk := buf[:n]
				if _, werr := w.Write(chunk); werr != nil {
					return // 客户端断开：取消 ctx 即断上游
				}
				if flusher != nil {
					flusher.Flush()
				}
				lineBuf = append(lineBuf, chunk...)
				for {
					idx := bytes.IndexByte(lineBuf, '\n')
					if idx < 0 {
						break
					}
					line := lineBuf[:idx]
					if bytes.Contains(line, []byte(`"usage"`)) {
						lastUsageLine = append(lastUsageLine[:0], line...)
					}
					lineBuf = append(lineBuf[:0], lineBuf[idx+1:]...)
				}
				if len(lineBuf) > 128*1024 { // 防御：畸形超长行直接丢弃，不拖内存
					lineBuf = lineBuf[:0]
				}
			}
			if rerr != nil {
				break // io.EOF 正常结束；其余错误（上游中断）同样终止透传
			}
		}
		lastUsageChunk = lastUsageLine
	} else {
		// 非流式：一次性读完（OpenAI 兼容端点的 JSON 响应），透传给客户端的同时留底解析。
		body, rerr := io.ReadAll(resp.Body)
		if len(body) > 0 {
			if _, werr := w.Write(body); werr != nil {
				return
			}
			if flusher != nil {
				flusher.Flush()
			}
			lastUsageChunk = body
		}
		_ = rerr // 读失败时透传已尽力；记账按已有内容判定
	}

	// 用量记账：forward 通道与 cn:/global: 同账本（realm=前缀，uid=forward），
	// 汇总页「Token 用量」因此能覆盖全部调用过的通道。失败（>=400）也计入请求数。
	h.recordForwardUsage(t, bareModel, resp.StatusCode, started, lastUsageChunk, isSSE)
}

// recordForwardUsage 把一次 forward 转发请求记入用量账本。
// ok 口径与主链路一致：状态码 <400 记成功（即使上游没回 usage——旁路服务可能
// 不带 token 统计，此时只有请求/延迟维度）；>=400 记一次失败。
func (h *Handler) recordForwardUsage(t *ForwardTarget, bareModel string, status int,
	started time.Time, chunk []byte, isSSE bool) {
	if h.cfg.Usage == nil || t == nil {
		return
	}
	latency := time.Since(started)
	latencyMs := latency.Milliseconds()
	if latencyMs < 1 {
		latencyMs = 1
	}
	d := usage.Delta{LatencyMs: latencyMs, HasLatency: true}
	found := extractForwardUsage(chunk, isSSE, &d)
	if found && d.HasCompletion && d.CompletionTokens > 0 {
		if tps, ok := tokensPerSecond(d.CompletionTokens, latency, 0); ok {
			d.TokensPerSecond = tps
			d.HasTPS = true
		}
	}
	h.cfg.Usage.Add(time.Now(), t.Prefix, "forward", bareModel, d,
		status < 400)
}

// extractForwardUsage 从响应内容提取 usage 三元组。
// 非流式：整个 JSON body；流式（SSE）：逐行找最后一个带 "usage" 的 data 帧。
func extractForwardUsage(chunk []byte, isSSE bool, d *usage.Delta) bool {
	if len(chunk) == 0 {
		return false
	}
	type usageObj struct {
		Usage *struct {
			PromptTokens     *int64 `json:"prompt_tokens"`
			CompletionTokens *int64 `json:"completion_tokens"`
			TotalTokens      *int64 `json:"total_tokens"`
		} `json:"usage"`
	}
	scan := func(payload []byte) bool {
		var o usageObj
		if json.Unmarshal(payload, &o) != nil || o.Usage == nil {
			return false
		}
		u := o.Usage
		if u.PromptTokens != nil {
			d.PromptTokens, d.HasPromptTokens = *u.PromptTokens, true
		}
		if u.CompletionTokens != nil {
			d.CompletionTokens, d.HasCompletion = *u.CompletionTokens, true
		}
		if u.TotalTokens != nil {
			d.TotalTokens, d.HasTotal = *u.TotalTokens, true
		}
		return d.HasPromptTokens || d.HasCompletion || d.HasTotal
	}
	if !isSSE {
		return scan(chunk)
	}
	found := false
	for _, line := range bytes.Split(chunk, []byte("\n")) {
		line = bytes.TrimSpace(line)
		if !bytes.HasPrefix(line, []byte("data:")) {
			continue
		}
		payload := bytes.TrimSpace(bytes.TrimPrefix(line, []byte("data:")))
		if bytes.Equal(payload, []byte("[DONE]")) || !bytes.Contains(payload, []byte(`"usage"`)) {
			continue
		}
		if scan(payload) {
			found = true
		}
	}
	return found
}

// forwardModelsCache 每个前缀的模型列表短缓存：/v1/models 每次都打旁路服务会
// 拖慢模型列表响应；30s TTL 足够面板/客户端轮询用，实例重启也能很快收敛。
type forwardModelsCache struct {
	mu    sync.Mutex
	until map[string]time.Time
	ids   map[string][]string
	err   map[string]bool
}

var fwdCache forwardModelsCache

// forwardModelIDs 拉取某前缀旁路服务的 /v1/models，id 加前缀返回。
// 失败返回 nil（调用方静默跳过：实例没起/没配时模型列表照常出，只少该段）。
func (h *Handler) forwardModelIDs(ctx context.Context, prefix string) []string {
	t := h.cfg.Forwards[prefix]
	if t == nil || t.BaseURL == "" {
		return nil
	}
	// 静态清单先行：上游没有 OpenAI 风格 /v1/models（讯飞 Spark X、GitHub Models 等）
	// 时，靠 config.forward.<prefix>.models 让模型名可见。
	static := make([]string, 0, len(t.Models))
	for _, m := range t.Models {
		if m = strings.TrimSpace(m); m != "" {
			static = append(static, prefix+":"+m)
		}
	}
	merge := func(ids []string) []string {
		if len(static) == 0 {
			return ids
		}
		seen := make(map[string]bool, len(ids)+len(static))
		out := make([]string, 0, len(ids)+len(static))
		for _, id := range append(append([]string{}, static...), ids...) {
			if !seen[id] {
				seen[id] = true
				out = append(out, id)
			}
		}
		return out
	}
	fwdCache.mu.Lock()
	if fwdCache.until == nil {
		fwdCache.until, fwdCache.ids, fwdCache.err = map[string]time.Time{}, map[string][]string{}, map[string]bool{}
	}
	if now := time.Now(); now.Before(fwdCache.until[prefix]) {
		ids, hadErr := fwdCache.ids[prefix], fwdCache.err[prefix]
		fwdCache.mu.Unlock()
		if hadErr {
			return merge(nil)
		}
		return merge(ids)
	}
	fwdCache.mu.Unlock()

	ids, err := h.fetchForwardModels(ctx, prefix, t)
	fwdCache.mu.Lock()
	fwdCache.until[prefix] = time.Now().Add(30 * time.Second)
	if err != nil {
		fwdCache.ids[prefix], fwdCache.err[prefix] = nil, true
	} else {
		fwdCache.ids[prefix], fwdCache.err[prefix] = ids, false
	}
	fwdCache.mu.Unlock()
	if err != nil {
		return merge(nil)
	}
	return merge(ids)
}

func (h *Handler) fetchForwardModels(ctx context.Context, prefix string, t *ForwardTarget) ([]string, error) {
	target := joinForwardPath(t, apiBase(t)+"/models")
	do := func(withAuth bool) (*http.Response, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
		if err != nil {
			return nil, err
		}
		if withAuth {
			if k := t.ResolveAPIKey(); k != "" {
				req.Header.Set("Authorization", "Bearer "+k)
			}
		}
		if t.UserAgent != "" {
			req.Header.Set("User-Agent", t.UserAgent)
		}
		var transport http.RoundTripper
		if t.Client != nil {
			transport = t.Client.Transport
		}
		client := &http.Client{Timeout: 10 * time.Second, Transport: transport}
		return client.Do(req)
	}
	resp, err := do(true)
	if err != nil {
		return nil, err
	}
	// 有些服务（OpenCode Zen）的模型目录匿名可读、但带**过期** key 反而 401——
	// 带 key 被拒时退回匿名再试一次。只作用于只读的模型列表，不影响推理鉴权。
	if resp.StatusCode == http.StatusUnauthorized && t.ResolveAPIKey() != "" {
		resp.Body.Close()
		if resp, err = do(false); err != nil {
			return nil, err
		}
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, io.EOF // 非 200 一律按不可用处理，不区分细节（模型列表不需要）
	}
	var parsed struct {
		Data []struct {
			ID string `json:"id"`
		} `json:"data"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&parsed); err != nil {
		return nil, err
	}
	ids := make([]string, 0, len(parsed.Data))
	for _, m := range parsed.Data {
		if m.ID == "" {
			continue
		}
		ids = append(ids, prefix+":"+m.ID)
	}
	return ids, nil
}
