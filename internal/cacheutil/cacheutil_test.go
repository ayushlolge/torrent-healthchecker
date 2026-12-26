package cacheutil

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestConstantsAndPaths(t *testing.T) {
	if DefaultMetadataMaxAge != 30*24*time.Hour {
		t.Fatalf("DefaultMetadataMaxAge = %v, want 720h", DefaultMetadataMaxAge)
	}
	if DefaultMetadataMaxFiles != 200 {
		t.Fatalf("DefaultMetadataMaxFiles = %d, want 200", DefaultMetadataMaxFiles)
	}
	if DefaultMetadataMaxBytes != 64<<20 {
		t.Fatalf("DefaultMetadataMaxBytes = %d, want %d", DefaultMetadataMaxBytes, 64<<20)
	}

	custom := filepath.Join(t.TempDir(), "custom-cache")
	t.Setenv("THC_CACHE_DIR", custom)

	dir, err := Dir()
	if err != nil {
		t.Fatalf("Dir() error: %v", err)
	}
	if dir != custom {
		t.Fatalf("Dir() = %q, want %q", dir, custom)
	}

	metaDir, err := MetadataDir()
	if err != nil {
		t.Fatalf("MetadataDir() error: %v", err)
	}
	if metaDir != filepath.Join(custom, "metadata") {
		t.Fatalf("MetadataDir() = %q, want %q", metaDir, filepath.Join(custom, "metadata"))
	}

	dhtPath, err := DHTNodesPath()
	if err != nil {
		t.Fatalf("DHTNodesPath() error: %v", err)
	}
	if dhtPath != filepath.Join(custom, "dht", "nodes.json") {
		t.Fatalf("DHTNodesPath() = %q, want %q", dhtPath, filepath.Join(custom, "dht", "nodes.json"))
	}
}

func TestDirDefaultWithoutEnv(t *testing.T) {
	t.Setenv("THC_CACHE_DIR", "")
	dir, err := Dir()
	if err != nil {
		t.Fatalf("Dir() without env error: %v", err)
	}
	if filepath.Base(dir) != "torrent-healthchecker" && filepath.Base(dir) != ".healthchecker-cache" {
		t.Fatalf("unexpected default Dir() = %q", dir)
	}
}

func TestDirRejectsRelativeEnv(t *testing.T) {
	t.Setenv("THC_CACHE_DIR", filepath.Join("relative", "cache"))
	if _, err := Dir(); err == nil {
		t.Fatal("expected relative THC_CACHE_DIR to be rejected")
	}
}

func TestRejectsUNCAndDevicePaths(t *testing.T) {
	badPaths := []string{
		`\\server\share\file.torrent`,
		`//server/share/file.torrent`,
		`\\.\pipe\healthchecker`,
		`\\?\C:\temp\file.torrent`,
	}
	for _, p := range badPaths {
		if _, err := ReadBoundedFile(p, 1024); err == nil {
			t.Fatalf("ReadBoundedFile(%q) succeeded, want error", p)
		}
		if err := WriteAtomic(p, []byte("x")); err == nil {
			t.Fatalf("WriteAtomic(%q) succeeded, want error", p)
		}
	}
}

func TestWriteAtomicAndReadBoundedFile(t *testing.T) {
	root := t.TempDir()
	target := filepath.Join(root, "nested", "data.bin")

	payload := []byte("hello world")
	if err := WriteAtomic(target, payload); err != nil {
		t.Fatalf("WriteAtomic error: %v", err)
	}

	got, err := ReadBoundedFile(target, int64(len(payload)))
	if err != nil {
		t.Fatalf("ReadBoundedFile exact limit error: %v", err)
	}
	if !bytes.Equal(got, payload) {
		t.Fatalf("ReadBoundedFile = %q, want %q", got, payload)
	}

	// Overwrite existing file cleanly
	payload2 := []byte("updated-bytes")
	if err := WriteAtomic(target, payload2); err != nil {
		t.Fatalf("WriteAtomic overwrite error: %v", err)
	}
	got2, err := ReadBoundedFile(target, 1024)
	if err != nil {
		t.Fatalf("ReadBoundedFile after overwrite error: %v", err)
	}
	if !bytes.Equal(got2, payload2) {
		t.Fatalf("ReadBoundedFile = %q, want %q", got2, payload2)
	}

	// No temp files left behind
	entries, err := os.ReadDir(filepath.Dir(target))
	if err != nil {
		t.Fatalf("ReadDir error: %v", err)
	}
	if len(entries) != 1 || entries[0].Name() != "data.bin" {
		t.Fatalf("unexpected files in dir after WriteAtomic: %v", entries)
	}

	// Exceeds maxBytes
	if _, err := ReadBoundedFile(target, int64(len(payload2)-1)); err == nil {
		t.Fatalf("ReadBoundedFile should fail when file exceeds maxBytes")
	}

	// Directory is not a regular file
	if _, err := ReadBoundedFile(filepath.Dir(target), 1024); err == nil {
		t.Fatalf("ReadBoundedFile should fail on directory")
	}
}

func TestReadBoundedFileRejectsSymlink(t *testing.T) {
	root := t.TempDir()
	realFile := filepath.Join(root, "real.txt")
	if err := os.WriteFile(realFile, []byte("secret"), 0o600); err != nil {
		t.Fatalf("WriteFile: %v", err)
	}
	linkPath := filepath.Join(root, "link.txt")
	if err := os.Symlink(realFile, linkPath); err != nil {
		if runtime.GOOS == "windows" {
			t.Skipf("symlinks unavailable without privilege on Windows: %v", err)
		}
		t.Fatalf("Symlink: %v", err)
	}

	if _, err := ReadBoundedFile(linkPath, 1024); err == nil {
		t.Fatalf("ReadBoundedFile should reject symlink")
	}
}

func TestEvictOldMissingDir(t *testing.T) {
	missing := filepath.Join(t.TempDir(), "does-not-exist")
	if err := EvictOld(missing, time.Hour, 10, 1024); err != nil {
		t.Fatalf("EvictOld on missing dir = %v, want nil", err)
	}
}

func TestEvictOldTTLMaxFilesAndMaxTotalBytes(t *testing.T) {
	dir := t.TempDir()
	now := time.Now()

	writeWithTime := func(name string, size int, age time.Duration) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, bytes.Repeat([]byte("x"), size), 0o600); err != nil {
			t.Fatalf("WriteFile %s: %v", name, err)
		}
		mt := now.Add(-age)
		if err := os.Chtimes(p, mt, mt); err != nil {
			t.Fatalf("Chtimes %s: %v", name, err)
		}
		return p
	}

	// Subdirectory should be ignored (not a regular file)
	subdir := filepath.Join(dir, "subdir")
	if err := os.Mkdir(subdir, 0o700); err != nil {
		t.Fatalf("Mkdir: %v", err)
	}

	// Optional symlink should be ignored/skipped
	symTarget := filepath.Join(t.TempDir(), "outside.txt")
	if err := os.WriteFile(symTarget, []byte("keep"), 0o600); err != nil {
		t.Fatalf("WriteFile symTarget: %v", err)
	}
	symPath := filepath.Join(dir, "link")
	hasSymlink := true
	if err := os.Symlink(symTarget, symPath); err != nil {
		hasSymlink = false
	}

	// Non-matching filenames must be left untouched.
	for _, keep := range []string{".tmp-12345", "unrelated.txt", strings.Repeat("A", 40) + ".torrent", "short.torrent"} {
		writeWithTime(keep, 100, 10*time.Hour)
	}

	expiredName := strings.Repeat("0", 40) + ".torrent"
	old1Name := strings.Repeat("1", 40) + ".torrent"
	old2Name := strings.Repeat("2", 40) + ".torrent"
	midName := strings.Repeat("3", 40) + ".torrent"
	newName := strings.Repeat("4", 40) + ".torrent"

	// Expired by TTL (> 2h)
	writeWithTime(expiredName, 10, 3*time.Hour)
	// Within TTL, oldest -> newest
	writeWithTime(old1Name, 30, 90*time.Minute)
	writeWithTime(old2Name, 30, 60*time.Minute)
	writeWithTime(midName, 30, 30*time.Minute)
	writeWithTime(newName, 30, 5*time.Minute)

	// Max age = 2h -> removes expiredName.
	// Remaining 4 matching files = 120 bytes.
	// MaxFiles = 3 -> would keep 3, but MaxTotalBytes = 70 forces keeping only midName (30) + newName (30) = 60 bytes.
	if err := EvictOld(dir, 2*time.Hour, 3, 70); err != nil {
		t.Fatalf("EvictOld error: %v", err)
	}

	mustNotExist := []string{expiredName, old1Name, old2Name}
	for _, name := range mustNotExist {
		if _, err := os.Stat(filepath.Join(dir, name)); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("expected %s to be evicted, stat err = %v", name, err)
		}
	}

	mustExist := []string{midName, newName, ".tmp-12345", "unrelated.txt", strings.Repeat("A", 40) + ".torrent", "short.torrent"}
	for _, name := range mustExist {
		if _, err := os.Stat(filepath.Join(dir, name)); err != nil {
			t.Fatalf("expected %s to remain, stat err = %v", name, err)
		}
	}

	if _, err := os.Stat(subdir); err != nil {
		t.Fatalf("expected subdir to remain untouched, err = %v", err)
	}
	if hasSymlink {
		if _, err := os.Lstat(symPath); err != nil {
			t.Fatalf("expected symlink to be skipped, err = %v", err)
		}
	}
}

func TestEvictOldMaxFilesOnly(t *testing.T) {
	dir := t.TempDir()
	now := time.Now()
	names := []string{
		strings.Repeat("a", 40) + ".torrent",
		strings.Repeat("b", 40) + ".torrent",
		strings.Repeat("c", 40) + ".torrent",
		strings.Repeat("d", 40) + ".torrent",
	}
	for i, name := range names {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte("1234"), 0o600); err != nil {
			t.Fatalf("WriteFile: %v", err)
		}
		mt := now.Add(-time.Duration(4-i) * time.Minute)
		if err := os.Chtimes(p, mt, mt); err != nil {
			t.Fatalf("Chtimes: %v", err)
		}
	}

	if err := EvictOld(dir, time.Hour, 2, 1024); err != nil {
		t.Fatalf("EvictOld: %v", err)
	}

	for _, evicted := range names[:2] {
		if _, err := os.Stat(filepath.Join(dir, evicted)); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("expected %s to be evicted", evicted)
		}
	}
	for _, kept := range names[2:] {
		if _, err := os.Stat(filepath.Join(dir, kept)); err != nil {
			t.Fatalf("expected %s to remain: %v", kept, err)
		}
	}
}
