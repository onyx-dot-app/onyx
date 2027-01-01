import variant from "@jitl/quickjs-singlefile-browser-release-sync";
import { newQuickJSWASMModuleFromVariant } from "quickjs-emscripten-core";
import { scalar, type Scope, type Value, type Scalar } from "./expressions";
import {
  MAX_ITEMS,
  MAX_PROGRAM_CHARACTERS,
  MAX_PROGRAM_INPUT_CHARACTERS,
  MAX_PROGRAM_KEY_CHARACTERS,
  MAX_PROGRAM_MEMORY_BYTES,
  MAX_PROGRAM_MS,
  MAX_PROGRAM_RESULT_CHARACTERS,
  MAX_PROGRAM_RESULT_DEPTH,
  MAX_PROGRAM_RESULT_VALUES,
  MAX_PROGRAM_STACK_BYTES,
} from "./limits";

type ResultValue =
  | Scalar
  | null
  | ResultValue[]
  | { [key: string]: ResultValue };

function decode(raw: string): Scope {
  if (raw.length > MAX_PROGRAM_RESULT_CHARACTERS)
    throw Error("Result too large");
  let remaining = MAX_PROGRAM_RESULT_VALUES;
  function read(x: ResultValue, depth: number): Value {
    if (--remaining < 0 || depth > MAX_PROGRAM_RESULT_DEPTH)
      throw Error("Result limit");
    if (x === null) return null;
    if (Array.isArray(x)) {
      if (x.length > MAX_ITEMS) throw Error("Array limit");
      return x.map((v) => read(v, depth + 1));
    }
    if (typeof x === "object") {
      const result: Scope = new Map();
      const entries = Object.entries(x);
      if (entries.length > MAX_ITEMS) throw Error("Object limit");
      for (const [name, v] of entries) {
        if (name.length > MAX_PROGRAM_KEY_CHARACTERS)
          throw Error("Invalid key");
        result.set(name, read(v, depth + 1));
      }
      return result;
    }
    return scalar(x);
  }
  const value = read(JSON.parse(raw), 0);
  if (!(value instanceof Map)) throw Error("Expected a result object");
  return value;
}

// One sandbox serves many programs: they share the compiled WASM, never a
// guest heap. The time limit stops a program between its steps, not inside one
// native call, such as a search in a very long text. `computeClient` therefore
// also stops the worker, and a page that runs the sandbox itself must hold only
// the card, as the mobile frame does.
export async function createSandbox() {
  const engine = await newQuickJSWASMModuleFromVariant(variant);
  return (code: string, inputs: Record<string, Scalar>): Scope => {
    const data = JSON.stringify(inputs);
    if (
      code.length > MAX_PROGRAM_CHARACTERS ||
      data.length > MAX_PROGRAM_INPUT_CHARACTERS
    )
      throw Error("Input limit");
    const vm = engine.newContext();
    try {
      vm.runtime.setMemoryLimit(MAX_PROGRAM_MEMORY_BYTES);
      vm.runtime.setMaxStackSize(MAX_PROGRAM_STACK_BYTES);
      const deadline = performance.now() + MAX_PROGRAM_MS;
      vm.runtime.setInterruptHandler(() => performance.now() > deadline);
      const result = vm.evalCode(
        `"use strict";
       const round=(n,d=0)=>Math.round(n*10**d)/10**d;
       const list=(a)=>Array.isArray(a[0])?a[0]:a;
       const sum=(...a)=>list(a).reduce((x,y)=>x+y,0);
       const avg=(...a)=>sum(...a)/list(a).length;
       const min=(...a)=>Math.min(...a.flat());
       const max=(...a)=>Math.max(...a.flat());
       JSON.stringify((function(inputs){
       for (const [key,value] of Object.entries(inputs)) {
         if (/^[a-zA-Z_$][a-zA-Z0-9_$]*$/.test(key) && !(key in globalThis)) {
           Object.defineProperty(globalThis,key,{value});
         }
       }
       ${code}
       })(JSON.parse(${JSON.stringify(data)})), (key,value)=>{
         if(typeof value==="number"&&!Number.isFinite(value)) throw Error("Non-finite number");
         return value;
       })`,
        "dashboard.js",
        { type: "global" }
      );
      if (result.error) {
        result.error.dispose();
        throw Error("Computation failed");
      }
      try {
        if (vm.typeof(result.value) !== "string") throw Error("Missing result");
        return decode(vm.getString(result.value));
      } finally {
        result.value.dispose();
      }
    } finally {
      vm.dispose();
    }
  };
}
