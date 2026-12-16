// "Send on WhatsApp" for invoices and payment requests. The button comes from a boot flag,
// so a site without a connected number makes no request when a form opens. On click the
// server picks the template that suits the invoice (paid, past due or neither) and fills
// its values from the template's mapping. The user checks them and sends.
const jarvis_whatsapp = {
	// Exactly {{1}}, {{2}} ...: the same rule as mapping.slot_count on the server.
	VARIABLE: /\{\{([0-9]+)\}\}/g,
	// Errors the server raises before anything reaches WhatsApp. Any other error, one
	// nobody planned for included, may follow a send, so Send is not offered again.
	REFUSED_BEFORE_SEND: ["ValidationError", "PermissionError", "BadNumber"],

	refresh(frm) {
		if (!frappe.boot.jarvis_whatsapp_connected) return;
		// Only a submitted document: a draft can still change after the customer has it.
		if (frm.doc.docstatus !== 1) return;
		// The server refuses credit notes: no template fits them yet.
		if (frm.doc.is_return) return;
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
				// Filled from the template's mapping and this document. The server makes the same
				// values itself and refuses a dialog that no longer matches them.
				{
					fieldname: "values",
					fieldtype: "Small Text",
					label: __("Template values (one per line)"),
					read_only: 1,
				},
				{ fieldname: "preview", fieldtype: "HTML" },
				// The server refuses without this unless the number is the opted-in contact's own
				// mobile. Shown whenever that is not plainly so; the server decides.
				{ fieldname: "opt_in", fieldtype: "Check" },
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
		const check_opt_in = () => jarvis_whatsapp.check_opt_in(dialog, data);
		dialog.fields_dict.to.df.onchange = check_opt_in;
		check_opt_in();
		jarvis_whatsapp.show_history(dialog, data.history || []);
		dialog.show();
		refill();
	},

	check_opt_in(dialog, data) {
		const digits = (v) => String(v || "").replace(/[^0-9]/g, "");
		const own = digits(data.mobile);
		const covered = data.opt_in && own && digits(dialog.get_value("to")) === own;
		let label = __("No contact on this document has opted in to WhatsApp. Send anyway.");
		if (data.opt_in) {
			label = __("This number is not the contact's opted-in mobile. Send anyway.");
		} else if (data.contact) {
			label = __("This contact has not opted in to WhatsApp. Send anyway.");
		}
		dialog.set_df_property("opt_in", "label", label);
		dialog.set_df_property("opt_in", "hidden", covered ? 1 : 0);
		if (covered) dialog.set_value("opt_in", 0);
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
		if (slots && !t.ready) {
			frappe.msgprint(
				__("Map this template's values in Jarvis Settings > WhatsApp before you send it.")
			);
			return;
		}
		const lines = t.prefill || [];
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
				if (r && jarvis_whatsapp.REFUSED_BEFORE_SEND.includes(r.exc_type)) {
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
