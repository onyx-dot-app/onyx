import variant from "@jitl/quickjs-singlefile-browser-release-sync";
import { newQuickJSWASMModuleFromVariant } from "quickjs-emscripten-core";
import { scalar, type Scope, type Value, type Scalar } from "./expressions";

type ResultValue =
  | Scalar
  | null
  | ResultValue[]
  | { [key: string]: ResultValue };

function decode(raw: string): Scope {
  if (raw.length > 65536) throw Error("Result too large");
  let remaining = 4096;
  function read(x: ResultValue, depth: number): Value {
    if (--remaining < 0 || depth > 10) throw Error("Result limit");
    if (x === null) return null;
    if (Array.isArray(x)) {
      if (x.length > 240) throw Error("Array limit");
      return x.map((v) => read(v, depth + 1));
    }
    if (typeof x === "object") {
      const result: Scope = new Map();
      for (const [name, v] of Object.entries(x)) {
        if (name.length > 128) throw Error("Invalid key");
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

// Only called inside the worker. Reuse the compiled WASM, never a guest heap.
export async function createSandbox() {
  const engine = await newQuickJSWASMModuleFromVariant(variant);
  return (code: string, inputs: Record<string, Scalar>): Scope => {
    const data = JSON.stringify(inputs);
    if (code.length > 12288 || data.length > 32768) throw Error("Input limit");
    const vm = engine.newContext();
    try {
      vm.runtime.setMemoryLimit(8 * 1024 * 1024);
      vm.runtime.setMaxStackSize(256 * 1024);
      const deadline = performance.now() + 150;
      vm.runtime.setInterruptHandler(() => performance.now() > deadline);
      const result = vm.evalCode(
        `"use strict";
       const round=(n,d=0)=>Math.round(n*10**d)/10**d;
       const sum=(a)=>a.reduce((x,y)=>x+y,0);
       const avg=(a)=>sum(a)/a.length;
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
