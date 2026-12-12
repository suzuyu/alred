import { build } from "esbuild";
import { mkdir, writeFile, readFile, rm, copyFile } from "node:fs/promises";
const out = "../alred/webui/static";
const contract = JSON.parse(
  await readFile("../alred/webui/data/ui-contract.json", "utf8"),
);
await rm(out + "/assets", { recursive: true, force: true });
const result = await build({
  entryPoints: ["src/main.tsx"],
  bundle: true,
  minify: true,
  metafile: true,
  outdir: out + "/assets",
  entryNames: "app-[hash]",
  assetNames: "[name]-[hash]",
  loader: {
    ".woff2": "file",
    ".woff": "file",
    ".ttf": "file",
    ".eot": "file",
    ".svg": "file",
  },
  define: {
    "process.env.NODE_ENV": '"production"',
    __ALRED_UI_API_CONTRACT__: JSON.stringify(contract.id),
  },
  legalComments: "external",
});
const entries = Object.entries(result.metafile.outputs);
const js = entries.find(([p, v]) => v.entryPoint)?.[0];
const css = entries.find(([p]) => p.endsWith(".css"))?.[0];
await mkdir(out, { recursive: true });
await mkdir(out + "/assets/swagger", { recursive: true });
for (const file of [
  "swagger-ui-bundle.js",
  "swagger-ui.css",
  "swagger-ui-bundle.js.LICENSE.txt",
  "LICENSE",
  "NOTICE",
]) {
  await copyFile(
    "node_modules/swagger-ui-dist/" + file,
    out + "/assets/swagger/" + file,
  );
}
for (const file of ["api-reference.js", "api-reference.css"]) {
  await copyFile("src/" + file, out + "/assets/swagger/" + file);
}
await copyFile("src/api-reference.html", out + "/api-reference.html");
await writeFile(out + "/ui-contract.json", JSON.stringify(contract));
await writeFile(
  out + "/index.html",
  `<!doctype html><html lang="ja"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>alred</title><link rel="icon" href="/favicon.ico"><link rel="stylesheet" href="/assets/${css.split("/").pop()}"></head><body><div id="root"></div><script type="module" src="/assets/${js.split("/").pop()}"></script></body></html>`,
);
const deps = [
  "@patternfly/react-core",
  "@patternfly/react-styles",
  "@patternfly/react-icons",
  "@patternfly/patternfly",
  "react",
  "react-dom",
  "scheduler",
  "react-is",
  "tslib",
  "@patternfly/react-tokens",
  "tabbable",
  "attr-accept",
  "file-selector",
  "js-tokens",
  "loose-envify",
  "prop-types",
  "react-dropzone",
  "focus-trap",
  "@xyflow/react",
  "@xyflow/system",
  "classcat",
  "zustand",
  "use-sync-external-store",
  "d3-drag",
  "d3-dispatch",
  "d3-selection",
  "d3-interpolate",
  "d3-color",
  "d3-zoom",
  "d3-transition",
  "d3-ease",
  "d3-timer",
  "swagger-ui-dist",
];
let notices = "alred WebUI bundled dependency licenses\n";
notices +=
  "\n--- Swagger UI distribution NOTICE / bundled dependency licenses ---\n" +
  (await readFile("node_modules/swagger-ui-dist/NOTICE", "utf8")) +
  "\n" +
  (await readFile(
    "node_modules/swagger-ui-dist/swagger-ui-bundle.js.LICENSE.txt",
    "utf8",
  ));
for (const dep of deps) {
  for (const file of ["LICENSE", "LICENSE.txt", "LICENSE.md"]) {
    try {
      notices +=
        `\n--- ${dep} ---\n` +
        (await readFile("node_modules/" + dep + "/" + file, "utf8"));
      break;
    } catch (e) {
      if (e.code !== "ENOENT") throw e;
    }
  }
}
for (const file of [
  "src/helpers/Popper/thirdparty/popper-core/LICENSE.md",
  "src/helpers/Popper/thirdparty/react-popper/LICENSE",
]) {
  notices +=
    "\n--- PatternFly bundled " +
    file +
    " ---\n" +
    (await readFile("node_modules/@patternfly/react-core/" + file, "utf8"));
}
notices += "\n--- tslib copyright notice ---\n" +
  (await readFile("node_modules/tslib/CopyrightNotice.txt", "utf8"));
notices +=
  "\n--- Red Hat fonts (Display / Text / Mono) ---\n" +
  (await readFile("licenses/RedHatFont-OFL.txt", "utf8"));
await writeFile(out + "/THIRD_PARTY_LICENSES.txt", notices);

// The release build keeps its input and output inventory outside the shipped UI.
if (process.env.ALRED_WEB_INVENTORY) {
  const { createHash } = await import("node:crypto");
  const { readdir } = await import("node:fs/promises");
  const packages = new Set(["swagger-ui-dist"]);
  for (const { inputs } of Object.values(result.metafile.outputs)) {
    for (const [input, use] of Object.entries(inputs)) {
      const match = input.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//);
      if (use.bytesInOutput && match) packages.add(match[1].slice("node_modules/".length));
    }
  }
  const components = [];
  for (const directory of [...packages].sort()) {
    const { name, version, license } = JSON.parse(
      await readFile("node_modules/" + directory + "/package.json", "utf8"),
    );
    components.push({ name, version, license });
  }
  const files = {};
  async function capture(relative) {
    for (const entry of await readdir(out + "/" + relative, { withFileTypes: true })) {
      const name = relative + entry.name;
      if (entry.isDirectory()) await capture(name + "/");
      else if (entry.isFile()) files[name] = createHash("sha256").update(await readFile(out + "/" + name)).digest("hex");
      else throw new Error("unexpected UI asset type: " + name);
    }
  }
  await capture("");
  await writeFile(process.env.ALRED_WEB_INVENTORY, JSON.stringify({ components, files, outputs: result.metafile.outputs }));
}
