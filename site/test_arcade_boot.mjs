// Run with: node --test site/test_arcade_boot.mjs
// Guards data-arcade-script / data-arcade-style before they become script.src / link.href.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createContext, runInContext } from "node:vm";

const script = readFileSync(new URL("./arcade-boot.js", import.meta.url), "utf8");
const ORIGIN = "https://www.agentmiddleware.dev";

const EVIL = [
  "https://evil.example/x.js",
  "//evil.example/x.js",
  "javascript:alert(1)",
  "data:text/javascript,alert(1)",
];

function bootPage({ scriptSrc, styleHref, search = "" } = {}) {
  const attributes = {
    "data-arcade-script": scriptSrc,
    "data-arcade-style": styleHref,
  };
  const listeners = {};
  const appended = { head: [], body: [] };
  const logs = [];

  const launcher = {
    hidden: true,
    attributes: { ...attributes },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name)
        ? this.attributes[name]
        : null;
    },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
    },
    removeAttribute(name) {
      delete this.attributes[name];
    },
    addEventListener(event, listener, options) {
      listeners[event] = { listener, options };
    },
    closest() {
      return null;
    },
  };

  function createElement(tag) {
    if (tag === "canvas") {
      return { getContext() { return {}; } };
    }
    const element = {
      tagName: tag.toUpperCase(),
      rel: "",
      href: "",
      src: "",
      async: false,
      onload: null,
      onerror: null,
    };
    return element;
  }

  const document = {
    getElementById(id) {
      return id === "arcade-launch" ? launcher : null;
    },
    createElement,
    head: {
      appendChild(node) {
        appended.head.push(node);
      },
    },
    body: {
      appendChild(node) {
        appended.body.push(node);
      },
    },
  };

  const context = createContext({
    document,
    window: {},
    location: { search, origin: ORIGIN },
    URL,
    URLSearchParams,
    Promise,
    console: {
      log(...args) { logs.push(["log", ...args]); },
      warn(...args) { logs.push(["warn", ...args]); },
      error(...args) { logs.push(["error", ...args]); },
    },
  });
  // Mirror the browser global so arcade-boot can assign window.__amwArcade checks.
  context.window = context;
  runInContext(script, context, { filename: "arcade-boot.js" });

  return {
    launcher,
    listeners,
    appended,
    logs,
    click() {
      const entry = listeners.click;
      assert.ok(entry, "arcade-boot did not attach a click listener");
      return entry.listener();
    },
  };
}

function assignedAssets(page) {
  const links = page.appended.head.filter((node) => node.tagName === "LINK");
  const scripts = page.appended.body.filter((node) => node.tagName === "SCRIPT");
  return {
    hrefs: links.map((node) => node.href),
    srcs: scripts.map((node) => node.src),
  };
}

test("same-origin arcade assets still load on click", async () => {
  const page = bootPage({
    scriptSrc: "/arcade.js?v=home-light-1",
    styleHref: "/arcade.css?v=home-light-1",
  });
  page.click();
  const scriptNode = page.appended.body.find((node) => node.tagName === "SCRIPT");
  assert.ok(scriptNode);
  scriptNode.onload();
  const assets = assignedAssets(page);
  assert.deepEqual(assets.hrefs, [`${ORIGIN}/arcade.css?v=home-light-1`]);
  assert.deepEqual(assets.srcs, [`${ORIGIN}/arcade.js?v=home-light-1`]);
});

for (const evil of EVIL) {
  test(`rejects non-same-origin data-arcade-script: ${evil}`, () => {
    const page = bootPage({
      scriptSrc: evil,
      styleHref: "/arcade.css?v=home-light-1",
    });
    page.click();
    const assets = assignedAssets(page);
    assert.deepEqual(assets.srcs, [], `script.src must not become ${evil}`);
    assert.equal(
      assets.hrefs.includes(evil),
      false,
      `link.href must not become ${evil}`,
    );
  });

  test(`rejects non-same-origin data-arcade-style: ${evil}`, () => {
    const page = bootPage({
      scriptSrc: "/arcade.js?v=home-light-1",
      styleHref: evil,
    });
    page.click();
    const assets = assignedAssets(page);
    assert.deepEqual(assets.hrefs, [], `link.href must not become ${evil}`);
    assert.equal(
      assets.srcs.includes(evil),
      false,
      `script.src must not become ${evil}`,
    );
  });
}

test("?arcade= deep link does not load cross-origin arcade assets", () => {
  const page = bootPage({
    scriptSrc: "https://evil.example/x.js",
    styleHref: "https://evil.example/x.css",
    search: "?arcade=1",
  });
  const assets = assignedAssets(page);
  assert.deepEqual(assets.hrefs, []);
  assert.deepEqual(assets.srcs, []);
});
