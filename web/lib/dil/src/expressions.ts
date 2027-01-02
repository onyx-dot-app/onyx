import {
  parseExpressionAt,
  type Expression,
  type ArrowFunctionExpression,
  type CallExpression,
  type SpreadElement,
} from "acorn";
import {
  MAX_DECIMALS,
  MAX_EVALUATION_STEPS,
  MAX_EXPRESSION_CHARACTERS,
  MAX_EXPRESSION_DEPTH,
  MAX_ITEMS,
  MAX_NUMBER,
  MAX_TEXT_CHARACTERS,
} from "./limits";

export type Scalar = number | string | boolean;
export type Value = Scalar | null | Value[] | Map<string, Value>;
export type Scope = Map<string, Value>;

export function requireValue<T>(v: T | null | undefined): T {
  if (v === undefined || v === null) throw Error("Missing value");
  return v;
}
export function finite(x: Value | undefined): number {
  if (typeof x !== "number" || !Number.isFinite(x) || Math.abs(x) > MAX_NUMBER)
    throw Error("Invalid number");
  return x;
}
export function scalar(x: Value | undefined): Scalar {
  if (typeof x === "number") return finite(x);
  if (
    typeof x === "boolean" ||
    (typeof x === "string" && x.length <= MAX_TEXT_CHARACTERS)
  )
    return x;
  throw Error("Expected a scalar");
}
export function array(x: Value | undefined): Value[] {
  if (!Array.isArray(x) || x.length > MAX_ITEMS)
    throw Error("Expected a bounded array");
  return x;
}
export function expression(source: string): Expression {
  if (source.length > MAX_EXPRESSION_CHARACTERS)
    throw Error("Expression too large");
  const node = parseExpressionAt("(" + source + "\n)", 0, {
    ecmaVersion: 2020,
    preserveParens: true,
  });
  if (node.end !== source.length + 3 || node.type !== "ParenthesizedExpression")
    throw Error("Invalid expression");
  return node.expression;
}

const unary = new Map<string, (n: number) => number>(
  (
    [
      "ceil",
      "floor",
      "trunc",
      "sign",
      "abs",
      "sqrt",
      "cbrt",
      "exp",
      "log",
      "log2",
      "log10",
      "sin",
      "cos",
      "tan",
      "asin",
      "acos",
      "atan",
    ] as const
  ).map((name) => [name, Math[name]])
);
function decimals(digits: Value) {
  const n = finite(digits);
  if (!Number.isInteger(n) || n < 0 || n > MAX_DECIMALS)
    throw Error("Invalid precision");
  return n;
}
function math(name: string, args: number[]) {
  const [a, b] = args;
  const apply = unary.get(name);
  if (apply) return apply(finite(a));
  switch (name) {
    case "min":
      return Math.min(...args);
    case "max":
      return Math.max(...args);
    case "sum":
      return args.reduce((x, y) => x + y, 0);
    case "avg":
      return args.reduce((x, y) => x + y, 0) / args.length;
    case "round": {
      const digits = decimals(b ?? 0);
      // The factor could make a large whole number inexact.
      if (Number.isInteger(a)) return finite(a);
      const factor = 10 ** digits;
      return Math.round(finite(a) * factor) / factor;
    }
    case "atan2":
      return Math.atan2(finite(a), finite(b));
    case "pow":
      return Math.pow(finite(a), finite(b));
    default:
      throw Error("Unsupported function");
  }
}

function binary(operator: string, a: Value, b: Value): Value {
  switch (operator) {
    case "===":
    case "==":
      return a === b;
    case "!==":
    case "!=":
      return a !== b;
    case "+":
      if (typeof a === "string" || typeof b === "string")
        return scalar(String(scalar(a)) + String(scalar(b)));
      return finite(finite(a) + finite(b));
    case "-":
      return finite(finite(a) - finite(b));
    case "*":
      return finite(finite(a) * finite(b));
    case "/":
      return finite(finite(a) / finite(b));
    case "%":
      return finite(finite(a) % finite(b));
    case "**":
      return finite(finite(a) ** finite(b));
    case ">":
      return finite(a) > finite(b);
    case "<":
      return finite(a) < finite(b);
    case ">=":
      return finite(a) >= finite(b);
    case "<=":
      return finite(a) <= finite(b);
  }
  throw Error("Unsupported expression");
}

// Parse with Acorn, then interpret only these operations over private values.
// No host object, callable or prototype is exposed to the expression.
export class Evaluator {
  private remaining = MAX_EVALUATION_STEPS;
  private functions = new Map<
    Value | undefined,
    { fn: ArrowFunctionExpression; scope: Scope }
  >();
  /** Returns the value that stands for the function in its scope. */
  define(fn: ArrowFunctionExpression, scope: Scope): Value {
    const reference: Value = [];
    this.functions.set(reference, { fn, scope });
    return reference;
  }
  spend(amount = 1) {
    this.remaining -= amount;
    if (this.remaining < 0) throw Error("Evaluation limit");
  }
  private expand(
    items: (Expression | SpreadElement | null)[],
    scope: Scope,
    depth: number
  ) {
    const values: Value[] = [];
    for (const item of items) {
      if (!item) throw Error("Sparse array");
      if (item.type === "SpreadElement") {
        const spread = array(this.run(item.argument, scope, depth + 1));
        this.spend(spread.length);
        values.push(...spread);
      } else values.push(this.run(item, scope, depth + 1));
      if (values.length > MAX_ITEMS) throw Error("Array limit");
    }
    return values;
  }

  private callback(
    fn: ArrowFunctionExpression,
    scope: Scope,
    depth: number,
    freshAccumulator: boolean
  ) {
    if (fn.async) throw Error("Async callback");
    const names = fn.params.map((p) => {
      if (p.type !== "Identifier") throw Error("Invalid parameter");
      return p.name;
    });
    return (...params: Value[]): Value => {
      this.spend(scope.size + 1);
      const local = new Map(scope);
      names.forEach((name, i) => local.set(name, params[i] ?? null));
      const read = (expr: Expression) => this.run(expr, local, depth + 1);
      if (fn.body.type !== "BlockStatement") return read(fn.body);
      const statements = fn.body.body;
      const last = statements.at(-1);
      if (last?.type !== "ReturnStatement" || !last.argument)
        throw Error("Expected return");
      // A constant hides an outer name in the whole block, also before its line.
      for (const statement of statements)
        if (statement.type === "VariableDeclaration")
          for (const { id } of statement.declarations)
            if (id.type === "Identifier") local.delete(id.name);
      for (const statement of statements.slice(0, -1)) {
        if (
          statement.type === "VariableDeclaration" &&
          statement.kind === "const"
        ) {
          for (const { id, init } of statement.declarations) {
            if (id.type !== "Identifier" || !init)
              throw Error("Expected local constant");
            local.set(id.name, read(init));
          }
          continue;
        }
        // Interpret an accumulator push as a local copy. Never mutate shared arrays.
        const call =
          statement.type === "ExpressionStatement"
            ? statement.expression
            : null;
        const acc = names[0];
        if (
          !freshAccumulator ||
          !acc ||
          last.argument.type !== "Identifier" ||
          last.argument.name !== acc ||
          call?.type !== "CallExpression" ||
          call.callee.type !== "MemberExpression" ||
          call.callee.computed ||
          call.callee.object.type !== "Identifier" ||
          call.callee.object.name !== acc ||
          call.callee.property.type !== "Identifier" ||
          call.callee.property.name !== "push"
        )
          throw Error("Unsupported callback statement");
        const before = array(local.get(acc));
        this.spend(before.length + local.size);
        // A second name would keep the array from before the push.
        for (const [name, v] of local)
          if (name !== acc && v === before)
            throw Error("Unsupported callback statement");
        local.set(
          acc,
          array([...before, ...this.expand(call.arguments, local, depth)])
        );
      }
      return read(last.argument);
    };
  }

  run(
    node: Expression,
    scope: Scope,
    depth = 0,
    allowMissingIndex = false
  ): Value {
    this.spend();
    if (depth > MAX_EXPRESSION_DEPTH) throw Error("Expression nesting");
    const run = (x: Expression, local = scope) => this.run(x, local, depth + 1);
    switch (node.type) {
      case "ParenthesizedExpression":
        return this.run(node.expression, scope, depth + 1, allowMissingIndex);
      case "Identifier": {
        if (this.functions.has(scope.get(node.name)))
          throw Error("Function used as a value");
        // Models read control values as inputs.x outside compute blocks too.
        if (node.name === "inputs" && !scope.has("inputs")) {
          this.spend(scope.size);
          const inputs = new Map(
            [...scope].filter(([, v]) => v !== null && typeof v !== "object")
          );
          if (inputs.size > MAX_ITEMS) throw Error("Object limit");
          return inputs;
        }
        if (!scope.has(node.name)) throw Error("Unknown binding");
        return scope.get(node.name) ?? null;
      }
      case "Literal": {
        const v = node.value;
        if (v === null) return null;
        if (
          typeof v === "string" ||
          typeof v === "boolean" ||
          typeof v === "number"
        )
          return scalar(v);
        break;
      }
      case "ArrayExpression":
        return this.expand(node.elements, scope, depth);
      case "ObjectExpression": {
        const value = new Map<string, Value>();
        for (const prop of node.properties) {
          if (prop.type !== "Property" || prop.kind !== "init" || prop.computed)
            throw Error();
          const k = String(
            scalar(
              prop.key.type === "Identifier" ? prop.key.name : run(prop.key)
            )
          );
          value.set(k, run(prop.value));
          if (value.size > MAX_ITEMS) throw Error("Object limit");
        }
        return value;
      }
      case "TemplateLiteral": {
        let text = node.quasis[0]?.value.cooked ?? "";
        node.expressions.forEach((item, i) => {
          text +=
            String(scalar(run(item))) +
            requireValue(node.quasis[i + 1]?.value.cooked);
          scalar(text);
        });
        return scalar(text);
      }
      case "MemberExpression": {
        if (
          node.object.type === "Identifier" &&
          node.object.name === "Math" &&
          !node.computed &&
          node.property.type === "Identifier" &&
          (node.property.name === "PI" || node.property.name === "E")
        )
          return Math[node.property.name];
        if (
          node.object.type === "Super" ||
          node.property.type === "PrivateIdentifier"
        )
          break;
        const v = run(node.object);
        const key =
          !node.computed && node.property.type === "Identifier"
            ? node.property.name
            : scalar(run(node.property));
        if (v instanceof Map && v.has(String(key)))
          return v.get(String(key)) ?? null;
        if (Array.isArray(v)) {
          if (key === "length") return v.length;
          if (
            typeof key === "number" &&
            Number.isInteger(key) &&
            (allowMissingIndex || (key >= 0 && key < v.length))
          )
            return v[key] ?? null;
        }
        break;
      }
      case "ConditionalExpression":
        return run(node.test) ? run(node.consequent) : run(node.alternate);
      case "LogicalExpression": {
        const left = this.run(
          node.left,
          scope,
          depth + 1,
          node.operator !== "&&"
        );
        if (node.operator === "&&") return left && run(node.right);
        if (node.operator === "??") return left ?? run(node.right);
        return left || run(node.right);
      }
      case "UnaryExpression": {
        const v = run(node.argument);
        if (node.operator === "!") return !v;
        if (node.operator === "-") return -finite(v);
        if (node.operator === "+") return finite(v);
        break;
      }
      case "BinaryExpression": {
        if (node.left.type === "PrivateIdentifier") break;
        const a = run(node.left),
          b = run(node.right);
        return binary(node.operator, a, b);
      }
      case "CallExpression": {
        return this.call(node, scope, depth);
      }
    }
    throw Error("Unsupported expression");
  }

  private call(node: CallExpression, scope: Scope, depth: number): Value {
    const run = (x: Expression) => this.run(x, scope, depth + 1);
    const f = node.callee;
    const own =
      f.type === "Identifier" && this.functions.get(scope.get(f.name));
    if (own) {
      const args = this.expand(node.arguments, scope, depth);
      return this.callback(own.fn, own.scope, depth, false)(...args);
    }
    if (
      f.type === "MemberExpression" &&
      !f.computed &&
      f.object.type === "Identifier" &&
      f.object.name === "Object" &&
      f.property.type === "Identifier" &&
      ["entries", "keys", "values"].includes(f.property.name)
    ) {
      const arg = node.arguments[0];
      if (!arg || arg.type === "SpreadElement")
        throw Error("Expected an object");
      const source = run(arg);
      if (!(source instanceof Map)) throw Error("Expected an object");
      if (source.size > MAX_ITEMS) throw Error("Object limit");
      const entries = [...source];
      this.spend(entries.length);
      return f.property.name === "keys"
        ? entries.map(([k]) => k)
        : f.property.name === "values"
          ? entries.map(([, v]) => v)
          : entries.map(([k, v]) => [k, v]);
    }
    if (
      f.type === "Identifier" ||
      (f.type === "MemberExpression" &&
        !f.computed &&
        f.property.type === "Identifier" &&
        f.object.type === "Identifier" &&
        f.object.name === "Math")
    ) {
      const name =
        f.type === "Identifier"
          ? f.name
          : f.property.type === "Identifier"
            ? f.property.name
            : "";
      const values = this.expand(node.arguments, scope, depth);
      const list =
        values.length === 1 && Array.isArray(values[0]) ? values[0] : values;
      this.spend(list.length);
      return finite(math(name, list.map(finite)));
    }
    if (
      f.type !== "MemberExpression" ||
      f.computed ||
      f.object.type === "Super" ||
      f.property.type !== "Identifier"
    )
      throw Error("Unsupported expression");
    const args = node.arguments.map((x) => {
      if (x.type === "SpreadElement") throw Error("Unsupported spread");
      return x;
    });
    const [first, second] = args;
    const method = f.property.name;
    if (
      method === "from" &&
      f.object.type === "Identifier" &&
      f.object.name === "Array"
    ) {
      const src = run(requireValue(first));
      const length =
        src instanceof Map ? finite(src.get("length")) : array(src).length;
      if (!Number.isInteger(length) || length < 0 || length > MAX_ITEMS)
        throw Error("Array limit");
      this.spend(length);
      if (second && second.type !== "ArrowFunctionExpression")
        throw Error("Invalid mapper");
      const map = second && this.callback(second, scope, depth, false);
      return Array.from({ length }, (_, i) => {
        const item =
          (src instanceof Map ? src.get(String(i)) : array(src)[i]) ?? null;
        return map ? map(item, i) : item;
      });
    }
    const value = run(f.object);
    if (method === "toLocaleString" && typeof value === "number")
      return finite(value).toLocaleString(undefined, {
        maximumFractionDigits: 2,
      });
    if (method === "toUpperCase" && typeof value === "string")
      return scalar(value.toUpperCase());
    if (method === "toLowerCase" && typeof value === "string")
      return scalar(value.toLowerCase());
    if (method === "toFixed") {
      const digits = decimals(first ? run(first) : 0);
      return finite(value).toFixed(digits);
    }
    return this.arrayMethod(method, array(value), args, scope, depth);
  }

  private arrayMethod(
    method: string,
    data: Value[],
    args: Expression[],
    scope: Scope,
    depth: number
  ): Value {
    const run = (x: Expression) => this.run(x, scope, depth + 1);
    const [first, second] = args;
    this.spend(data.length);
    switch (method) {
      case "slice":
        return data.slice(
          first ? finite(run(first)) : 0,
          second ? finite(run(second)) : undefined
        );
      case "indexOf":
        return data.indexOf(
          run(requireValue(first)),
          second ? finite(run(second)) : 0
        );
      case "flat":
        switch (first ? run(first) : 1) {
          case 0:
            return data.slice();
          case 1:
            return array(data.flat(1));
        }
        throw Error("Unsupported depth");
      case "sort": {
        if (!first) return data.map(scalar).sort();
        if (first.type !== "ArrowFunctionExpression")
          throw Error("Unsupported expression");
        const compare = this.callback(first, scope, depth, false);
        return data.slice().sort((a, b) => finite(compare(a, b)));
      }
      case "at":
        return data.at(finite(run(requireValue(first)))) ?? null;
      case "concat": {
        let out = data.slice();
        for (const arg of args) {
          const part = run(arg);
          this.spend(out.length);
          out = array(out.concat(part));
        }
        return out;
      }
      case "join": {
        const separator = first ? String(scalar(run(first))) : ",";
        return data.reduce<string>(
          (text, x, i) =>
            String(scalar(text + (i ? separator : "") + String(scalar(x)))),
          ""
        );
      }
    }
    if (first?.type !== "ArrowFunctionExpression")
      throw Error("Unsupported expression");
    const apply = this.callback(
      first,
      scope,
      depth,
      method === "reduce" && second?.type === "ArrayExpression"
    );
    if (method === "map") return data.map((x, i) => apply(x, i, data));
    if (method === "find")
      return data.find((x, i) => apply(x, i, data)) ?? null;
    if (method === "filter") return data.filter((x, i) => apply(x, i, data));
    if (method === "reduce") {
      const combine = (a: Value, x: Value, i: number) => apply(a, x, i, data);
      return second ? data.reduce(combine, run(second)) : data.reduce(combine);
    }
    throw Error("Unsupported expression");
  }
}
