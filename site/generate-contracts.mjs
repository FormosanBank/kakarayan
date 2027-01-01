import {execFileSync} from "node:child_process";
import {mkdirSync, writeFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import Ajv from "ajv/dist/2020.js";
import standalone from "ajv/dist/standalone/index.js";
import {compile} from "json-schema-to-typescript";
import {build} from "vite";

const root = fileURLToPath(new URL("../", import.meta.url));
const schema = JSON.parse(execFileSync("uv", ["run", "--locked", "python", "-c", "import json; from api.contracts import response_schema; print(json.dumps(response_schema()))"], {cwd: root, encoding: "utf8"}));
const ajv = new Ajv({strictTypes: false, inlineRefs: false, messages: false, code: {source: true, optimize: 2}});
ajv.addSchema(schema);
const names = ["Ready", "ExportReady", "DictionaryPage", "ConcordancePage", "SearchRecord", "SummaryResponse", "DatasetPreviewResult"];
const mapping = Object.fromEntries(names.map((name) => [name, `${schema.$id}#/$defs/${name}`]));
const output = `${root}site/node_modules/.cache/kakarayan-contracts`;
mkdirSync(output, {recursive: true});
// Ajv writes CommonJS, which the dev server cannot load. Bundle it into one ES module.
writeFileSync(`${output}/compiled.cjs`, standalone(ajv, mapping));
writeFileSync(`${output}/entry.mjs`,
  'import compiled from "./compiled.cjs";\n' +
  Object.keys(mapping).map((name) => `export const ${name} = compiled.${name};`).join("\n"));
await build({
  configFile: false, logLevel: "error", root: output,
  build: {outDir: ".", emptyOutDir: false, minify: false, lib: {entry: "entry.mjs", formats: ["es"], fileName: () => "validators.js"}},
});
writeFileSync(`${output}/validators.d.ts`,
  'import type * as T from "../../../src/contractTypes";\n' +
  names.map((name) => `export function ${name}(value: unknown): value is T.${name};`).join("\n") + "\n");
// Pydantic titles every scalar property. Drop those titles to avoid hundreds of
// meaningless aliases such as Id1 and Text2 in the generated declarations.
const typeSchema = JSON.parse(JSON.stringify(schema, (key, value) => key === "title" ? undefined : value));
typeSchema.title = "ApiResponse";
const types = await compile(typeSchema, "ApiResponse", {
  bannerComment: "/* Generated from api/contracts.py. Run npm run contracts. */",
  unknownAny: true, unreachableDefinitions: true, style: {singleQuote: false},
});
writeFileSync(`${root}site/src/contractTypes.d.ts`, types);
