import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const compareCss = readFileSync(
  new URL("./compare/compare.css", import.meta.url),
  "utf8",
);
const stylesCss = readFileSync(new URL("./styles.css", import.meta.url), "utf8");

function rule(css, selector) {
  const start = css.indexOf(`${selector} {`);
  assert.notEqual(start, -1, `Missing ${selector}`);
  // Strip comments so prose like "hex: …" cannot be mistaken for declarations.
  const body = css
    .slice(start + selector.length + 2, css.indexOf("}", start))
    .replace(/\/\*[\s\S]*?\*\//g, "");
  return Object.fromEntries(
    [...body.matchAll(/([\w-]+):\s*([^;]+);/g)].map((match) => [match[1], match[2].trim()]),
  );
}

function rgb(hex) {
  assert.match(hex, /^#[0-9a-f]{6}$/i);
  return [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16));
}

function contrast(foreground, background) {
  const luminance = (color) => {
    const channels = color.map((value) => {
      const channel = value / 255;
      return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
    });
    return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
  };
  const [lighter, darker] = [luminance(foreground), luminance(background)].sort((a, b) => b - a);
  return (lighter + 0.05) / (darker + 0.05);
}

test("compare retry figure background follows a theme token, not a fixed light hex", () => {
  const page = rule(compareCss, ".compare-page");
  const figure = rule(compareCss, ".retry-figure");
  assert.equal(figure.background, "var(--compare-bg)");
  // Reject the pre-fix hardcode and any other bare light hex. The token must
  // resolve through styles.css so high-contrast remapping can reach the figure.
  assert.match(page["--compare-bg"], /^var\(--home-(?:soft|bg)\)$/);
  assert.doesNotMatch(page["--compare-bg"], /#fcfcfa/i);
});

test("high-contrast remapped palette keeps retry-figure text readable on compare-bg", () => {
  const page = rule(compareCss, ".compare-page");
  const token = page["--compare-bg"].match(/^var\((--home-(?:soft|bg))\)$/)[1];
  const root = rule(stylesCss, 'html[data-a11y-contrast="high"]');
  const home = rule(stylesCss, 'html[data-a11y-contrast="high"] body.site-light');
  const color = (name) => rgb(root[home[name].slice(4, -1)]);
  const background = color(token);
  assert.ok(
    contrast(color("--home-text"), background) >= 7,
    `retry-figure text contrast on high-contrast ${token} is too low`,
  );
  assert.ok(
    contrast(color("--home-muted"), background) >= 7,
    `retry-figure muted contrast on high-contrast ${token} is too low`,
  );
});
