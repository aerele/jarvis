// "Send on WhatsApp" for the documents in whatsapp/documents.py. The button comes from a boot flag,
// so a site without a connected number makes no request when a form opens. On click the
// server picks the template that suits the invoice (paid, past due or neither) and fills
// its values from the template's mapping. The user checks them and sends.
const jarvis_whatsapp = {
	// Exactly {{1}}, {{2}} ...: the same rule as mapping.slot_count on the server.
	VARIABLE: /\{\{([0-9]+)\}\}/g,
	// Errors that mean nothing was sent: refused before sending, or refused by WhatsApp.
	// Any other error, one nobody planned for included, may follow a send, so Send is not
	// offered again.
	REFUSED_BEFORE_SEND: [
		"ValidationError",
		"PermissionError",
		"BadNumber",
		"WhatsAppRefused",
		"WhatsAppUnavailable",
	],
	// HTTP statuses where Frappe stopped the request before the method ran: sign-in,
	// permission, not found, too big, locked by another transaction.
	STOPPED_BEFORE_SEND: [401, 403, 404, 413, 508],

	refresh(frm) {
		if (!frappe.boot.jarvis_whatsapp_connected) return;
		// Only a submitted document: a draft can still change after the customer has it.
		if (frm.doc.docstatus !== 1) return;
		// The server refuses both: a returned delivery, and a request to pay someone else.
		if (frm.doctype === "Delivery Note" && frm.doc.is_return) return;
		if (frm.doc.payment_request_type === "Outward") return;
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
				__(
					"No approved WhatsApp template for a {0} yet. Add one in Jarvis Settings > WhatsApp. Approval can take a few minutes.",
					[__(data.kind)]
				)
			);
			return;
		}
		const by_key = (t) => `${t.name}:${t.language}`;
		const dialog = new frappe.ui.Dialog({
			title: __("Send on WhatsApp"),
			fields: [
				{ fieldname: "history", fieldtype: "HTML" },
				jarvis_whatsapp.number_field(data),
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
				{ fieldname: "opt_in_note", fieldtype: "HTML" },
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
			// Only a mapped template has values to require: an unmapped one gets send()'s
			// "map this template" message, not Frappe's "mandatory fields" one.
			dialog.set_df_property("values", "reqd", slots && t.ready ? 1 : 0);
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

	// Several Contacts of the customer have a number: offer them, and let the user type another.
	number_field(data) {
		const field = {
			fieldname: "to",
			fieldtype: "Data",
			label: __("WhatsApp number"),
			reqd: 1,
			default: data.number,
			description: __("With country code, for example +91 99999 00000"),
		};
		const choices = data.choices || [];
		if (!choices.length) return field;
		return {
			...field,
			fieldtype: "Autocomplete",
			options: choices.map((c) => ({
				value: c.number,
				label: c.opt_in
					? __("{0} ({1}, opted in)", [c.number, c.contact])
					: __("{0} ({1})", [c.number, c.contact]),
			})),
			description: __("Several contacts have a number. Pick one, or type another."),
		};
	},

	// The numbers whose opt-in the server will accept: the contact's mobile, or an
	// opted-in choice. The server decides; this only hides the box when it plainly applies.
	opted_numbers(data) {
		const numbers = (data.choices || []).filter((c) => c.opt_in).map((c) => c.number);
		if (data.opt_in && data.mobile) numbers.push(data.mobile);
		return numbers.map((n) => jarvis_whatsapp.normalised(n, data.default_country_code));
	},

	// The same rule as numbers.to_whatsapp_number on the server, so "099999 00000" and
	// "+91 99999 00000" are one number on a site whose default code is 91.
	normalised(value, country_code) {
		const text = String(value || "").trim();
		const digits = text.replace(/[^0-9]/g, "");
		if (text.startsWith("+")) return digits;
		if (digits.startsWith("00")) return digits.slice(2);
		if (country_code && digits) return country_code + digits.replace(/^0+/, "");
		return digits;
	},

	check_opt_in(dialog, data) {
		const opted = jarvis_whatsapp.opted_numbers(data);
		const to = jarvis_whatsapp.normalised(dialog.get_value("to"), data.default_country_code);
		const covered = Boolean(to) && opted.includes(to);
		let label = __("No contact on this document has opted in to WhatsApp. Send anyway.");
		if (opted.length) {
			label = __("This number is not an opted-in contact's mobile. Send anyway.");
		} else if (data.contact) {
			label = __("This contact has not opted in to WhatsApp. Send anyway.");
		}
		dialog.set_df_property("opt_in", "label", label);
		// Only a manager may override. Others read why the send would be refused; the server
		// still decides, since a number typed here can belong to an opted-in contact.
		const offered = !covered && data.can_override;
		dialog.set_df_property("opt_in", "hidden", offered ? 0 : 1);
		if (!offered) dialog.set_value("opt_in", 0);
		dialog.fields_dict.opt_in_note.$wrapper.html(
			covered || offered
				? ""
				: `<div class="text-muted small">${__(
						"No opt-in found for this number. Only a manager can send without one."
				  )}</div>`
		);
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
		if (!t) {
			frappe.msgprint(__("Pick an approved template."));
			return;
		}
		const slots = jarvis_whatsapp.slots_of(t);
		if (slots && !t.ready) {
			frappe.msgprint(
				__("Map this template's values in Jarvis Settings > WhatsApp before you send it.")
			);
			return;
		}
		const lines = t.prefill || [];
		dialog.disable_primary_action();
		frappe
			.call({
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
			})
			.fail((xhr) => jarvis_whatsapp.after_failure(frm, dialog, xhr));
	},

	// Frappe calls `error` with nothing for a 403, 404 or 5xx, so the status decides here.
	// A refusal (wrong values, no opt-in, WhatsApp said no) or a request Frappe stopped
	// (sign-in, permission, not found, too big, locked) sent nothing: fix it and send
	// again. Anything else may have gone out, and Send would then message twice.
	after_failure(frm, dialog, xhr) {
		const exc_type = (xhr && xhr.responseJSON && xhr.responseJSON.exc_type) || "";
		const status = (xhr && xhr.status) || 0;
		if (
			jarvis_whatsapp.REFUSED_BEFORE_SEND.includes(exc_type) ||
			jarvis_whatsapp.STOPPED_BEFORE_SEND.includes(status)
		) {
			dialog.enable_primary_action();
			return;
		}
		dialog.hide();
		frm.reload_doc();
		// A known error has already said what happened. No answer, or a server error,
		// says nothing, and the message may have gone out.
		if (!exc_type || status >= 500) {
			frappe.msgprint({
				title: __("WhatsApp send not confirmed"),
				indicator: "orange",
				message: __(
					"Jarvis did not answer, so the message may have been sent. Check its status in Jarvis WhatsApp Message before you send it again."
				),
			});
		}
	},
};

[
	"Sales Invoice",
	"Payment Request",
	"Quotation",
	"Sales Order",
	"Delivery Note",
	"Purchase Order",
].forEach((doctype) => frappe.ui.form.on(doctype, { refresh: jarvis_whatsapp.refresh }));
