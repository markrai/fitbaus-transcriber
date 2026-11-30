import {readFileSync} from "node:fs";

const mode = process.argv[2];
const raw = readFileSync(0);
if (!raw.length || raw.length > 8 * 1024 * 1024 || !["tex", "png"].includes(mode)) process.exit(2);
const items = JSON.parse(raw.toString("utf8"));
if (!Array.isArray(items) || !items.length || items.length > 16 ||
    new Set(items.map(item => item.id)).size !== items.length ||
    items.some(item => !/^[a-f0-9]{64}$/.test(item.id) || typeof item.value !== "string" ||
      !item.value.length || Buffer.byteLength(item.value) > (mode === "tex" ? 512 : 256 * 1024))) process.exit(2);

function emit(id, value) {
  console.log(JSON.stringify({id, value}));
}
function reject(id) {
  console.log(JSON.stringify({id, error: "render_rejected"}));
}

if (mode === "tex") {
  globalThis.MathJax = {
    loader: {
      paths: {mathjax: "@mathjax/src/bundle"},
      load: ["input/tex-base", "[tex]/ams", "output/svg", "adaptors/liteDOM"],
      require: file => import(file)
    },
    startup: {typeset: false},
    tex: {
      packages: ["base", "ams"], maxBuffer: 4096, maxMacros: 1000, tags: "none",
      formatError: (_jax, error) => { throw error; }
    },
    output: {font: "mathjax-newcm", linebreaks: {inline: false}},
    svg: {fontCache: "none"}
  };
  await import("@mathjax/src/bundle/startup.js");
  const mj = globalThis.MathJax;
  await mj.startup.promise;
  const adaptor = mj.startup.adaptor;
  try {
    for (const item of items) {
      try {
        mj.texReset();
        const node = await mj.tex2svgPromise(item.value, {display: false, em: 16, ex: 8, containerWidth: 1024});
        const svgs = adaptor.tags(node, "svg");
        if (svgs.length !== 1) throw new Error("Expected a single complete equation SVG");
        const svg = svgs[0];
        if (adaptor.tags(svg, "g").some(g => adaptor.getAttribute(g, "data-mml-node") === "merror"))
          throw new Error("Invalid equation");
        const value = adaptor.serializeXML(svg);
        if (Buffer.byteLength(value) > 256 * 1024) throw new Error("SVG limit");
        emit(item.id, value);
      } catch {
        reject(item.id);
      }
    }
  } finally {
    mj.done();
  }
} else {
  const {Resvg} = await import("@resvg/resvg-js");
  for (const item of items) {
    try {
      const result = new Resvg(item.value, {font: {loadSystemFonts: false}}).render();
      if (!result.width || !result.height || result.width > 1024 || result.height > 600)
        throw new Error("Raster limit");
      const png = result.asPng();
      if (png.length > 1024 * 1024) throw new Error("PNG limit");
      emit(item.id, Buffer.from(png).toString("base64"));
    } catch {
      reject(item.id);
    }
  }
}
