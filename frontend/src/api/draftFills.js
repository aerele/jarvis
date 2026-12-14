// Behavioural Learning draft fills - thin wrappers around `jarvis.chat.draft_fills_api.*`.
import { call } from "frappe-ui";

const DF = "jarvis.chat.draft_fills_api.";

// "Save as default" on a pattern-filled value: the server writes the finding's value
// into its ERP master default (e.g. Customer > Payment Terms) as the caller.
// → { ok, doctype, name, field, value, already? }
export const savePatternDefault = (pattern) => call(DF + "save_pattern_default", { pattern });

// The values Behavioural Learning fills into a draft, header fields and item rows.
// → { fills: [{ field, label, value, mode: "auto"|"suggest"|"matched", evidence,
//              pattern, strong, can_save_default, master, replaces? }] }
// `field` is a fieldname or "<table>.<row index>.<field>" ("items.0.warehouse").
// `fields`: the in-chat draft's [{label, value, fieldname?}] list (mapped server-side);
// `tables`: its [{fieldname, rows}] list; `conversation`: the chat it is in (a value
// the user named there is kept, never replaced).
export const getDraftFills = (doctype, values, fields, tables, conversation) =>
	call(DF + "get_draft_fills", {
		doctype,
		values: JSON.stringify(values || {}),
		fields: JSON.stringify(fields || []),
		tables: JSON.stringify(tables || []),
		conversation: conversation || "",
	});
