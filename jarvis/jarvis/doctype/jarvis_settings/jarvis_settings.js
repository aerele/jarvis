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

		// Rotates the plugin agent_token (X-Jarvis-Token / Boundary 6). Distinct
		// from "Reset Agent Pairing" above, which resets the chat-device pairing
		// (Boundary 5). Use this when tool calls fail plugin-auth with
		// "invalid X-Jarvis-Token" or "agent_token expired".
		// A site holding a per-tenant callback key no longer holds the owner token, and the
		// server refuses the rotation, so the button is hidden there (onload flag, never the key).
		if (!(frm.doc.__onload && frm.doc.__onload.has_callback_key)) {
			frm.add_custom_button(
				__("Rotate Agent Token"),
				() => {
					frappe.confirm(
						__(
							"Rotate the agent token? A fresh token is pushed to the container, which is briefly recreated (~10–30s downtime). Chat history and the device pairing are preserved. Use this if tool calls fail with an 'invalid X-Jarvis-Token' or 'agent_token expired' error."
						),
						() => {
							frappe
								.call({
									method: "jarvis.api.rotate_agent_token",
									freeze: true,
									freeze_message: __(
										"Rotating the agent token and recreating the container…"
									),
								})
								.then((r) => {
									const m = r.message || {};
									if (m.ok) {
										frappe.msgprint({
											title: __("Agent Token Rotated"),
											message: __("Rotated at: {0}", [
												(m.data && m.data.rotated_at) || "(no timestamp)",
											]),
											indicator: "green",
										});
										frm.reload_doc();
									} else {
										const err = m.error || {};
										frappe.msgprint({
											title: __("Rotate Failed ({0})", [
												err.code || "error",
											]),
											message: err.message || "unknown",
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
					"Use when tool calls fail with 'invalid X-Jarvis-Token' or 'agent_token expired', or after a suspected token leak. Issues a NEW token and recreates the container (~10–30s). System Manager only."
				)
			);
		}

		// Reset onboarding moved to the `bench reset-onboarding` CLI command
		// (jarvis.commands); a destructive dev reset no longer belongs on the
		// HTTP form.

		frm.add_custom_button(
			__("Force Resync"),
			() => {
				const d = new frappe.ui.Dialog({
					title: __("Force Resync"),
					fields: [
						{
							fieldname: "action",
							fieldtype: "Select",
							label: "Action",
							options: "reload\nrestart",
							default: "reload",
							reqd: 1,
							description: __(
								"reload = re-push the current config (hot-swap the key where possible). restart = also restore skills and bounce the container when the config drifted or it is unhealthy."
							),
						},
					],
					primary_action_label: __("Resync Now"),
					primary_action(values) {
						frappe
							.call({
								method: "jarvis.diagnostics.force_resync",
								args: { action: values.action },
							})
							.then((r) => {
								const m = r.message || {};
								// state (applied/applying/failed/skipped) is authoritative;
								// fall back to the status string for an older backend. A pool
								// resync converges async, so "applying" is normal, not a failure.
								const state =
									m.state ||
									((m.last_sync_status || "").startsWith("ok")
										? "applied"
										: "failed");
								const meta = {
									applied: { title: __("Resync OK"), indicator: "green" },
									applying: { title: __("Resync Queued"), indicator: "blue" },
									skipped: {
										title: __("Nothing to Resync"),
										indicator: "orange",
									},
									failed: {
										title: __("Resync Reported a Problem"),
										indicator: "red",
									},
								}[state] || {
									title: __("Resync Reported a Problem"),
									indicator: "red",
								};
								frappe.msgprint({
									title: meta.title,
									message: __("Action: {0}<br>At: {1}<br>Status: {2}", [
										m.action || "?",
										m.last_sync_at || "(no timestamp)",
										m.last_sync_status || "(no status)",
									]),
									indicator: meta.indicator,
								});
								frm.reload_doc();
							});
						d.hide();
					},
				});
				d.show();
			},
			__("Agent Recovery")
		)?.attr(
			"title",
			__(
				"Use when a Settings or LLM-key change has not taken effect, or setup is stuck on 'Applying your AI configuration'. Re-pushes the current config to the container; changes no secrets."
			)
		);
	},
});
