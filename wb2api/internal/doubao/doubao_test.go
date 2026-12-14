package doubao

import (
	"os"
	"path/filepath"
	"testing"
)

// TestCopyCookiesDBCopiesSidecars Cookie 库必须连 WAL/SHM 边车一起拷。
//
// Chromium 的 Cookies 库跑在 WAL 模式：新写入的 Cookie 先落在 `Cookies-wal`，
// checkpoint 之后才并回主库。只拷主库会拿到旧快照 —— 用户在客户端里刚登录完，
// 面板提取到的还是没有新 sessionid 的那一版，于是误报「未登录」。
func TestCopyCookiesDBCopiesSidecars(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "Cookies")
	if err := os.WriteFile(src, []byte("main-db"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(src+"-wal", []byte("wal-log"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(src+"-shm", []byte("shm"), 0o600); err != nil {
		t.Fatal(err)
	}
	dst := filepath.Join(dir, "copy.db")
	if err := CopyCookiesDB(src, dst); err != nil {
		t.Fatalf("拷贝失败: %v", err)
	}
	for _, name := range []string{dst, dst + "-wal", dst + "-shm"} {
		if _, err := os.Stat(name); err != nil {
			t.Fatalf("缺少 %s: %v", filepath.Base(name), err)
		}
	}
	if b, _ := os.ReadFile(dst + "-wal"); string(b) != "wal-log" {
		t.Fatalf("wal 内容不对: %q", string(b))
	}
}

// TestCopyCookiesDBWithoutSidecars 没有边车（已 checkpoint）是正常情况，不报错。
func TestCopyCookiesDBWithoutSidecars(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "Cookies")
	if err := os.WriteFile(src, []byte("main-db"), 0o600); err != nil {
		t.Fatal(err)
	}
	dst := filepath.Join(dir, "copy.db")
	if err := CopyCookiesDB(src, dst); err != nil {
		t.Fatalf("没有边车不应报错: %v", err)
	}
	if _, err := os.Stat(dst + "-wal"); !os.IsNotExist(err) {
		t.Fatalf("不该凭空造一个 -wal：%v", err)
	}
}

// TestCopyCookiesDBMissingSource 源文件不存在时要如实报错（而不是生成空库）。
func TestCopyCookiesDBMissingSource(t *testing.T) {
	dir := t.TempDir()
	if err := CopyCookiesDB(filepath.Join(dir, "nope"), filepath.Join(dir, "copy.db")); err == nil {
		t.Fatal("源文件不存在时必须报错")
	}
}
