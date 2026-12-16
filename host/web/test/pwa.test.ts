// Installable app: manifest, icons (lib/icons, made by tools/brand_assets.py), colours (lib/pwa.ts).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { COLORS, DARK, ICONS, iconFile, webManifest } from "../src/lib/pwa.ts";
import { checkManifest, pixel, readPng } from "./checks.ts";

const css = readFileSync(new URL("../src/app.css", import.meta.url), "utf8");
const token = (block: string, name: string) => block.match(new RegExp(`--${name}:\\s*(#[0-9a-f]{6})`))?.[1];

test("manifest and theme colours are app.css's tokens", () => {
  const light = css.slice(css.indexOf(":root {"), css.indexOf("@media (prefers-color-scheme: dark)"));
  const dark = css.slice(css.indexOf("@media (prefers-color-scheme: dark)"));
  assert.equal(COLORS.bg, token(light, "bg"));
  assert.equal(COLORS.warn, token(light, "warn"));
  assert.equal(COLORS.warnSoft, token(light, "warn-soft"));
  assert.equal(DARK.bg, token(dark, "bg"));
  assert.equal(DARK.warnSoft, token(dark, "warn-soft"));
});

test("the manifest is installable and follows the base path", () => {
  for (const base of ["", "/rotorlink", "/pr-42"]) {
    const url = `https://example.test${base}/manifest.webmanifest`;
    const { start, scope, icons } = checkManifest({ ...webManifest({ preview: false }) }, url);
    assert.equal(start.pathname, `${base}/app/`);
    assert.equal(scope.pathname, `${base}/`);
    for (const i of icons) assert.ok(i.url.pathname.startsWith(`${base}/icons/`), i.url.pathname);
  }
  assert.equal(webManifest({ preview: false }).name, "ROTORLINK");
});

test("a preview's manifest can't be taken for the real app", () => {
  const p = webManifest({ preview: true, pr: "42" });
  checkManifest({ ...p }, "https://pr-42.example.test/manifest.webmanifest");
  assert.match(p.name, /preview #42/);
  assert.match(p.short_name, /#42/);
  assert.notEqual(p.theme_color, webManifest({ preview: false }).theme_color);
});

test("the development manifest is distinct from production and PR previews", () => {
  const dev = webManifest({ preview: true, dev: true });
  checkManifest({ ...dev }, "https://dev.example.test/manifest.webmanifest");
  assert.match(dev.name, /development/);
  assert.notEqual(dev.name, webManifest({ preview: false }).name);
  assert.notEqual(dev.name, webManifest({ preview: true, pr: "42" }).name);
  assert.equal(dev.theme_color, COLORS.warnSoft);
});

test("icons: the goggles as PNGs of the listed sizes, on the logo's navy or a preview's warning colour", () => {
  const hex = (c: string) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16));
  for (const icon of ICONS) for (const preview of [false, true]) {
    const file = iconFile(icon, preview);
    const png = readPng(readFileSync(new URL(`../src/lib/icons/${file}`, import.meta.url)));
    const s = icon.size;
    assert.deepEqual([png.w, png.h], [s, s], file);
    assert.equal(pixel(png, 0, 0)[3], icon.purpose === "maskable" ? 255 : 0, `${file}: corner`);
    const background = (p: number[]) => preview ? p.join() === [...hex(COLORS.warn), 255].join()
      : p[3] === 255 && Math.max(p[0], p[1], p[2]) <= 40 && p[2] >= p[0];
    assert.ok(background(pixel(png, s >> 1, Math.round(s * 0.06))), `${file}: background at the top`);
    let lens = 0;
    for (let x = 0; x < s; x++) {
      const [r, g, b] = pixel(png, x, Math.round(s * 0.57));
      lens += +(b > 200 && g > 120 && r < 120);
    }
    assert.ok(lens > s / 8, `${file}: the lenses glow blue across the middle (${lens} px)`);
    if (icon.purpose === "maskable") {
      // Android may cut a maskable icon to a circle of 40 % of its size: the goggles stay inside
      let outside = 0;
      for (let y = 0; y < s; y++) for (let x = 0; x < s; x++)
        if (Math.hypot(x + 0.5 - s / 2, y + 0.5 - s / 2) > 0.4 * s && !background(pixel(png, x, y))) outside++;
      assert.equal(outside, 0, `${file}: pixels of the goggles outside the safe zone`);
    }
  }
});
