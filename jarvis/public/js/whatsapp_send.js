// "Send on WhatsApp" for invoices and payment requests. The button comes from a boot flag,
// so a site without a connected number makes no request when a form opens. On click the
// server picks the template that suits the invoice (paid, past due or neither) and fills
// its values from the template's mapping. The user checks them and sends.
const jarvis_whatsapp = {
	refresh(frm) {
		if (!frappe.boot.jarvis_whatsapp_connected) return;
		if (frm.is_new() || frm.doc.docstatus === 2) return;
		frm.add_custom_button(__("Send on WhatsApp"), () => jarvis_whatsapp.prepare(frm), __("Actions"));
	},

	prepare(frm) {
		frappe.call({
			method: "jarvis.whatsapp.api.prepare_send",
			args: { doctype: frm.doctype, name: frm.doc.name },
			callback: ({ message }) => message && jarvis_whatsapp.open(frm, message),
		});
	},

	open(frm, data) {
		if (!data.templates.length) {
			frappe.msgprint(__("No approved WhatsApp templates yet. Template approval can take a few minutes."));
			return;
		}
		const by_key = (t) => `${t.name}:${t.language}`;
		const dialog = new frappe.ui.Dialog({
			title: __("Send on WhatsApp"),
			fields: [
				{ fieldname: "to", fieldtype: "Data", label: __("WhatsApp number"), reqd: 1, default: data.number,
					description: __("With country code, for example +91 99999 00000") },
				{ fieldname: "template", fieldtype: "Select", label: __("Template"), reqd: 1,
					options: data.templates.map(by_key).join("\n"), default: data.suggested || by_key(data.templates[0]) },
				{ fieldname: "values", fieldtype: "Small Text", label: __("Template values (one per line)"), reqd: 1 },
				{ fieldname: "preview", fieldtype: "HTML" },
				{ fieldname: "opt_in", fieldtype: "Check", hidden: data.opt_in !== false,
					label: __("This contact has not opted in. Send anyway.") },
			],
			primary_action_label: __("Send"),
			primary_action: (values) => jarvis_whatsapp.send(frm, data, dialog, values),
		});
		const refill = () => {
			const t = data.templates.find((x) => by_key(x) === dialog.get_value("template"));
			dialog.set_value("values", (t.prefill || []).join("\n"));
			dialog.set_df_property("values", "description", t.ready ? "" :
				__("Map this template's values once in Jarvis Settings > WhatsApp, and they fill in by themselves."));
			const body = (t.components.find((c) => c.type === "BODY") || {}).text || "";
			dialog.fields_dict.preview.$wrapper.html(`<pre style="white-space:pre-wrap">${frappe.utils.escape_html(body)}</pre>`);
		};
		dialog.fields_dict.template.df.onchange = refill;
		dialog.show();
		refill();
	},

	send(frm, data, dialog, values) {
		const t = data.templates.find((x) => `${x.name}:${x.language}` === values.template);
		dialog.disable_primary_action();
		frappe.call({
			method: "jarvis.whatsapp.api.send_document",
			args: {
				doctype: frm.doctype, name: frm.doc.name, template: t.name, language: t.language,
				params: JSON.stringify(values.values.split("\n").map((v) => v.trim()).filter(Boolean)),
				to: values.to, contact: data.contact || "", opt_in_confirmed: values.opt_in ? 1 : 0,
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
