// Small helpers shared by the WhatsApp pane and its dialogs.

const VARIABLE = /\{\{\s*(\d+)\s*\}\}/g;

export const bodyText = (template) =>
	((template.components || []).find((c) => c.type === "BODY") || {}).text || "";

// How many {{n}} values a message text needs: the distinct numbers in it.
export const slotCount = (text) => new Set([...String(text || "").matchAll(VARIABLE)].map((m) => m[1])).size;

export const statusTheme = (status) =>
	status === "APPROVED" ? "green" : status === "PENDING" || status === "IN_APPEAL" ? "orange" : "red";

export const keyOf = (template) => `${template.name}:${template.language}`;
