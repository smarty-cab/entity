// Standalone record adapter for validated Entity documents. Node built-ins only.
// Usage: node direct.mjs MODEL COLLECTION read|create|patch < record.json
import { readFileSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";

const [path, collection, mode] = process.argv.slice(2);
const model = JSON.parse(readFileSync(path, "utf8"));
const catalog = JSON.parse(readFileSync(new URL("../v3/json-constraints.json", import.meta.url)));
const tables = new Map(model.collections.map(c => [c.name, c]));
const table = tables.get(collection);
if (model.version !== 3 || !table || !["read", "create", "patch"].includes(mode)) process.exit(2);

function requireValue(ok) {
  if (!ok) throw new RangeError("invalid record");
}

function decode(bytes) {
  const text = new TextDecoder("utf8", { fatal: true, ignoreBOM: true }).decode(bytes);
  // Count syntactic member names, including escaped aliases. JSON.parse can only
  // decrease this count by merging duplicates or dropping their subtrees.
  let keys = 0;
  for (const match of text.matchAll(/"(?:[^"\\]|\\.)*"\s*(:)?/g)) {
    if (match[1]) keys++;
  }
  const value = JSON.parse(text, (name, v, context) => {
    requireValue(name.isWellFormed());
    if (typeof v === "string") requireValue(v.isWellFormed());
    if (typeof v === "number") requireValue(Number.isSafeInteger(v) && String(v) === context.source);
    if (isObject(v)) keys -= Object.keys(v).length;
    return v;
  });
  requireValue(keys === 0 && isObject(value));
  return value;
}

function isObject(x) {
  return x !== null && typeof x === "object" && !Array.isArray(x);
}

function range(n, low, high) {
  requireValue((low === undefined || n >= low) && (high === undefined || n <= high));
}

function nested(schema, v) {
  const type = v === null ? "null" : Array.isArray(v) ? "array" : typeof v;
  if (schema.type) {
    const types = [schema.type].flat();
    requireValue(types.includes(type) || (type === "number" && types.includes("integer")));
  }
  if (schema.enum) requireValue(schema.enum.some(item => isDeepStrictEqual(item, v)));
  if (type === "object") {
    for (const k of schema.required ?? []) requireValue(Object.hasOwn(v, k));
    for (const [k, child] of Object.entries(v)) {
      if (Object.hasOwn(schema.properties ?? {}, k)) nested(schema.properties[k], child);
      else requireValue(schema.additionalProperties !== false);
    }
  }
  if (type === "array") {
    range(v.length, schema.minItems, schema.maxItems);
    if (schema.items) for (const child of v) nested(schema.items, child);
  }
  if (type === "number") range(v, schema.minimum, schema.maximum);
  if (type === "string") {
    range([...v].length, schema.minLength, schema.maxLength);
    const re = schema.format ? catalog.formats[schema.format] : schema.pattern;
    if (re) requireValue(!/[\r\n]/.test(v) && new RegExp(re, "u").test(v));
  }
}

function id(name, v) {
  if (tables.get(name).idStrategy === "integer") requireValue(Number.isSafeInteger(v) && v > 0);
  else requireValue(typeof v === "string" && /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(v));
}

function scalar(f, v) {
  if (v === null) return requireValue(f.nullable);
  switch (f.type) {
    case "belongsTo": return id(f.target, v);
    case "manyToMany":
      requireValue(Array.isArray(v) && new Set(v).size === v.length);
      for (const ref of v) id(f.target, ref);
      return;
    case "boolean": return requireValue(typeof v === "boolean");
    case "integer":
    case "money":
      requireValue(Number.isSafeInteger(v));
      return range(v, f.minimum, f.maximum);
    case "json": return nested(f.schema ?? {}, v);
  }
  requireValue(typeof v === "string" && !v.includes("\0"));
  switch (f.type) {
    case "string":
    case "text": return range([...v].length, f.minLength, f.maxLength);
    case "enum": return requireValue(f.options.some(o => o.value === v));
    case "decimal": {
      requireValue(/^-?(0|[1-9][0-9]*)(\.[0-9]+)?$/.test(v));
      const [whole, part = ""] = v.replace(/^-/, "").split(".");
      requireValue(part.length === f.scale && (whole === "0" || whole.length <= f.precision - f.scale));
      return requireValue(!v.startsWith("-") || /[1-9]/.test(v));
    }
    case "date":
    case "datetime":
    case "timestamp": {
      const stamp = v + ({ date: "T00:00:00Z", datetime: ":00Z", timestamp: "" })[f.type];
      requireValue(stamp.length === 20 && !stamp.startsWith("0000"));
      return requireValue(new Date(stamp).toISOString() === stamp.slice(0, -1) + ".000Z" && stamp.endsWith("Z"));
    }
    default: process.exit(2);
  }
}

function processRow(input) {
  const result = Object.create(null);
  const rest = new Set(Object.keys(input));
  if (mode === "read") {
    id(collection, input.id);
    rest.delete("id");
    if (table.versioned) {
      requireValue(Number.isSafeInteger(input.version) && input.version > 0);
      rest.delete("version");
    }
    if (table.timestamps) for (const k of ["createdAt", "updatedAt"]) {
      scalar({type:"timestamp"}, input[k]);
      rest.delete(k);
    }
  }
  for (const f of table.fields) {
    const key = f.foreignKey ?? f.name;
    let v;
    if (rest.delete(key)) v = input[key];
    else if (mode === "patch") continue;
    else {
      requireValue(mode === "create" && !f.required);
      if (Object.hasOwn(f, "default")) v = f.default;
      else v = f.type === "manyToMany" ? [] : null;
    }
    scalar(f, v);
    result[key] = v;
  }
  requireValue(rest.size === 0);
  return mode === "read" ? input : result;
}

const bytes = readFileSync(0);
try {
  console.log(JSON.stringify(processRow(decode(bytes))));
} catch (e) {
  if (e instanceof RangeError || e instanceof SyntaxError || e.code === "ERR_ENCODING_INVALID_ENCODED_DATA")
    process.exit(1);
  throw e;
}
