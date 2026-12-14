package panel

import (
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"

	"github.com/linguo2625469/workbuddy2api-panel/internal/codearts"
)

// caStubUpstream 起一个假的上游，按 path 返回预设响应，并把 codearts.APIBase
// 指过去（测试结束自动还原）。
//
// 每个响应都带一条 Set-Cookie：列表页并发查两个接口时，两个 goroutine 都会把
// Set-Cookie 吸收进 Account —— 这正是数据竞争的场景，配合 `go test -race`
// 可以盯住 codeartsAccountItem 不许再直接改共享 Account。
func caStubUpstream(t *testing.T, fn func(path string, w http.ResponseWriter)) {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.SetCookie(w, &http.Cookie{Name: "SSOTGC", Value: "refreshed", Path: "/", MaxAge: 7200})
		fn(r.URL.Path, w)
	}))
	t.Cleanup(srv.Close)
	old := codearts.APIBase
	codearts.APIBase = srv.URL
	t.Cleanup(func() { codearts.APIBase = old })
}

// TestCodeartsAccountItemNetworkErrorIsNotExpired 接口打不通（非会话失效）时
// 不得标成 login_expired。
//
// 旧实现：积分接口**任何**错误都置 expired=true ⇒ 一次 DNS 抖动/解析失败就让
// 面板显示「会话失效 · 需重新登录」，用户白扫一次码（与 keepalive 的
// 「网络错误不是会话失效」口径自相矛盾）。
func TestCodeartsAccountItemNetworkErrorIsNotExpired(t *testing.T) {
	t.Setenv("IDEAUTH_POOL_DIR", t.TempDir())
	t.Setenv("CODEARTS_POOL_FILE", filepath.Join(t.TempDir(), "pool.json"))
	caStubUpstream(t, func(path string, w http.ResponseWriter) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("not-json")) // 解析失败 = 接口异常，不是会话失效
	})

	p := &Panel{}
	acc := &codearts.Account{
		ID: "ca-net", Label: "CodeArts net",
		LastOKAt: "2026-11-30T09:00:00+08:00",
		Cookies:  []codearts.Cookie{{Name: "domain_tag", Value: "d"}, {Name: "user_tag", Value: "u"}},
	}
	item := p.codeartsAccountItem(acc)

	if item["login_expired"] != false {
		t.Fatalf("接口解析失败不是会话失效，login_expired 必须为 false：%v", item["login_expired"])
	}
	if item["action"] != "retry" {
		t.Fatalf("可恢复失败应给 action=retry，实际 %v（hint=%v）", item["action"], item["action_hint"])
	}
	if s, _ := item["last_error"].(string); !strings.Contains(s, "不是会话失效") {
		t.Fatalf("必须把「接口打不通但不是失效」的原因说清楚，实际 %q", s)
	}
	if item["last_ok_at"] != acc.LastOKAt {
		t.Fatalf("last_ok_at 必须原样透出（上一次成功的时刻），实际 %v", item["last_ok_at"])
	}
}

// TestCodeartsAccountItemSessionExpiredIsExpired 会话真的失效（HTTP 200 + 空 body）
// 时才标 login_expired，并给出 action=relogin + 可操作提示。
func TestCodeartsAccountItemSessionExpiredIsExpired(t *testing.T) {
	t.Setenv("IDEAUTH_POOL_DIR", t.TempDir())
	t.Setenv("CODEARTS_POOL_FILE", filepath.Join(t.TempDir(), "pool.json"))
	caStubUpstream(t, func(path string, w http.ResponseWriter) {
		w.WriteHeader(http.StatusOK) // 华为云对死会话返回 200 + 空 body
	})

	p := &Panel{}
	acc := &codearts.Account{
		ID: "ca-dead", Label: "CodeArts dead",
		LastOKAt:      "2026-11-29T09:00:00+08:00",
		CreditsRemain: 5600, CreditsTotal: 6000, CreditsUsed: 400,
		RenewResult:  "needs_login",
		RenewFailAt:  "2026-11-30T10:00:00+08:00",
		RenewFailMsg: "票据换不回会话（停在 authui/login.html）",
		Cookies:      []codearts.Cookie{{Name: "domain_tag", Value: "d"}, {Name: "user_tag", Value: "u"}},
	}
	item := p.codeartsAccountItem(acc)

	if item["login_expired"] != true {
		t.Fatalf("空 body 必须判成会话失效，实际 %v", item["login_expired"])
	}
	if item["credits"] != 0.0 {
		t.Fatalf("会话失效时 credits 必须是 0（不能拿旧快照冒充余额），实际 %v", item["credits"])
	}
	if item["action"] != "relogin" {
		t.Fatalf("会话失效应给 action=relogin，实际 %v", item["action"])
	}
	if !strings.Contains(item["action_hint"].(string), "登录并签到") {
		t.Fatalf("action_hint 必须告诉用户点哪里：%v", item["action_hint"])
	}
	if item["needs_manual"] != true {
		t.Fatalf("needs_login 且无新登录时应需人工，实际 %v", item["needs_manual"])
	}
}

// TestCodeartsAccountItemNoCookieSkipsUpstream 没有 Cookie 的账号不打上游，
// 直接给「去登录」（两个请求必然失败，白等 2×5 秒超时）。
func TestCodeartsAccountItemNoCookieSkipsUpstream(t *testing.T) {
	t.Setenv("IDEAUTH_POOL_DIR", t.TempDir())
	t.Setenv("CODEARTS_POOL_FILE", filepath.Join(t.TempDir(), "pool.json"))
	caStubUpstream(t, func(path string, w http.ResponseWriter) {
		t.Errorf("没有 Cookie 的账号不该打上游：%s", path)
	})

	p := &Panel{}
	item := p.codeartsAccountItem(&codearts.Account{ID: "ca-empty"})
	if item["login_expired"] != true || item["action"] != "relogin" {
		t.Fatalf("空账号应直接要求重新登录：expired=%v action=%v", item["login_expired"], item["action"])
	}
	if item["credits"] != 0.0 {
		t.Fatalf("没有会话时 credits 必须是 0：%v", item["credits"])
	}
}

// TestCodeartsAccountItemHealthy 正常账号：不需要动作、积分取真实值、
// 两个接口的 Set-Cookie 都能合并回来。
func TestCodeartsAccountItemHealthy(t *testing.T) {
	t.Setenv("IDEAUTH_POOL_DIR", t.TempDir())
	t.Setenv("CODEARTS_POOL_FILE", filepath.Join(t.TempDir(), "pool.json"))
	caStubUpstream(t, func(path string, w http.ResponseWriter) {
		w.Header().Set("Content-Type", "application/json")
		switch {
		case strings.Contains(path, "PromptCenterService"):
			_, _ = w.Write([]byte(`{"code":0,"data":{"items":[
				{"campaignId":3,"title":"每日签到领100积分","type":"USER_LOGIN",
				 "benefitAmount":100,"claimable":true,"status":"ELIGIBLE"}]}}`))
		default:
			_, _ = w.Write([]byte(`{"all_credit_package":{"package_credit_amount":6000,
				"package_credit_used":400,"package_credit_remain":5600,"expiring_credit_amount":0}}`))
		}
	})

	p := &Panel{}
	acc := &codearts.Account{
		ID: "ca-ok", Label: "CodeArts ok",
		Cookies: []codearts.Cookie{{Name: "domain_tag", Value: "d"}, {Name: "user_tag", Value: "u"}},
	}
	item := p.codeartsAccountItem(acc)

	if item["login_expired"] != false {
		t.Fatalf("正常账号不得标会话失效：%v", item["login_expired"])
	}
	if item["credits"] != 5600.0 {
		t.Fatalf("credits 应取上游真实余额 5600，实际 %v", item["credits"])
	}
	if item["daily_bonus"] != 100.0 {
		t.Fatalf("daily_bonus 应取当天活动面值 100，实际 %v", item["daily_bonus"])
	}
	if item["checked_in_today"] != false {
		t.Fatalf("活动可领时不应判今日已签：%v", item["checked_in_today"])
	}
	if item["action"] != "" {
		t.Fatalf("正常账号不需要动作，实际 %v（%v）", item["action"], item["action_hint"])
	}
	// 两个接口都下发了 Set-Cookie，合并后账号里必须有这条（且只能有一条）。
	n := 0
	for _, c := range acc.Cookies {
		if c.Name == "SSOTGC" && c.Value == "refreshed" {
			n++
		}
	}
	if n != 1 {
		t.Fatalf("并发吸收的 Set-Cookie 应合并成 1 条，实际 %d 条", n)
	}
	if acc.LastOKAt == "" {
		t.Fatal("两个接口都成功，LastOKAt 必须被写上")
	}
}
