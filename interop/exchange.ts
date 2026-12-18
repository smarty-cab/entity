import { readFileSync } from "node:fs";
import { readInput } from "./wire.ts";
import { Ajv2020 } from "ajv/dist/2020.js";

type Field = { name: string; type: string };
type Form = { id: number; version: number; fieldsJson: Field[] } & (
  | { title: string }
  | { caption: string }
);

function field(v: any): v is Field {
  return (
    v !== null &&
    typeof v === "object" &&
    Object.keys(v).length === 2 &&
    typeof v.name === "string" &&
    typeof v.type === "string"
  );
}

function form(v: any): v is Form {
  const text = process.env.ENTITY_EXCHANGE_PHASE === "after" ? "caption" : "title";
  return (
    v !== null &&
    typeof v === "object" &&
    Object.keys(v).length === 4 &&
    Number.isSafeInteger(v.id) &&
    v.id > 0 &&
    Number.isSafeInteger(v.version) &&
    v.version > 0 &&
    typeof v[text] === "string" &&
    !v[text].includes("\0") &&
    Array.isArray(v.fieldsJson) &&
    v.fieldsJson.every(field)
  );
}

const input = readInput();
const path = process.env.ENTITY_RECORD_SCHEMA;
// Apply create defaults or collect patch values exactly as the reference record() does.
function write(contract: any, wire: any): any {
  if (
    wire === null ||
    typeof wire !== "object" ||
    Array.isArray(wire) ||
    !["create", "patch"].includes(contract.mode) ||
    !Array.isArray(contract.fields)
  )
    process.exit(1);
  const ajv = new Ajv2020({ strict: false, ownProperties: true });
  const pending = new Set(Object.keys(wire));
  const result: Record<string, unknown> = {};
  for (const field of contract.fields) {
    let v: unknown;
    if (Object.hasOwn(wire, field.key)) {
      v = wire[field.key];
      pending.delete(field.key);
    } else if (contract.mode === "patch") continue;
    else if (field.fill === "default") v = field.default;
    else process.exit(1);
    if (!ajv.validate(field.schema, v)) process.exit(1);
    Object.defineProperty(result, field.key, { value: v, enumerable: true, writable: true, configurable: true });
  }
  if (pending.size) process.exit(1);
  return result;
}

let output: unknown = input;
if (path) {
  const schema = JSON.parse(readFileSync(path, "utf8"));
  if (schema !== null && typeof schema === "object" && "mode" in schema) output = write(schema, input);
  else if (!new Ajv2020({ strict: false, ownProperties: true }).validate(schema, input)) process.exit(1);
} else if (!form(input)) process.exit(1);
console.log(JSON.stringify(output));
