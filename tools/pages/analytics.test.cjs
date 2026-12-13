// Run with node --test tools/pages/analytics.test.cjs. No requests leave this test.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "analytics.js"), "utf8");
const endpoint = "https://lucabugeag.goatcounter.com/count?p=";
const view = endpoint + "%2FPaperArena%2F";
const event = name => endpoint + name + "&e=1";

function load({origin, pathname, search, privacy, dnt, frame, replay} = {}) {
  const calls = [];
  const listeners = new Map();
  const window = {
    fetch(url, options) {
      calls.push({url, options});
      return Promise.reject(new Error("analytics blocked"));
    }
  };
  window.top = frame ? {} : window;
  const document = {
    body: {classList: {contains: name => name === "replay-view" && replay}},
    querySelector: selector => ({
      selector,
      addEventListener(type, fn) { listeners.set(selector + " " + type, fn); }
    })
  };
  class MutationObserver {
    constructor(callback) { this.callback = callback; }
    observe(target) { listeners.set(target.selector + " step", this.callback); }
    disconnect() { listeners.delete("#replayStatus step"); }
  }
  vm.runInNewContext(script, {
    window, document, navigator: {globalPrivacyControl: privacy, doNotTrack: dnt},
    location: {origin: origin ?? "https://lucabugeag.github.io", pathname: pathname ?? "/PaperArena/", search},
    MutationObserver, URLSearchParams
  });
  return {calls, listeners, urls: () => calls.map(call => call.url)};
}

test("only the official hosted demo can count, and privacy signals prevent all calls", () => {
  for (const options of [
    {origin: "null"}, {origin: "http://localhost"}, {origin: "https://fork.github.io"},
    {pathname: "/AnotherProject/"}, {privacy: true}, {dnt: "1"}, {frame: true}
  ]) {
    const result = load(options);
    assert.deepEqual(result.urls(), []);
    assert.equal(result.listeners.size, 0);
  }
});

test("send only fixed labels once with no credentials or referring URL", () => {
  const result = load({search: "?from=github&date=private&strategy=private"});
  for (const key of ["#strategy change", "#calendarHolding click", '.top a[href="#standings"] click', "#repoLink click"]) {
    result.listeners.get(key)();
    result.listeners.get(key)();
  }
  assert.deepEqual(result.urls(), [
    view, ...["from-github", "change-strategy", "compare-holding", "open-standings", "open-github"].map(event)
  ]);
  for (const {options} of result.calls) {
    assert.equal(options.credentials, "omit");
    assert.equal(options.referrerPolicy, "no-referrer");
    assert.equal(options.mode, "no-cors");
    // Browsers reject no-cors requests unless redirect mode is the default "follow".
    assert.equal(options.redirect ?? "follow", "follow");
    assert.equal(options.cache, "no-store");
    assert.equal(options.body, undefined);
  }
});

test("ignore arbitrary campaign input and distinguish replay opens from actual steps", () => {
  const result = load({search: "?from=github%26x%3Dprivate&view=replay", replay: true});
  assert.deepEqual(result.urls(), [view, event("open-replay")]);
  result.listeners.get("#replayStatus step")();
  assert.deepEqual(result.urls(), [view, event("open-replay"), event("step-replay")]);
  assert.ok(!result.listeners.has("#replayStatus step"));
});
