package main

import (
	"bytes"
	"fmt"
	"maps"
	"os"
	"slices"
	"strconv"
)

type report struct {
	errors, total uint64
	times         []uint64
}

func number(field []byte) uint64 {
	n, err := strconv.ParseUint(string(field), 10, 64)
	if err != nil {
		panic(err)
	}
	return n
}

func collectReports(input []byte) map[string]*report {
	reports := make(map[string]*report)
	tab := []byte{'\t'}
	for line := range bytes.Lines(input) {
		if n := len(line); line[n-1] == '\n' {
			line = bytes.TrimSuffix(line[:n-1], []byte{'\r'})
		}
		route, fields, _ := bytes.Cut(line, tab)
		status, fields, _ := bytes.Cut(fields, tab)
		size, latency, _ := bytes.Cut(fields, tab)
		r := reports[string(route)]
		if r == nil {
			r = &report{}
			reports[string(route)] = r
		}
		if number(status) >= 500 {
			r.errors++
		}
		r.total += number(size)
		r.times = append(r.times, number(latency))
	}
	return reports
}

func main() {
	input, err := os.ReadFile(os.Args[1])
	if err != nil {
		panic(err)
	}
	reports := collectReports(input)
	for _, route := range slices.Sorted(maps.Keys(reports)) {
		r := reports[route]
		slices.Sort(r.times)
		n := len(r.times)
		percentile := func(p int) uint64 { return r.times[(n*p-1)/100] }
		if _, err := fmt.Printf("%s\t%d\t%d\t%d\t%d\t%d\t%d\n",
			route, n, r.errors, r.total, percentile(50), percentile(95), percentile(99)); err != nil {
			panic(err)
		}
	}
}
