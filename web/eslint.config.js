import js from "@eslint/js";
import hooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

const boundary = (files, group, message) => ({
  files,
  rules: { "no-restricted-imports": ["error", { patterns: [{ group, message }] }] },
});

export default tseslint.config(
  { ignores: ["dist", "public", "tools", "test-results"] },
  js.configs.recommended,
  tseslint.configs.recommended,
  hooks.configs.flat.recommended,
  boundary(["src/shared/**"], ["@/features/*", "@/app/*", "../../*"], "shared 不得依赖上层"),
  boundary(["src/features/**"], ["@/features/*", "@/app/*", "../*"], "feature 之间互不依赖"),
  {
    files: ["src/**"],
    rules: { "no-restricted-globals": ["error", { name: "fetch", message: "数据只经 shared/api 读取" }] },
  },
  { files: ["src/shared/api/client.ts"], rules: { "no-restricted-globals": "off" } },
  { files: ["scripts/**"], languageOptions: { globals: { console: "readonly", process: "readonly", URL: "readonly" } } },
);
