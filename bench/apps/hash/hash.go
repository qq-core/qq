package main

import (
	"bytes"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/binary"
	"errors"
	"fmt"
	"hash/crc32"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
)

type entry struct {
	name   string
	size   uint64
	digest []byte
	sum    uint32
}

func (e *entry) scan(root string, buf []byte) error {
	f, err := os.Open(root + e.name)
	if err != nil {
		return err
	}
	defer f.Close()
	h := sha256.New()
	for {
		n, err := f.Read(buf)
		if n > 0 {
			h.Write(buf[:n])
			e.sum = crc32.Update(e.sum, crc32.IEEETable, buf[:n])
			e.size += uint64(n)
		}
		if err == io.EOF {
			break
		}
		if err != nil {
			return err
		}
	}
	e.digest = h.Sum(nil)
	return nil
}

func publish(dst string, data []byte, durable bool) error {
	// Split leaves each parent component for the filesystem to resolve in order.
	dir, base := filepath.Split(dst)
	if base == "" || base == "." || base == ".." {
		return errors.New("invalid output path")
	}
	if dir == "" {
		dir = "."
	}
	parent, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer parent.Close()
	parentFD := int(parent.Fd())
	if info, err := os.Lstat(dst); err == nil {
		if mode := info.Mode(); !mode.IsRegular() && mode&os.ModeSymlink == 0 {
			return errors.New("invalid output file type")
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	for i := 0; i < 32; i++ {
		name := fmt.Sprintf(".qhash-%d-%d", os.Getpid(), i)
		if name == base {
			continue
		}
		fd, err := syscall.Openat(parentFD, name,
			syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_CLOEXEC|syscall.O_NOFOLLOW,
			0600)
		if err == syscall.EEXIST {
			continue
		}
		if err != nil {
			return err
		}
		stage := os.NewFile(uintptr(fd), name)
		if n, writeErr := stage.Write(data); writeErr != nil {
			err = writeErr
		} else if n != len(data) {
			err = io.ErrShortWrite
		}
		if err == nil && durable {
			err = stage.Sync()
		}
		if closeErr := stage.Close(); err == nil {
			err = closeErr
		}
		if err != nil {
			_ = syscall.Unlinkat(parentFD, name)
			return err
		}
		if err = syscall.Renameat(parentFD, name, parentFD, base); err != nil {
			_ = syscall.Unlinkat(parentFD, name)
			return err
		}
		if durable {
			return parent.Sync()
		}
		return nil
	}
	return errors.New("no free staging name")
}

func trimRootSlashes(root string) string {
	if root == "" {
		return root
	}
	trimmed := strings.TrimRight(root, string(os.PathSeparator))
	if trimmed == "" {
		return string(os.PathSeparator)
	}
	return trimmed
}

// Keep the root spelling intact so the filesystem resolves each component in order.
func collect(root, prefix string, entries *[]entry) error {
	children, err := os.ReadDir(root + prefix)
	if err != nil {
		return err
	}
	for _, child := range children {
		name := prefix + child.Name()
		if child.IsDir() {
			if err := collect(root, name+string(os.PathSeparator), entries); err != nil {
				return err
			}
		} else if child.Type().IsRegular() {
			*entries = append(*entries, entry{name: name})
		}
	}
	return nil
}

func manifest(root, dst string, workers int, durable bool) error {
	info, err := os.Lstat(root)
	if err != nil {
		return err
	}
	if !info.IsDir() {
		return errors.New("expected a directory")
	}
	if !strings.HasSuffix(root, string(os.PathSeparator)) {
		root += string(os.PathSeparator)
	}
	var entries []entry
	if err := collect(root, "", &entries); err != nil {
		return err
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].name < entries[j].name })
	var wg sync.WaitGroup
	errs := make([]error, workers)
	scan := func(k int) {
		buf := make([]byte, 128<<10)
		for i := len(entries) * k / workers; i < len(entries)*(k+1)/workers; i++ {
			if err := entries[i].scan(root, buf); err != nil {
				errs[k] = err
				return
			}
		}
	}
	for k := 1; k < workers; k++ {
		wg.Add(1)
		go func(k int) { defer wg.Done(); scan(k) }(k)
	}
	scan(0)
	wg.Wait()
	for _, err := range errs {
		if err != nil {
			return err
		}
	}

	var out bytes.Buffer
	out.WriteString("QHASH001")
	le := binary.LittleEndian
	out.Write(le.AppendUint32(nil, uint32(len(entries))))
	for _, e := range entries {
		out.Write(le.AppendUint32(nil, uint32(len(e.name))))
		out.WriteString(e.name)
		out.Write(le.AppendUint64(nil, e.size))
		out.Write(e.digest)
		out.Write(le.AppendUint32(nil, e.sum))
	}
	mac := hmac.New(sha256.New, []byte("qq-hash benchmark key"))
	mac.Write(out.Bytes())
	out.Write(mac.Sum(nil))
	return publish(dst, out.Bytes(), durable)
}

func main() {
	if len(os.Args) != 5 {
		os.Exit(2)
	}
	durable := false
	if os.Args[4] == "--durable" {
		durable = true
	} else if os.Args[4] != "--no-fsync" {
		os.Exit(2)
	}
	n, err := strconv.ParseUint(os.Args[3], 10, 8)
	if err != nil || n < 1 || n > 64 {
		os.Exit(2)
	}
	if err := manifest(trimRootSlashes(os.Args[1]), os.Args[2], int(n), durable); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
