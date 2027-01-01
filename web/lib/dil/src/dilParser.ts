import { parse, type Expression, type Pattern } from "acorn";
import { expression, requireValue } from "./expressions";
import {
  MAX_EXPRESSION_CHARACTERS,
  MAX_LAYOUT_DEPTH,
  MAX_PROGRAM_CHARACTERS,
  MAX_PROPERTIES,
  MAX_SOURCE_CHARACTERS,
  MAX_TOKENS,
} from "./limits";

export interface Syntax {
  tag: string;
  key: number;
  props: Map<string, string | Expression>;
  children: Syntax[];
  alternate: Syntax[];
}
interface Token {
  end: number;
  tag: string;
  key: number;
  props: Syntax["props"];
  leaf: boolean;
  declarations?: Syntax[];
}

function declarations(source: string, key: number): Syntax[] {
  if (source.length > MAX_EXPRESSION_CHARACTERS)
    throw Error("Declaration limit");
  const nodes: Syntax[] = [];
  for (const statement of parse(source, { ecmaVersion: 2020 }).body) {
    if (statement.type !== "VariableDeclaration" || statement.kind !== "const")
      throw Error("Expected const");
    for (const { id, init, start } of statement.declarations) {
      const props: Syntax["props"] = new Map();
      if (id.type === "Identifier") {
        props.set("id", id.name);
        props.set("value", requireValue(init));
      } else if (
        id.type === "ArrayPattern" &&
        id.elements.length === 2 &&
        init?.type === "CallExpression"
      ) {
        const [name, setter] = id.elements;
        const fn = init.callee;
        const value = init.arguments[0];
        const hook =
          fn.type === "MemberExpression" &&
          !fn.computed &&
          fn.object.type === "Identifier" &&
          fn.object.name === "DIL"
            ? fn.property
            : fn;
        if (
          hook.type !== "Identifier" ||
          hook.name !== "useState" ||
          name?.type !== "Identifier" ||
          setter?.type !== "Identifier" ||
          !value ||
          value.type === "SpreadElement" ||
          init.arguments.length !== 1
        )
          throw Error("Invalid state");
        props.set("id", name.name);
        props.set("setter", setter.name);
        props.set("value", value);
      } else throw Error("Unsupported declaration");
      nodes.push({
        key: key + start,
        tag: props.has("setter") ? "#state" : "#let",
        props,
        children: [],
        alternate: [],
      });
    }
  }
  return nodes;
}

// A body block with statements and a top-level return runs as a computation.
function returnsValues(body: string) {
  return !!statements(body)?.some((s) => s.type === "ReturnStatement");
}
// Returns the offset of the first computation, or -1.
export function findComputation(source: string) {
  if (!source.includes("<compute>") && !source.includes("{@body")) return -1;
  let position = 0;
  try {
    while (position < source.length) {
      const next = token(source, position);
      if (next?.tag === "#compute") return position;
      if (!next)
        return source.startsWith("<compute>", position) ? position : -1;
      position = next.end;
    }
  } catch {
    // The parser reports the invalid tag.
  }
  return -1;
}

// Models often omit the final return. Return every top-level declaration.
function statements(code: string) {
  try {
    return parse(code, { ecmaVersion: 2020, allowReturnOutsideFunction: true })
      .body;
  } catch {
    return null;
  }
}
function boundNames(pattern: Pattern): string[] {
  switch (pattern.type) {
    case "Identifier":
      return [pattern.name];
    case "ArrayPattern":
      return pattern.elements.flatMap((x) => (x ? boundNames(x) : []));
    case "ObjectPattern":
      return pattern.properties.flatMap((x) =>
        boundNames(x.type === "Property" ? x.value : x.argument)
      );
    case "RestElement":
      return boundNames(pattern.argument);
    case "AssignmentPattern":
      return boundNames(pattern.left);
    default:
      return [];
  }
}
function completeComputation(code: string) {
  const body = statements(code);
  if (!body) return code;
  if (body.some((s) => s.type === "ReturnStatement")) return code;
  const names = body.flatMap((s) =>
    s.type === "VariableDeclaration"
      ? s.declarations.flatMap((d) => boundNames(d.id))
      : s.type === "FunctionDeclaration" && s.id
        ? [s.id.name]
        : []
  );
  return names.length ? `${code}\nreturn {${names.join(",")}};` : code;
}

// A regular expression follows an operator, not a value.
const beforeRegex = /(?:[=(,:[!&|?{;]|return)\s*$/;
const regex = /\/(?:[^\\/[\n]|\\.|\[(?:[^\]\\\n]|\\.){0,200}\]){1,200}\//y;
function boundary(s: string, start: number, tag: boolean) {
  // The depth of each open \${ } in a template text.
  const inserts: number[] = [];
  let quote = "",
    comment = false,
    depth = 0;
  for (let i = start; i < s.length; i++) {
    const c = s[i];
    if (quote) {
      if (c === "\\") i++;
      else if (c === quote) quote = "";
      else if (quote === "`" && s.startsWith("${", i)) {
        inserts.push(++depth);
        quote = "";
        i++;
      }
    } else if (depth && s.startsWith("/*", i)) {
      const stop = s.indexOf("*/", i + 2);
      if (stop < 0) return -1;
      i = stop + 1;
    } else if (depth && s.startsWith("//", i)) comment = true;
    else if (c === "\n") comment = false;
    // A line comment can hold an apostrophe. Its braces still count, because
    // {value // note} closes on the same line.
    else if (!comment && (c === '"' || c === "'" || c === "`")) quote = c;
    else if (!comment && depth && c === "/" && i > start + 1) {
      regex.lastIndex = i;
      if (beforeRegex.test(s.slice(Math.max(0, i - 10), i)) && regex.test(s))
        i = regex.lastIndex - 1;
    } else if (c === "}" && inserts.at(-1) === depth) {
      inserts.pop();
      depth--;
      quote = "`";
    } else if (c === "{") depth++;
    else if (c === "}" && --depth === 0 && !tag) return i + 1;
    else if (c === ">" && tag && !depth) return i + 1;
  }
  return -1;
}
// {#each items as item, index (key)}. A text in the items or in the key can
// hold "as", so this tries the last few ones and not all of them.
function eachHeader(raw: string) {
  if (!/^[#@]each\s/.test(raw)) return null;
  const splits = [...raw.matchAll(/\sas\s/g)].slice(-4).reverse();
  for (const { index: split } of splits) {
    const names =
      /^(\w+|\[\s*\w+(?:\s*,\s*\w+)*\s*\])(?:\s*,\s*(\w+))?(?:\s*\([^()]*\))?$/.exec(
        raw.slice(split + 4).trim()
      );
    if (names)
      return {
        items: raw.slice(6, split).trim(),
        item: requireValue(names[1]).replace(/\s/g, ""),
        index: names[2] ?? "index",
      };
  }
  return null;
}
function token(s: string, key: number): Token | null {
  const props: Syntax["props"] = new Map();
  if (s.startsWith("{/*", key)) {
    const stop = s.indexOf("*/}", key + 3);
    return stop < 0
      ? null
      : { tag: "#comment", key, props, end: stop + 3, leaf: true };
  }
  if (s.startsWith("<!--", key)) {
    const stop = s.indexOf("-->", key + 4);
    return stop < 0
      ? null
      : { tag: "#comment", key, props, end: stop + 3, leaf: true };
  }
  if (s.startsWith("<compute>", key)) {
    const stop = s.indexOf("</compute>", key + 9);
    if (stop < 0) return null;
    const code = s.slice(key + 9, stop);
    if (code.length > MAX_PROGRAM_CHARACTERS) throw Error("Program too large");
    props.set("code", completeComputation(code));
    return { tag: "#compute", key, props, end: stop + 10, leaf: true };
  }
  const tag = s[key] === "<";
  if (!tag && s[key] !== "{") {
    let end = key + 1;
    while (end < s.length && s[end] !== "<" && s[end] !== "{") end++;
    props.set("value", s.slice(key, end));
    return { tag: "#literal", key, props, end, leaf: true };
  }
  const end = boundary(s, key, tag);
  if (end < 0) return null;
  const raw = s.slice(key + 1, end - 1).trim();
  if (!tag) {
    if (/^@body\s/.test(raw) && returnsValues(raw.slice(5))) {
      props.set("code", raw.slice(5));
      return { tag: "#compute", key, props, end, leaf: true };
    }
    if (/^@body\s/.test(raw))
      return {
        key,
        end,
        props,
        tag: "#body",
        leaf: true,
        declarations: declarations(raw.slice(5), key),
      };
    const each = eachHeader(raw);
    const loop = /^#for\s+(\w+)(?:\s*,\s*(\w+))?\s+(?:in|of)\s+([^]+)$/.exec(
      raw
    );
    let kind = "#value";
    if (each) {
      kind = "#each";
      props.set("id", each.item);
      props.set("index", each.index);
      props.set("value", expression(each.items));
    } else if (loop) {
      kind = "#each";
      props.set("id", requireValue(loop[1]));
      props.set("index", loop[2] ?? "index");
      props.set("value", expression(requireValue(loop[3])));
    } else if (raw.startsWith("#if ")) {
      kind = "#if";
      props.set("value", expression(raw.slice(4)));
    } else if (raw.startsWith(":else if ")) {
      kind = ":elseif";
      props.set("value", expression(raw.slice(9)));
    } else if (raw === "/for" || raw === "/@each") kind = "/each";
    else if (raw === ":else" || raw === "/if" || raw === "/each") kind = raw;
    else props.set("value", expression(raw));
    return {
      key,
      end,
      props,
      tag: kind,
      leaf: kind !== "#if" && kind !== "#each",
    };
  }
  const name = requireValue(/^\/?[a-zA-Z][\w-]*/.exec(raw)?.[0]);
  const leaf = raw.endsWith("/");
  let i = name.length;
  const prop = /\s+([\w-]+)(?:\s*=\s*)?/y;
  while (i < raw.length) {
    if (!raw.slice(i).trim() || (leaf && raw.slice(i).trim() === "/")) break;
    prop.lastIndex = i;
    const match = requireValue(prop.exec(raw));
    const k = requireValue(match[1]);
    if (props.has(k) || props.size >= MAX_PROPERTIES)
      throw Error("Invalid property");
    i = prop.lastIndex;
    if (!match[0].includes("=")) {
      if (
        !(
          (name === "series" && k === "stack") ||
          (name === "chart" && (k === "stacked" || k === "grid"))
        )
      )
        throw Error("Expected property value");
      props.set(k, expression("true"));
      continue;
    }
    const opener = raw[i];
    if (opener === "{") {
      const last = boundary(raw, i, false);
      if (last < 0) throw Error();
      props.set(k, expression(raw.slice(i + 1, last - 1)));
      i = last;
    } else if (opener === '"' || opener === "'") {
      const last = raw.indexOf(opener, i + 1);
      if (last < 0) throw Error();
      const text = raw.slice(i + 1, last);
      // Models also quote an expression: x="{20+n*4}".
      props.set(
        k,
        /^\{[^{}]+\}$/.test(text) ? expression(text.slice(1, -1)) : text
      );
      i = last + 1;
    } else {
      // Accept an unquoted HTML value such as x=200.
      const bare = /^[\w.%#-]+/.exec(raw.slice(i));
      if (!bare) throw Error("Expected quoted property");
      props.set(k, bare[0]);
      i += bare[0].length;
    }
  }
  return { tag: name, key, props, end, leaf };
}

// Reuse the complete lexical prefix, but rebuild the small tree so a React
// render in progress never sees its nodes mutated by the next stream update.
export function createDilParser() {
  let previous = "",
    tokens: Token[] = [];
  return (source: string, partial = false) => {
    if (source.length > MAX_SOURCE_CHARACTERS) throw Error("Answer limit");
    if (!source.startsWith(previous)) tokens = [];
    let position = tokens.at(-1)?.end ?? 0;
    previous = source.slice(0, position);
    while (position < source.length) {
      if (tokens.length >= MAX_TOKENS) throw Error("Token limit");
      const next = token(source, position);
      if (!next) {
        if (partial) break;
        throw Error("Incomplete tag");
      }
      tokens.push(next);
      position = next.end;
      // Before the next token can fail, so `tokens` always belong to `previous`.
      previous = source.slice(0, position);
    }
    const parts = tokens;
    // The next update can make the last text longer.
    if (tokens.at(-1)?.tag === "#literal") {
      tokens = tokens.slice(0, -1);
      previous = source.slice(0, tokens.at(-1)?.end ?? 0);
    }
    const root: Syntax = {
      tag: "root",
      key: -1,
      props: new Map(),
      children: [],
      alternate: [],
    };
    const stack = [{ node: root, children: root.children }];
    for (const t of parts) {
      const parent = requireValue(stack.at(-1));
      if (t.tag === "#comment") continue;
      if (t.declarations) {
        parent.children.push(...t.declarations);
        continue;
      }
      if (t.tag.startsWith("/")) {
        if (
          stack.length <= 1 ||
          parent.node.tag.replace(/^#/, "") !== t.tag.slice(1)
        )
          throw Error("Mismatched tag");
        stack.pop();
      } else if (t.tag === ":elseif") {
        if (
          parent.node.tag !== "#if" ||
          parent.children === parent.node.alternate
        )
          throw Error("Invalid branch");
        const node: Syntax = { ...t, tag: "#if", children: [], alternate: [] };
        parent.node.alternate.push(node);
        stack[stack.length - 1] = { node, children: node.children };
      } else if (t.tag === ":else") {
        if (
          parent.node.tag !== "#if" ||
          parent.children === parent.node.alternate
        )
          throw Error();
        parent.children = parent.node.alternate;
      } else {
        const n: Syntax = { ...t, children: [], alternate: [] };
        parent.children.push(n);
        if (!t.leaf) stack.push({ node: n, children: n.children });
        if (stack.length > MAX_LAYOUT_DEPTH) throw Error("Layout depth");
      }
    }
    if (!partial && stack.length !== 1) throw Error("Incomplete layout");
    return root;
  };
}
