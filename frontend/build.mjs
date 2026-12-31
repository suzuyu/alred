import { build } from "esbuild";
import { mkdir, writeFile, readFile, rm, copyFile, readdir } from "node:fs/promises";
const out = "../alred/webui/static";
const contract = JSON.parse(
  await readFile("../alred/webui/data/ui-contract.json", "utf8"),
);
await rm(out + "/assets", { recursive: true, force: true });
const result = await build({
  entryPoints: ["src/main.tsx"],
  bundle: true,
  format: "esm",
  splitting: true,
  chunkNames: "part-[hash]",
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
    ".png": "file",
    ".html": "text",
    ".txt": "text",
  },
  define: {
    "process.env.NODE_ENV": '"production"',
    __ALRED_UI_API_CONTRACT__: JSON.stringify(contract.id),
  },
  legalComments: "external",
});
const entries = Object.entries(result.metafile.outputs);
const js = entries.find(([p, v]) => v.entryPoint === "src/main.tsx")?.[0];
const css = entries.find(([p]) => p.endsWith(".css"))?.[0];
await mkdir(out, { recursive: true });
await mkdir(out + "/assets/swagger", { recursive: true });
// Use the browser module so the sanitizer is resolved from the lockfile.
const swagger = await build({
  stdin: {
    contents: 'import SwaggerUI from "swagger-ui"; window.SwaggerUIBundle = SwaggerUI;',
    resolveDir: process.cwd(),
  },
  bundle: true,
  platform: "browser",
  format: "iife",
  minify: true,
  legalComments: "external",
  metafile: true,
  outfile: out + "/assets/swagger/swagger-ui-bundle.js",
});
const outputs = { ...result.metafile.outputs, ...swagger.metafile.outputs };
await copyFile("node_modules/swagger-ui/dist/swagger-ui.css", out + "/assets/swagger/swagger-ui.css");
for (const file of ["LICENSE", "NOTICE"]) {
  await copyFile("node_modules/swagger-ui/" + file, out + "/assets/swagger/" + file);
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
// Derive notices and the release inventory from the same shipped inputs.
const packages = new Set();
for (const { inputs } of Object.values(outputs)) {
  for (const [input, use] of Object.entries(inputs)) {
    const match = input.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//);
    if (use.bytesInOutput && match) packages.add(match[1].slice("node_modules/".length));
  }
}
const components = [];
let notices = "alred WebUI bundled dependency licenses\n";
notices += await readFile(out + "/assets/swagger/swagger-ui-bundle.js.LEGAL.txt", "utf8");
const extraMIT = await readFile("licenses/Swagger-dependencies-MIT.txt", "utf8");
const sharedNotices = new Map();
for (const directory of [...packages].sort()) {
  const root = "node_modules/" + directory;
  const pkg = JSON.parse(await readFile(root + "/package.json", "utf8"));
  const { name, version } = pkg;
  const license = pkg.license ?? pkg.licenses?.[0]?.type;
  const files = await readdir(root);
  const file = files.find((f) => /^license(?:-MIT)?(?:\.txt|\.md)?$/i.test(f));
  let text;
  if (file) {
    text = await readFile(root + "/" + file, "utf8");
  } else if (name === "@patternfly/chatbot" && version === "6.7.0") {
    text = await readFile("licenses/PatternFly-Chatbot-MIT.txt", "utf8");
  } else if (name.startsWith("@swagger-api/apidom-") && files.includes("LICENSES")) {
    const dir = root + "/LICENSES/";
    const names = (await readdir(dir)).sort();
    if (!names.includes("Apache-2.0.txt") || !files.includes("NOTICE")) {
      throw new Error("Incomplete ApiDOM notices for " + name);
    }
    text = await Promise.all(names.map((f) => readFile(dir + f, "utf8"))).then((v) => v.join("\n"));
  } else if (name === "short-unique-id" && version === "5.3.2" && license === "Apache-2.0") {
    text = "Copyright (c) 2018-2025 Short Unique ID Contributors\n" +
      (await readFile("node_modules/swagger-ui/LICENSE", "utf8"));
  } else if (license === "MIT" && ["format@0.2.2", "toggle-selection@1.0.6"].includes(name + "@" + version)) {
    text = extraMIT;
  }
  if (!license || !text?.trim()) throw new Error("Missing license for " + name + " " + version);
  components.push({ name, version, license });
  notices += `\n--- ${name} ${version} (${license}) ---\n`;
  if (files.includes("NOTICE")) text = (await readFile(root + "/NOTICE", "utf8")) + "\n" + text;
  if (!sharedNotices.has(text)) {
    sharedNotices.set(text, name + " " + version);
    notices += text;
  } else {
    notices += "Same license and notices as " + sharedNotices.get(text) + ".\n";
  }
}
for (const name of ["swagger-ui", "js-yaml", "dompurify"]) {
  if (!components.some((pkg) => pkg.name === name)) {
    throw new Error("Missing Swagger UI dependency: " + name);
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

await writeFile(
  out + "/assets/LICENSE.txt",
  (await readFile("../LICENSE", "utf8")) + "\n" + notices,
);

// The release build keeps its input and output inventory outside the shipped UI.
if (process.env.ALRED_WEB_INVENTORY) {
  const { createHash } = await import("node:crypto");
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
  await writeFile(process.env.ALRED_WEB_INVENTORY, JSON.stringify({ components, files, outputs }));
}
