package cacheutil

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"time"
)

var cachedTorrentNameRe = regexp.MustCompile(`^[0-9a-f]{40}\.torrent$`)

func isUNCOrDevicePath(path string) bool {
	if len(path) < 2 {
		return false
	}
	return (path[0] == '\\' || path[0] == '/') && (path[1] == '\\' || path[1] == '/')
}

const (
	// DefaultMetadataMaxAge is the default retention period for cached metadata files.
	DefaultMetadataMaxAge = 30 * 24 * time.Hour
	// DefaultMetadataMaxFiles is the default maximum number of cached metadata files.
	DefaultMetadataMaxFiles = 200
	// DefaultMetadataMaxBytes is the default maximum total size of cached metadata files.
	DefaultMetadataMaxBytes int64 = 64 << 20
)

// Dir returns the cache root directory, honoring THC_CACHE_DIR if non-empty,
// otherwise using os.UserCacheDir()/torrent-healthchecker with a fallback next
// to the executable if os.UserCacheDir fails.
func Dir() (string, error) {
	if custom := os.Getenv("THC_CACHE_DIR"); custom != "" {
		if !filepath.IsAbs(custom) {
			return "", fmt.Errorf("THC_CACHE_DIR must be an absolute path")
		}
		return custom, nil
	}
	if base, err := os.UserCacheDir(); err == nil && base != "" {
		return filepath.Join(base, "torrent-healthchecker"), nil
	}
	exe, err := os.Executable()
	if err != nil {
		return "", fmt.Errorf("resolve cache dir: %w", err)
	}
	return filepath.Join(filepath.Dir(exe), ".healthchecker-cache"), nil
}

// MetadataDir returns the metadata cache directory under Dir().
func MetadataDir() (string, error) {
	dir, err := Dir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, "metadata"), nil
}

// DHTNodesPath returns the persisted DHT nodes file path under Dir().
func DHTNodesPath() (string, error) {
	dir, err := Dir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, "dht", "nodes.json"), nil
}

// ReadBoundedFile reads a regular non-symlink file whose size does not exceed maxBytes.
func ReadBoundedFile(path string, maxBytes int64) ([]byte, error) {
	if maxBytes < 0 {
		return nil, fmt.Errorf("invalid maxBytes %d", maxBytes)
	}
	if isUNCOrDevicePath(path) {
		return nil, fmt.Errorf("refusing UNC or device path %q", path)
	}
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if info.Mode()&os.ModeSymlink != 0 {
		return nil, fmt.Errorf("refusing symlink %q", path)
	}
	if !info.Mode().IsRegular() {
		return nil, fmt.Errorf("refusing non-regular file %q", path)
	}
	if info.Size() > maxBytes {
		return nil, fmt.Errorf("file %q size %d exceeds max %d", path, info.Size(), maxBytes)
	}

	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()

	data, err := io.ReadAll(io.LimitReader(f, maxBytes+1))
	if err != nil {
		return nil, err
	}
	if int64(len(data)) > maxBytes {
		return nil, fmt.Errorf("file %q read exceeds max %d", path, maxBytes)
	}
	return data, nil
}

// WriteAtomic writes data to path atomically via a temporary file in the target directory.
func WriteAtomic(path string, data []byte) error {
	if isUNCOrDevicePath(path) {
		return fmt.Errorf("refusing UNC or device path %q", path)
	}
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}

	tmp, err := os.CreateTemp(dir, ".tmp-*")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = tmp.Close()
			_ = os.Remove(tmpName)
		}
	}()

	if _, err := tmp.Write(data); err != nil {
		return err
	}
	if err := tmp.Sync(); err != nil {
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmpName, path); err != nil {
		return err
	}
	cleanup = false
	return nil
}

type cachedFile struct {
	path    string
	size    int64
	modTime time.Time
}

// EvictOld removes expired regular files in dir and then removes oldest regular files
// until remaining count <= maxFiles and total size <= maxTotalBytes.
func EvictOld(dir string, maxAge time.Duration, maxFiles int, maxTotalBytes int64) error {
	entries, err := os.ReadDir(dir)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return err
	}

	now := time.Now()
	var kept []cachedFile
	var totalBytes int64

	for _, entry := range entries {
		if !cachedTorrentNameRe.MatchString(entry.Name()) {
			continue
		}
		fullPath := filepath.Join(dir, entry.Name())
		info, err := os.Lstat(fullPath)
		if err != nil {
			if errors.Is(err, os.ErrNotExist) {
				continue
			}
			return err
		}
		if info.Mode()&os.ModeSymlink != 0 || !info.Mode().IsRegular() {
			continue
		}

		if maxAge > 0 && now.Sub(info.ModTime()) > maxAge {
			if err := os.Remove(fullPath); err != nil && !errors.Is(err, os.ErrNotExist) {
				return err
			}
			continue
		}

		kept = append(kept, cachedFile{
			path:    fullPath,
			size:    info.Size(),
			modTime: info.ModTime(),
		})
		totalBytes += info.Size()
	}

	sort.Slice(kept, func(i, j int) bool {
		if !kept[i].modTime.Equal(kept[j].modTime) {
			return kept[i].modTime.Before(kept[j].modTime)
		}
		return kept[i].path < kept[j].path
	})

	count := len(kept)
	for _, f := range kept {
		if count <= maxFiles && totalBytes <= maxTotalBytes {
			break
		}
		if err := os.Remove(f.path); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
		count--
		totalBytes -= f.size
	}
	return nil
}
