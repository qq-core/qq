package main

import (
	"fmt"
	"strconv"
	"strings"
)

const data = `101,east,420,ok
102,west,150,skip
103,north,bad,ok
104,south,890,ok
105,east,305,ok
106,west,75,err
107,north,1250,ok
108,south,,ok
109,east,640,ok
110,west,95,ok
`

func parseCSV(src string) (uint64, uint64) {
	var sum, ok uint64
	for len(src) > 0 {
		line, rest, _ := strings.Cut(src, "\n")
		src = rest
		_, afterID, _ := strings.Cut(line, ",")
		_, afterRegion, _ := strings.Cut(afterID, ",")
		amount, status, _ := strings.Cut(afterRegion, ",")
		if status != "ok" {
			continue
		}
		if v, err := strconv.ParseUint(amount, 10, 64); err == nil {
			sum += v
			ok++
		}
	}
	return sum, ok
}

func main() {
	var total, count uint64
	for i := 0; i < 40000; i++ {
		s, ok := parseCSV(data)
		total += s
		count += ok
	}
	fmt.Println(total*1000 + count)
}
