import { SIDES } from "@/api/paymentCalendarV2";
import { __ } from "@/lib/i18n";
import { sign } from "@/lib/paymentCalendar/format";

export { SIDES };

export const invoiceTitle = (side) =>
	side === "payable" ? __("Purchase Invoices") : __("Sales Invoices");
export const sideTitle = (side) => (side === "payable" ? __("Payable") : __("Receivable"));
export const directionTitle = (side) => (side === "payable" ? __("Pay") : __("Receive"));
export const basisTitle = (basis) => (basis === "net" ? __("Net Total") : __("Grand Total"));
export const dateBasisTitle = (view) => (view === "posting" ? __("Posting Date") : __("Due Date"));
export const basisTax = (basis) =>
	basis === "net" ? __("excluding taxes") : __("including taxes");

export function bucketLabel(bucket) {
	return {
		overdue: __("Overdue"),
		this_month: __("Due This Month"),
		after_this_month: __("Due After This Month"),
		no_due_date: __("No Due Date"),
	}[bucket];
}

export function sideReason(side) {
	return side === "payable"
		? __("You do not have access to Accounts Payable")
		: __("You do not have access to Accounts Receivable");
}

export function forbidden(access, side) {
	return access?.[side]?.status === "forbidden";
}

// `hidden` maps a figure id to the voucher doctypes whose field is masked (contract 4.2).
export function masked(access, side, id) {
	return !!access?.[side]?.hidden?.[id]?.length;
}

// Why a dated open figure is hidden. The server nulls it; this only picks the words.
export function openReason(access, side) {
	if (masked(access, side, "due_basis"))
		return __("You do not have permission to view Due Date");
	if (masked(access, side, "posting_basis"))
		return __("You do not have permission to view Posting Date");
	return __("Hidden for your role");
}

export function basisMasked(book, side) {
	const access = book?.access;
	const ids = book?.view === "posting" ? ["posting_basis"] : ["due_basis", "posting_basis"];
	return book?.month?.[side]?.count === null && ids.some((id) => masked(access, side, id));
}

// Counts and amounts in the answer already account for which doctypes are
// present in this source. A field mask alone does not determine membership.
export function canOpenList({ kind, side, bucket }, data) {
	if (!data?.access?.[side] || forbidden(data.access, side)) return false;
	if (kind === "day" || kind === "month") return !basisMasked(data, side);
	if (kind === "overdue_and_today") return data.cards?.[side]?.total != null;
	const field = kind === "adjustments" ? "adjustments" : bucket;
	return data.outstanding?.[side]?.[field]?.count != null;
}

export function openFigure(figures, book, side, format, { tile = false } = {}) {
	const access = book?.access;
	if (
		forbidden(access, side) ||
		basisMasked(book, side) ||
		(figures?.outstanding == null && masked(access, side, "outstanding"))
	)
		return { text: __("Hidden") };
	if (book?.open_state === "preparing" && figures?.outstanding == null)
		return { text: __("Preparing…"), preparing: true };
	if (!figures) return { text: __("Hidden") };
	if (figures.updating > 0) {
		const stamp = format.stamp(book.as_of);
		const title = __("Added after {0}; outstanding amount is being updated", [stamp]);
		const text = tile
			? __("Updating…")
			: sign(figures.outstanding)
				? __("{0} + updating", [format.money(figures.outstanding)])
				: __("updating");
		return { text, title, updating: true };
	}
	if (tile && figures.count === 0 && figures.outstanding != null) return { text: __("–") };
	return {
		text: format.money(figures.outstanding, { compact: tile }),
		settled: figures.count > 0 && sign(figures.outstanding) === 0 && figures.updating === 0,
	};
}

export function hasInvoices(day) {
	return SIDES.some((side) => day?.[side]?.count > 0);
}

// A forbidden side has no figures and is left out, as the server leaves it out of
// `is_empty`. A masked side has a null count, which is never "no invoices".
export function emptyDay(day, access) {
	const visible = SIDES.filter((side) => !forbidden(access, side));
	return visible.length > 0 && visible.every((side) => day?.[side]?.count === 0);
}

// True only when the server says so. null (a masked set) is not "empty".
export function emptyMonth(book) {
	return book?.is_empty === true;
}

export function balance(value) {
	return { "-1": "negative", 0: "balanced", 1: "positive" }[sign(value)];
}

// The Net Difference as text: an arrow for the direction, then the amount. The grid shows the size
// only (absolute); the sheet shows the signed figure, as the prototype does.
export function differenceText(value, format, { signed = false } = {}) {
	const polarity = sign(value);
	if (polarity === null) return __("Hidden");
	const amount = format.money(value, signed ? { signed: true } : { absolute: true });
	if (!polarity) return amount;
	return polarity > 0 ? __("▲ {0}", [amount]) : __("▼ {0}", [amount]);
}
