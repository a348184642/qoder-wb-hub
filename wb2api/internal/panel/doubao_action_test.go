package panel

import (
	"strings"
	"testing"
)

// TestMainlandRegion 出口地区判定：港澳台必须判成"非大陆"。
//
// 旧实现只比国家字段「中国」，于是「中国 香港 九龙」被当成大陆 → 预检放过 →
// 白起一个无头浏览器干等 60 秒，最后还是「该页面暂时不可用」。
func TestMainlandRegion(t *testing.T) {
	cases := []struct {
		region string
		want   bool
	}{
		{"中国 广东 深圳", true},
		{"中国 北京 北京", true},
		{"CN Guangdong Shenzhen", true},
		{"中国 香港 九龙", false},
		{"中国 香港", false},
		{"中国香港", false},
		{"中国 澳门", false},
		{"中国 台湾 台北", false},
		{"中国 台湾省 高雄", false},
		{"美国 加利福尼亚州 圣何塞", false},
		{"新加坡", false},
		{"", false},
	}
	for _, c := range cases {
		if got := mainlandRegion(c.region); got != c.want {
			t.Errorf("mainlandRegion(%q) = %v, want %v", c.region, got, c.want)
		}
	}
}

// TestDoubaoDecorate 失败必须给出可操作的 action + action_hint。
func TestDoubaoDecorate(t *testing.T) {
	eg := &doubaoEgress{IP: "199.239.97.149", Region: "美国 加利福尼亚州 圣何塞", OK: true}

	blocked := doubaoCheckinResult{Phase: "region_blocked"}
	doubaoDecorate(&blocked, eg)
	if blocked.Action != "set_proxy" || !blocked.RegionBlocked {
		t.Fatalf("境外出口应给 action=set_proxy，实际 %+v", blocked)
	}
	if !strings.Contains(blocked.ActionHint, "国内代理") {
		t.Fatalf("action_hint 必须说清怎么办：%q", blocked.ActionHint)
	}
	if blocked.EgressIP != "199.239.97.149" || blocked.Region == "" {
		t.Fatalf("必须带上出口 IP/地区：%+v", blocked)
	}

	login := doubaoCheckinResult{Phase: "login_required"}
	doubaoDecorate(&login, nil)
	if login.Action != "relogin" || login.RegionBlocked {
		t.Fatalf("登录失效应给 action=relogin，实际 %+v", login)
	}
	if login.EgressIP != "" {
		t.Fatalf("预检失败时不得编造出口 IP：%q", login.EgressIP)
	}

	errRes := doubaoCheckinResult{Phase: "error"}
	doubaoDecorate(&errRes, nil)
	if errRes.Action != "retry" || errRes.ActionHint == "" {
		t.Fatalf("可恢复失败应给 action=retry，实际 %+v", errRes)
	}

	okRes := doubaoCheckinResult{Phase: "already"}
	doubaoDecorate(&okRes, eg)
	if okRes.Action != "" || okRes.ActionHint != "" {
		t.Fatalf("成功状态不得编造动作：%+v", okRes)
	}
	if okRes.EgressIP == "" {
		t.Fatal("成功状态也应带出口信息（诊断用）")
	}
}

// TestDoubaoBatchBlock 整批被境外出口拦下时才给顶层动作。
func TestDoubaoBatchBlock(t *testing.T) {
	eg := &doubaoEgress{IP: "1.2.3.4", Region: "美国 加利福尼亚州", OK: true}
	a := doubaoCheckinResult{Phase: "region_blocked"}
	doubaoDecorate(&a, eg)
	b := doubaoCheckinResult{Phase: "region_blocked"}
	doubaoDecorate(&b, eg)

	got, action, hint := doubaoBatchBlock([]doubaoCheckinResult{a, b}, eg)
	if got == nil || action != "set_proxy" || hint == "" {
		t.Fatalf("全部被拦时应给顶层 set_proxy：eg=%v action=%q hint=%q", got, action, hint)
	}
	if got.IP != "1.2.3.4" || got.Region == "" {
		t.Fatalf("顶层必须带出口信息：%+v", got)
	}

	// 混入一个已签 → 不是整批问题，不给顶层动作。
	if eg3, action3, _ := doubaoBatchBlock([]doubaoCheckinResult{a, {Phase: "already"}}, eg); eg3 != nil || action3 != "" {
		t.Fatalf("混合结果不应给顶层动作：eg=%v action=%q", eg3, action3)
	}
	if _, action, _ := doubaoBatchBlock(nil, eg); action != "" {
		t.Fatalf("空结果不应给动作：%q", action)
	}
	// 预检失败（没有 IP/地区）时只给动作，不编出口信息。
	if eg2, action2, _ := doubaoBatchBlock([]doubaoCheckinResult{a}, &doubaoEgress{}); eg2 != nil || action2 != "set_proxy" {
		t.Fatalf("预检失败时应只给动作：eg=%v action=%q", eg2, action2)
	}
}
