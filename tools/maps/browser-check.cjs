// PLAYWRIGHT_MODULE may point at an existing installation; no browser in production.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || "/usr/bin/google-chrome",
    headless: true,
    args: ["--no-sandbox", "--enable-unsafe-swiftshader"],
  });
  const base = process.env.PREVIEW_URL || "http://127.0.0.1:8876";
  try {
  for (const [name, width, height] of [
    ["desktop", 1440, 1100],
    ["tablet", 820, 1180],
    ["mobile", 390, 844],
  ]) {
    const page = await browser.newPage({
        viewport: { width, height },
        hasTouch: name !== "desktop",
      }),
      external = [],
      errors = [],
      bad = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("console", (m) => {
      if (m.text().startsWith("Local map renderer:")) errors.push(m.text());
    });
    page.on("request", (r) => {
      if (!r.url().startsWith(base) && !r.url().startsWith("data:"))
        external.push(r.url());
    });
    page.on("response", (r) => {
      if (r.status() >= 400) bad.push([r.status(), r.url()]);
    });
    await page.goto(base);
    await page.locator("#geography").scrollIntoViewIfNeeded();
    await page.waitForFunction(() =>
      Object.values(meshCoverage.map._layers).some(
        (l) => l.getMaplibreMap?.().queryRenderedFeatures().length > 0,
      ),
    );
    await page.waitForFunction(() =>
      typeof state !== "undefined" && Array.isArray(state?.nodes)
        && window.meshIntelligence?.report,
    );
    assert.ok(await page.locator("#map-data-status").textContent());
    assert.ok(await page.locator("#map-base").evaluate(
      (e) => e.getBoundingClientRect().width >= 140,
    ));
    await page.selectOption("#map-base", "light");
    await page.waitForTimeout(900);
    await page.selectOption("#map-base", "terrain");
    await page.waitForTimeout(1600);
    await page.click("#map-maximize");
    await page.waitForTimeout(300);
    await page.waitForFunction(() =>
      Object.values(meshCoverage.map._layers).some((l) =>
        l.getMaplibreMap?.().loaded(),
      ),
    );
    assert.equal(
      await page
        .locator("#map-workspace")
        .evaluate((e) => e.classList.contains("map-maximized")),
      true,
    );
    assert.ok(
      (await page
        .locator("#map")
        .evaluate((e) => e.getBoundingClientRect().height)) >= 300,
    );
    await page.screenshot({ path: `/tmp/meshdeck-map-${name}.png` });
    await page.click("#map-maximize");
    await page.waitForTimeout(250);
    if (name === "desktop") {
      await page.click("#map-measure");
      await page.evaluate(() => {
        meshCoverage.map.fire("click", { latlng: L.latLng(38.2, -84.59) });
        meshCoverage.map.fire("click", { latlng: L.latLng(38.23, -84.54) });
      });
      await page.waitForFunction(
        () =>
          document
            .getElementById("map-measure-note")
            .textContent.includes("elevations available"),
        { timeout: 30000 },
      );
      assert.equal(await page.locator("#terrain-profile svg").count(), 1);
      await page.screenshot({ path: "/tmp/meshdeck-map-profile.png" });
      await page.click("#map-clear");
      assert.equal(await page.locator("#terrain-profile svg").count(), 0);
      const catalog = await page.evaluate(async () =>
        (await (await fetch("/api/maps")).json()).layers,
      );
      const imagery = catalog.filter((item) => item.kind === "aerial");
      if (imagery.length === 3) {
        await page.selectOption("#map-base", "aerial");
        await page.click("#map-maximize");
        await page.waitForTimeout(300);
        for (const layer of imagery) {
          await page.evaluate((item) => {
            const [west, south, east, north] = item.bounds;
            meshCoverage.map.setView(
              [(south + north) / 2, (west + east) / 2],
              item.maxzoom + 1,
              { animate: false },
            );
          }, layer);
          await page.waitForFunction((id) => {
            const gl = Object.values(meshCoverage.map._layers)
              .find((l) => l.getMaplibreMap)?.getMaplibreMap();
            const target = meshCoverage.map.getCenter();
            return gl?.getSource(id) && gl.loaded()
              && Math.abs(gl.getCenter().lat - target.lat) < 0.0001
              && Math.abs(gl.getCenter().lng - target.lng) < 0.0001;
          }, layer.id);
          await page.screenshot({ path: `/tmp/meshdeck-${layer.id}.png` });
        }
        await page.click("#map-maximize");
        console.log("All three regional aerial layers loaded at maximum stored zoom");
      }
    }
    await page.selectOption("#map-base", "grid");
    await page.waitForTimeout(200);
    assert.equal(
      await page.evaluate(
        () =>
          Object.values(meshCoverage.map._layers).filter(
            (l) => l.getMaplibreMap,
          ).length,
      ),
      0,
    );
    assert.equal(
      await page.evaluate(
        () => document.documentElement.scrollWidth > innerWidth + 1,
      ),
      false,
    );
    assert.deepEqual(external, []);
    assert.deepEqual(errors, []);
    assert.deepEqual(bad, []);
    console.log(
      name,
      "passed: local rendering, layers, fullscreen, layout, no external requests",
    );
    await page.close();
  }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
