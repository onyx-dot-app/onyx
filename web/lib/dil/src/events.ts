import type { Expression } from "acorn";
import {
  requireValue,
  scalar,
  type Scalar,
  type Evaluator,
  type Scope,
} from "./expressions";
import { MAX_ACTIONS } from "./limits";

export type Changes = [string, Scalar][];
// The handle's coordinate is offset + scale * value.
export interface DragAxis {
  id: string;
  min: number;
  max: number;
  value: number;
  scale: number;
  offset: number;
  whole: boolean;
}

// Only an identity callback can bind directly to a controlled value.
export function changeBinding(
  handler: Expression,
  setters: ReadonlyMap<string, string>
) {
  if (handler.type === "Identifier")
    return requireValue(setters.get(handler.name));
  if (
    handler.type === "ArrowFunctionExpression" &&
    !handler.async &&
    handler.params.length === 1 &&
    handler.params[0]?.type === "Identifier" &&
    handler.body.type === "CallExpression" &&
    handler.body.callee.type === "Identifier" &&
    handler.body.arguments.length === 1 &&
    handler.body.arguments[0]?.type === "Identifier" &&
    handler.body.arguments[0].name === handler.params[0].name
  )
    return requireValue(setters.get(handler.body.callee.name));
  throw Error("Expected setter");
}

export function actions(
  handler: Expression | string,
  setters: ReadonlyMap<string, string>,
  evaluator: Evaluator,
  scope: Scope
): Changes {
  if (
    typeof handler === "string" ||
    handler.type !== "ArrowFunctionExpression" ||
    handler.params.length ||
    handler.async
  )
    throw Error("Invalid handler");
  const statements =
    handler.body.type === "BlockStatement" ? handler.body.body : [handler.body];
  if (!statements.length || statements.length > MAX_ACTIONS)
    throw Error("Action limit");
  // Updaters in one handler build on each other. Plain values read the scope.
  const pending = new Map<string, Scalar>();
  return statements.map((statement) => {
    const call =
      statement.type === "ExpressionStatement"
        ? statement.expression
        : statement;
    if (
      call.type !== "CallExpression" ||
      call.callee.type !== "Identifier" ||
      call.arguments.length !== 1
    )
      throw Error("Expected setter");
    const arg = call.arguments[0];
    if (!arg || arg.type === "SpreadElement") throw Error("Expected value");
    const id = requireValue(setters.get(call.callee.name));
    let value: Scalar;
    if (arg.type === "ArrowFunctionExpression") {
      if (
        arg.async ||
        arg.params.length !== 1 ||
        arg.params[0]?.type !== "Identifier" ||
        arg.body.type === "BlockStatement"
      )
        throw Error("Invalid updater");
      evaluator.spend(scope.size);
      const local = new Map(scope).set(
        arg.params[0].name,
        pending.get(id) ?? scalar(scope.get(id))
      );
      value = scalar(evaluator.run(arg.body, local));
    } else value = scalar(evaluator.run(arg, scope));
    pending.set(id, value);
    return [id, value];
  });
}
