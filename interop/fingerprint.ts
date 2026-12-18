// Independent computation on validated v3 documents. Numeric-looking keys
// and astral Unicode characters need explicit ordering even in JavaScript.
import { createHash } from "node:crypto";
import { readInput } from "./wire.ts";
import { validate } from "./validate.ts";

function canonical(v: any): string {
  if (Array.isArray(v)) return "[" + v.map(canonical).join(",") + "]";
  if (v === null || typeof v !== "object") return JSON.stringify(v);
  const keys = Object.keys(v).sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)));
  return "{" + keys.map((k) => JSON.stringify(k) + ":" + canonical(v[k])).join(",") + "}";
}

const app: any = readInput();
try {
  validate(app);
} catch {
  console.error("Invalid Entity model");
  process.exit(1);
}
delete app.$schema;
const byName = (a: any, b: any) => Buffer.compare(Buffer.from(a.name), Buffer.from(b.name));
app.collections.sort(byName);
for (const collection of app.collections) {
  delete collection.title;
  for (const key of ["timestamps", "versioned", "singleton"])
    if (collection[key] === false) delete collection[key];
  if (!collection.indexes?.length) delete collection.indexes;
  for (const index of collection.indexes ?? []) if (index.unique === false) delete index.unique;
  collection.indexes?.sort((a: any, b: any) =>
    Buffer.compare(Buffer.from(a.fields.join(",")), Buffer.from(b.fields.join(","))),
  );
  for (const field of collection.fields) {
    field.options?.sort((a: any, b: any) => Buffer.compare(Buffer.from(a.value), Buffer.from(b.value)));
    delete field.title;
    for (const key of ["required", "nullable", "unique"]) if (field[key] === false) delete field[key];
    if (field.minLength === 0) delete field.minLength;
    for (const option of field.options ?? []) delete option.label;
  }
  collection.fields.sort(byName);
}
console.log("3:" + createHash("sha256").update(canonical(app)).digest("hex"));
