package main

import (
	"bufio"
	"bytes"
	"maps"
	"math"
	"os"
	"slices"
	"strconv"
)

type report struct {
	errors, total uint64
	times         []uint64
}

func nextNumber(fields []byte) (uint64, []byte) {
	if len(fields) < 2 || fields[0] != '\t' || fields[1]-'0' > 9 {
		panic("missing number")
	}
	const limit = math.MaxUint64 / 10
	n := uint64(fields[1] - '0')
	for i, b := range fields[2:] {
		d := b - '0'
		if d > 9 {
			return n, fields[i+2:]
		}
		if n > limit || n == limit && d > math.MaxUint64%10 {
			panic("invalid number")
		}
		n = n*10 + uint64(d)
	}
	return n, nil
}

func collectReports(input []byte) map[string]*report {
	reports := make(map[string]*report)
	for len(input) > 0 {
		i := bytes.IndexByte(input, '\t')
		if i < 0 || bytes.IndexByte(input[:i], '\n') >= 0 {
			panic("missing fields")
		}
		route, fields := input[:i], input[i:]
		status, fields := nextNumber(fields)
		size, fields := nextNumber(fields)
		latency, tail := nextNumber(fields)
		switch {
		case len(tail) == 0:
			input = nil
		case tail[0] == '\n':
			input = tail[1:]
		case len(tail) >= 2 && tail[0] == '\r' && tail[1] == '\n':
			input = tail[2:]
		default:
			panic("expected end of row")
		}
		r := reports[string(route)]
		if r == nil {
			r = &report{}
			reports[string(route)] = r
		}
		if status >= 500 {
			r.errors++
		}
		r.total += size
		r.times = append(r.times, latency)
	}
	return reports
}

func main() {
	input, err := os.ReadFile(os.Args[1])
	if err != nil {
		panic(err)
	}
	reports := collectReports(input)
	out := bufio.NewWriterSize(os.Stdout, 8192)
	for _, route := range slices.Sorted(maps.Keys(reports)) {
		r := reports[route]
		slices.Sort(r.times)
		n := len(r.times)
		percentile := func(p int) uint64 { return r.times[(n*p-1)/100] }
		row := append(out.AvailableBuffer(), route...)
		for _, v := range [...]uint64{uint64(n), r.errors, r.total, percentile(50), percentile(95), percentile(99)} {
			row = strconv.AppendUint(append(row, '\t'), v, 10)
		}
		if _, err := out.Write(append(row, '\n')); err != nil {
			panic(err)
		}
	}
	if err := out.Flush(); err != nil {
		panic(err)
	}
}
