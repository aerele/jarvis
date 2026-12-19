// Dev-only paging, sorting and export-job helper for the list methods. It stands in for the server
// (contract 3.7 to 3.9) and draws no screen text: the stub in paymentCalendarV2Stub.js loads it.
// The fixtures hold one page of F41 and F44. `pages` adds rows, so the pager and the companion
// tabs run with sample vouchers and the fixture totals stay as they are.
import pages from "./paymentCalendarV2ListPages.json";

const LIST_FIXTURE = /^F4[0-9]$/;
const SORTS = ["outstanding", "date", "party"];
const AMOUNTS = ["net", "tax", "total", "outstanding"];
const HEADINGS = {
	net: "Net Total",
	tax: "Taxes and Charges",
	total: "Total Amount",
	outstanding: "Outstanding Amount",
};
const ADJUSTMENTS = {
	advance: "Advance",
	unallocated_payment: "Unallocated Payment",
	surplus: "Overpayment",
	exchange_adjustment: "Exchange Gain/Loss",
	journal_entry: "Journal Entry",
};
const BACKGROUND_FIXTURES = ["F51", "F52", "F53", "F54", "F55", "F56", "F58"];

const cursors = new Map();
const exportJobs = new Map();
let cursorSequence = 0;

const isBookList = (kind) => kind === "day" || kind === "month";
const defaultOrder = (sort) => (sort === "outstanding" ? "desc" : "asc");
const dateFieldOf = ({ kind, view }) =>
	(isBookList(kind) && view === "posting") || kind === "adjustments"
		? "posting_date"
		: "due_date";

// `expand(id)` is the fixture reader of the stub.
export function createListStub(expand) {
	return { listSample, pageList, startExport, exportStatus };

	// The list of the pinned fixture, or a sample that fits the request.
	function listSample(args, pinnedId) {
		const pinned = LIST_FIXTURE.test(pinnedId) ? expand(pinnedId) : null;
		const data = pinned?.data;
		const sameList = data?.kind === args.kind && data?.view === (args.view ?? null);
		if (pinned && (!sameList || !isBookList(args.kind) || data.side === args.side))
			return pinned;

		const payable = args.side === "payable";
		let sample;
		if (args.kind === "day" && args.view === "due")
			sample = payable ? expand("F40") : structuredClone(pages.dayReceivable);
		else if (args.kind === "adjustments" && !payable) sample = expand("F43");
		else if (args.kind === "open_bucket" && payable) sample = expand("F42");
		else if (args.kind === "open_bucket" || args.kind === "overdue_and_today")
			sample = expand(payable ? "F42" : "F44");
		else if (args.kind === "month" && args.view === "posting")
			sample = payable ? structuredClone(pages.monthPayable) : expand("F41");
		else sample = expand("F48");

		const list = sample.data;
		if (list.kind === "month" && list.side === args.side) list.ym = args.ym;
		if (args.kind === "day") {
			list.date = args.date;
			for (const row of list.rows) row[dateFieldOf(args)] = args.date;
		}
		if (isBookList(args.kind) && (list.kind !== args.kind || list.view !== args.view)) {
			list.counts = { payable: 0, receivable: 0 };
		}
		if (!isBookList(args.kind)) list.counts = null;
		Object.assign(list, {
			company: args.company,
			side: args.side,
			kind: args.kind,
			view: args.view ?? null,
			date: args.date ?? null,
			ym: args.ym ?? null,
			bucket: args.bucket ?? null,
			date_field: dateFieldOf(args),
		});
		return sample;
	}

	function pageList(sample, args, id = "") {
		const list = sample.data;
		if (list.rows == null) return sample;
		const rows = wholeListRows(list);
		const { sort, order } = effectiveSort(
			list,
			rows,
			id === "F41" && !args.sort ? { ...args, sort: list.sort } : args
		);
		const pageSize =
			LIST_FIXTURE.test(id) || list.pages > 1 ? list.page_size : args.page_size ?? 25;
		const total = Math.max(1, Math.ceil(list.total / pageSize));
		const key = JSON.stringify([
			list.company,
			list.kind,
			list.side,
			list.view,
			list.date,
			list.ym,
			list.bucket,
			sort,
			order,
			pageSize,
		]);
		let page = 1;
		if (args.cursor) page = cursors.get(args.cursor)?.get(key);
		else if (id === "F41" && sort === list.sort) page = 2;
		if (!page || page > total) return expand("F63");

		const keepSample =
			list.pages > 1 && page === list.page && sort === list.sort && order === list.order;
		const ordered = sortRows(rows, list, sort, order);
		const officialCursor = (target) => {
			if (list.page_size !== pageSize || sort !== list.sort || order !== list.order)
				return null;
			if (target === list.page - 1) return list.prev_cursor;
			if (target === list.page + 1) return list.next_cursor;
			return null;
		};
		const makeCursor = (target) => rememberCursor(key, target, officialCursor(target));
		return {
			ok: true,
			data: {
				...list,
				sort,
				order,
				page,
				pages: total,
				page_size: pageSize,
				prev_cursor: page > 1 ? makeCursor(page - 1) : null,
				next_cursor: page < total ? makeCursor(page + 1) : null,
				rows: keepSample
					? list.rows
					: ordered.slice((page - 1) * pageSize, page * pageSize),
			},
		};
	}

	function startExport(args, sample, selected = "") {
		if (BACKGROUND_FIXTURES.includes(selected)) {
			const response = expand(selected === "F58" ? "F58" : "F51");
			exportJobs.set(response.data.export_id, 0);
			return response;
		}
		const list = sample.data;
		if (!list.rows) return expand("F62");
		if (selected === "F50" || selected === "F57") return fileResult(expand(selected).data);
		const rows = wholeListRows(list);
		const { sort, order } = effectiveSort(list, rows, args);
		const currency = args.currency ?? "company";
		const day = list.kind === "day" && list.view === "due" && list.side === "payable";
		const sameAsF50 =
			day &&
			!["F46", "F47", "F48"].includes(selected) &&
			list.date === "2026-12-05" &&
			currency === "company" &&
			sort === "outstanding" &&
			order === "desc";
		const sameAsF57 =
			list.kind === "adjustments" &&
			list.side === "receivable" &&
			currency === "company" &&
			sort === "outstanding" &&
			order === "desc";
		if (sameAsF50) return fileResult(expand("F50").data);
		if (sameAsF57) return fileResult(expand("F57").data);
		const csv = serializeList(list, sortRows(rows, list, sort, order), currency);
		return fileResult({ csv, filename: exportFileName(list) });
	}

	function exportStatus(selected, exportId) {
		const step = exportJobs.get(exportId);
		if (step == null || selected === "F56") return expand("F56");
		exportJobs.set(exportId, step + 1);
		if (["F52", "F53", "F54", "F55"].includes(selected)) return expand(selected);
		return expand(["F52", "F53", "F54"][Math.min(step, 2)]);
	}
}

function fileResult({ csv, filename }) {
	const blob = new Blob(["\uFEFF", csv.replace(/^\uFEFF/, "")], {
		type: "text/csv;charset=utf-8",
	});
	return { ok: true, data: { mode: "file", blob, filename } };
}

function wholeListRows(list) {
	if (list.page === 2 && list.page_size === 5 && list.total === 22)
		return [...pages.F41.slice(0, 5), ...list.rows, ...pages.F41.slice(5)];
	if (list.page === 1 && list.page_size === 10 && list.total === 18)
		return [...list.rows, ...pages.F44];
	return list.rows ?? [];
}

// The server sorts by a field the user may see. When the asked field is hidden, it falls back to the
// first usable one (contract 3.7).
function effectiveSort(list, rows, args) {
	const usable = SORTS.filter((sort) => sortUsable(list, rows, sort));
	const asked = args.sort ?? "outstanding";
	if (usable.includes(asked)) return { sort: asked, order: args.order ?? defaultOrder(asked) };
	const sort = usable[0] ?? "voucher";
	return { sort, order: defaultOrder(sort) };
}

function hides(list, id, row) {
	const doctypes = list.access?.[list.side]?.hidden?.[id];
	return !!doctypes?.length && (!row || doctypes.includes(row.voucher_type));
}

function sortUsable(list, rows, sort) {
	if (list.sort === "voucher") return false;
	if (sort === "party") return !rows.some((row) => hides(list, "party", row));
	if (sort === "date") return !rows.some((row) => dateHidden(list, row));
	return (
		list.open_state !== "preparing" &&
		!rows.some((row) => hides(list, "outstanding", row)) &&
		!(list.list_total?.outstanding === null && hides(list, "outstanding"))
	);
}

function dateHidden(list, row) {
	const postingHidden = hides(list, "posting_basis", row);
	if (list.date_field === "posting_date") return postingHidden;
	return (
		hides(list, "due_basis", row) ||
		(row.row_kind === "due" && row.due_date == null && postingHidden)
	);
}

function sortRows(rows, list, sort, order) {
	const direction = order === "desc" ? -1 : 1;
	const text = (a, b) => String(a ?? "").localeCompare(String(b ?? ""));
	const compare = (a, b) => {
		if (sort === "outstanding") {
			return (
				Number(a.updating) - Number(b.updating) ||
				direction * (Math.abs(a.company.outstanding) - Math.abs(b.company.outstanding))
			);
		}
		if (sort === "date") {
			const left = a[list.date_field];
			const right = b[list.date_field];
			return Number(left == null) - Number(right == null) || direction * text(left, right);
		}
		if (sort === "party") {
			return direction * (text(a.party_name, b.party_name) || text(a.party, b.party));
		}
		return 0;
	};
	return [...rows].sort(
		(a, b) =>
			compare(a, b) ||
			text(a.voucher_no, b.voucher_no) ||
			(a.term?.idx ?? 0) - (b.term?.idx ?? 0)
	);
}

function rememberCursor(key, page, sample) {
	const cursor = sample ?? "c2.fixture-" + ++cursorSequence;
	if (!cursors.has(cursor)) cursors.set(cursor, new Map());
	cursors.get(cursor).set(key, page);
	return cursor;
}

function serializeList(list, rows, currency) {
	const includeTerm = !(isBookList(list.kind) && list.view === "posting");
	const party = currency === "party";
	const dateHeading = list.date_field === "posting_date" ? "Posting Date" : "Due Date";
	const header = [
		"Voucher No",
		"Voucher Type",
		...(includeTerm ? ["Term"] : []),
		"Party",
		dateHeading,
		...AMOUNTS.map((field) => HEADINGS[field]),
		"Currency",
	].map(quoteText);
	const body = rows.map((row) => {
		const amounts = party ? row.party_currency : row.company;
		const labels = [
			row.voucher_no,
			row.voucher_type,
			...(includeTerm ? [termText(list, row)] : []),
			row.party_name ?? row.party,
			row[list.date_field],
		];
		const figures = AMOUNTS.map((field) => figureCell(list, row, amounts, field));
		const code = party ? amounts?.currency : list.currency;
		return [...labels.map(quoteNullable), ...figures, quoteNullable(code)].join(",");
	});
	return [header.join(","), ...body].join("\r\n");
}

// A null figure is an empty cell. Outstanding says "updating" or "preparing" (contract 3.8, O28-4),
// unless a mask hides it.
function figureCell(list, row, amounts, field) {
	const value = amounts?.[field];
	if (field === "outstanding" && !(value == null && hides(list, "outstanding", row))) {
		if (list.open_state === "preparing") return quoteText("preparing");
		if (row.updating) return quoteText("updating");
	}
	return value ?? "";
}

function termText(list, row) {
	const kind = row.adjustment_kind;
	if (row.row_kind === "adjustment" && hides(list, "is_return", row)) return "";
	if (kind === "return") return list.side === "payable" ? "Debit Note" : "Credit Note";
	if (kind === "other") return row.voucher_type;
	if (kind) return ADJUSTMENTS[kind] ?? "";
	return row.term ? `Term ${row.term.idx} of ${row.term.count}` : "";
}

function quoteNullable(value) {
	return value == null ? "" : quoteText(value);
}

function quoteText(value) {
	const safe = /^[=+\-@\t\r]/.test(value) ? "'" + value : value;
	return '"' + safe.replaceAll('"', '""') + '"';
}

function exportFileName({ kind, side, date, ym, bucket, view }) {
	const basis = view === "posting" ? "posted" : "due";
	const slug = {
		day: `${basis}-on-${date}-${side}`,
		month: `${basis}-in-${ym}-${side}`,
		overdue_and_today: side === "payable" ? "overdue-payables" : "overdue-receivables",
		open_bucket: `outstanding-${side}-${bucket}`,
		adjustments: `adjustments-${side}`,
	}[kind];
	return `${slug}-20261205-1308.csv`;
}
