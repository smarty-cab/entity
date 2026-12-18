import {readFileSync} from "node:fs";
import {TextDecoder} from "node:util";

type Field = {name: string, type: string};
type Form = {id: number, version: number, fieldsJson: Field[]} &
  ({title: string} | {caption: string});

function field(v: any): v is Field {
  return v !== null && typeof v === "object" && Object.keys(v).length === 2 &&
    typeof v.name === "string" && typeof v.type === "string";
}

function form(v: any): v is Form {
  const text = process.env.ENTITY_EXCHANGE_PHASE === "after" ? "caption" : "title";
  return v !== null && typeof v === "object" && Object.keys(v).length === 4 &&
    Number.isSafeInteger(v.id) && v.id > 0 && Number.isSafeInteger(v.version) && v.version > 0 &&
    typeof v[text] === "string" && !v[text].includes("\0") &&
    Array.isArray(v.fieldsJson) && v.fieldsJson.every(field);
}

function parse(raw: string): unknown {
  // JSON.parse discards duplicate keys. For valid JSON each colon outside
  // a string denotes one member. Even escaped aliases reduce the final count.
  let members = 0;
  const data: unknown = JSON.parse(raw, function (key: string, v: unknown, context?: {source?: string}) {
    if (!key.isWellFormed() || (typeof v === "string" && !v.isWellFormed()))
      throw new SyntaxError("unpaired surrogate");
    if (typeof v === "number" && !/^[1-9][0-9]*$/.test(context?.source ?? ""))
      throw new SyntaxError("expected positive integer literal");
    if (v !== null && typeof v === "object" && !Array.isArray(v))
      members += Object.keys(v).length;
    return v;
  });
  for (const [token] of raw.matchAll(/"(?:[^"\\]|\\.)*"|:/g)) {
    if (token === ":") members--;
  }
  if (members !== 0) throw new SyntaxError("duplicate key");
  return data;
}

const bytes = readFileSync(0);
let input: unknown;
try {
  input = parse(new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(bytes));
} catch (error) {
  if (error instanceof SyntaxError || (error as NodeJS.ErrnoException).code === "ERR_ENCODING_INVALID_ENCODED_DATA")
    process.exit(1);
  throw error;
}
if (!form(input)) process.exit(1);
console.log(JSON.stringify(input));
