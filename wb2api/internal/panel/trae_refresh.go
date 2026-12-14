// trae_refresh.go Trae 令牌**自动续期**。
//
// 问题：Trae 的 access token 就是 Cloud-IDE-JWT，**有效期只有 8 小时**（实测
// iat→exp 恒为 28800s），过期后签到接口一律 401。exp 由 Trae 服务器签发，
// 客户端改不了（改了签名即失效）——所以「延长」的唯一手段是**续期**。
//
// 两条续期通道，按优先级：
//  1. refresh_token → ExchangeToken（不开浏览器、秒级完成；最理想）
//  2. 账号绑定的持久 profile → 拉起无头浏览器打开 trae.cn，让站点用长效登录态
//     自己换新 JWT，再从 localStorage 读回（兜底，覆盖「浏览器提取」的老账号）
//
// 定时循环每 4 小时巡检一遍（JWT 8h，留一半余量），只对「剩余不足 3 小时」的账号动手。
package panel

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/linguo2625469/workbuddy2api-panel/internal/ideauth"
	"github.com/linguo2625469/workbuddy2api-panel/internal/upstream"
)

const (
	// traeRefreshMargin 剩余不足这个时长就续期（JWT 8h → 提前 3h 续，够容错）。
	traeRefreshMargin = 3 * time.Hour
	// traeRefreshInterval 续期巡检间隔。
	//
	// ⚠ 2026-11-08：从 4 小时收到 **1 小时**（用户要求自动续期快一点）。
	//   巡检本身很轻（只看本地 JWT 还剩多久），真正要续时才起浏览器，
	//   1 小时一轮不会把浏览器拖垮，却能把"临期没赶上续"的窗口从
	//   "最多 4 小时"压到"最多 1 小时"。
	traeRefreshInterval = 1 * time.Hour
)

const (
	// traeNeedsLoginTTL 「已确认需重新登录」账号的退避时长。
	//
	// 为什么需要退避：上游以 4014 拒绝过的账号（登录态被吊销/快照过期），
	// refresh_token 换出来的仍是一张被拒的 JWT，浏览器通道也换不出有效凭证。
	// 以前每小时巡检都盲试一遍（没有 refresh_token 的还要起一次 30s+ 的无头浏览器），
	// 日志刷屏、机器白忙。确认过就记住 6 小时，期间不再发任何上游请求；
	// 到期后允许再试一次（用户可能自己重登了、或上游恢复了）。
	traeNeedsLoginTTL = 6 * time.Hour
)

// traeRefreshMu 串行化续期：浏览器通道一次只能占一个 profile / 调试端口，
// 并发跑会互相抢端口。签到用的是另一把锁（traeMu），两者互不阻塞。
var traeRefreshMu sync.Mutex

// traeNeedsLoginMu/traeNeedsLoginAt 进程内「该账号需重新登录」标记表。
// value 是**退避截止时刻**（写入时刻 + TTL），过期即视为未标记。
// 只放内存：重启后重新探一轮是可接受的（进程重启本来就少）。
var (
	traeNeedsLoginMu sync.Mutex
	traeNeedsLoginAt = map[string]time.Time{}
)

// traeMarkNeedsLogin 标记某账号「需重新登录」，ttl 内不再自动续期。
// ttl<=0 时用默认 traeNeedsLoginTTL（测试会显式传短 TTL）。
func traeMarkNeedsLogin(userID string, ttl time.Duration) {
	userID = strings.TrimSpace(userID)
	if userID == "" {
		return
	}
	if ttl <= 0 {
		ttl = traeNeedsLoginTTL
	}
	until := time.Now().Add(ttl)
	traeNeedsLoginMu.Lock()
	defer traeNeedsLoginMu.Unlock()
	traeNeedsLoginAt[userID] = until
}

// traeNeedsLoginCached 该账号是否处于「已确认需重新登录」的退避期内。
// 命中即代表上一轮已确认凭证被上游拒绝，无需再向上游试。
func traeNeedsLoginCached(userID string) bool {
	_, ok := traeNeedsLoginUntil(userID)
	return ok
}

// traeNeedsLoginUntil 取退避截止时刻；已过期顺手清掉（允许再试一次）。
func traeNeedsLoginUntil(userID string) (time.Time, bool) {
	userID = strings.TrimSpace(userID)
	if userID == "" {
		return time.Time{}, false
	}
	traeNeedsLoginMu.Lock()
	defer traeNeedsLoginMu.Unlock()
	until, ok := traeNeedsLoginAt[userID]
	if !ok {
		return time.Time{}, false
	}
	if !time.Now().Before(until) {
		delete(traeNeedsLoginAt, userID)
		return time.Time{}, false
	}
	return until, true
}

// traeClearNeedsLogin 撤销标记（续期并验证通过后调用）。
func traeClearNeedsLogin(userID string) {
	userID = strings.TrimSpace(userID)
	if userID == "" {
		return
	}
	traeNeedsLoginMu.Lock()
	defer traeNeedsLoginMu.Unlock()
	delete(traeNeedsLoginAt, userID)
}

// traeVerifyRefreshedJWT 用刚拿到的新 JWT 探一次上游，确认它不是「签出来也一样被拒」的废票。
//
// ExchangeToken 的坑：refresh_token 还在，但登录态已被吊销，换出来的 JWT 时间上
// 完全合法（exp 还是 8 小时后），上游却仍按 4014 拒绝。以前这种情况也算「续期成功」，
// 前端弹「续期成功」、实际一次都签不了到。
//
// 返回 (verified, authFailed)：
//   - (true, false)  验证通过（上游返回 code=0）
//   - (false, true)  上游明确按鉴权拒绝 → 应标记需重新登录
//   - (false, false) 网络/解析等非鉴权错误 → 无法验证，但不应据此判定凭证已死
func traeVerifyRefreshedJWT(a upstream.TraeAccount, jwt string) (verified, authFailed bool) {
	a2 := a
	a2.JWT = jwt
	if _, _, _, err := upstream.TraeStatus(a2); err != nil {
		if upstream.TraeAuthFailed(err) {
			return false, true
		}
		return false, false
	}
	return true, false
}

// traeRefreshMessage 拼续期成功文案：未验证时在末尾注明，别把「没验」说成「验过了」。
func traeRefreshMessage(base string, verified bool) string {
	if verified {
		return base
	}
	return base + "（续期后验证遇到网络错误，未验证）"
}

// traeRefreshResult 单账号续期结果。
type traeRefreshResult struct {
	Name      string `json:"name"`
	UserID    string `json:"user_id"`
	Status    string `json:"status"`           // refreshed | skipped | fail
	Method    string `json:"method,omitempty"` // api | browser
	Message   string `json:"message,omitempty"`
	ExpiresAt string `json:"expires_at,omitempty"`
}

// traeRefreshOne 续期单个账号。force=true 时忽略「还没到点」直接续。
func (p *Panel) traeRefreshOne(a upstream.TraeAccount, force bool) traeRefreshResult {
	res := traeRefreshResult{Name: a.Name, UserID: a.UserID}

	// ── 退避：已确认需重新登录的账号这一轮直接放过 ──────────────────────────
	// 必须放在「还没到点」判断**之前**：被上游吊销的 JWT 在时间上往往仍未过期，
	// 先判有效期只会一直回 skipped，把「已被拒绝」这个事实盖住。
	// force 是用户手动点的续期（通常刚在面板里重登完），允许越过退避。
	if !force {
		if until, ok := traeNeedsLoginUntil(a.UserID); ok {
			res.Status = "fail"
			res.Message = fmt.Sprintf("该账号需重新登录（%s 前已确认），已跳过自动续期",
				until.Local().Format("2006-01-02 15:04"))
			return res
		}
	}

	if !force && !upstream.TraeNeedsRefresh(a, traeRefreshMargin) {
		res.Status = "skipped"
		res.Message = "凭证仍在有效期内，无需续期"
		if exp, ok := upstream.JWTExpiry(a.JWT); ok {
			res.ExpiresAt = exp.Local().Format("2006-01-02 15:04")
		}
		return res
	}

	// ── 通道 1：refresh_token（首选）────────────────────────────────────────
	if rt := strings.TrimSpace(a.RefreshToken); rt != "" {
		jwt, newRT, err := upstream.TraeExchangeToken(rt)
		if err == nil {
			// 换到 JWT ≠ 凭证可用：登录态被吊销时照样能换出一张 8h 有效的废票。
			// 先验证再写回，别把「换了张废票」当成功报给前端。
			verified, denied := traeVerifyRefreshedJWT(a, jwt)
			if denied {
				traeMarkNeedsLogin(a.UserID, traeNeedsLoginTTL)
				res.Status, res.Method = "fail", "api"
				res.Message = "续期后仍被上游拒绝（需重新登录）"
				log.Printf("panel: Trae 续期(api)后仍被上游拒绝 uid=%s，标记需重新登录", a.UserID)
				return res
			}
			if _, serr := upstream.SaveTraeAccount(p.cfg.TraeDataDir, upstream.TraeAccount{
				UserID: a.UserID, JWT: jwt, RefreshToken: newRT,
			}); serr != nil {
				res.Status, res.Method, res.Message = "fail", "api", "续期成功但写回失败: "+serr.Error()
				return res
			}
			traeClearNeedsLogin(a.UserID)
			res.Status, res.Method = "refreshed", "api"
			res.Message = traeRefreshMessage("已用 refresh_token 续期", verified)
			if exp, ok := upstream.JWTExpiry(jwt); ok {
				res.ExpiresAt = exp.Local().Format("2006-01-02 15:04")
			}
			log.Printf("panel: Trae 续期成功(api) uid=%s 新到期 %s 已验证=%v", a.UserID, res.ExpiresAt, verified)
			return res
		}
		res.Message = "refresh_token 续期失败：" + err.Error()
		if upstream.TraeAuthFailed(err) {
			// 鉴权类失败：refresh_token 已死，下一轮别再拿它撞墙。
			traeMarkNeedsLogin(a.UserID, traeNeedsLoginTTL)
			res.Message += "（需重新登录）"
		}
		log.Printf("panel: Trae 续期(refresh_token)失败 uid=%s: %v，改试浏览器通道", a.UserID, err)
	}

	// ── 通道 2：绑定的持久 profile + 无头浏览器 ──────────────────────────────
	dir := traeProfileDirFor(p, a.UserID)
	if st, err := os.Stat(dir); err != nil || !st.IsDir() {
		res.Status = "fail"
		if res.Message == "" {
			res.Message = "该账号既无 refresh_token、也无绑定的浏览器会话，需在「添加账号」里重新登录一次"
		} else {
			res.Message += "；且无绑定的浏览器会话"
		}
		return res
	}
	jwt, err := traeBrowserRefresh(dir)
	if err != nil {
		res.Status, res.Method = "fail", "browser"
		res.Message = strings.TrimSpace(res.Message + "；浏览器续期失败：" + err.Error())
		if upstream.TraeAuthFailed(err) {
			traeMarkNeedsLogin(a.UserID, traeNeedsLoginTTL)
			res.Message += "（需重新登录）"
		}
		return res
	}
	verified, denied := traeVerifyRefreshedJWT(a, jwt)
	if denied {
		traeMarkNeedsLogin(a.UserID, traeNeedsLoginTTL)
		res.Status, res.Method = "fail", "browser"
		res.Message = "续期后仍被上游拒绝（需重新登录）"
		log.Printf("panel: Trae 续期(browser)后仍被上游拒绝 uid=%s，标记需重新登录", a.UserID)
		return res
	}
	if _, serr := upstream.SaveTraeAccount(p.cfg.TraeDataDir, upstream.TraeAccount{
		UserID: a.UserID, JWT: jwt,
	}); serr != nil {
		res.Status, res.Method, res.Message = "fail", "browser", "续期成功但写回失败: "+serr.Error()
		return res
	}
	traeClearNeedsLogin(a.UserID)
	res.Status, res.Method = "refreshed", "browser"
	res.Message = traeRefreshMessage("已用绑定的浏览器会话续期", verified)
	if exp, ok := upstream.JWTExpiry(jwt); ok {
		res.ExpiresAt = exp.Local().Format("2006-01-02 15:04")
	}
	log.Printf("panel: Trae 续期成功(browser) uid=%s 新到期 %s 已验证=%v", a.UserID, res.ExpiresAt, verified)
	return res
}

// traeRefreshAll 巡检全部账号。串行处理，避免并发抢浏览器端口 / 触发风控。
func (p *Panel) traeRefreshAll(force bool) []traeRefreshResult {
	traeRefreshMu.Lock()
	defer traeRefreshMu.Unlock()

	accts, err := p.traeLoadAccounts()
	if err != nil {
		log.Printf("panel: Trae 续期读取账号失败: %v", err)
		return nil
	}
	out := make([]traeRefreshResult, 0, len(accts))
	refreshed, skipped, failed := 0, 0, 0
	for _, a := range accts {
		r := p.traeRefreshOne(a, force)
		switch r.Status {
		case "refreshed":
			refreshed++
		case "skipped":
			skipped++
		default:
			failed++
		}
		out = append(out, r)
		time.Sleep(500 * time.Millisecond)
	}
	if len(accts) > 0 {
		log.Printf("panel: Trae 续期巡检完成：续期 %d / 免续 %d / 失败 %d", refreshed, skipped, failed)
	}
	return out
}

// traeRefresh HTTP：手动触发续期。body 可给 {"user_ids":[...]} 指定账号、{"force":true} 强制。
func (p *Panel) traeRefresh(w http.ResponseWriter, r *http.Request) {
	var body struct {
		UserIDs []string `json:"user_ids"`
		Force   bool     `json:"force"`
	}
	_ = json.NewDecoder(r.Body).Decode(&body)

	if len(body.UserIDs) > 0 {
		want := map[string]bool{}
		for _, u := range body.UserIDs {
			if u != "" {
				want[u] = true
			}
		}
		accts, err := p.traeLoadAccounts()
		if err != nil {
			writeErr(w, http.StatusBadGateway, "读取 Trae 账号失败: "+err.Error())
			return
		}
		traeRefreshMu.Lock()
		defer traeRefreshMu.Unlock()
		results := make([]traeRefreshResult, 0, len(body.UserIDs))
		for _, a := range accts {
			if want[a.UserID] {
				results = append(results, p.traeRefreshOne(a, body.Force))
			}
		}
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "results": results})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "results": p.traeRefreshAll(body.Force)})
}

// StartTraeAutoRefresh 启动 Trae 令牌自动续期巡检（配置关闭时不动）。
//
// 与自动签到（StartTraeAuto）互补：签到负责「每天领积分」，续期负责「凭证别过期」。
// 两者各用一把锁，互不阻塞。
func (p *Panel) StartTraeAutoRefresh(ctx context.Context) {
	if !p.cfg.TraeEnabled {
		return
	}
	go func() {
		// 启动后先等 1 分钟：避开进程启动期的初始化高峰，也让账号列表先就绪。
		startup := time.NewTimer(time.Minute)
		select {
		case <-ctx.Done():
			startup.Stop()
			return
		case <-startup.C:
		}
		for {
			// ── 三家客户端统一提取（都在这轮巡检里做，失败静默不影响彼此）──
			// 1) Trae：storage.json 解 iCube 块 → 当前登录账号的新 JWT。
			if r := p.TraeSyncFromClient(false); r.OK {
				log.Printf("panel: Trae 客户端提取: %s", r.Message)
			}
			// 2) Qoder：客户端 auth.v1.dat（DPAPI 解密）随客户端自刷新，
			//    巡检时同步进号池——客户端登录着谁就更新谁，新账号直接入池。
			if snap, added, err := ideauth.UpsertQoderAccount(); err == nil {
				log.Printf("panel: Qoder 客户端提取: %s（新增=%v）", snap.Email, added)
			}
			// 3) WorkBuddy：把号池各账号的客户端会话文件原文对齐客户端最新
			//    （客户端在线会随使用刷新 token，切号恢复需要最新原文）。
			if n, err := ideauth.RefreshWorkBuddyAuthFilesFromClient(); err == nil && n > 0 {
				log.Printf("panel: WorkBuddy 会话文件已对齐客户端（更新 %d 个）", n)
			}
			p.traeRefreshAll(false)
			t := time.NewTimer(traeRefreshInterval)
			select {
			case <-ctx.Done():
				t.Stop()
				return
			case <-t.C:
			}
		}
	}()
	log.Printf("panel: Trae 令牌自动续期已启用（每 %s 巡检一次）", traeRefreshInterval)
}
