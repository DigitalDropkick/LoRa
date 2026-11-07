"use strict";
// Local map presentation and terrain sampling; no radio calls or external requests.
(() => {
  const $ = (id) => document.getElementById(id),
    RAD = Math.PI / 180,
    EARTH = 6371008.8;
  function distance(a, b) {
    const dlat = (b.lat - a.lat) * RAD,
      dlon = (b.lng - a.lng) * RAD;
    return (
      2 *
      EARTH *
      Math.asin(
        Math.min(
          1,
          Math.sqrt(
            Math.sin(dlat / 2) ** 2 +
              Math.cos(a.lat * RAD) *
                Math.cos(b.lat * RAD) *
                Math.sin(dlon / 2) ** 2,
          ),
        ),
      )
    );
  }
  function bearing(a, b) {
    const d = (b.lng - a.lng) * RAD;
    return (
      (Math.atan2(
        Math.sin(d) * Math.cos(b.lat * RAD),
        Math.cos(a.lat * RAD) * Math.sin(b.lat * RAD) -
          Math.sin(a.lat * RAD) * Math.cos(b.lat * RAD) * Math.cos(d),
      ) /
        RAD +
        360) %
      360
    );
  }
  const inside = (p, b) =>
    b && p.lng >= b[0] && p.lng <= b[2] && p.lat >= b[1] && p.lat <= b[3];
  const decode = (r, g, b) => r * 256 + g + b / 256 - 32768;
  // Exposed pure helpers allow deterministic tests without a browser or radio.
  window.meshMapMath = { distance, bearing, inside, decode };
  window.meshBasemap = {
    async attach(map) {
      let catalog = [],
        glLayer = null,
        mode = "dark",
        measuring = false,
        points = [],
        revision = 0,
        styleRevision = 0;
      const ruler = L.layerGroup().addTo(map),
        archives = new Map();
      map.createPane("basemapPane");
      map.getPane("basemapPane").style.zIndex = 210;
      map.getPane("basemapPane").style.pointerEvents = "none";
      L.control
        .scale({ position: "topleft", imperial: true, metric: true })
        .addTo(map);
      map.attributionControl.setPrefix(
        '<a href="/assets/vendor/maps/NOTICE.txt">Map software & data credits</a>',
      );
      const status = (text) => {
        $("map-data-status").textContent =
          (typeof state !== "undefined" && state?.demo
            ? "SIMULATED NODE DATA · "
            : "") + text;
      };
      function overview() {
        const p = map.getCenter(),
          shown = catalog.filter((x) => inside(p, x.bounds));
        status(
          shown.length
            ? `Stored on SER3D · ${shown.map((x) => x.title).join(" · ")}. Zoom ${map.getZoom()}; zooming beyond source detail adds no measurements.`
            : "Outside downloaded map bounds. Radio observations remain visible; no external map fallback.",
        );
      }
      async function style() {
        const response = await fetch(
          `/assets/vendor/maps/streets-${mode === "dark" ? "dark" : "light"}.json`,
        );
        if (!response.ok) throw Error("Map style unavailable");
        const s = await response.json();
        s.glyphs = location.origin + s.glyphs;
        s.sprite = new URL(s.sprite, location.href).href;
        if (!catalog.some((x) => x.id === "kentucky-streets")) {
          s.sources = {};
          s.layers = [s.layers[0]];
        } else
          s.sources.streets.url = `pmtiles://${location.origin}/maps/kentucky-streets.pmtiles`;
        if (mode === "terrain") {
          for (const t of catalog.filter((x) => x.kind === "terrain")) {
            s.sources[t.id] = {
              type: "raster-dem",
              url: `pmtiles://${location.origin}${t.url}`,
              tileSize: 512,
              encoding: "terrarium",
              bounds: t.bounds,
              minzoom: t.minzoom,
              maxzoom: t.maxzoom,
            };
            const layer = {
              id: t.id,
              type: "hillshade",
              source: t.id,
              minzoom: t.minzoom === 0 ? 0 : 13,
              maxzoom: t.minzoom === 0 ? 13 : 24,
              paint: {
                "hillshade-exaggeration": 0.65,
                "hillshade-shadow-color": "#4b5145",
                "hillshade-highlight-color": "#f8f1da",
                "hillshade-accent-color": "#74786c",
              },
            };
            const before = s.layers.findIndex(
              (l) => l.id.includes("roads") || l.id.includes("road"),
            );
            s.layers.splice(before < 0 ? s.layers.length : before, 0, layer);
          }
        }
        if (mode === "aerial") {
          const imagery = [];
          for (const t of catalog.filter((x) => x.kind === "aerial")) {
            s.sources[t.id] = {
              type: "raster",
              url: `pmtiles://${location.origin}${t.url}`,
              tileSize: t.tile_size || 256,
              bounds: t.bounds,
              minzoom: t.minzoom,
              maxzoom: t.maxzoom,
            };
            imagery.push({
              id: t.id,
              type: "raster",
              source: t.id,
              paint: { "raster-fade-duration": 0 },
            });
          }
          const before = s.layers.findIndex((l) => l.type === "symbol");
          s.layers.splice(before < 0 ? s.layers.length : before, 0, ...imagery);
        }
        return s;
      }
      async function change() {
        const turn = ++styleRevision;
        mode = $("map-base").value;
        if (mode === "grid") {
          if (glLayer) {
            map.removeLayer(glLayer);
            glLayer = null;
          }
          status("Coordinate grid · no basemap selected.");
          return;
        }
        status("Loading local map…");
        try {
          const s = await style();
          if (turn !== styleRevision) return;
          if (glLayer) glLayer.getMaplibreMap().setStyle(s, { diff: false });
          else {
            glLayer = L.maplibreGL({
              pane: "basemapPane",
              style: { version: 8, sources: {}, layers: [] },
              attributionControl: false,
              interactive: false,
              renderWorldCopies: false,
              maxTileCacheSize: 80,
              failIfMajorPerformanceCaveat: false,
            }).addTo(map);
            glLayer.getMaplibreMap().on("error", (e) => {
              console.warn("Local map renderer:", e.error?.message);
              status(
                "Some map detail could not load. Try a wider view or the coordinate grid; radio evidence remains available.",
              );
            });
            glLayer.getMaplibreMap().setStyle(s, { diff: false });
          }
          overview();
        } catch (e) {
          if (glLayer) {
            map.removeLayer(glLayer);
            glLayer = null;
          }
          status(
            "Basemap unavailable on this device. Coordinate grid and radio evidence remain available.",
          );
        }
      }
      $("map-base").onchange = change;
      $("map-ky").onclick = () =>
        map.fitBounds([
          [36.48, -89.72],
          [39.16, -81.95],
        ]);
      $("map-bluegrass").onclick = () =>
        map.fitBounds([
          [38.0, -84.65],
          [38.29, -84.42],
        ]);
      const resize = () =>
        setTimeout(() => map.invalidateSize({ pan: false }), 50);
      $("map-maximize").onclick = async () => {
        const card = $("map-workspace");
        if (card.classList.contains("map-maximized")) {
          if (document.fullscreenElement) await document.exitFullscreen();
          card.classList.remove("map-maximized");
        } else {
          card.classList.add("map-maximized");
          try {
            await card.requestFullscreen?.();
          } catch (e) {
            /* Expanded layout is the touch-browser fallback. */
          }
        }
        $("map-maximize").textContent = card.classList.contains("map-maximized")
          ? "Restore map"
          : "Fullscreen map";
        resize();
      };
      document.addEventListener("fullscreenchange", () => {
        if (!document.fullscreenElement) {
          $("map-workspace").classList.remove("map-maximized");
          $("map-maximize").textContent = "Fullscreen map";
        }
        resize();
      });
      document.addEventListener("keydown", (e) => {
        if (
          e.key === "Escape" &&
          $("map-workspace").classList.contains("map-maximized")
        )
          $("map-maximize").click();
      });
      function clear() {
        revision++;
        ruler.clearLayers();
        points = [];
        $("terrain-profile").replaceChildren();
        $("map-measure-note").textContent = measuring
          ? "Tap two points on the map for distance, bearing and sampled ground elevation."
          : "Ruler is off. No points or planning positions are saved.";
      }
      $("map-measure").onclick = () => {
        measuring = !measuring;
        $("map-measure").setAttribute("aria-pressed", String(measuring));
        $("map-measure").textContent = measuring
          ? "Stop ruler"
          : "Distance & terrain";
        clear();
      };
      $("map-clear").onclick = clear;
      async function terrain(p, cache) {
        const options = catalog
          .filter((x) => x.kind === "terrain" && inside(p, x.bounds))
          .sort((a, b) => b.maxzoom - a.maxzoom);
        for (const t of options) {
          const z = Math.min(t.maxzoom, 15),
            n = 2 ** z,
            xf = ((p.lng + 180) / 360) * n,
            yf = ((1 - Math.asinh(Math.tan(p.lat * RAD)) / Math.PI) / 2) * n,
            x = Math.floor(xf),
            y = Math.floor(yf),
            key = `${t.id}/${z}/${x}/${y}`;
          if (!cache.has(key))
            cache.set(
              key,
              (async () => {
                if (!archives.has(t.id))
                  archives.set(
                    t.id,
                    new pmtiles.PMTiles(`${location.origin}${t.url}`),
                  );
                const tile = await archives.get(t.id).getZxy(z, x, y);
                if (!tile) return null;
                const bitmap = await createImageBitmap(
                  new Blob([tile.data], { type: "image/webp" }),
                );
                const canvas = document.createElement("canvas");
                canvas.width = bitmap.width;
                canvas.height = bitmap.height;
                const ctx = canvas.getContext("2d", {
                  willReadFrequently: true,
                });
                ctx.drawImage(bitmap, 0, 0);
                bitmap.close();
                return {
                  pixels: ctx.getImageData(0, 0, canvas.width, canvas.height)
                    .data,
                  size: canvas.width,
                };
              })(),
            );
          const tile = await cache.get(key);
          if (cache.size > 32) cache.delete(cache.keys().next().value);
          if (!tile) continue;
          const ix = Math.min(tile.size - 1, Math.floor((xf - x) * tile.size)),
            iy = Math.min(tile.size - 1, Math.floor((yf - y) * tile.size)),
            offset = (iy * tile.size + ix) * 4;
          if (tile.pixels[offset + 3] === 0) return null;
          const height = decode(...tile.pixels.slice(offset, offset + 3));
          return height === -32768 ? null : height;
        }
        return null;
      }
      function graph(samples, total) {
        const host = $("terrain-profile");
        host.replaceChildren();
        const valid = samples.filter(Number.isFinite);
        if (!valid.length) return;
        const low = Math.min(...valid),
          high = Math.max(...valid),
          pad = Math.max(5, (high - low) * 0.1),
          min = low - pad,
          range = high - low + 2 * pad;
        const svg = document.createElementNS(
          "http://www.w3.org/2000/svg",
          "svg",
        );
        svg.setAttribute("viewBox", "0 0 800 190");
        svg.setAttribute("role", "img");
        svg.setAttribute(
          "aria-label",
          `Sampled ground profile; ${Math.round(low)} to ${Math.round(high)} metres above sea level. Gaps mean missing terrain data.`,
        );
        const add = (tag, attrs, text) => {
          const el = document.createElementNS(svg.namespaceURI, tag);
          for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
          if (text) el.textContent = text;
          svg.append(el);
        };
        let path = "";
        samples.forEach((h, i) => {
          if (!Number.isFinite(h)) {
            path += " ";
            return;
          }
          const x = 50 + (i / (samples.length - 1)) * 730,
            y = 150 - ((h - min) / range) * 125;
          path += `${i === 0 || !Number.isFinite(samples[i - 1]) ? "M" : "L"}${x.toFixed(2)},${y.toFixed(2)} `;
        });
        add("path", {
          d: path,
          fill: "none",
          stroke: "#55ded1",
          "stroke-width": 2,
        });
        add(
          "text",
          { x: 5, y: 25, fill: "#a6b8c9", "font-size": 12 },
          `${Math.round(high)} m`,
        );
        add(
          "text",
          { x: 5, y: 150, fill: "#a6b8c9", "font-size": 12 },
          `${Math.round(low)} m`,
        );
        add(
          "text",
          { x: 50, y: 180, fill: "#a6b8c9", "font-size": 12 },
          "A · 0",
        );
        add(
          "text",
          { x: 680, y: 180, fill: "#a6b8c9", "font-size": 12 },
          `B · ${(total / 1000).toFixed(2)} km`,
        );
        host.append(svg);
      }
      map.on("click", async (e) => {
        if (!measuring) return;
        if (points.length === 2) clear();
        points.push(e.latlng);
        L.circleMarker(e.latlng, { radius: 6, color: "#ffcf69", weight: 3 })
          .bindTooltip(points.length === 1 ? "A" : "B", { permanent: true })
          .addTo(ruler);
        if (points.length < 2) return;
        const [a, b] = points,
          total = distance(a, b),
          azimuth = bearing(a, b),
          mine = ++revision;
        L.polyline(points, {
          color: "#ffcf69",
          dashArray: "5 7",
          weight: 2,
        }).addTo(ruler);
        const summary = `${(total / 1000).toFixed(2)} km / ${(total / 1609.344).toFixed(2)} mi · initial bearing ${azimuth.toFixed(0)}° true. `;
        if (total > 250000) {
          $("map-measure-note").textContent =
            summary + "Ground profiles are limited to 250 km.";
          return;
        }
        $("map-measure-note").textContent = summary + "Sampling local terrain…";
        const count = Math.min(256, Math.max(16, Math.ceil(total / 50))),
          samples = [],
          cache = new Map();
        try {
          for (let i = 0; i <= count; i++) {
            if (mine !== revision) return;
            const t = i / count;
            samples.push(
              await terrain(
                {
                  lat: a.lat + (b.lat - a.lat) * t,
                  lng: a.lng + (b.lng - a.lng) * t,
                },
                cache,
              ),
            );
          }
          if (mine !== revision) return;
          graph(samples, total);
          $("map-measure-note").textContent =
            summary +
            `${samples.filter(Number.isFinite).length}/${samples.length} elevations available; approximately ${Math.round(total / count)} m between samples. Ground only: buildings, foliage, antenna heights, Fresnel clearance and earth curvature are not modeled. This is not a link prediction.`;
        } catch (e) {
          if (mine === revision)
            $("map-measure-note").textContent =
              summary +
              "Terrain unavailable for this profile. No connectivity conclusion is made.";
        }
      });
      map.on("moveend", () => {
        if (mode !== "grid" && catalog.length) overview();
      });
      try {
        const response = await fetch("/api/maps");
        if (!response.ok) throw Error();
        catalog = (await response.json()).layers;
        const list = $("map-catalog");
        list.replaceChildren();
        for (const item of catalog) {
          const row = document.createElement("p");
          row.textContent = `${item.title} · ${(item.bytes / 1e9).toFixed(2)} GB · ${item.resolution} · ${item.data_date}. ${item.description}`;
          list.append(row);
        }
        if (!catalog.length) {
          status(
            "No local map archives installed. Coordinate grid remains available.",
          );
          $("map-base").value = "grid";
          mode = "grid";
          return;
        }
        window.maplibregl = await import("/assets/vendor/maps/maplibre-gl.mjs");
        const probe = document.createElement("canvas").getContext("webgl2");
        if (!probe) {
          mode = "grid";
          $("map-base").value = "grid";
          status(
            "WebGL 2 is unavailable. Coordinate grid, observations and the ruler remain available.",
          );
          return;
        }
        probe.getExtension("WEBGL_lose_context")?.loseContext();
        await import("/assets/vendor/maps/leaflet-maplibre.js");
        maplibregl.setWorkerUrl("/assets/vendor/maps/maplibre-gl-worker.mjs");
        maplibregl.setWorkerCount(2);
        const protocol = new pmtiles.Protocol();
        maplibregl.addProtocol("pmtiles", async (params, controller) => {
          const result = await protocol.tile(params, controller);
          // Sparse terrain archives legitimately omit some fine zoom tiles.
          // MapLibre uses 404 to request an available parent instead of showing a hole.
          if (result.data === null) {
            const missing = new Error("No map tile at this zoom");
            missing.status = 404;
            throw missing;
          }
          return result;
        });
        for (const item of catalog) {
          const credit = document.createElement("span");
          credit.textContent = item.attribution;
          map.attributionControl.addAttribution(credit.innerHTML);
        }
        if (!catalog.some((x) => x.kind === "aerial"))
          $("map-base").querySelector('[value="aerial"]').disabled = true;
        await change();
      } catch (e) {
        status(
          "Local map catalog unavailable. Coordinate grid remains available.",
        );
      }
    },
  };
})();
