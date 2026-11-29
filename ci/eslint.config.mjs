// Lint for the dashboard's page script (extracted from index.html by
// ci/check_page_js.py). Catches undefined names and similar mistakes that a
// syntax check misses, including ones that tick()'s try/catch would hide.
import globals from "globals";

export default [{
  files: ["**/*.js"],
  languageOptions: {ecmaVersion: "latest", sourceType: "script", globals: {...globals.browser}},
  rules: {"no-undef": "error", "no-unused-vars": "off", "no-dupe-keys": "error",
          "no-redeclare": "error", "no-const-assign": "error", "no-func-assign": "error",
          "no-unreachable": "error", "no-self-assign": "error", "use-isnan": "error",
          "valid-typeof": "error"},
}];
