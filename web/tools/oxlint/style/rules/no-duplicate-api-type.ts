import { readFileSync } from "node:fs";
import { defineRule, type ESTree } from "@oxlint/plugins";
import { parseSync, type TSSignature, type TSType } from "oxc-parser";

// Only compare self-contained types. A reference can resolve to different
// declarations in the generated module and the app.
function typeKey(type: TSType | ESTree.TSType): string | undefined {
  switch (type.type) {
    case "TSStringKeyword":
    case "TSNumberKeyword":
    case "TSBooleanKeyword":
    case "TSNullKeyword":
      return type.type;
    case "TSLiteralType":
      return type.literal.type === "Literal" &&
        typeof type.literal.value === "string"
        ? JSON.stringify(type.literal.value)
        : undefined;
    case "TSArrayType": {
      const element = typeKey(type.elementType);
      return element && `(${element})[]`;
    }
    case "TSUnionType": {
      const keys = type.types.map(typeKey);
      return keys.includes(undefined) ? undefined : keys.sort().join("|");
    }
  }
}

function modelKey(
  name: string,
  members: readonly (TSSignature | ESTree.TSSignature)[]
) {
  const fields: string[] = [];
  for (const member of members) {
    if (
      member.type !== "TSPropertySignature" ||
      member.key.type !== "Identifier" ||
      member.computed ||
      member.readonly ||
      !member.typeAnnotation
    )
      return;
    const type = member.typeAnnotation.typeAnnotation;
    const key = typeKey(type);
    if (!key) return;
    // Packet names can differ between the frontend and the API.
    if (member.key.name === "type" && type.type === "TSLiteralType") name = key;
    fields.push(`${member.key.name}${member.optional ? "?" : ""}:${key}`);
  }
  if (fields.length) return JSON.stringify([name, ...fields.sort()]);
}

function readApiModels() {
  const url = new URL(
    "../../../../lib/shared/src/api/openapi.ts",
    import.meta.url
  );
  const { program, errors } = parseSync(
    "openapi.ts",
    readFileSync(url, "utf8")
  );
  if (errors.length) throw new Error(errors[0]?.message);

  const schemas = new Map<string, TSSignature[]>();
  const models = new Map<string, string>();
  for (const statement of program.body) {
    if (statement.type !== "ExportNamedDeclaration") continue;
    const declaration = statement.declaration;
    if (
      declaration?.type === "TSInterfaceDeclaration" &&
      declaration.id.name === "components"
    ) {
      const section = declaration.body.body.find(
        (member) =>
          member.type === "TSPropertySignature" &&
          member.key.type === "Identifier" &&
          member.key.name === "schemas"
      );
      if (section?.type !== "TSPropertySignature") continue;
      const types = section.typeAnnotation?.typeAnnotation;
      if (types?.type !== "TSTypeLiteral") continue;
      for (const schema of types.members) {
        if (
          schema.type !== "TSPropertySignature" ||
          schema.key.type !== "Identifier"
        )
          continue;
        const model = schema.typeAnnotation?.typeAnnotation;
        if (model?.type === "TSTypeLiteral")
          schemas.set(schema.key.name, model.members);
      }
    }

    // The generator exports aliases after components. For example,
    // SsoLoginDomainStatus points to components["schemas"]["SSOLoginDomainStatus"].
    if (declaration?.type !== "TSTypeAliasDeclaration") continue;
    const alias = declaration.typeAnnotation;
    if (
      alias.type !== "TSIndexedAccessType" ||
      alias.indexType.type !== "TSLiteralType"
    )
      continue;
    const key = alias.indexType.literal;
    if (key.type !== "Literal" || typeof key.value !== "string") continue;
    const members = schemas.get(key.value);
    if (!members) continue;
    const exported = declaration.id.name;
    for (const name of new Set([key.value, exported])) {
      const signature = modelKey(name, members);
      if (signature) models.set(signature, exported);
    }
  }
  if (!models.size) throw new Error("No API models found in " + url.pathname);
  return models;
}

export const noDuplicateApiTypeRule = defineRule({
  meta: {
    type: "problem",
    docs: { description: "Use generated API types instead of local copies." },
    messages: {
      duplicate:
        "Import `{{model}}` from @onyx-ai/shared/api instead of duplicating the API type.",
    },
  },
  createOnce(context) {
    const models = readApiModels();
    function check(
      id: ESTree.TSInterfaceDeclaration["id"],
      members: ESTree.TSSignature[]
    ) {
      const key = modelKey(id.name, members);
      const model = key && models.get(key);
      if (model)
        context.report({ node: id, messageId: "duplicate", data: { model } });
    }
    return {
      TSInterfaceDeclaration(node) {
        if (
          node.extends.some(
            ({ expression }) =>
              expression.type !== "Identifier" || expression.name !== "BaseObj"
          )
        )
          return;
        check(node.id, node.body.body);
      },
      TSTypeAliasDeclaration(node) {
        if (node.typeAnnotation.type === "TSTypeLiteral")
          check(node.id, node.typeAnnotation.members);
      },
    };
  },
});
