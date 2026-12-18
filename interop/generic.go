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

func compile(schema any) (*jsonschema.Schema, error) {
	const url = "urn:entity:field"
	compiler := jsonschema.NewCompiler()
	if err := compiler.AddResource(url, schema); err != nil {
		return nil, err
	}
	return compiler.Compile(url)
}

// Apply create defaults or collect patch values exactly as the reference record() does.
func write(contract map[string]any, wire any) (map[string]any, bool) {
	input, ok := wire.(map[string]any)
	mode, _ := contract["mode"].(string)
	fields, fieldsOK := contract["fields"].([]any)
	if !ok || !fieldsOK || (mode != "create" && mode != "patch") {
		return nil, false
	}
	pending := map[string]bool{}
	for key := range input {
		pending[key] = true
	}
	result := map[string]any{}
	for _, item := range fields {
		field, ok := item.(map[string]any)
		if !ok {
			return nil, false
		}
		key, _ := field["key"].(string)
		var v any
		if _, present := input[key]; present {
			v = input[key]
			delete(pending, key)
		} else if mode == "patch" {
			continue
		} else if field["fill"] == "default" {
			v = field["default"]
		} else {
			return nil, false
		}
		validator, err := compile(field["schema"])
		if err != nil || validator.Validate(v) != nil {
			return nil, false
		}
		result[key] = v
	}
	return result, len(pending) == 0
}

func generic(path string, raw []byte) int {
	buf, err := os.ReadFile(path)
	var contract, wire any
	if err != nil || json.Unmarshal(buf, &contract) != nil {
		return 2
	}
	if !portable(raw) || json.Unmarshal(raw, &wire) != nil {
		return 1
	}
	object, _ := contract.(map[string]any)
	if _, writing := object["mode"]; writing {
		result, ok := write(object, wire)
		if !ok {
			return 1
		}
		wire = result
	} else {
		validator, err := compile(contract)
		if err != nil {
			return 2
		}
		if validator.Validate(wire) != nil {
			return 1
		}
	}
	if json.MarshalWrite(os.Stdout, wire) != nil {
		return 2
	}
	return 0
}
