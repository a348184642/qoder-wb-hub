package panel

import "testing"

// TestPanelSecurity 暴露面判定：只有「全网卡 / 空 host」才算 lan_exposed。
// 之前面板绑 0.0.0.0 且 api_key 为空，没有任何提示，属于最危险的组合。
func TestPanelSecurity(t *testing.T) {
	cases := []struct {
		listen    string
		apiKey    string
		wantLAN   bool
		wantLevel string
	}{
		{":7863", "", true, "high"},
		{"0.0.0.0:7863", "", true, "high"},
		{"[::]:7863", "k", true, "warn"},
		{"127.0.0.1:7863", "", false, "warn"},
		{"127.0.0.1:7863", "k", false, ""},
		{"192.168.1.5:7863", "", false, "warn"},
	}
	for _, c := range cases {
		p := &Panel{cfg: Config{Listen: c.listen, APIKey: c.apiKey}}
		got := p.panelSecurity()
		if got["lan_exposed"] != c.wantLAN {
			t.Errorf("%s/%q lan_exposed=%v want %v", c.listen, c.apiKey, got["lan_exposed"], c.wantLAN)
		}
		if lv, _ := got["level"].(string); lv != c.wantLevel {
			t.Errorf("%s/%q level=%q want %q", c.listen, c.apiKey, lv, c.wantLevel)
		}
		if c.wantLevel != "" && got["warning"] == "" {
			t.Errorf("%s/%q 缺 warning 文案", c.listen, c.apiKey)
		}
	}
}
