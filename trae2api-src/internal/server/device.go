// device.go 签到设备号管理。
//
// 背景（实测确认）：checkin_credits/claim 校验 X-Device-Id，必须是 TRAE 客户端
// 真实注册过的设备号；自造的 16 位数字一律返回 9074「当前参与用户太多」（文案误导）。
// 设备号是**机器级**的：同一台机器换 profile 启动，号码不变。
//
// 本机客户端把注册设备号明文写在 storage.json 的键名里：
//
//	"iCubeAuthInfo://icube-dc:<16位数字>": "<加密信封>"
//
// 因此无需解密即可读出真实设备号，供账号写入。
package server

import (
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"trae2api/internal/auth"
)

var deviceIDRe = regexp.MustCompile(`^\d{16}$`)

const icubeDeviceKeyPrefix = "iCubeAuthInfo://icube-dc:"

// localStorageCandidates 常见客户端 storage.json 位置（Windows / macOS / Linux）。
func localStorageCandidates() []string {
	var out []string
	if ad := os.Getenv("APPDATA"); ad != "" {
		for _, name := range []string{"Trae CN", "TRAE SOLO CN", "Trae", "TRAE SOLO"} {
			out = append(out, filepath.Join(ad, name, "User", "globalStorage", "storage.json"))
		}
	}
	if la := os.Getenv("LOCALAPPDATA"); la != "" {
		for _, name := range []string{"Trae CN", "TRAE SOLO CN"} {
			out = append(out, filepath.Join(la, "Programs", name, "User", "globalStorage", "storage.json"))
		}
	}
	if up := os.Getenv("USERPROFILE"); up != "" {
		for _, name := range []string{".trae-cn", ".trae"} {
			out = append(out, filepath.Join(up, name, "User", "globalStorage", "storage.json"))
		}
	}
	if home, err := os.UserHomeDir(); err == nil {
		out = append(out,
			filepath.Join(home, "Library", "Application Support", "Trae CN", "User", "globalStorage", "storage.json"),
			filepath.Join(home, ".config", "Trae CN", "User", "globalStorage", "storage.json"),
		)
	}
	return out
}

// detectLocalDeviceIDs 扫描本机客户端 storage.json，返回真实注册设备号与来源文件。
func detectLocalDeviceIDs() (ids []string, source string) {
	seen := map[string]bool{}
	for _, p := range localStorageCandidates() {
		raw, err := os.ReadFile(p)
		if err != nil {
			continue
		}
		var m map[string]json.RawMessage
		if json.Unmarshal(raw, &m) != nil {
			continue
		}
		var found []string
		for k := range m {
			if !strings.HasPrefix(k, icubeDeviceKeyPrefix) {
				continue
			}
			id := strings.TrimSpace(strings.TrimPrefix(k, icubeDeviceKeyPrefix))
			if deviceIDRe.MatchString(id) && !seen[id] {
				seen[id] = true
				found = append(found, id)
			}
		}
		if len(found) > 0 {
			return found, p
		}
	}
	return nil, ""
}

// adminLocalDevice GET /admin/api/device/local —— 读本机客户端已注册的设备号。
func (h *Handler) adminLocalDevice(w http.ResponseWriter, r *http.Request) {
	ids, source := detectLocalDeviceIDs()
	if len(ids) == 0 {
		writeJSON(w, http.StatusOK, map[string]any{
			"found": false,
			"hint":  "本机没找到 TRAE 客户端注册记录。请先安装 TRAE CN 客户端并登录过一次，再回来读取。",
		})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"found":      true,
		"device_id":  ids[0],
		"device_ids": ids,
		"source":     source,
		"note":       "签到额度按设备计：一台设备一天只能签一个账号",
	})
}

// adminSetDevice POST /admin/api/accounts/{uid}/device {"device_id":"..."}
func (h *Handler) adminSetDevice(w http.ResponseWriter, r *http.Request) {
	uid := r.PathValue("uid")
	var req struct {
		DeviceID string `json:"device_id"`
	}
	if err := decodeBody(w, r, &req); err != nil {
		return
	}
	id := strings.TrimSpace(req.DeviceID)
	if !deviceIDRe.MatchString(id) {
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request",
			"device_id 必须是 16 位纯数字（TRAE 客户端真实注册的设备号）")
		return
	}
	a := h.cfg.Pool.AuthByUID(uid)
	if a == nil {
		writeOpenAIError(w, http.StatusNotFound, "not_found", "account not found")
		return
	}
	a.Lock()
	a.DeviceID = id
	if a.FilePath == "" {
		a.FilePath = auth.FilePathFor(h.cfg.AuthDir, uid)
	}
	a.Unlock()
	if err := a.SaveAtomic(); err != nil {
		writeOpenAIError(w, http.StatusInternalServerError, "save_failed", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "uid": uid, "device_id": id})
}
