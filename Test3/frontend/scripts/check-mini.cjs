// Parse only: never execute project code or the generated templates.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const compiler = require("miniprogram-compiler");
const root = process.argv[2];
const files = fs.readdirSync(root, {recursive:true});
for (const name of files) {
  if (!/\.[jt]s$/.test(name)) continue;
  const filename = name.replaceAll("\\", "/");
  let source = fs.readFileSync(path.join(root, name), "utf8");
  if (name.endsWith(".ts") || /^\s*(import|export)\b/m.test(source)) {
    const ts = require("typescript");
    const result = ts.transpileModule(source, {fileName:filename, reportDiagnostics:true,
      compilerOptions: {target:ts.ScriptTarget.ES2020, module:ts.ModuleKind.CommonJS, allowJs:true}});
    const error = result.diagnostics?.find(d => d.category === ts.DiagnosticCategory.Error);
    if (error) throw new SyntaxError(filename + ": " + ts.flattenDiagnosticMessageText(error.messageText, " "));
    source = result.outputText;
  }
  new vm.Script(source, {filename});
}
for (const [suffix, compile] of [[".wxml", compiler.wxmlToJs], [".wxss", compiler.wxssToJs]]) {
  if (files.some(file => file.endsWith(suffix))) {
    new vm.Script("(function(global) {" + compile(root) + "})");
  }
}
