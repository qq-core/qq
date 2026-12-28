package main

import (
	"slices"
	"testing"
)

func TestReportsLineEndings(t *testing.T) {
	input := []byte("/raw\t503\t3\t20\r\n/other\t200\t11\t10\n/raw\t200\t9\t5")
	reports := collectReports(input)
	if len(reports) != 2 {
		t.Fatalf("got %d routes, want 2", len(reports))
	}
	r := reports["/raw"]
	if r == nil || r.errors != 1 || r.total != 12 || !slices.Equal(r.times, []uint64{20, 5}) {
		t.Fatalf("wrong report for /raw: %+v", r)
	}
}
