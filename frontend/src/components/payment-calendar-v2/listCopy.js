import { __ } from "@/lib/i18n";
import { SIDES } from "@/api/paymentCalendarV2";
import { bucketLabel } from "@/pages/payment-calendar-v2/figures";
import { dateFieldLabel, isBookList } from "./listDisplay.js";

export function exportReasonText(side) {
	return side === "payable"
		? __("Export needs the Export permission on Purchase Invoice. Ask your administrator.")
		: __("Export needs the Export permission on Sales Invoice. Ask your administrator.");
}

export function listErrorText(code) {
	switch (code) {
		case "page_updated":
			return __("Page updated. Reload.");
		case "forbidden":
			return __("You do not have permission to view payment data.");
		case "side_forbidden":
			return __("You do not have access to this side.");
		case "hidden_by_mask":
			return __("You do not have permission to view this list.");
		case "party_sort_masked":
			return __(
				"You cannot sort by Party because some party names are hidden. Choose a different sort."
			);
		case "export_not_permitted":
			return __(
				"You do not have permission to export this Payment Calendar list. Ask your administrator."
			);
		case "rate_limited":
			return __("Try again in a few minutes.");
		case "not_found_or_expired":
			return __("The export has expired or is unavailable.");
		case "invalid_request":
			return __(
				"The payment data request was invalid. Reload the page. If this continues, contact support."
			);
		default:
			return __("Unable to load payment data. Please try again.");
	}
}

// A failed export says "export", not "load". A code with its own text keeps that text.
const EXPORT_CODES = [
	"export_not_permitted",
	"side_forbidden",
	"hidden_by_mask",
	"rate_limited",
	"not_found_or_expired",
	"page_updated",
];

export function exportErrorText(code, side, cause) {
	if (code === "ledger_scope" || cause === "ledger_scope")
		return __(
			"Your User Permissions limit access to the ledger entries for this export. Ask your administrator."
		);
	if (code === "export_not_permitted") {
		switch (cause) {
			case "invoice_export":
				if (SIDES.includes(side)) return exportReasonText(side);
				break;
			case "mask":
				return __(
					"Field permissions prevent this export. Ask your administrator to check which fields you can view."
				);
			case "row_gate":
				return __(
					"You cannot access all records in this export. Ask your administrator to check which records you can view."
				);
			case "side":
				return __(
					"You do not have access to this side. Ask your administrator to check your report access."
				);
			case "company_scope_evaluator":
				return __(
					"The export could not verify your company access. Ask your administrator to check your company permissions."
				);
		}
	}
	return EXPORT_CODES.includes(code)
		? listErrorText(code)
		: __("Unable to export payment data. Please try again.");
}

// `format` is a paymentFormatter.
export function dialogTitle(request, format) {
	if (request.kind === "overdue_and_today") {
		return request.side === "payable" ? __("Overdue Payables") : __("Overdue Receivables");
	}
	if (!isBookList(request.kind)) {
		const bucket =
			request.kind === "adjustments" ? __("Adjustments") : bucketLabel(request.bucket);
		return __("Outstanding: {0} ({1})", [bucket, sideLabel(request)]);
	}
	if (request.kind === "month") {
		const month = format.date(request.ym + "-01", { month: "long", year: "numeric" });
		if (!month) return __("View Invoices");
		return request.view === "posting"
			? __("Posted in {0}", [month])
			: __("Due in {0}", [month]);
	}
	const date = format.date(request.date);
	if (!date) return __("View Invoices");
	return request.view === "posting" ? __("Posted on {0}", [date]) : __("Due on {0}", [date]);
}

export function sideLabel({ side, view }) {
	if (view === "posting") return side === "payable" ? __("Purchases") : __("Sales");
	return side === "payable" ? __("Payable") : __("Receivable");
}

export function returnLabel(side) {
	return side === "payable" ? __("Debit Note") : __("Credit Note");
}

export function termLabel(row, side) {
	switch (row.adjustment_kind) {
		case "advance":
			return __("Advance");
		case "unallocated_payment":
			return __("Unallocated Payment");
		case "return":
			return returnLabel(side);
		case "surplus":
			return __("Overpayment");
		case "exchange_adjustment":
			return __("Exchange Gain/Loss");
		case "journal_entry":
			return __("Journal Entry");
		case "other":
			// Dynamic __() on purpose: contract OP-20 requires it. Deferred (MT-m4).
			return __(row.voucher_type);
	}
	if (row.term) return __("Term {0} of {1}", [row.term.idx, row.term.count]);
	if (row.term_count) return __("{0} terms", [row.term_count]);
	return "";
}

export function dialogDescription(selection, dateField, asOf, state, format) {
	const stamp = format.stamp(asOf);
	const updated = stamp ? __("Last Updated: {0}", [stamp]) : "";
	let parts;
	if (isBookList(selection.kind)) {
		parts = [dateFieldLabel(dateField), updated, __("includes settled invoices")];
	} else if (selection.kind === "overdue_and_today") {
		const invoices =
			selection.side === "payable"
				? __("Purchase Invoices: overdue or due today")
				: __("Sales Invoices: overdue or due today");
		parts = [invoices, updated];
	} else {
		parts = [
			updated ? __("As of today, {0}", [updated]) : __("As of today"),
			selection.kind === "adjustments" && __("shown separately"),
		];
	}
	if (state === "refreshing") parts.push(__("updating…"));
	return parts.filter(Boolean).join(" · ");
}

export function listTabs(selection, data, access, format) {
	if (!isBookList(selection.kind)) return [];
	const { counts } = data ?? {};
	return SIDES.filter((side) => access?.[side]?.status !== "forbidden").map((side) => {
		const name = sideLabel({ side, view: selection.view });
		const count = counts?.[side];
		const disabled = count == null;
		const countLabel = disabled ? __("Hidden") : format.count(count);
		return { side, disabled, label: counts ? __("{0} ({1})", [name, countLabel]) : name };
	});
}

export function maskMessages(access, view) {
	const messages = (access?.masked ?? []).map(({ label, fieldname }) => {
		// `label` is the ERPNext field label, translated by the server.
		const reason = __("You do not have permission to view {0}.", [label]);
		if (fieldname !== "due_date") return reason;
		const help =
			view === "posting"
				? __("Showing invoices by Posting Date.")
				: __("Select Posting Date to continue.");
		return __("{0} {1}", [reason, help]);
	});
	return [...new Set(messages)];
}

export function listNotice(data, error) {
	if (error) return listErrorText(error.code);
	if (!data) return __("Loading…");
	const { state, job, rows, open_state: openState } = data;
	if (state === "calculating") {
		if (job?.queued) return __("Calculating… waiting");
		return job?.progress == null
			? __("Calculating…")
			: __("Calculating… {0}%", [job.progress]);
	}
	return rows == null && openState === "preparing" ? __("Preparing outstanding amounts…") : "";
}

export function listRange(data, format) {
	const { page, page_size: size, total } = data ?? {};
	if (total == null) return "";
	if (total === 0) return __("Showing 0 of 0");
	const values = [(page - 1) * size + 1, Math.min(page * size, total), total];
	return __(
		"Showing {0}–{1} of {2}",
		values.map((value) => format.count(value))
	);
}
