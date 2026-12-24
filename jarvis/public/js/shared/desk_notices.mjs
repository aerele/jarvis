// Keep the desk's own bell honest (#3226). Frappe adds a row when a notice is
// written but never takes one away, so an open desk tab would keep offering an
// approval that someone else already answered. Reads Frappe internals, so every
// access is guarded: at worst the row stays until the next page load.

const NOTICE = /^jarvis-appr-[0-9a-f-]+$/;

// v15: the toolbar's bell. v16: the sidebar's, and the desktop page's own.
export function bellViews(frappe, desktop) {
  return [frappe?.frappe_toolbar, frappe?.app?.sidebar, desktop]
    .map((host) => host?.notifications?.tabs?.notifications)
    .filter((view, i, all) => view && all.indexOf(view) === i);
}

// v16 shows a count, shared by every bell; v15 has only a "seen" dot.
function lowerCount(views, by) {
  const counting = views.filter(
    (v) => typeof v.update_count_badge === "function"
  );
  if (!counting.length || !by) return;
  const left = Math.max((counting[0].unread_count || 0) - by, 0);
  counting.forEach((v) => v.update_count_badge(left));
}

function closed(view, name) {
  if (Array.isArray(view.dropdown_items))
    view.dropdown_items = view.dropdown_items.filter(
      (row) => row && row.name !== name
    );
  view.container?.find?.(`[data-name="${name}"]`)?.remove?.();
  if (view.dropdown_items && !view.dropdown_items.length)
    view.render_notifications_dropdown?.();
}

function read(view, name) {
  (view.dropdown_items || []).forEach((row) => {
    if (row && row.name === name) row.read = 1;
  });
  view.container?.find?.(`[data-name="${name}"]`)?.removeClass?.("unread");
}

export function onNotice(payload, views) {
  if (payload?.kind === "notice:closed" && NOTICE.test(payload.notice || "")) {
    views.forEach((view) => closed(view, payload.notice));
    lowerCount(views, payload.was_unread ? 1 : 0);
  } else if (payload?.kind === "notice:read") {
    const names = (payload.notices || []).filter((name) => NOTICE.test(name));
    names.forEach((name) => views.forEach((view) => read(view, name)));
    lowerCount(views, names.length);
  }
}
