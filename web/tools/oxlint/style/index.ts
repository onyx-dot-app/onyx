import { eslintCompatPlugin } from "@oxlint/plugins";

import { componentFunctionDeclarationRule } from "./rules/component-function-declaration.ts";
import { noDuplicateApiTypeRule } from "./rules/no-duplicate-api-type.ts";
import { noHardcodedLocaleRule } from "./rules/no-hardcoded-locale.ts";
import { noParentImportRule } from "./rules/no-parent-import.ts";

const stylePlugin = eslintCompatPlugin({
  meta: { name: "style" },
  rules: {
    "component-function-declaration": componentFunctionDeclarationRule,
    "no-duplicate-api-type": noDuplicateApiTypeRule,
    "no-hardcoded-locale": noHardcodedLocaleRule,
    "no-parent-import": noParentImportRule,
  },
});

export default stylePlugin;
