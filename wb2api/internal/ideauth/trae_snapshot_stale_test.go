package ideauth

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestTraeSnapshotStale 旧版快照必须被识别出来并拒绝写回。
// 线上事故：号池里 11-11 那份 13KB 快照不含 iCubeAuthInfo://icube.cloudide，
// 切号写回后客户端解不出会话，表现为「切完号退登录」，而面板还报成功。
func TestTraeSnapshotStale(t *testing.T) {
	old := &TraeSnapshot{UserID: "1", Storage: `{"icube_gtm":{"users":{"1":{}}}}`}
	if stale, reason := TraeSnapshotStale(old); !stale || reason == "" {
		t.Fatalf("旧版快照应判定为 stale，得到 stale=%v reason=%q", stale, reason)
	}

	fresh := &TraeSnapshot{UserID: "2", Storage: `{"iCubeAuthInfo://icube.cloudide":"dGMFEAAA..."}`}
	if stale, reason := TraeSnapshotStale(fresh); stale {
		t.Fatalf("新格式快照不应判定为 stale：%s", reason)
	}

	if stale, _ := TraeSnapshotStale(nil); !stale {
		t.Fatal("nil 快照应判定为 stale")
	}
}

// TestRestoreTraeSnapshotRejectsStale 拒绝写盘：不能把旧快照覆盖到真实 storage.json。
func TestRestoreTraeSnapshotRejectsStale(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("APPDATA", dir)
	if err := os.MkdirAll(filepath.Join(dir, "Trae CN", "User", "globalStorage"), 0o755); err != nil {
		t.Fatal(err)
	}
	target := filepath.Join(dir, "Trae CN", "User", "globalStorage", "storage.json")
	original := `{"keep":"me"}`
	if err := os.WriteFile(target, []byte(original), 0o644); err != nil {
		t.Fatal(err)
	}

	err := RestoreTraeSnapshot(&TraeSnapshot{UserID: "1", Storage: `{"old":true}`}, false)
	if err == nil || !strings.Contains(err.Error(), "拒绝切号") {
		t.Fatalf("旧快照应被拒绝，得到 %v", err)
	}
	got, _ := os.ReadFile(target)
	if string(got) != original {
		t.Fatalf("拒绝时不得改动 storage.json，实际变成 %q", string(got))
	}
}
