export type JsonPrimitive = string | number | boolean | null;

export type JsonValue = JsonPrimitive | JsonValue[] | JsonObject;

export interface JsonObject {
  [key: string]: JsonValue;
}

export function isJsonObject(
  value: JsonValue | undefined
): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isJsonArray(
  value: JsonValue | undefined
): value is JsonValue[] {
  return Array.isArray(value);
}

function firstSetValue(
  source: JsonObject,
  keys: string[]
): JsonValue | undefined {
  for (const key of keys) {
    const value = source[key];
    if (value !== undefined && value !== null) return value;
  }
  return undefined;
}

export function readString(
  source: JsonObject,
  ...keys: string[]
): string | null {
  const value = firstSetValue(source, keys);
  return typeof value === "string" ? value : null;
}

export function readNumber(
  source: JsonObject,
  ...keys: string[]
): number | null {
  const value = firstSetValue(source, keys);
  return typeof value === "number" ? value : null;
}

export function readObject(
  source: JsonObject,
  ...keys: string[]
): JsonObject | null {
  const value = firstSetValue(source, keys);
  return isJsonObject(value) ? value : null;
}

export function readArray(
  source: JsonObject,
  ...keys: string[]
): JsonValue[] | null {
  const value = firstSetValue(source, keys);
  return isJsonArray(value) ? value : null;
}
