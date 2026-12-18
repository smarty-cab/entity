import { readFileSync } from "node:fs";
import { Ajv2020 } from "ajv/dist/2020.js";

const asset = (name: string) =>
  JSON.parse(readFileSync(new URL("../v3/" + name, import.meta.url), "utf8"));
const ajv = new Ajv2020({ strict: false, ownProperties: true, useDefaults: false });
const shape = ajv.compile(asset("application.schema.json"));
const limits = asset("json-constraints.json");
const registry = asset("field-types.json");
function requireValid(ok: unknown) {
  if (!ok) throw new Error("Invalid Entity model");
}

function reserve(names: Set<string>, name: string, table = false) {
  const sql = name.replace(/[A-Z]/g, (ch) => "_" + ch.toLowerCase());
  requireValid(sql.length <= 63 && !["oid", "rowid"].includes(sql) && !names.has(name.toLowerCase()));
  if (table) requireValid(!/^(pg_|sqlite_|entity_idx_)/.test(sql));
  names.add(name.toLowerCase());
}

const allowed = new Set([
  "type",
  "enum",
  "items",
  "properties",
  "additionalProperties",
  "required",
  "minLength",
  "maxLength",
  "minItems",
  "maxItems",
  "minimum",
  "maximum",
  "pattern",
  "format",
]);
function inline(s: any) {
  requireValid(
    s && typeof s === "object" && !Array.isArray(s) && Object.keys(s).every((k) => allowed.has(k)),
  );
  if ("additionalProperties" in s) requireValid(typeof s.additionalProperties === "boolean");
  if ("minimum" in s || "maximum" in s)
    requireValid(s.type === "integer" && (s.minimum ?? -Infinity) <= (s.maximum ?? Infinity));
  if ("pattern" in s || "format" in s) {
    requireValid(s.type === "string" && !("pattern" in s && "format" in s));
    if ("pattern" in s) requireValid(limits.patterns.includes(s.pattern));
    else {
      requireValid(Object.hasOwn(limits.formats, s.format));
      s.pattern = limits.formats[s.format];
      delete s.format;
    }
    s.not = { pattern: "[\\r\\n]" };
  }
  if ("items" in s) inline(s.items);
  for (const child of Object.values(s.properties ?? {})) inline(child);
  return s;
}

function checkDefault(f: any, v: any) {
  if (v === null) return requireValid(f.nullable);
  if (f.type === "json") return requireValid(ajv.validate(f.schema ?? {}, v));
  if (f.type === "boolean") return requireValid(typeof v === "boolean");
  if (["integer", "money"].includes(f.type))
    return requireValid(Number.isSafeInteger(v) && (f.minimum ?? -Infinity) <= v && v <= (f.maximum ?? Infinity));
  requireValid(typeof v === "string" && !v.includes("\0"));
  if (f.type === "enum") return requireValid(f.options.some((o: any) => o.value === v));
  if (f.type === "decimal") {
    const [whole, part] = v.replace(/^-/, "").split(".");
    requireValid(/^-?(0|[1-9][0-9]*)(\.[0-9]+)?$/.test(v) && !/^-0(\.0+)?$/.test(v));
    requireValid(
      (whole === "0" ? 0 : whole.length) <= f.precision - f.scale && (part?.length ?? 0) === f.scale,
    );
  } else if (["date", "datetime", "timestamp"].includes(f.type)) {
    const iso = f.type === "date" ? v + "T00:00:00Z" : f.type === "datetime" ? v + ":00Z" : v;
    requireValid(
      /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$/.test(iso) &&
        !iso.startsWith("0000") &&
        new Date(iso).toISOString() === iso.slice(0, -1) + ".000Z",
    );
  } else {
    requireValid([...v].length >= (f.minLength ?? 0) && [...v].length <= (f.maxLength ?? Infinity));
  }
}

export function validate(app: any) {
  requireValid(shape(app));
  const reserved = ["constructor", "prototype"];
  const tables = new Set(reserved);
  const targets = new Set<string>();
  for (const c of app.collections) {
    reserve(tables, c.name, true);
    targets.add(c.name);
  }
  for (const c of app.collections) {
    const used = new Set([...reserved, "id", "createdat", "updatedat", "version"]);
    const fields = new Map<string, any>(c.fields.map((f: any) => [f.name, f]));
    const indices = new Set<string>();
    for (const f of c.fields) {
      reserve(used, f.name);
      if (f.foreignKey) reserve(used, f.foreignKey);
      if (f.target) requireValid(targets.has(f.target));
      if (f.through) reserve(tables, f.through, true);
      if (f.onDelete === "setNull") requireValid(f.nullable);
      if (f.format) requireValid(registry.formats[f.format].types.includes(f.type));
      if (f.options) {
        const values = f.options.map((o: any) => o.value);
        requireValid(
          new Set(values).size === values.length && values.every((v: string) => !v.includes("\0")),
        );
      }
      if (f.currencyField) {
        const cur = fields.get(f.currencyField);
        requireValid(
          cur?.type === "enum" &&
            !cur.nullable &&
            (cur.required || "default" in cur) &&
            cur.options.every((o: any) => /^[A-Z]{3}$/.test(o.value)),
        );
      }
      if (f.scale !== undefined) requireValid(f.scale <= f.precision);
      if (f.maxLength) requireValid((f.minLength ?? 0) <= f.maxLength);
      if (f.unique) {
        requireValid(f.type !== "json");
        indices.add(f.name);
      }
      requireValid((f.minimum ?? -Infinity) <= (f.maximum ?? Infinity));
      if (f.schema) {
        requireValid(ajv.validateSchema(f.schema));
        // Lower assertions on a copy so the original schema is fingerprinted.
        const schema = inline(structuredClone(f.schema));
        if ("default" in f) checkDefault({ ...f, schema }, f.default);
      } else if ("default" in f) checkDefault(f, f.default);
    }
    for (const idx of c.indexes ?? []) {
      const key = idx.fields.join(",");
      requireValid(!indices.has(key));
      indices.add(key);
      for (const name of idx.fields)
        requireValid(fields.has(name) && !["json", "manyToMany"].includes(fields.get(name).type));
    }
  }
}
