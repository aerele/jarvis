// Small helpers shared by the WhatsApp pane and its dialogs.

// Exactly {{1}}, {{2}} ...: the rule admin checks a new template with, and the one the
// server counts values with (mapping.slot_count). A spaced "{{ 1 }}" is not a variable.
const VARIABLE = /\{\{([0-9]+)\}\}/g;

export const bodyText = (template) =>
	((template.components || []).find((c) => c.type === "BODY") || {}).text || "";

// How many {{n}} values a message text needs: the distinct numbers in it.
export const slotCount = (text) =>
	new Set([...String(text || "").matchAll(VARIABLE)].map((m) => m[1])).size;

export const statusTheme = (status) =>
	status === "APPROVED"
		? "green"
		: ["PENDING", "IN_APPEAL", "NOT_CHECKED"].includes(status)
		? "orange"
		: "red";

// What a template can be for. "" is any invoice: the server never sends another document with it.
export const PURPOSES = [
	{ value: "", label: "Any invoice" },
	{ value: "Invoice", label: "Unpaid invoices" },
	{ value: "Reminder", label: "Past due invoices" },
	{ value: "Receipt", label: "Paid invoices" },
	{ value: "Credit Note", label: "Credit notes" },
	{ value: "Quotation", label: "Quotations" },
	{ value: "Sales Order", label: "Sales orders" },
	{ value: "Delivery Note", label: "Delivery notes" },
	{ value: "Purchase Order", label: "Purchase orders" },
];

export const purposeLine = (useFor) => {
	const label = PURPOSES.find((p) => p.value === useFor)?.label;
	return useFor && label ? `For ${label.toLowerCase()}` : "";
};

export const keyOf = (template) => `${template.name}:${template.language}`;
