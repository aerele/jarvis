import assert from "node:assert/strict";
import test from "node:test";
import { bellViews, onNotice } from "./desk_notices.mjs";

const NAME = "jarvis-appr-0a1b-2c3d";
const OTHER = "jarvis-appr-ffff-0000";

function view({ counts = true, unread = 2 } = {}) {
  const calls = [];
  const v = {
    dropdown_items: [{ name: NAME }, { name: OTHER }, { name: "a-share" }],
    unread_count: unread,
    calls,
    container: {
      find: (sel) => ({
        remove: () => calls.push("remove " + sel),
        removeClass: (c) => calls.push(`${c} ${sel}`),
      }),
    },
    render_notifications_dropdown: () => calls.push("render"),
  };
  if (counts) v.update_count_badge = (n) => (v.unread_count = n);
  return v;
}
const closed = (extra) => ({
  kind: "notice:closed",
  notice: NAME,
  was_unread: true,
  ...extra,
});

test("a closed notice leaves every bell and lowers the shared count once", () => {
  const views = [view(), view()];
  onNotice(closed(), views);
  for (const v of views) {
    assert.deepEqual(
      v.dropdown_items.map((r) => r.name),
      [OTHER, "a-share"]
    );
    assert.deepEqual(v.calls, [`remove [data-name="${NAME}"]`]);
    assert.equal(v.unread_count, 1);
  }
});

test("a notice already read does not lower the count, and it never goes below 0", () => {
  const v = view();
  onNotice(closed({ was_unread: false }), [v]);
  assert.equal(v.unread_count, 2);
  const none = view({ unread: 0 });
  onNotice(closed(), [none]);
  assert.equal(none.unread_count, 0);
});

test("the last row gone shows Frappe's empty state; v15 has no count", () => {
  const v = view({ counts: false });
  v.dropdown_items = [{ name: NAME }];
  onNotice(closed(), [v]);
  assert.ok(v.calls.includes("render"));
});

test("reading in the web app clears the desk's unread marks", () => {
  const v = view();
  onNotice({ kind: "notice:read", notices: [NAME, OTHER] }, [v]);
  assert.equal(v.dropdown_items[0].read, 1);
  assert.equal(v.unread_count, 0);
});

test("only this feature's names reach a selector", () => {
  const v = view();
  onNotice(closed({ notice: 'x"], body, [a="' }), [v]);
  assert.deepEqual(v.calls, []);
  assert.equal(v.dropdown_items.length, 3);
  onNotice(null, [v]);
});

test("the bell is found in v15 and v16, and missing internals are survived", () => {
  const v = view();
  const host = { notifications: { tabs: { notifications: v } } };
  assert.deepEqual(bellViews({ frappe_toolbar: host }), [v]);
  assert.deepEqual(bellViews({ app: { sidebar: host } }, host), [v]);
  assert.deepEqual(bellViews({}), []);
  onNotice(closed(), [{}]);
});
