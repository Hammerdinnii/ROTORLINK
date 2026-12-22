// The app's state (app.svelte.ts) in Node: Svelte's runes compiled, SvelteKit's and the build's
// modules replaced. One test file is one process, so each gets its own copy.
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import type { TestContext } from "node:test";
import { compileModule } from "svelte/compiler";
import ts from "typescript";

type AppModule = typeof import("../src/lib/app.svelte.ts");

/** `connectControl`: source that replaces the one of `#core/link.ts`; `marketplace`: a build with a mod proxy. */
export function appModule(t: TestContext, opts: { marketplace?: boolean; connectControl?: string } = {}): () => Promise<AppModule> {
  const appUrl = new URL(`../src/lib/app.svelte.ts?marketplace=${!!opts.marketplace}`, import.meta.url);
  const linkUrl = new URL("../../core/src/link.ts", import.meta.url);
  const moduleUrl = (source: string) => ({ url: `data:text/javascript,${encodeURIComponent(source)}`, shortCircuit: true });
  const hook = registerHooks({
    resolve(specifier, context, next) {
      if (context.parentURL === appUrl.href) {
        if (specifier === "$app/paths") return moduleUrl("export const asset = (p) => p;");
        if (specifier === "./site.ts") return moduleUrl(`export const SOURCE = "official", BUNDLE_PATH = "", BUNDLE_SHA256 = null, MARKETPLACE = ${!!opts.marketplace}, PREVIEW_PR = undefined;`);
        if (specifier === "./update.svelte.ts") return moduleUrl('export const BUSY_LOCK = "test";');
        if (specifier === "./connection.svelte.ts") return moduleUrl("export const connection = {};");
        if (specifier === "#core/link.ts" && opts.connectControl) return moduleUrl(`export * from ${JSON.stringify(linkUrl.href)};
          export const connectControl = ${opts.connectControl};`);
      }
      return next(specifier, context);
    },
    load(url, context, next) {
      // Node 24.11's default load gives a CommonJS file (semver and ajv, through the manifest) no source, which the
      // chain then refuses; a .js file whose package names no type is CommonJS
      if (url.startsWith("file:") && /\.c?js$/.test(url) && (context.format ?? "commonjs") === "commonjs")
        return { format: "commonjs", source: readFileSync(new URL(url)), shortCircuit: true };
      if (url !== appUrl.href) return next(url, context);
      const plain = ts.transpileModule(readFileSync(appUrl, "utf8"), {
        compilerOptions: { target: ts.ScriptTarget.ESNext, module: ts.ModuleKind.ESNext },
      }).outputText;
      return { source: compileModule(plain, { generate: "client" }).js.code, format: "module", shortCircuit: true };
    },
  });
  t.after(() => hook.deregister());
  return () => import(appUrl.href) as Promise<AppModule>;
}
