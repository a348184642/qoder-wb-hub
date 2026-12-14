package panel

import (
	"strings"
	"testing"
	"time"

	"github.com/linguo2625469/workbuddy2api-panel/internal/upstream"
)

// traeNeedsLoginAt 是进程内全局表，测试之间用互不相同的 userID 隔离，
// 并且都在 defer 里清掉，避免污染其它用例。

func TestTraeNeedsLoginBackoffTTL(t *testing.T) {
	const uid = "test-backoff-ttl"
	traeClearNeedsLogin(uid)

	if traeNeedsLoginCached(uid) {
		t.Fatalf("未标记的账号不应命中退避")
	}

	traeMarkNeedsLogin(uid, 120*time.Millisecond)
	if !traeNeedsLoginCached(uid) {
		t.Fatalf("刚标记的账号应命中退避")
	}

	time.Sleep(200 * time.Millisecond)
	if traeNeedsLoginCached(uid) {
		t.Fatalf("TTL 过期后不应再命中退避（应允许再试一次）")
	}
	// 过期即被顺手清理，不留垃圾
	traeNeedsLoginMu.Lock()
	_, left := traeNeedsLoginAt[uid]
	traeNeedsLoginMu.Unlock()
	if left {
		t.Fatalf("TTL 过期的条目应被清理")
	}
}

func TestTraeNeedsLoginCachedIgnoresEmptyAndUnknown(t *testing.T) {
	if traeNeedsLoginCached("") {
		t.Fatalf("空 userID 不应命中退避")
	}
	traeMarkNeedsLogin("", 6*time.Hour) // 应被忽略，不 panic
	if traeNeedsLoginCached("test-backoff-never-marked") {
		t.Fatalf("未知账号不应命中退避")
	}
}

func TestTraeRefreshOneSkipsMarkedAccount(t *testing.T) {
	const uid = "test-backoff-skip"
	traeClearNeedsLogin(uid)
	traeMarkNeedsLogin(uid, traeNeedsLoginTTL)
	defer traeClearNeedsLogin(uid)

	// 未填 cfg：命中退避时函数必须在碰任何配置/上游之前就返回。
	p := &Panel{}
	res := p.traeRefreshOne(upstream.TraeAccount{Name: "n", UserID: uid}, false)

	if res.Status != "fail" {
		t.Fatalf("退避中的账号应返回 fail，实际 %q", res.Status)
	}
	if !strings.Contains(res.Message, "已跳过自动续期") {
		t.Fatalf("文案应说明已跳过，实际 %q", res.Message)
	}
	if res.Method != "" {
		t.Fatalf("跳过时不应声明续期通道，实际 %q", res.Method)
	}
}

func TestTraeClearNeedsLogin(t *testing.T) {
	const uid = "test-backoff-clear"
	traeMarkNeedsLogin(uid, traeNeedsLoginTTL)
	if !traeNeedsLoginCached(uid) {
		t.Fatalf("标记后应命中")
	}
	traeClearNeedsLogin(uid)
	if traeNeedsLoginCached(uid) {
		t.Fatalf("清除后不应再命中")
	}
}

func TestTraeRefreshMessageMarksUnverified(t *testing.T) {
	if got := traeRefreshMessage("已续期", true); strings.Contains(got, "未验证") {
		t.Fatalf("已验证的文案不该带未验证，实际 %q", got)
	}
	if got := traeRefreshMessage("已续期", false); !strings.Contains(got, "未验证") {
		t.Fatalf("未验证的文案应注明，实际 %q", got)
	}
}
