package main

import (
	"encoding/json"
	"fmt"
	"testing"

	"google.golang.org/protobuf/encoding/protojson"
	"google.golang.org/protobuf/types/known/structpb"
)

func mustStruct(t *testing.T, js string) *structpb.Struct {
	var s structpb.Struct
	if err := protojson.Unmarshal([]byte(js), &s); err != nil {
		t.Fatal(err)
	}
	return &s
}

func TestCompileFilter(t *testing.T) {
	cases := []string{
		`{"term": {"feed": 10}}`,
		`{"or": [{"term": {"feed": 10}}]}`,
		`{"range": {"timestamp": {"gt": 1699999999}}}`,
		`{"and": [{"or": [{"term": {"feed": 10}}]}, {"range": {"timestamp": {"gt": 1699999999}}}]}`,
		`{"match_all": {}}`,
		`{"not": {"term": {"read": true}}}`,
	}
	for _, js := range cases {
		s := mustStruct(t, js)
		var b []byte
		b, _ = json.Marshal(s)
		c, err := compileFilter(structValue(s))
		if err != nil {
			t.Errorf("%s: %v", string(b), err)
			continue
		}
		fmt.Printf("%s -> %s %#v\n", string(b), c.sql, c.args)
	}
}
