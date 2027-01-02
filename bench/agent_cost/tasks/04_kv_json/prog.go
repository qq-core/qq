package main

import (
	"bytes"
	"encoding/json"
	"fmt"
)

const data = `{"id":1,"kind":"job","cost":175,"ok":true}
{"id":2,"kind":"job","cost":400,"ok":false}
{"ok":true,"id":3,"cost":250,"kind":"io"}
{"id":4,"cost":90,"kind":"net","ok":true}
{"id":5,"kind":"job","ok":false,"cost":999}
{"kind":"cpu","cost":610,"ok":true,"id":6}
{"id":7,"kind":"job","cost":0,"ok":true}
{"ok":true,"cost":315,"id":8,"kind":"db"}
`

type rec struct {
	Cost uint64 `json:"cost"`
	Ok   bool   `json:"ok"`
}

func extract(src []byte) (uint64, uint64) {
	var sum, hits uint64
	var r rec
	for len(src) > 0 {
		line, rest, _ := bytes.Cut(src, []byte("\n"))
		src = rest
		// Unmarshal leaves missing fields untouched.
		r = rec{}
		if json.Unmarshal(line, &r) == nil && r.Ok {
			sum += r.Cost
			hits++
		}
	}
	return sum, hits
}

func main() {
	input := []byte(data)
	var total, hits uint64
	for i := 0; i < 40000; i++ {
		s, h := extract(input)
		total += s
		hits += h
	}
	fmt.Println(total*1000 + hits)
}
