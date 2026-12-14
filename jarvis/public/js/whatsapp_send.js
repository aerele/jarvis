// "Send on WhatsApp" for invoices and payment requests. The button comes from a boot flag,
// so a site without a connected number makes no request when a form opens. On click the
// server picks the template that suits the invoice (paid, past due or neither) and fills
// its values from the template's mapping. The user checks them and sends.
const jarvis_whatsapp = {
	// Exactly {{1}}, {{2}} ...: the same rule as mapping.slot_count on the server.
	VARIABLE: /\{\{([0-9]+)\}\}/g,

	refresh(frm) {
		if (!frappe.boot.jarvis_whatsapp_connected) return;
		// Only a submitted document: a draft can still change after the customer has it.
		if (frm.doc.docstatus !== 1) return;
		frm.add_custom_button(
			__("Send on WhatsApp"),
			() => jarvis_whatsapp.prepare(frm),
			__("Actions")
		);
	},

	prepare(frm) {
		frappe.call({
			method: "jarvis.whatsapp.api.prepare_send",
			args: { doctype: frm.doctype, name: frm.doc.name },
			callback: ({ message }) => message && jarvis_whatsapp.open(frm, message),
		});
	},

	body_of(t) {
		return (t.components.find((c) => c.type === "BODY") || {}).text || "";
	},

	slots_of(t) {
		return new Set(
			[...jarvis_whatsapp.body_of(t).matchAll(jarvis_whatsapp.VARIABLE)].map((m) => m[1])
		).size;
	},

	open(frm, data) {
		// The boot flag can be stale after a disconnect in another tab.
		if (!data.connected) {
			frappe.msgprint(
				__("No WhatsApp number is connected. Connect one in Jarvis Settings > WhatsApp.")
			);
			return;
		}
		if (!data.templates.length) {
			frappe.msgprint(
				__("No approved WhatsApp templates yet. Template approval can take a few minutes.")
			);
			return;
		}
		const by_key = (t) => `${t.name}:${t.language}`;
		const dialog = new frappe.ui.Dialog({
			title: __("Send on WhatsApp"),
			fields: [
				{ fieldname: "history", fieldtype: "HTML" },
				{
					fieldname: "to",
					fieldtype: "Data",
					label: __("WhatsApp number"),
					reqd: 1,
					default: data.number,
					description: __("With country code, for example +91 99999 00000"),
				},
				{
					fieldname: "template",
					fieldtype: "Select",
					label: __("Template"),
					reqd: 1,
					options: data.templates.map(by_key).join("\n"),
					default: data.suggested || by_key(data.templates[0]),
				},
				{
					fieldname: "values",
					fieldtype: "Small Text",
					label: __("Template values (one per line)"),
				},
				{ fieldname: "preview", fieldtype: "HTML" },
				// The server decides who the document is for. It refuses without this when that
				// person has not opted in, or when no contact is known at all.
				{
					fieldname: "opt_in",
					fieldtype: "Check",
					hidden: data.opt_in ? 1 : 0,
					label: data.contact
						? __("This contact has not opted in to WhatsApp. Send anyway.")
						: __("No contact on this document has opted in to WhatsApp. Send anyway."),
				},
			],
			primary_action_label: __("Send"),
			primary_action: (values) => jarvis_whatsapp.send(frm, data, dialog, values),
		});
		const refill = () => {
			const t = data.templates.find((x) => by_key(x) === dialog.get_value("template"));
			if (!t) return;
			// A template without variables has nothing to fill, so the box is hidden.
			const slots = jarvis_whatsapp.slots_of(t);
			dialog.set_df_property("values", "hidden", slots ? 0 : 1);
			dialog.set_df_property("values", "reqd", slots ? 1 : 0);
			dialog.set_value("values", (t.prefill || []).join("\n"));
			dialog.set_df_property(
				"values",
				"description",
				t.ready || !slots
					? ""
					: __(
							"Map this template's values once in Jarvis Settings > WhatsApp, and they fill in by themselves."
					  )
			);
			dialog.fields_dict.preview.$wrapper.html(
				`<div class="text-muted small" style="white-space:pre-wrap">${frappe.utils.escape_html(
					jarvis_whatsapp.body_of(t)
				)}</div>`
			);
		};
		dialog.fields_dict.template.df.onchange = refill;
		jarvis_whatsapp.show_history(dialog, data.history || []);
		dialog.show();
		refill();
	},

	// Earlier attempts for this document, so nobody sends the same invoice twice by mistake.
	show_history(dialog, history) {
		if (!history.length) return;
		const rows = history.slice(0, 3).map((h) => {
			const text = __("{0} to +{1}: {2}", [h.template, h.to_number, __(h.status)]);
			const when = frappe.datetime.comment_when(h.creation);
			return `<div>${frappe.utils.escape_html(
				text
			)} <span class="text-muted">${when}</span></div>`;
		});
		dialog.fields_dict.history.$wrapper.html(
			`<div class="alert alert-warning small">${__(
				"Earlier sends of this document:"
			)}${rows.join("")}</div>`
		);
	},

	send(frm, data, dialog, values) {
		const t = data.templates.find((x) => `${x.name}:${x.language}` === values.template);
		const slots = jarvis_whatsapp.slots_of(t);
		// Keep every line in place: a blank middle line must read as a missing value, not
		// shift the rest up. Only trailing blank lines are dropped.
		const lines = slots ? (values.values || "").split("\n").map((v) => v.trim()) : [];
		while (lines.length > slots && !lines[lines.length - 1]) lines.pop();
		if (lines.length !== slots || lines.some((v) => !v)) {
			frappe.msgprint(__("Write {0} values, one per line, with none left blank.", [slots]));
			return;
		}
		dialog.disable_primary_action();
		frappe.call({
			method: "jarvis.whatsapp.api.send_document",
			args: {
				doctype: frm.doctype,
				name: frm.doc.name,
				template: t.name,
				language: t.language,
				params: JSON.stringify(lines),
				to: values.to,
				opt_in_confirmed: values.opt_in ? 1 : 0,
			},
			callback: () => {
				dialog.hide();
				frappe.show_alert({ message: __("Sent to WhatsApp"), indicator: "green" });
				frm.reload_doc();
			},
			error: (r) => {
				// Only a refusal before sending (wrong values, no opt-in) may be fixed and sent
				// again. Anything else may have gone out, and Send would then message twice.
				if (r && r.exc_type && r.exc_type !== "WhatsAppOutcomeUnknown") {
					dialog.enable_primary_action();
					return;
				}
				dialog.hide();
				frm.reload_doc();
			},
		});
	},
};

frappe.ui.form.on("Sales Invoice", { refresh: jarvis_whatsapp.refresh });
frappe.ui.form.on("Payment Request", { refresh: jarvis_whatsapp.refresh });
