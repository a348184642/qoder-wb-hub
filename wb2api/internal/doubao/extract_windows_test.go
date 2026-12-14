//go:build windows

package doubao

import (
	"bytes"
	"testing"

	"github.com/linguo2625469/workbuddy2api-panel/internal/ideauth"
)

func gcmEncode(t *testing.T, key, plain []byte) []byte {
	t.Helper()
	iv := bytes.Repeat([]byte{7}, 12)
	body, err := ideauth.GCMEncryptIV12(key, plain, iv)
	if err != nil {
		t.Fatalf("加密失败: %v", err)
	}
	return append([]byte("v10"), body...)
}

// TestDecryptCookieValueStrips32BytePrefix Chromium v10 明文 = 32 字节校验块 + 值。
func TestDecryptCookieValueStrips32BytePrefix(t *testing.T) {
	key := bytes.Repeat([]byte{1}, 32)
	prefix := bytes.Repeat([]byte{0xff}, 32) // 校验块一般不可打印
	enc := gcmEncode(t, key, append(append([]byte{}, prefix...), []byte("abc123")...))
	got, err := decryptCookieValue(key, enc)
	if err != nil {
		t.Fatalf("解密失败: %v", err)
	}
	if got != "abc123" {
		t.Fatalf("值应为 abc123，实际 %q", got)
	}
}

// TestDecryptCookieValueEmptyValueIsEmpty 值为空时明文恰好 32 字节：
// 旧实现用 `len > 32` 判前缀，于是把这 32 字节二进制哈希当成 Cookie 值返回
// （注入页面是一堆乱码，签到必判未登录）。
func TestDecryptCookieValueEmptyValueIsEmpty(t *testing.T) {
	key := bytes.Repeat([]byte{2}, 32)
	enc := gcmEncode(t, key, bytes.Repeat([]byte{0xab}, 32))
	got, err := decryptCookieValue(key, enc)
	if err != nil {
		t.Fatalf("解密失败: %v", err)
	}
	if got != "" {
		t.Fatalf("空值必须返回空串，实际 %q（%d 字节）", got, len(got))
	}
}

// TestDecryptCookieValuePlainPrintableStays 明文整体可打印（老库无前缀）时原样返回。
func TestDecryptCookieValuePlainPrintableStays(t *testing.T) {
	key := bytes.Repeat([]byte{3}, 32)
	enc := gcmEncode(t, key, []byte("plain-value-32-bytes-long-abcdefg"))
	got, err := decryptCookieValue(key, enc)
	if err != nil {
		t.Fatalf("解密失败: %v", err)
	}
	if got != "plain-value-32-bytes-long-abcdefg" {
		t.Fatalf("可打印明文应原样返回，实际 %q", got)
	}
}
