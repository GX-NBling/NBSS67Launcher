package main

import (
	"archive/zip"
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const userAgent = "NBSS67Launcher/0.1 (fetcher)"

type Download struct {
	URL      string `json:"url"`
	Dest     string `json:"dest"`
	Size     int64  `json:"size"`
	SHA1     string `json:"sha1"`
	SHA256   string `json:"sha256"`
	Optional bool   `json:"optional"`
	Label    string `json:"label"`
}

type Native struct {
	Jar     string   `json:"jar"`
	Dest    string   `json:"dest"`
	Exclude []string `json:"exclude"`
}

type Job struct {
	ID          string     `json:"id"`
	Concurrency int        `json:"concurrency"`
	Phase       string     `json:"phase"`
	Message     string     `json:"message"`
	Downloads   []Download `json:"downloads"`
	Natives     []Native   `json:"natives"`
}

type Emitter struct {
	mu  sync.Mutex
	enc *json.Encoder
}

func (e *Emitter) Send(value any) {
	e.mu.Lock()
	defer e.mu.Unlock()
	_ = e.enc.Encode(value)
}

type Stats struct {
	FilesDone  atomic.Int64
	BytesDone  atomic.Int64
	Skipped    atomic.Int64
	FilesTotal int64
	BytesTotal int64
}

func main() {
	jobPath := flag.String("job", "", "path to job json")
	flag.Parse()
	if *jobPath == "" {
		fmt.Fprintln(os.Stderr, "nbss-fetcher: --job is required")
		os.Exit(2)
	}
	raw, err := os.ReadFile(*jobPath)
	if err != nil {
		fmt.Fprintf(os.Stderr, "nbss-fetcher: read job: %v\n", err)
		os.Exit(2)
	}
	var job Job
	if err := json.Unmarshal(raw, &job); err != nil {
		fmt.Fprintf(os.Stderr, "nbss-fetcher: parse job: %v\n", err)
		os.Exit(2)
	}
	if job.Concurrency <= 0 || job.Concurrency > 64 {
		job.Concurrency = 16
	}
	em := &Emitter{enc: json.NewEncoder(os.Stdout)}
	if err := run(&job, em); err != nil {
		em.Send(map[string]any{"type": "error", "message": err.Error()})
		fmt.Fprintf(os.Stderr, "nbss-fetcher: %v\n", err)
		os.Exit(1)
	}
}

func run(job *Job, em *Emitter) error {
	start := time.Now()
	stats := &Stats{FilesTotal: int64(len(job.Downloads))}
	for _, item := range job.Downloads {
		if item.Size > 0 {
			stats.BytesTotal += item.Size
		}
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	stopTick := make(chan struct{})
	var tickWG sync.WaitGroup
	tickWG.Add(1)
	go func() {
		defer tickWG.Done()
		ticker := time.NewTicker(150 * time.Millisecond)
		defer ticker.Stop()
		var lastBytes int64
		var lastTime = time.Now()
		for {
			select {
			case <-stopTick:
				return
			case <-ticker.C:
				now := time.Now()
				current := stats.BytesDone.Load()
				delta := current - lastBytes
				elapsed := now.Sub(lastTime).Seconds()
				speed := 0.0
				if elapsed > 0 {
					speed = float64(delta) / elapsed
				}
				lastBytes = current
				lastTime = now
				em.Send(map[string]any{
					"type":       "progress",
					"phase":      job.Phase,
					"done":       stats.FilesDone.Load(),
					"total":      stats.FilesTotal,
					"bytes":      current,
					"totalBytes": stats.BytesTotal,
					"speed":      speed,
					"message":    job.Message,
				})
			}
		}
	}()

	client := &http.Client{
		Timeout: 180 * time.Second,
		Transport: &http.Transport{
			MaxIdleConns:        64,
			MaxIdleConnsPerHost: 32,
			IdleConnTimeout:     90 * time.Second,
			ForceAttemptHTTP2:   true,
			Proxy:               http.ProxyFromEnvironment,
		},
	}

	type result struct {
		index int
		err   error
	}
	jobs := make(chan int)
	results := make(chan result, job.Concurrency)
	var workerWG sync.WaitGroup
	for w := 0; w < job.Concurrency; w++ {
		workerWG.Add(1)
		go func() {
			defer workerWG.Done()
			for idx := range jobs {
				if ctx.Err() != nil {
					results <- result{index: idx, err: ctx.Err()}
					continue
				}
				err := downloadOne(ctx, client, &job.Downloads[idx], stats, em)
				if err != nil {
					cancel()
				}
				results <- result{index: idx, err: err}
			}
		}()
	}
	go func() {
		workerWG.Wait()
		close(results)
	}()

	go func() {
		defer close(jobs)
		for idx := range job.Downloads {
			select {
			case jobs <- idx:
			case <-ctx.Done():
				return
			}
		}
	}()

	var firstErr error
	for res := range results {
		if res.err != nil && firstErr == nil && !errors.Is(res.err, context.Canceled) {
			firstErr = res.err
		}
		if firstErr != nil {
			cancel()
		}
	}
	close(stopTick)
	tickWG.Wait()

	if firstErr != nil {
		return firstErr
	}
	if ctx.Err() != nil && len(job.Downloads) != 0 {
		return ctx.Err()
	}

	if len(job.Natives) > 0 {
		em.Send(map[string]any{
			"type":    "phase",
			"phase":   "extract",
			"message": "正在解压原生库…",
		})
		for idx, native := range job.Natives {
			if err := extractNative(native); err != nil {
				return fmt.Errorf("extract natives (%d/%d): %w", idx+1, len(job.Natives), err)
			}
		}
	}

	em.Send(map[string]any{
		"type":       "done",
		"files":      stats.FilesTotal,
		"bytes":      stats.BytesDone.Load(),
		"totalBytes": stats.BytesTotal,
		"skipped":    stats.Skipped.Load(),
		"elapsed":    time.Since(start).Seconds(),
	})
	return nil
}

func downloadOne(ctx context.Context, client *http.Client, item *Download, stats *Stats, em *Emitter) error {
	if item.Dest == "" || item.URL == "" {
		return fmt.Errorf("invalid download entry: %q", item.Label)
	}
	if err := validateDownloadURL(item.URL); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(item.Dest), 0o755); err != nil {
		return fmt.Errorf("mkdir %s: %w", filepath.Dir(item.Dest), err)
	}
	if ok, err := verifyFile(item); err == nil && ok {
		stats.FilesDone.Add(1)
		stats.Skipped.Add(1)
		stats.BytesDone.Add(item.Size)
		return nil
	}
	var lastErr error
	for attempt := 0; attempt < 4; attempt++ {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		err := downloadAttempt(ctx, client, item, stats)
		if err == nil {
			stats.FilesDone.Add(1)
			return nil
		}
		lastErr = err
		var httpErr *HTTPStatusError
		if errors.As(err, &httpErr) && httpErr.Code == http.StatusNotFound && item.Optional {
			stats.FilesDone.Add(1)
			stats.Skipped.Add(1)
			return nil
		}
		select {
		case <-time.After(time.Duration(attempt+1) * 600 * time.Millisecond):
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	return fmt.Errorf("download %s: %w", item.Label, lastErr)
}

type HTTPStatusError struct {
	Code int
	URL  string
}

func (e *HTTPStatusError) Error() string {
	return fmt.Sprintf("HTTP %d for %s", e.Code, e.URL)
}

func validateDownloadURL(raw string) error {
	parsed, err := url.Parse(raw)
	if err != nil {
		return fmt.Errorf("invalid url: %w", err)
	}
	scheme := strings.ToLower(parsed.Scheme)
	if scheme != "http" && scheme != "https" {
		return fmt.Errorf("unsupported url scheme %q", parsed.Scheme)
	}
	if parsed.Host == "" {
		return fmt.Errorf("url missing host: %q", raw)
	}
	return nil
}

func downloadAttempt(ctx context.Context, client *http.Client, item *Download, stats *Stats) error {
	part := item.Dest + ".part"
	offset := int64(0)
	if info, err := os.Stat(part); err == nil && info.Size() > 0 && (item.Size <= 0 || info.Size() < item.Size) {
		offset = info.Size()
	} else if err == nil {
		_ = os.Remove(part)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, item.URL, nil)
	if err != nil {
		return err
	}
	req.Header.Set("User-Agent", userAgent)
	req.Header.Set("Accept-Encoding", "identity")
	if offset > 0 {
		req.Header.Set("Range", fmt.Sprintf("bytes=%d-", offset))
	}
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusRequestedRangeNotSatisfiable {
		_ = os.Remove(part)
		return fmt.Errorf("range not satisfiable")
	}
	if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusPartialContent {
		return &HTTPStatusError{Code: resp.StatusCode, URL: item.URL}
	}
	flags := os.O_CREATE | os.O_WRONLY
	if resp.StatusCode == http.StatusPartialContent && offset > 0 {
		flags |= os.O_APPEND
	} else {
		flags |= os.O_TRUNC
		offset = 0
	}
	fh, err := os.OpenFile(part, flags, 0o644)
	if err != nil {
		return err
	}
	buf := make([]byte, 256*1024)
	for {
		if ctx.Err() != nil {
			fh.Close()
			return ctx.Err()
		}
		n, readErr := resp.Body.Read(buf)
		if n > 0 {
			if _, writeErr := fh.Write(buf[:n]); writeErr != nil {
				fh.Close()
				return writeErr
			}
			stats.BytesDone.Add(int64(n))
		}
		if readErr == io.EOF {
			break
		}
		if readErr != nil {
			fh.Close()
			return readErr
		}
	}
	if err := fh.Close(); err != nil {
		return err
	}
	if item.Size > 0 {
		info, err := os.Stat(part)
		if err != nil {
			return err
		}
		if info.Size() != item.Size {
			_ = os.Remove(part)
			return fmt.Errorf("size mismatch: got %d want %d", info.Size(), item.Size)
		}
	}
	if ok, err := verifyFile(item, part); err != nil {
		return err
	} else if !ok {
		_ = os.Remove(part)
		return fmt.Errorf("hash mismatch for %s", item.Label)
	}
	_ = os.Remove(item.Dest)
	if err := os.Rename(part, item.Dest); err != nil {
		return err
	}
	return nil
}

func verifyFile(item *Download, candidates ...string) (bool, error) {
	target := item.Dest
	if len(candidates) > 0 {
		target = candidates[0]
	}
	info, err := os.Stat(target)
	if err != nil {
		return false, err
	}
	if item.Size > 0 && info.Size() != item.Size {
		return false, nil
	}
	if item.SHA1 == "" && item.SHA256 == "" {
		return true, nil
	}
	fh, err := os.Open(target)
	if err != nil {
		return false, err
	}
	defer fh.Close()
	var h1 = sha1.New()
	var h256 = sha256.New()
	var writer io.Writer = io.Discard
	if item.SHA1 != "" && item.SHA256 != "" {
		writer = io.MultiWriter(h1, h256)
	} else if item.SHA1 != "" {
		writer = h1
	} else {
		writer = h256
	}
	if _, err := io.CopyBuffer(writer, fh, make([]byte, 1024*1024)); err != nil {
		return false, err
	}
	if item.SHA1 != "" && !strings.EqualFold(hex.EncodeToString(h1.Sum(nil)), item.SHA1) {
		return false, nil
	}
	if item.SHA256 != "" && !strings.EqualFold(hex.EncodeToString(h256.Sum(nil)), item.SHA256) {
		return false, nil
	}
	return true, nil
}

const (
	maxNativeEntries     = 20000
	maxNativeFileBytes   = 256 * 1024 * 1024
	maxNativeTotalBytes  = 1024 * 1024 * 1024
	maxNativeCompressGap = 200
)

func extractNative(native Native) error {
	if native.Jar == "" || native.Dest == "" {
		return fmt.Errorf("invalid native entry")
	}
	r, err := zip.OpenReader(native.Jar)
	if err != nil {
		return err
	}
	defer r.Close()
	root, err := filepath.Abs(native.Dest)
	if err != nil {
		return err
	}
	var entries int
	var total uint64
	for _, f := range r.File {
		name := strings.ReplaceAll(f.Name, "\\", "/")
		name = strings.TrimPrefix(name, "/")
		if name == "" || f.FileInfo().IsDir() {
			continue
		}
		excluded := false
		for _, prefix := range native.Exclude {
			if prefix != "" && strings.HasPrefix(name, prefix) {
				excluded = true
				break
			}
		}
		if excluded || strings.HasPrefix(name, "META-INF/") || strings.HasSuffix(name, "module-info.class") {
			continue
		}
		if f.UncompressedSize64 > maxNativeFileBytes {
			return fmt.Errorf("native entry %s exceeds size limit", name)
		}
		if f.CompressedSize64 > 0 && f.UncompressedSize64 > 1024*1024 &&
			f.UncompressedSize64/f.CompressedSize64 > maxNativeCompressGap {
			return fmt.Errorf("native entry %s has a suspicious compression ratio", name)
		}
		entries++
		total += f.UncompressedSize64
		if entries > maxNativeEntries {
			return fmt.Errorf("too many native entries")
		}
		if total > maxNativeTotalBytes {
			return fmt.Errorf("native extraction exceeds total size limit")
		}
		clean := filepath.Clean(filepath.FromSlash(name))
		if filepath.IsAbs(clean) || strings.HasPrefix(clean, "..") {
			continue
		}
		target := filepath.Join(root, clean)
		rel, err := filepath.Rel(root, target)
		if err != nil || strings.HasPrefix(rel, "..") {
			continue
		}
		if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
			return err
		}
		src, err := f.Open()
		if err != nil {
			return err
		}
		_ = os.Remove(target)
		dst, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
		if err != nil {
			src.Close()
			return err
		}
		_, copyErr := io.Copy(dst, src)
		src.Close()
		dst.Close()
		if copyErr != nil {
			return copyErr
		}
	}
	return nil
}
