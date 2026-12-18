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
  // Canvas street rendering for devices without WebGL2. Overscale the parent
  // vector tile so paths and labels stay sharp beyond the source zoom.
  async function drawStreets(ctx, data, coords, scale, mode) {
    const { VectorTile, Pbf } = await import("/assets/vendor/maps/mvt.mjs");
    const { layers } = new VectorTile(new Pbf(new Uint8Array(data)));
    const light = mode === "light", overlay = ["terrain", "aerial"].includes(mode);
    if (!overlay) {
      ctx.fillStyle = light ? "#f5f2ea" : "#142330";
      ctx.fillRect(0, 0, 256, 256);
    }
    const labels = [], roads = [];
    for (const key of ["landuse", "water", "buildings", "roads", "places", "pois"]) {
      const layer = layers[key];
      if (!layer || (overlay && !["roads", "places"].includes(key))) continue;
      if (key === "pois" && coords.z < 16) continue;
      for (let i = 0; i < layer.length; i++) {
        const feature = layer.feature(i), { kind, name } = feature.properties;
        const path = new Path2D();
        let anchor, longest = 0;
        for (const line of feature.loadGeometry()) {
          let prev;
          for (const pt of line) {
            const x = (pt.x * scale / layer.extent - coords.x % scale) * 256;
            const y = (pt.y * scale / layer.extent - coords.y % scale) * 256;
            if (prev) {
              path.lineTo(x, y);
              const dx = x - prev.x, dy = y - prev.y, len = Math.hypot(dx, dy);
              const mx = x - dx / 2, my = y - dy / 2;
              if (len > longest && mx > 8 && mx < 248 && my > 8 && my < 248) {
                longest = len;
                anchor = { x: mx, y: my, angle: Math.atan(dy / (dx || 0.001)) };
              }
            } else {
              path.moveTo(x, y);
              if (feature.type === 1) anchor = { x, y, angle: 0 };
            }
            prev = { x, y };
          }
        }
        if (key === "roads") {
          const major = ["highway", "major_road"].includes(kind);
          roads.push({ path, major });
          if (!major && coords.z < 14) continue;
        } else if (feature.type === 3) {
          if (key === "water") ctx.fillStyle = light ? "#aed7ea" : "#11466a";
          else if (key === "buildings") ctx.fillStyle = light ? "#d8cbbd" : "#374b5d";
          else if (["park", "forest", "grass", "wood", "cemetery"].includes(kind))
            ctx.fillStyle = light ? "#d1e7c7" : "#17483f";
          else continue;
          ctx.fill(path, "evenodd");
        }
        if (name && anchor && ["roads", "places", "pois"].includes(key))
          labels.push({ ...anchor, name, key });
      }
    }
    ctx.lineJoin = ctx.lineCap = "round";
    for (const edge of [true, false]) {
      for (const { path, major } of roads) {
        ctx.lineWidth = (major ? 3 : 1.2) * (coords.z >= 15 ? 2 : 1) + (edge ? 1.6 : 0);
        ctx.strokeStyle = edge ? (light ? "#bbb8ae" : "#0a1825") :
          light ? (major ? "#efb965" : "#fff") : (major ? "#8297a9" : "#526d81");
        if (mode !== "aerial") ctx.stroke(path);
      }
    }
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.lineWidth = 3;
    ctx.strokeStyle = light ? "#fff" : "#0b1926";
    ctx.fillStyle = light ? "#223243" : "#f7fafc";
    const used = [];
    for (const { x, y, angle, name, key } of labels) {
      ctx.font = key === "places" ? "bold 14px sans-serif" : "11px sans-serif";
      const half = ctx.measureText(name).width / 2;
      const w = Math.abs(Math.cos(angle)) * half + 7, h = Math.abs(Math.sin(angle)) * half + 7;
      if (x < w || x > 256-w || y < h || y > 256-h ||
          used.some(p => p.name === name || (Math.abs(p.x-x) < p.w+w && Math.abs(p.y-y) < p.h+h))) continue;
      used.push({ x, y, w, h, name });
      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(angle);
      ctx.strokeText(name, 0, 0);
      ctx.fillText(name, 0, 0);
      ctx.restore();
    }
  }
  const inside = (p, b) =>
    b && p.lng >= b[0] && p.lng <= b[2] && p.lat >= b[1] && p.lat <= b[3];
  const decode = (r, g, b) => r * 256 + g + b / 256 - 32768;
  const onNAS = item => item.url.startsWith("/maps/nas/");
  // Paint in ascending detail order, regardless of publication or storage order.
  const aerialLayers = items => items.filter(x => x.kind === "aerial")
    .sort((a, b) => a.maxzoom - b.maxzoom || Number(onNAS(b)) - Number(onNAS(a)));
  function regionalLayers(items, region) {
    const localDetail = items.some(x => x.id === "georgetown-aerial" && !onNAS(x));
    if (region === "fallback" || (region === "georgetown" && localDetail))
      return items.filter(x => !onNAS(x));
    return items;
  }
  // Exposed pure helpers allow deterministic tests without a browser or radio.
  window.meshMapMath = { distance, bearing, inside, decode, aerialLayers, regionalLayers };
  window.meshBasemap = {
    async attach(map) {
      let local = [], selection = 0, source = "705 SSD", catalog = [],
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
            ? `${source} · ${shown.map((x) => x.title).join(" · ")}. Zoom ${map.getZoom()}; zooming beyond source detail adds no measurements.`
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
          s.sources.streets.url = `pmtiles://${location.origin}${catalog.find(x => x.id === "kentucky-streets").url}`;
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
        if (mode === "aerial" || mode === "photo") {
          const imagery = [];
          for (const t of aerialLayers(catalog)) {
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
          // Only draw labels above the imagery when the operator requests them.
          const labels = mode === "aerial" ? s.layers.filter(l => l.type === "symbol") : [];
          s.layers = [...s.layers.filter(l => l.type !== "symbol"), ...imagery, ...labels];
        }
        return s;
      }
      async function change() {
        const turn = ++styleRevision;
        mode = $("map-base").value;
        // Release 4: automatic aerial fallback when fitted view has no aerial imagery
        if ((mode === "aerial" || mode === "photo") && catalog.length) {
          const p = map.getCenter(), z = map.getZoom();
          const hasAerial = catalog.some(x => x.kind === "aerial" && inside(p, x.bounds) && z >= (x.minzoom || 0));
          if (!hasAerial) {
            mode = "dark";
            $("map-base").value = "dark";
          }
        }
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
      // Only the explicit online choices start a Google session. Leave Leaflet's
      // private evidence layers in place while switching the basemap beneath them.
      function enableOnline(renderLocal) {
        const picker = $("map-base"), card = $("map").parentElement;
        const credits = $("google-credit"), message = $("google-message");
        let active = null, previous = picker.value, epoch = 0, timer;
        const options = {roadmap:"Streets", satellite:"Satellite", hybrid:"Hybrid"};
        fetch("/api/google/available").then(r => r.ok && r.json()).then(config => {
          if (!config?.enabled) return;
          const group = document.createElement("optgroup");
          group.label = "Google Maps · internet required";
          for (const [key, label] of Object.entries(options))
            group.append(new Option("Google " + label, "google-" + key));
          picker.append(group);
          $("google-info").hidden = false;
        }).catch(() => {});
        function stop() {
          ++epoch;
          clearTimeout(timer);
          if (active) {
            active.abort.abort();
            if (active.layer) map.removeLayer(active.layer);
            active = null;
          }
          credits.hidden = true;
          card.classList.remove("online-map");
        }
        function restore(reason) {
          if (!active) return;
          stop();
          picker.value = previous;
          renderLocal();
          message.textContent = reason + " · Returned to " + picker.selectedOptions[0].text;
          message.hidden = false;
          clearTimeout(message.timeout);
          message.timeout = setTimeout(() => message.hidden = true, 8000);
        }
        async function request(path, state) {
          const controller = new AbortController();
          const cancel = () => controller.abort();
          state.abort.signal.addEventListener("abort", cancel, {once:true});
          const timeout = setTimeout(cancel, 9000);
          try {
            const response = await fetch("/google/" + state.kind + "/" + path, {
              signal:controller.signal, cache:"no-store", redirect:"error",
              headers:{"X-MeshDeck-Map":"1"}
            });
            if (!response.ok) throw Error(response.status === 429 ? "limit" : "offline");
            return await (path.startsWith("viewport") ? response.json() : response.blob());
          } finally {
            clearTimeout(timeout);
            state.abort.signal.removeEventListener("abort", cancel);
          }
        }
        function fail(state, error) {
          if (active === state)
            restore(error.message === "limit" ? "Google request limit reached" : "Google Maps unavailable");
        }
        function layer(state) {
          const grid = L.gridLayer({pane:"basemapPane", maxZoom:22, keepBuffer:0,
            updateWhenIdle:true, updateWhenZooming:false, noWrap:true});
          grid.createTile = function(coords, done) {
            const tile = document.createElement("canvas");
            tile.width = tile.height = 256;
            request([coords.z,coords.x,coords.y].join("/"), state)
              .then(blob => createImageBitmap(blob)).then(bitmap => {
                if (active === state) tile.getContext("2d").drawImage(bitmap,0,0,256,256);
                bitmap.close();
                if (active === state) done(null,tile);
              }).catch(error => fail(state,error));
            return tile;
          };
          return grid;
        }
        async function viewport(state) {
          const turn = ++epoch;
          const b = map.getBounds();
          const query = new URLSearchParams({zoom:Math.round(map.getZoom()),
            north:b.getNorth().toFixed(6),south:b.getSouth().toFixed(6),
            east:b.getEast().toFixed(6),west:b.getWest().toFixed(6)});
          try {
            const data = await request("viewport?" + query, state);
            if (active !== state || turn !== epoch) return;
            $("google-provider").textContent = data.credit;
            card.classList.add("online-map");
            credits.hidden = false;
            if (!state.layer) state.layer = layer(state).addTo(map);
            status("Google " + options[state.kind] + " · Online · Imagery dates vary");
          } catch (error) {
            if (turn === epoch) fail(state,error);
          }
        }
        map.on("moveend", () => {
          if (!active) return;
          ++epoch;
          clearTimeout(timer);
          timer = setTimeout(() => { if (active) viewport(active); }, 250);
        });
        window.addEventListener("offline", () => restore("Internet connection unavailable"));
        picker.onchange = () => {
          const choice = picker.value;
          stop();
          message.hidden = true;
          if (!choice.startsWith("google-")) {
            previous = choice;
            return renderLocal();
          }
          $("map-layers-panel").classList.add("hidden");
          $("map-layers-btn").setAttribute("aria-expanded","false");
          picker.value = "grid";
          renderLocal();
          picker.value = choice;
          active = {kind:choice.slice(7), abort:new AbortController()};
          status("Connecting to Google Maps…");
          viewport(active);
        };
      }

      async function selectRegion(region) {
        const turn = ++selection;
        let next = regionalLayers(local, region), label = next.some(onNAS) ? "705 SSD + NAS" : "705 SSD";
        if (region === "fallback") label = "NAS unavailable · 705 SSD";
        if (region === "ky") {
          status("Checking Kentucky archives…");
          try {
            const response = await fetch("/api/maps/kentucky");
            if (!response.ok) throw Error();
            const remote = (await response.json()).layers;
            if (!remote.some(x => x.kind === "streets")) throw Error();
            next = [...remote, ...local.filter(x => !remote.some(y => y.id === x.id))];
            label = "Kentucky · NAS + local";
          } catch {
            label = "NAS unavailable · 705 SSD";
            next = regionalLayers(local, "fallback");
          }
        }
        if (turn !== selection) return;
        source = label;
        catalog = next;
        archives.clear();
        showCatalog();
        $("map-base").value = "dark";
        if (region === "ky") map.fitBounds([[36.48, -89.72], [39.16, -81.95]]);
        else if (region === "bluegrass") map.fitBounds([[38.0, -84.65], [38.29, -84.42]]);
        else if (region !== "fallback") map.setView(region === "georgetown" ?
          [38.2098, -84.5588] : [38.047, -84.497], 16);
        $("map-base").onchange();
      }
      for (const region of ["ky", "bluegrass", "georgetown", "lexington"])
        $("map-" + region).onclick = () => selectRegion(region);
      function showCatalog() {
        const list = $("map-catalog");
        list.replaceChildren();
        for (const item of catalog) {
          const row = document.createElement("p");
          row.textContent = `${item.title} · ${item.url.startsWith("/maps/nas/") ? "NAS" : "705"} · ${(item.bytes / 1e9).toFixed(2)} GB · ${item.resolution} · ${item.data_date}. ${item.description || ""}`;
          list.append(row);
        }
      }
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
                if (!archives.has(t.url))
                  archives.set(
                    t.url,
                    new pmtiles.PMTiles(`${location.origin}${t.url}`),
                  );
                const tile = await archives.get(t.url).getZxy(z, x, y);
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
      window.stationElevation = terrain;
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
        local = catalog;
        if (catalog.some(onNAS)) source = "705 SSD + NAS";
        showCatalog();
        if (!catalog.length) {
          status(
            "No local map archives installed. Coordinate grid remains available.",
          );
          $("map-base").value = "grid";
          mode = "grid";
          return;
        }
        for (const item of catalog) {
          const credit = document.createElement("span");
          credit.textContent = item.attribution;
          map.attributionControl.addAttribution(credit.innerHTML);
        }
        if (!catalog.some((x) => x.kind === "aerial"))
          for (const key of ["photo", "aerial"])
            $("map-base").querySelector('[value="' + key + '"]').disabled = true;

        const probe = document.createElement("canvas").getContext("webgl2");
        if (!probe) {
          // 2D PMTiles fallback for iOS Lockdown Mode / WebViews without WebGL2:
          // Render Aerial (Georgetown/Lexington/Bluegrass) and Terrain Hillshade directly via 2D Canvas/Image tiles!
          let fallbackGroup = L.layerGroup().addTo(map);
          const FallbackTileLayer = L.GridLayer.extend({
            initialize(items, kind) {
              this.items = items;
              this.kind = kind;
              L.GridLayer.prototype.initialize.call(this, { tileSize: 256, pane: "basemapPane", maxZoom: 22 });
            },
            createTile(coords, done) {
              const tile = document.createElement("canvas");
              tile.width = tile.height = 256;
              const ctx = tile.getContext("2d");
              ctx.fillStyle = "#121d28";
              if (this.kind !== "streets") ctx.fillRect(0, 0, 256, 256);
              (async () => {
                for (const item of this.items) {
                  if (coords.z < item.minzoom) continue;
                  if (item.bounds && !this._tileCoordsToBounds(coords).intersects([
                    [item.bounds[1], item.bounds[0]], [item.bounds[3], item.bounds[2]]
                  ])) continue;
                  const z = Math.min(coords.z, item.maxzoom);
                  const scale = 2 ** (coords.z - z);
                  const tx = Math.floor(coords.x / scale), ty = Math.floor(coords.y / scale);
                  if (!archives.has(item.url)) {
                    archives.set(item.url, new pmtiles.PMTiles(`${location.origin}${item.url}`));
                  }
                  const res = await archives.get(item.url).getZxy(z, tx, ty);
                  if (!res || !res.data) continue;
                  if (this.kind === "streets")
                    return drawStreets(ctx, res.data, coords, scale, mode);
                  const blob = new Blob([res.data]);
                  const bmp = await createImageBitmap(blob);
                  const sx = ((coords.x % scale) / scale) * bmp.width;
                  const sy = ((coords.y % scale) / scale) * bmp.height;
                  const sw = bmp.width / scale, sh = bmp.height / scale;
                  if (this.kind === "terrain") {
                    const tmp = document.createElement("canvas");
                    tmp.width = tmp.height = 64;
                    const tctx = tmp.getContext("2d");
                    tctx.drawImage(bmp, sx, sy, sw, sh, 0, 0, 64, 64);
                    const px = tctx.getImageData(0, 0, 64, 64).data;
                    const out = ctx.createImageData(64, 64);
                    for (let y = 0; y < 64; y++) {
                      for (let x = 0; x < 64; x++) {
                        const idx = (y * 64 + x) * 4;
                        const idxR = (y * 64 + Math.min(63, x + 1)) * 4;
                        const idxD = (Math.min(63, y + 1) * 64 + x) * 4;
                        const h = decode(px[idx], px[idx + 1], px[idx + 2]);
                        const hR = decode(px[idxR], px[idxR + 1], px[idxR + 2]);
                        const hD = decode(px[idxD], px[idxD + 1], px[idxD + 2]);
                        const slope = (h - hR) * 2.5 + (h - hD) * 2.5;
                        const shade = Math.max(20, Math.min(235, 95 + slope + (h - 200) * 0.18));
                        out.data[idx] = shade * 0.72;
                        out.data[idx + 1] = shade * 0.86;
                        out.data[idx + 2] = shade * 0.78;
                        out.data[idx + 3] = 255;
                      }
                    }
                    tctx.putImageData(out, 0, 0);
                    ctx.imageSmoothingEnabled = true;
                    ctx.drawImage(tmp, 0, 0, 64, 64, 0, 0, 256, 256);
                  } else {
                    ctx.drawImage(bmp, sx, sy, sw, sh, 0, 0, 256, 256);
                  }
                  bmp.close();
                }
              })().catch(() => {
                if (catalog.some(onNAS) && this.items.some(onNAS))
                  selectRegion("fallback");
                else status("Map tile unavailable. Select a region to retry.");
              }).finally(() => done(null, tile));
              return tile;
            }
          });
          const render2D = () => {
            fallbackGroup.clearLayers();
            mode = $("map-base").value;
            if (mode === "grid") {
              status("Coordinate grid · 2D mode (WebGL disabled on this browser).");
              return;
            }
            const aerials = aerialLayers(catalog);
            const terrains = catalog.filter(x => x.kind === "terrain").sort((a, b) => a.maxzoom - b.maxzoom);
            if (["photo", "aerial"].includes(mode) && !aerials.some(item =>
              inside(map.getCenter(), item.bounds) && map.getZoom() >= item.minzoom)) {
              mode = $("map-base").value = "dark";
            }
            if ((mode === "aerial" || mode === "photo") && aerials.length)
              new FallbackTileLayer(aerials, "aerial").addTo(fallbackGroup);
            else if (mode === "terrain" && terrains.length)
              new FallbackTileLayer(terrains, "terrain").addTo(fallbackGroup);
            const streets = catalog.filter(x => x.kind === "streets");
            if (mode !== "photo" && streets.length) new FallbackTileLayer(streets, "streets").addTo(fallbackGroup);
            overview();
          };
          if (!catalog.some(x => x.kind === "streets")) $("map-base").value = "terrain";
          enableOnline(render2D);
          render2D();
          return;
        }
        window.maplibregl = await import("/assets/vendor/maps/maplibre-gl.mjs");
        probe.getExtension("WEBGL_lose_context")?.loseContext();
        await import("/assets/vendor/maps/leaflet-maplibre.js");
        maplibregl.setWorkerUrl("/assets/vendor/maps/maplibre-gl-worker.mjs");
        maplibregl.setWorkerCount(2);
        const protocol = new pmtiles.Protocol();
        maplibregl.addProtocol("pmtiles", async (params, controller) => {
          let result;
          try {
            result = await protocol.tile(params, controller);
          } catch (err) {
            if (!controller.signal.aborted && params.url.includes("/maps/nas/") &&
                catalog.some(onNAS) && err.status !== 404) selectRegion("fallback");
            throw err;
          }
          // Sparse terrain archives legitimately omit some fine zoom tiles.
          // MapLibre uses 404 to request an available parent instead of showing a hole.
          if (result.data === null) {
            const missing = new Error("No map tile at this zoom");
            missing.status = 404;
            throw missing;
          }
          return result;
        });
        enableOnline(change);
        await change();
      } catch (e) {
        status(
          "Local map catalog unavailable. Coordinate grid remains available.",
        );
      }
    },
  };
})();
