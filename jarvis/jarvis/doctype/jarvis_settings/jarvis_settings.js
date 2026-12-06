frappe.ui.form.on("Jarvis Settings", {
	refresh(frm) {
		if (frm.is_new()) return;

		// Diagnostics now return only a redacted connectivity verdict
		// ({ok, kind, connected}) — the admin_url / customer status / agent_url
		// details were removed (PART 4 REVISED TASK 34-R redaction). Show a clean
		// pass/fail verdict with no URL/status detail.
		frm.add_custom_button(
			__("Test Admin Connection"),
			() => {
				frappe
					.call({
						method: "jarvis.diagnostics.ping_admin",
					})
					.then((r) => {
						const m = r.message || {};
						if (m.ok) {
							frappe.show_alert({
								message: __("Admin reachable"),
								indicator: "green",
							});
						} else {
							frappe.msgprint({
								title: __("Admin Connection Failed ({0})", [m.kind || "error"]),
								message: m.error || "unknown",
								indicator: "red",
							});
						}
					});
			},
			__("Diagnostics")
		);

		frm.add_custom_button(
			__("Test Agent Connection"),
			() => {
				frappe
					.call({
						method: "jarvis.diagnostics.ping_agent",
					})
					.then((r) => {
						const m = r.message || {};
						if (m.ok) {
							frappe.show_alert({
								message: __("Agent reachable"),
								indicator: "green",
							});
						} else {
							frappe.msgprint({
								title: __("Agent Connection Failed ({0})", [m.kind || "error"]),
								message: m.error || "unknown",
								indicator: "red",
							});
						}
					});
			},
			__("Diagnostics")
		);

		// Fetch the container address from admin now: after a move to another host the address
		// changes, and this site otherwise picks it up by itself or with the daily sync.
		frm.add_custom_button(
			__("Sync connection"),
			() => {
				frappe
					.call({
						method: "jarvis.diagnostics.sync_connection_now",
						freeze: true,
						freeze_message: __("Fetching the container address from admin…"),
					})
					.then((r) => {
						const m = r.message || {};
						frappe.msgprint({
							title: m.ok ? __("Connection synced") : __("Connection not changed"),
							message: m.message || __("No answer."),
							indicator: m.ok
								? "green"
								: m.kind === "busy" || m.kind === "not_ready"
								? "orange"
								: "red",
						});
						if (m.kind === "changed") frm.reload_doc();
					});
			},
			__("Agent Recovery")
		)?.attr(
			"title",
			__(
				"Use when chat stopped after the container moved to another host. Fetches the current container address from admin; no container downtime."
			)
		);

		frm.add_custom_button(
			__("Reset Agent Pairing"),
			() => {
				frappe.confirm(
					__(
						"Clear the cached agent pairing and re-pair from scratch? Use this if chat fails with a device/token mismatch error."
					),
					() => {
						frappe
							.call({
								method: "jarvis.diagnostics.reset_agent_pairing",
								freeze: true,
								freeze_message: __(
									"Clearing pairing and reconnecting to the agent…"
								),
							})
							.then((r) => {
								const m = r.message || {};
								if (m.ok) {
									frappe.msgprint({
										title: __("Reconnected"),
										message: m.message || __("Re-paired with the agent."),
										indicator: "green",
									});
									frm.reload_doc();
								} else {
									frappe.msgprint({
										title: __("Re-pair Failed ({0})", [m.kind || "error"]),
										message: m.error || "unknown",
										indicator: "red",
									});
								}
							});
					}
				);
			},
			__("Agent Recovery")
		)?.attr(
			"title",
			__(
				"Use when the agent rejects the connection (e.g. a device/token mismatch) and chat will not connect. Re-pairs this device; instant, no container downtime."
			)
		);

		// Rotate Agent Token and Force Resync live in the admin console (Resync agent
		// token, Reapply config). Customers pressing them made faults worse and left no trace.

		// Reset onboarding moved to the `bench reset-onboarding` CLI command
		// (jarvis.commands); a destructive dev reset no longer belongs on the
		// HTTP form.
	},
});
