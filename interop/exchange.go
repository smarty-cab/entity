// One record per process. Go 1.27's json/v2 rejects duplicate names,
// unpaired surrogates and case-insensitive matches by default.
package main

import (
	"encoding/json/v2"
	"io"
	"os"
	"strings"
)

type field struct {
	Name *string `json:"name"`
	Kind *string `json:"type"`
}

type Common struct {
	ID      int64   `json:"id"`
	Version int64   `json:"version"`
	Fields  []field `json:"fieldsJson"`
}

func (f Common) valid(text *string) bool {
	const max = 1<<53 - 1
	if f.ID < 1 || f.ID > max || f.Version < 1 || f.Version > max ||
		text == nil || strings.ContainsRune(*text, 0) || f.Fields == nil {
		return false
	}
	for _, v := range f.Fields {
		if v.Kind == nil || v.Name == nil {
			return false
		}
	}
	return true
}

func main() {
	raw, err := io.ReadAll(os.Stdin)
	if err != nil {
		os.Exit(2)
	}
	if path := os.Getenv("ENTITY_RECORD_SCHEMA"); path != "" {
		os.Exit(generic(path, raw))
	}
	var form any
	if os.Getenv("ENTITY_EXCHANGE_PHASE") == "after" {
		var f struct {
			Common
			Caption *string `json:"caption"`
		}
		if json.Unmarshal(raw, &f, json.RejectUnknownMembers(true)) != nil || !f.valid(f.Caption) {
			os.Exit(1)
		}
		form = f
	} else {
		var f struct {
			Common
			Title *string `json:"title"`
		}
		if json.Unmarshal(raw, &f, json.RejectUnknownMembers(true)) != nil || !f.valid(f.Title) {
			os.Exit(1)
		}
		form = f
	}
	if json.MarshalWrite(os.Stdout, form) != nil {
		os.Exit(2)
	}
}
