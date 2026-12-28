// Desk listener for Approval Board notices (#3226): see shared/desk_notices.mjs.
import { bellViews, onNotice } from "./shared/desk_notices.mjs";

(function () {
	if (window.__jarvisNotices) return;
	window.__jarvisNotices = true;

	let desktop = null;
	$(document).on("desktop_screen", (_event, data) => {
		desktop = data && data.desktop;
	});
	$(document).on("app_ready", () => {
		if (!window.frappe || !frappe.realtime || !frappe.realtime.on) return;
		frappe.realtime.on("jarvis:event", (payload) => {
			if (!payload || !String(payload.kind || "").startsWith("notice:")) return;
			try {
				onNotice(payload, bellViews(frappe, desktop));
			} catch (e) {
				// Frappe changed its bell: a reload still shows the true list.
				console.warn("Jarvis: the desk bell was not updated", e);
			}
		});
	});
})();
