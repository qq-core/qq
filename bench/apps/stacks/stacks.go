package main

import (
	"bufio"
	"io"
	"maps"
	"os"
	"slices"
	"strconv"
	"strings"
)

func readText(path string) string {
	file, err := os.Open(path)
	if err != nil {
		panic(err)
	}
	defer file.Close()

	var text strings.Builder
	if info, err := file.Stat(); err == nil {
		if size := int(info.Size()); size > 0 && int64(size) == info.Size() {
			text.Grow(size)
		}
	}
	if _, err := io.Copy(&text, file); err != nil {
		panic(err)
	}
	return text.String()
}

func main() {
	data := readText(os.Args[1])
	own := make(map[string]uint64)
	for line := range strings.Lines(data) {
		if n := len(line); line[n-1] == '\n' {
			line = strings.TrimSuffix(line[:n-1], "\r")
		}
		i := strings.LastIndexByte(line, ' ')
		if i < 0 {
			panic("missing sample count")
		}
		n, err := strconv.ParseUint(line[i+1:], 10, 64)
		if err != nil {
			panic(err)
		}
		own[line[:i]] += n
	}

	// Expand each distinct stack once, regardless of how often it was sampled.
	total := maps.Clone(own)
	for path, n := range own {
		for {
			i := strings.LastIndexByte(path, ';')
			if i < 0 {
				break
			}
			path = path[:i]
			total[path] += n
		}
	}

	type entry struct {
		path          string
		samples, self uint64
	}
	rows := make([]entry, 0, len(total))
	for path, samples := range total {
		rows = append(rows, entry{path, samples, own[path]})
	}
	slices.SortFunc(rows, func(a, b entry) int { return strings.Compare(a.path, b.path) })

	out := bufio.NewWriterSize(os.Stdout, 8192)
	for _, e := range rows {
		row := append(out.AvailableBuffer(), e.path...)
		row = strconv.AppendUint(append(row, '\t'), e.samples, 10)
		row = strconv.AppendUint(append(row, '\t'), e.self, 10)
		if _, err := out.Write(append(row, '\n')); err != nil {
			panic(err)
		}
	}
	if err := out.Flush(); err != nil {
		panic(err)
	}
}
