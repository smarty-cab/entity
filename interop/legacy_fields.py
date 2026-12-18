"""Version-specific import/export boundary for the two legacy starter snapshots."""

import argparse
import json
import sys


def distinct(pairs):
    result = {}
    for key, item in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = item
    return result


def translate(fields, source="kind", target="type"):
    """Change only top-level field descriptors, never arbitrary user documents."""
    if not isinstance(fields, list):
        raise TypeError("expected an array of field descriptions")
    out = []
    for index, field in enumerate(fields):
        if not isinstance(field, dict) or not isinstance(field.get(source), str) or not field[source]:
            raise ValueError(f"fields[{index}] requires {source}")
        if any(k.lower() in ("kind", "type") and k != source for k in field):
            raise ValueError(f"fields[{index}] contains ambiguous keys")
        out.append({target if k == source else k: v for k, v in field.items()})
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--to-legacy-go", action="store_true")
    args = parser.parse_args()
    try:
        fields = json.loads(sys.stdin.buffer.read().decode("utf-8"), object_pairs_hook=distinct)
        converted = translate(fields, "type", "kind") if args.to_legacy_go else translate(fields)
        payload = json.dumps(converted, ensure_ascii=False, allow_nan=False).encode("utf-8")
        sys.stdout.buffer.write(payload + b"\n")
    except (TypeError, ValueError) as e:
        parser.error(str(e))
