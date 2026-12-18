import { readFileSync } from "node:fs";
import { TextDecoder } from "node:util";

function parse(raw: string): unknown {
  // JSON.parse discards duplicate keys. For valid JSON each colon outside
  // a string denotes one member. Even escaped aliases reduce the final count.
  let members = 0;
  const data: unknown = JSON.parse(
    raw,
    function (key: string, v: unknown, context?: { source?: string }) {
      if (!key.isWellFormed() || (typeof v === "string" && !v.isWellFormed()))
        throw new SyntaxError("unpaired surrogate");
      if (
        typeof v === "number" &&
        (!Number.isSafeInteger(v) || !/^(0|-?[1-9][0-9]*)$/.test(context?.source ?? ""))
      )
        throw new SyntaxError("expected safe integer literal");
      if (v !== null && typeof v === "object" && !Array.isArray(v)) members += Object.keys(v).length;
      return v;
    },
  );
  for (const [token] of raw.matchAll(/"(?:[^"\\]|\\.)*"|:/g)) {
    if (token === ":") members--;
  }
  if (members !== 0) throw new SyntaxError("duplicate key");
  return data;
}

export function readInput(): unknown {
  const bytes = readFileSync(0);
  let input: unknown;
  try {
    input = parse(new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes));
  } catch (error) {
    if (
      error instanceof SyntaxError ||
      (error as NodeJS.ErrnoException).code === "ERR_ENCODING_INVALID_ENCODED_DATA"
    )
      process.exit(1);
    throw error;
  }
  return input;
}
