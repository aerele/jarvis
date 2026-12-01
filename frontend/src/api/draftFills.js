// Behavioural Learning draft fills - thin wrappers around `jarvis.chat.draft_fills_api.*`.
import { call } from "frappe-ui";

const DF = "jarvis.chat.draft_fills_api.";

// "Save as default" on a "From pattern" value: the server writes the finding's value
// into its ERP master default (e.g. Customer > Payment Terms) as the caller.
// → { ok, doctype, name, field, value, already? }
export const savePatternDefault = (pattern) => call(DF + "save_pattern_default", { pattern });

// The values Behavioural Learning would fill into a draft's empty fields.
// → { fills: [{ field, label, value, mode: "auto"|"suggest", evidence, pattern,
//              strong, can_save_default, master }] }
// `fields`: the in-chat draft's [{label, value, fieldname?}] list (mapped server-side).
export const getDraftFills = (doctype, values, fields) =>
	call(DF + "get_draft_fills", {
		doctype,
		values: JSON.stringify(values || {}),
		fields: JSON.stringify(fields || []),
	});
