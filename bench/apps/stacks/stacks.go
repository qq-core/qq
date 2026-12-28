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

	out := bufio.NewWriter(os.Stdout)
	for _, path := range slices.Sorted(maps.Keys(total)) {
		row := append(out.AvailableBuffer(), path...)
		row = strconv.AppendUint(append(row, '\t'), total[path], 10)
		row = strconv.AppendUint(append(row, '\t'), own[path], 10)
		out.Write(append(row, '\n'))
	}
	if err := out.Flush(); err != nil {
		panic(err)
	}
}
