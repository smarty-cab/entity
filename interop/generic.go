package main

import (
	"bytes"
	"encoding/json/jsontext"
	"encoding/json/v2"
	"io"
	"os"
	"strconv"

	"github.com/santhosh-tekuri/jsonschema/v6"
)

// Check the original number lexemes before decoding into an interface.
func portable(raw []byte) bool {
	d := jsontext.NewDecoder(bytes.NewReader(raw))
	for {
		token, err := d.ReadToken()
		if err == io.EOF {
			return true
		}
		if err != nil {
			return false
		}
		if token.Kind() == '0' {
			n, err := strconv.ParseInt(token.String(), 10, 64)
			if err != nil || n < -(1<<53-1) || n > 1<<53-1 || token.String() == "-0" {
				return false
			}
		}
	}
}

func generic(path string, raw []byte) int {
	const url = "urn:entity:read"
	compiler := jsonschema.NewCompiler()
	buf, err := os.ReadFile(path)
	var schema, wire any
	if err != nil || json.Unmarshal(buf, &schema) != nil || compiler.AddResource(url, schema) != nil {
		return 2
	}
	validator, err := compiler.Compile(url)
	if err != nil {
		return 2
	}
	if !portable(raw) || json.Unmarshal(raw, &wire) != nil || validator.Validate(wire) != nil {
		return 1
	}
	if json.MarshalWrite(os.Stdout, wire) != nil {
		return 2
	}
	return 0
}
