// 管理面板（/admin）：只读查询，无鉴权（本地面板）；CLI 操作留待开发。
package server

import (
	_ "embed"
	"errors"
	"net/http"
	"sync"
	"time"

	"trae2api/internal/pool"
	"trae2api/internal/upstream"
)

//go:embed admin.html
var adminPageHTML []byte

// adminPage 返回内嵌 HTML 面板（深色简洁风，无外部依赖）。
func (h *Handler) adminPage(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	_, _ = w.Write(adminPageHTML)
}

// adminCredits 查询全部账号的实时额度 + 签到状态（并发拉取上游）。
func (h *Handler) adminCredits(w http.ResponseWriter, r *http.Request) {
	type acct struct {
		UID            string  `json:"uid"`
		Nickname       string  `json:"nickname"`
		Remain         int64   `json:"remain"`
		Limit          int64   `json:"limit"`
		Used           int64   `json:"used"`
		Packs          int     `json:"packs"`
		WorkCredits    float64 `json:"work_credits"`
		CheckedIn      bool    `json:"checked_in"`
		CheckinCredits int64   `json:"checkin_credits"`
		CheckinEnable  bool    `json:"checkin_enable"`
		Cooling        bool    `json:"cooling"`
		WorkCooling    bool    `json:"work_cooling"`
		Disabled       bool    `json:"disabled"`
		Error          string  `json:"error,omitempty"`
	}

	st := h.cfg.Pool.List()
	out := make([]acct, len(st))
	var wg sync.WaitGroup
	for i, s := range st {
		wg.Add(1)
		go func(i int, s pool.Status) {
			defer wg.Done()
			a := h.cfg.Pool.AuthByUID(s.UID)
			if a == nil {
				out[i] = acct{UID: s.UID, Nickname: s.Nickname, Error: "no auth found"}
				return
			}
			var ac acct
			ac.UID = s.UID
			ac.Nickname = s.Nickname
			ac.Cooling = s.Cooling
			ac.WorkCooling = s.WorkCooling
			ac.WorkCredits = s.WorkCredits
			ac.Disabled = s.Disabled
			remain, limit, used, packs, err := h.cfg.Upstream.EntUsage(a)
			if err != nil {
				ac.Error = "ent_usage: " + err.Error()
			} else {
				ac.Remain, ac.Limit, ac.Used, ac.Packs = remain, limit, used, packs
			}
			checkedIn, credits, enable, cerr := h.cfg.Upstream.CheckinStatus(a)
			if cerr != nil {
				if ac.Error != "" {
					ac.Error += "; "
				}
				ac.Error += "checkin: " + cerr.Error()
			} else {
				ac.CheckedIn, ac.CheckinCredits, ac.CheckinEnable = checkedIn, credits, enable
			}
			if h.cfg.WorkClient != nil && h.cfg.WorkMode != upstream.WorkModeDisabled {
				if snap, werr := h.cfg.WorkClient.ProbeCredits(r.Context(), a); werr == nil {
					ac.WorkCredits = snap.WorkCredits
					h.cfg.Pool.SetWorkCredits(s.UID, snap.WorkCredits)
				}
			}
			out[i] = ac
		}(i, s)
	}
	wg.Wait()

	writeJSON(w, http.StatusOK, map[string]any{
		"fetched_at": time.Now().Format("2006-01-02 15:04:05"),
		"accounts":   out,
	})
}

// adminCheckin POST /admin/api/checkin：手动触发一次全账号签到 + 积分刷新 + 冷却解冻。
// 语义与 scheduler.RunCheckinNow 一致：已签到/签到禁用的账号不发请求，禁用的跳过。
func (h *Handler) adminCheckin(w http.ResponseWriter, r *http.Request) {
	type acct struct {
		UID            string `json:"uid"`
		Nickname       string `json:"nickname"`
		Action         string `json:"action"` // checked_in | already | checkin_disabled | disabled | skipped | error
		Detail         string `json:"detail,omitempty"`
		Remain         int64  `json:"remain"`
		CheckinCredits int64  `json:"checkin_credits"`
		CheckedIn      bool   `json:"checked_in"`
	}

	st := h.cfg.Pool.List()
	out := make([]acct, len(st))
	var newly int

	// 串行执行：上游对同 IP 并发签到会返回 9074 限流，逐个来更稳。
	for i, s := range st {
		a := acct{UID: s.UID, Nickname: s.Nickname}
		if s.Disabled {
			a.Action = "disabled"
			out[i] = a
			continue
		}
		auth := h.cfg.Pool.AuthByUID(s.UID)
		if auth == nil || auth.RefreshTokenValue() == "" {
			a.Action = "skipped"
			a.Detail = "no auth"
			out[i] = a
			continue
		}
		checkedIn, credits, enable, err := h.cfg.Upstream.CheckinStatus(auth)
		switch {
		case err != nil:
			a.Action = "error"
			a.Detail = "status: " + err.Error()
		case checkedIn:
			a.Action = "already"
			a.CheckedIn = true
			a.CheckinCredits = credits
		case !enable:
			a.Action = "checkin_disabled"
			a.CheckinCredits = credits
		default:
			if cerr := h.cfg.Upstream.CheckinClaim(auth); cerr != nil {
				switch {
				case errors.Is(cerr, upstream.ErrCheckinDeviceUsed):
					// 同一设备今天已经签过别的账号：平台按设备计额度，不是故障
					a.Action = "device_used"
					a.Detail = cerr.Error()
				case errors.Is(cerr, upstream.ErrCheckinDeviceInvalid):
					// 账号里的设备号不是客户端真实注册号 → 页面引导去读本机设备号
					a.Action = "device_invalid"
					a.Detail = cerr.Error()
				default:
					a.Action = "error"
					a.Detail = "claim: " + cerr.Error()
				}
			} else {
				a.Action = "checked_in"
				a.CheckedIn = true
				a.CheckinCredits = credits
				newly++
			}
		}
		// 签到后重查积分，并解冻仍有额度的冷却账号
		if remain, uerr := h.cfg.Upstream.UserEntUsage(auth); uerr == nil {
			a.Remain = remain
			h.cfg.Pool.ReenableIfCredits(s.UID, remain)
		}
		out[i] = a
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"at":         time.Now().Format("2006-01-02 15:04:05"),
		"total":      len(out),
		"checked_in": newly,
		"accounts":   out,
	})
}
