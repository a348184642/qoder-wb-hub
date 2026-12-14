package codearts

import (
	"testing"
	"time"
)

// TestMergeCookiesFrom 合并规则：只接受"更新鲜"的观测，绝不能把旧票据盖到新票据上。
//
// 为什么需要这个函数：面板列表页对同一个账号**并发**查活动/积分两个接口，
// 每个请求都会把响应头里的 Set-Cookie 吸收进 Account。两个 goroutine 直接改
// 同一份 Account.Cookies 是数据竞争（append 同一个 slice = 丢票/串票），
// 所以改成各改克隆、结束后串行合并。
func TestMergeCookiesFrom(t *testing.T) {
	later := float64(time.Now().Add(48 * time.Hour).Unix())
	sooner := float64(time.Now().Add(time.Hour).Unix())

	t.Run("新键追加", func(t *testing.T) {
		a := &Account{Cookies: []Cookie{{Name: "SSOTGC", Value: "v1", Domain: ".huaweicloud.com", Path: "/"}}}
		n := a.MergeCookiesFrom([]Cookie{{Name: "sessionid", Value: "s", Domain: ".doubao.com"}})
		if n != 1 || len(a.Cookies) != 2 {
			t.Fatalf("新键应追加：changed=%d n=%d", n, len(a.Cookies))
		}
	})

	t.Run("更晚的绝对过期时间覆盖", func(t *testing.T) {
		a := &Account{Cookies: []Cookie{{
			Name: "SSOTGC", Value: "old", Domain: ".huaweicloud.com", Path: "/",
			Expires: sooner, ExpiresKnown: true,
		}}}
		n := a.MergeCookiesFrom([]Cookie{{
			Name: "SSOTGC", Value: "new", Domain: ".huaweicloud.com", Path: "/",
			Expires: later, ExpiresKnown: true,
		}})
		if n != 1 || a.Cookies[0].Value != "new" || a.Cookies[0].Expires != later {
			t.Fatalf("应取更新的票据：changed=%d %+v", n, a.Cookies[0])
		}
	})

	t.Run("更早的过期时间不得覆盖", func(t *testing.T) {
		a := &Account{Cookies: []Cookie{{
			Name: "SSOTGC", Value: "keep", Domain: ".huaweicloud.com", Path: "/",
			Expires: later, ExpiresKnown: true,
		}}}
		if n := a.MergeCookiesFrom([]Cookie{{
			Name: "SSOTGC", Value: "stale", Domain: ".huaweicloud.com", Path: "/",
			Expires: sooner, ExpiresKnown: true,
		}}); n != 0 {
			t.Fatalf("旧票据不得覆盖新票据：changed=%d", n)
		}
		if a.Cookies[0].Value != "keep" {
			t.Fatalf("值被旧快照覆盖了：%q", a.Cookies[0].Value)
		}
	})

	t.Run("没有过期信息时保留本地值", func(t *testing.T) {
		a := &Account{Cookies: []Cookie{{Name: "cbc-sid", Value: "keep", Domain: ".huaweicloud.com", Path: "/"}}}
		if n := a.MergeCookiesFrom([]Cookie{{Name: "cbc-sid", Value: "other", Domain: ".huaweicloud.com", Path: "/"}}); n != 0 {
			t.Fatalf("两边都没有过期信息时应保留本地：changed=%d", n)
		}
	})

	t.Run("同键不同域互不覆盖", func(t *testing.T) {
		a := &Account{Cookies: []Cookie{{Name: "cbc-sid", Value: "a", Domain: ".huaweicloud.com", Path: "/"}}}
		a.MergeCookiesFrom([]Cookie{{Name: "cbc-sid", Value: "b", Domain: ".devcloud.huaweicloud.com", Path: "/"}})
		if len(a.Cookies) != 2 {
			t.Fatalf("同名不同域必须各存一份，实际 %d 条", len(a.Cookies))
		}
	})

	t.Run("幂等", func(t *testing.T) {
		src := []Cookie{{Name: "SSOTGC", Value: "v", Domain: ".huaweicloud.com", Path: "/", Expires: later, ExpiresKnown: true}}
		a := &Account{}
		a.MergeCookiesFrom(src)
		if n := a.MergeCookiesFrom(src); n != 0 {
			t.Fatalf("重复合并不应有变更，changed=%d", n)
		}
	})

	t.Run("合并后重算票据到期", func(t *testing.T) {
		a := &Account{}
		a.MergeCookiesFrom([]Cookie{{
			Name: "SSOTGC", Value: "v", Domain: ".huaweicloud.com", Path: "/",
			Expires: later, ExpiresKnown: true,
		}})
		if a.TicketSource != "cookie" {
			t.Fatalf("合并到带绝对时间的票据后 TicketSource 应为 cookie，实际 %q", a.TicketSource)
		}
		if a.TicketDeadline != time.Unix(int64(later), 0).Format(time.RFC3339) {
			t.Fatalf("TicketDeadline 没跟着更新：%q", a.TicketDeadline)
		}
	})
}

// TestResetDeadConclusions 换凭据后只清"死结论"，保留有效的探测结论。
func TestResetDeadConclusions(t *testing.T) {
	a := &Account{
		ProbeState: "login_dead", ProbeMsg: "注入后仍停在 authui/login.html",
		RenewResult: "needs_login", RenewFailAt: "2026-11-30T10:00:00+08:00",
		RenewFailMsg: "票据换不回会话（停在 authui/login.html）",
		TicketSource: "session",
	}
	a.ResetDeadConclusions()
	if a.ProbeState != "" || a.ProbeMsg != "" {
		t.Fatalf("login_dead 必须清掉：%q/%q", a.ProbeState, a.ProbeMsg)
	}
	if a.RenewResult != "" || a.RenewFailAt != "" || a.RenewFailMsg != "" {
		t.Fatalf("needs_login 结论必须清掉：%q/%q/%q", a.RenewResult, a.RenewFailAt, a.RenewFailMsg)
	}
	if a.TicketSource != "session" {
		t.Fatalf("session_only 这类有效结论必须保留，实际 %q", a.TicketSource)
	}

	// 有效结论（ok / session_only / probed）一律不动。
	b := &Account{ProbeState: "session_only", ProbeMsg: "票据全是会话级"}
	b.ResetDeadConclusions()
	if b.ProbeState != "session_only" {
		t.Fatalf("有效探测结论被误清：%q", b.ProbeState)
	}
	// nil 不 panic。
	var nilAcc *Account
	nilAcc.ResetDeadConclusions()
}

// TestUpsertClearsDeadConclusions 重新登录成功后，账号不能再被旧的
// 「需重新登录」结论锁死（needs_manual 必须与 can_auto_renew 一致）。
func TestUpsertClearsDeadConclusions(t *testing.T) {
	old := time.Now().Add(-3 * time.Hour)
	p := &Pool{}
	first := &Account{
		ID: "acc1", SavedAt: old.Format(time.RFC3339),
		Identity: "d|u",
		Cookies:  []Cookie{ck("domain_tag", "d"), ck("user_tag", "u"), ck("SSOTGC", "ticket")},
	}
	saved, _ := Upsert(p, first)
	// 模拟补采/续期给出的死结论。
	saved.ProbeState = "login_dead"
	saved.ProbeMsg = "注入后仍停在 authui/login.html"
	saved.ProbeAt = old.Format(time.RFC3339)
	saved.RenewResult = "needs_login"
	saved.RenewFailAt = old.Format(time.RFC3339)
	saved.RenewFailMsg = "票据换不回会话（停在 authui/login.html）"

	// 用户重新登录：同一身份，新 Cookie + 更新的 SavedAt。
	again := &Account{
		ID: "acc1", SavedAt: time.Now().Format(time.RFC3339), Identity: "d|u",
		Cookies: []Cookie{ck("domain_tag", "d"), ck("user_tag", "u"), ck("SSOTGC", "ticket2")},
	}
	got, added := Upsert(p, again)
	if added {
		t.Fatal("同一身份必须更新而不是新增")
	}
	if got.ProbeState != "" || got.RenewResult != "" || got.RenewFailMsg != "" {
		t.Fatalf("重新登录后死结论必须作废，实际 probe=%q renew=%q msg=%q",
			got.ProbeState, got.RenewResult, got.RenewFailMsg)
	}
	if !CanAutoRenew(got) {
		t.Fatal("重新登录后应允许自动续期")
	}
}
