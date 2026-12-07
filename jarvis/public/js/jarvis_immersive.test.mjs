import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

// jarvis_immersive.bundle.js is a plain app_include_js script loaded on EVERY Desk
// page: it registers its sync on frappe.router "change", on jQuery's "page-change" and
// on DOM ready. Run it in a sandbox with just those globals stubbed and keep the
// handlers it registers, so a test can fire them against any document state.
const SOURCE = readFileSync(
  new URL("./jarvis_immersive.bundle.js", import.meta.url),
  "utf8"
);

function load({ route = ["List", "Sales Invoice"], head, body } = {}) {
  const handlers = [];
  const added = [];
  const document = {
    head: head === undefined ? { appendChild: (el) => added.push(el) } : head,
    body: body === undefined ? { classList: { toggle: () => {} } } : body,
    getElementById: () => null,
    createElement: () => ({}),
  };
  const $ = (arg) => {
    if (typeof arg === "function") handlers.push(arg);
    return { on: (_event, fn) => handlers.push(fn) };
  };
  const frappe = {
    get_route: () => route,
    router: { on: (_event, fn) => handlers.push(fn) },
  };
  const window = { frappe, location: { replace: () => {} } };
  vm.runInNewContext(SOURCE, { window, document, frappe, $ });
  return { handlers, added };
}

test("a page change while the document has no body or head does not throw", () => {
  // Production Desk reports: "Cannot read properties of null" at document.body.classList
  // and document.head.appendChild, fired from Container.change_to's page-change.
  const { handlers } = load({ head: null, body: null });
  assert.ok(handlers.length >= 1, "the script registers at least one handler");
  for (const fn of handlers) assert.doesNotThrow(() => fn());
});

test("a page change still toggles the immersive class on a Jarvis route", () => {
  const toggled = [];
  const body = {
    classList: { toggle: (name, on) => toggled.push([name, on]) },
  };
  const { handlers, added } = load({ route: ["jarvis-chat"], body });
  handlers[0]();
  assert.deepEqual(toggled.at(-1), ["jarvis-immersive", true]);
  assert.equal(added.length, 1);
});
