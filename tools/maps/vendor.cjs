// Run npm ci --ignore-scripts in this directory, then node vendor.cjs.
const fs = require("node:fs"),
  path = require("node:path");
const { layers, namedFlavor } = require("@protomaps/basemaps");
const root = path.resolve(
  __dirname,
  "../../src/meshdeck/web_assets/vendor/maps",
);
fs.mkdirSync(root, { recursive: true });
const files = {
  "maplibre-gl/dist/maplibre-gl.mjs": "maplibre-gl.mjs",
  "maplibre-gl/dist/maplibre-gl-worker.mjs": "maplibre-gl-worker.mjs",
  "maplibre-gl/dist/maplibre-gl-shared.mjs": "maplibre-gl-shared.mjs",
  "maplibre-gl/dist/maplibre-gl.css": "maplibre.css",
  "maplibre-gl/LICENSE.txt": "MapLibre-LICENSE.txt",
  "@maplibre/maplibre-gl-leaflet/leaflet-maplibre-gl.js": "leaflet-maplibre.js",
  "@maplibre/maplibre-gl-leaflet/LICENSE": "Leaflet-adapter-LICENSE.txt",
  "pmtiles/dist/pmtiles.js": "pmtiles.js",
};
for (const [src, dest] of Object.entries(files))
  fs.copyFileSync(
    path.join(__dirname, "node_modules", src),
    path.join(root, dest),
  );
for (const theme of ["dark", "light"]) {
  const style = {
    version: 8,
    glyphs: "/assets/vendor/maps/fonts/{fontstack}/{range}.pbf",
    sprite: `/assets/vendor/maps/sprites/${theme}`,
    sources: {
      streets: {
        type: "vector",
        url: "pmtiles:///maps/kentucky-streets.pmtiles",
        attribution: "© OpenStreetMap contributors · Protomaps",
      },
    },
    layers: layers("streets", namedFlavor(theme), { lang: "en" }),
  };
  fs.writeFileSync(
    path.join(root, `streets-${theme}.json`),
    JSON.stringify(style),
  );
}
