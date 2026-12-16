import { __ } from "@/lib/i18n";

export const AMOUNT_FIELDS = ["net", "tax", "total", "outstanding"];

export function amountLabel(field) {
	return {
		net: __("Net Total"),
		tax: __("Taxes and Charges"),
		total: __("Total Amount"),
		outstanding: __("Outstanding Amount"),
	}[field];
}

const MASKS = {
	net: ["net"],
	tax: ["net", "tax", "grand"],
	rounding: ["grand"],
	total: ["grand"],
	outstanding: ["outstanding"],
};

export function isBookList(kind) {
	return kind === "day" || kind === "month";
}

export function listDateField({ kind, view }) {
	return (isBookList(kind) && view === "posting") || kind === "adjustments"
		? "posting_date"
		: "due_date";
}

export function dateFieldLabel(field) {
	return field === "posting_date" ? __("Posting Date") : __("Due Date");
}

export function isDateHidden(access, field, row) {
	const postingMasked = isMasked(access, "posting_basis", row.voucher_type);
	if (field === "posting_date") return postingMasked;
	return (
		isMasked(access, "due_basis", row.voucher_type) ||
		(row.row_kind === "due" && row.due_date == null && postingMasked)
	);
}

export function isMasked(access, id, doctype) {
	const hidden = access?.hidden;
	const doctypes = hidden?.[id];
	return !!doctypes?.length && (!doctype || doctypes.includes(doctype));
}

export function sortOptions(list, access, dateField, rejected = []) {
	const rows = list?.rows ?? [];
	const isBlocked = (id) => rows.some((row) => isMasked(access, id, row.voucher_type));
	return [
		{
			value: "outstanding",
			label: __("Outstanding Amount"),
			disabled:
				isBlocked("outstanding") ||
				list?.open_state === "preparing" ||
				(list?.list_total?.outstanding === null && isMasked(access, "outstanding")),
		},
		{
			value: "date",
			label: dateFieldLabel(dateField),
			disabled: rows.some((row) => isDateHidden(access, dateField, row)),
		},
		{ value: "party", label: __("Party"), disabled: isBlocked("party") },
	].map((option) => ({
		...option,
		disabled: list?.sort === "voucher" || option.disabled || rejected.includes(option.value),
	}));
}

export function defaultOrder(sort) {
	return sort === "outstanding" ? "desc" : "asc";
}

export function amountState(list, amounts, field, { row, party = false } = {}) {
	const adjustment = row ? row.row_kind === "adjustment" : list.kind === "adjustments";
	if (adjustment && (field === "net" || field === "tax")) return "inapplicable";
	const access = list.access?.[list.side];
	const masked = (id) => isMasked(access, id, row?.voucher_type);
	const maskIds = MASKS[field].map((id) => (party && id !== "outstanding" ? "party_" + id : id));
	if (
		access?.status === "forbidden" ||
		(party && masked("party_currency")) ||
		(amounts?.[field] == null && maskIds.some(masked))
	)
		return "hidden";
	if (field === "outstanding") {
		if (list.open_state === "preparing") return "preparing";
		if (row?.updating) return "updating";
	}
	// A figure with no value and no mask is a server gap. It reads Hidden, never a plain dash (fail closed).
	return amounts?.[field] == null ? "hidden" : "amount";
}

// `format` is a paymentFormatter: the amount shows with the currency block of its own row.
export function amountText(state, value, format) {
	switch (state) {
		case "inapplicable":
			return __("—");
		case "hidden":
			return __("Hidden");
		case "preparing":
			return __("preparing…");
		case "updating":
			return __("updating");
		default:
			return format.money(value);
	}
}
