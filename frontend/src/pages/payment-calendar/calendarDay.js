// Display model for one calendar date. The server owns every figure; this file only
// inspects decimal strings (never parses or adds them), formats them and picks copy.
import {
	dayMonthLabel,
	fullDateLabel,
	isSelectable,
	weekdayShort,
} from "@/lib/paymentCalendar/dates";
import {
	cellNet,
	compactSign,
	netLabel,
	shortMoney,
	sign,
	snapshotMoney,
} from "@/lib/paymentCalendar/format";

// Side names match the composable's "Payable" / "Receivable": keep in sync with SIDES in
// usePaymentLedger.js.
const SIDES = [
	{ side: "Payable", label: "Pay", field: "payable_remaining" },
	{ side: "Receivable", label: "Receive", field: "receivable_remaining" },
];

// Template status words; the server's "Paid"/"Settled" and both "Partially" forms collapse.
const STATUS = {
	Paid: { text: "Settled", kind: "settled" },
	Settled: { text: "Settled", kind: "settled" },
	"Partially paid": { text: "Partial", kind: "partial" },
	"Partially settled": { text: "Partial", kind: "partial" },
	Unpaid: { text: "Unpaid", kind: "unpaid" },
	"No dues": { text: "No dues", kind: "none" },
};

export const hasAmount = (value) => !!sign(value);

export const hasActivity = (entry) =>
	!!entry && (hasAmount(entry.payable_remaining) || hasAmount(entry.receivable_remaining));

export function netSign(net) {
	const direction = sign(net);
	if (!direction) return "zero";
	return direction < 0 ? "negative" : "positive";
}

// The tone of the phone cell figure comes from the value as the compact figure shows it, so a
// net that rounds to zero (0.40, -0.40) is a neutral 0 there. Desktop and List keep netSign.
function compactTone(net) {
	const direction = compactSign(net);
	if (!direction) return "zero";
	return direction < 0 ? "negative" : "positive";
}

// Status phrase of the accessible name and of the selected-day line (supplier status is
// words, never colour alone).
const STATUS_PHRASE = {
	settled: "supplier status settled",
	partial: "supplier status partial",
	unpaid: "supplier status unpaid",
	none: "no supplier dues",
};
const NEUTRAL_PHRASE = {
	"Loading…": "supplier status loading",
	"Load month": "supplier status not in the loaded month",
	"Not loaded": "supplier status not loaded",
	Unavailable: "supplier status unavailable",
};
const MARKED = ["settled", "partial", "unpaid"];
const CAPS = { negative: "▼", positive: "▲" };

function statusPhrase(status) {
	if (!status) return "";
	return STATUS_PHRASE[status.kind] ?? NEUTRAL_PHRASE[status.text] ?? "";
}

// Builds the view of every date from the props the grid already has.
export class DayViews {
	constructor({ snapshot, month, loading, loadError }) {
		this.snapshot = snapshot;
		this.month = month;
		this.loading = loading;
		this.loadError = loadError;
		this.scope = snapshot.scope;
		this.projection = snapshot.projection;
		this.currency = snapshot.currency;
		this.money = snapshotMoney(snapshot);
	}

	view(date) {
		const entry = this.projection.days[date];
		const selectable = isSelectable(date, this.scope);
		const exact = (value) => this.exact(value);
		const star = this.star(entry);
		const base = {
			date,
			entry,
			selectable,
			today: date === this.scope.anchor,
			adjacent: !date.startsWith(this.month),
			short: dayMonthLabel(date),
			star,
			sides: SIDES.map((spec) => this.side(spec, entry)),
			status: selectable ? this.status(date, entry) : null,
			net: this.net(entry),
		};
		base.dash = base.net ? "" : this.dash(entry);
		base.activity = hasActivity(entry);
		base.line = this.line(base);
		base.listNet = {
			text: netLabel(entry?.net, this.currency),
			negative: netSign(entry?.net) === "negative",
		};
		Object.assign(base, this.phoneCell(base));
		base.label = [
			fullDateLabel(date),
			entry
				? `payable ${exact(entry.payable_remaining)}, receivable ${exact(
						entry.receivable_remaining
				  )}`
				: "data unavailable",
			star ? "one invoice exceeds half of supplier dues" : "",
		]
			.filter(Boolean)
			.join(", ");
		base.phrase = statusPhrase(base.status);
		base.phoneLabel = this.phoneLabel(base);
		base.summary = this.summary(base);
		return base;
	}

	// What a phone month cell shows: the shape marker, the compact net (or n/a, or a dash) and
	// the cap glyph the fit guard shows in its place when the figure does not fit.
	phoneCell({ entry, selectable, activity, status }) {
		const mark = MARKED.includes(status?.kind) ? status.kind : null;
		const cell = (netShort, netShortSign = "zero", netCap = "") => ({
			mark,
			netShort,
			netShortSign,
			netCap,
		});
		if (!selectable || (!entry && this.loading)) return cell("");
		if (!activity) return cell("\u2014");
		// n/a has a cap too (a dash: no figure), so it too is never cut under a wide font or text spacing.
		if (entry.net == null) return cell("n/a", "zero", "\u2014");
		const figure = cellNet(entry.net, this.currency);
		// A malformed net has no figure and no direction: a dash, never a cap.
		if (figure === "\u2014") return cell(figure);
		const tone = compactTone(entry.net);
		return cell(figure, tone, CAPS[tone === "negative" ? "negative" : "positive"]);
	}

	// The accessible name of a phone cell button: the date, the status phrase, both exact amounts
	// and the net, followed by the visible figure text so it is in the name (WCAG 2.5.3). A dash or
	// the cap glyph is not repeated: the exact net already carries the value
	// (a screen reader reads the cap as a triangle).
	phoneLabel({ date, entry, star, phrase, netShort }) {
		const net = entry
			? `payable ${this.figure(entry.payable_remaining)}, receivable ${this.figure(
					entry.receivable_remaining
			  )}, net ${this.figure(entry.net, { plus: true })}${
					netShort && !/^[\u2014\u25B2\u25BC]$/.test(netShort) ? ` (${netShort})` : ""
			  }`
			: "data unavailable";
		return [
			fullDateLabel(date),
			phrase,
			net,
			star ? "one invoice exceeds half of supplier dues" : "",
		]
			.filter(Boolean)
			.join(", ");
	}

	// An exact figure for a name or the selected-day line: U+2212 for a minus, "unavailable"
	// for a null or malformed server value.
	figure(value, options) {
		const text = value == null ? "Unavailable" : this.money.signed(value, options);
		return text === "Unavailable" ? "unavailable" : text;
	}

	// The selected-day line of the phone month view: the exact figures one tap behind the cell.
	summary({ date, entry, activity, status, short, phrase }) {
		const heading = `${weekdayShort(date)}, ${short}${
			phrase ? ` · ${phrase[0].toUpperCase()}${phrase.slice(1)}` : ""
		}`;
		if (!entry) {
			const text =
				status?.text === "Loading…"
					? "Loading values…"
					: status?.text === "Not loaded"
					? "Not loaded"
					: "Data unavailable";
			return { state: "unavailable", heading, text, sides: [], net: "" };
		}
		if (!activity)
			return { state: "empty", heading, text: "No scheduled amounts", sides: [], net: "" };
		const net = this.figure(entry.net, { plus: true });
		return {
			state: "activity",
			heading,
			text: "",
			sides: SIDES.map(({ side, label, field }) => {
				const amount = this.figure(entry[field]);
				return {
					side,
					label,
					amount,
					name: `${label}: view ${side.toLowerCase()} invoices for ${short}, ${amount}`,
				};
			}),
			net: net === "unavailable" ? "Net not available" : `Net ${net}`,
		};
	}

	// List sub-line: "Today · Partial", or why the date has no status.
	line({ today, status }) {
		return (today ? "Today · " : "") + (status?.text ?? "Data unavailable");
	}

	// Accessible amount: exact, or "unavailable" for a null / malformed server value.
	exact(value) {
		const text = value == null ? "—" : this.money.exact(value);
		return text === "—" ? "unavailable" : text;
	}

	side({ side, label, field }, entry) {
		const value = entry?.[field];
		return {
			side,
			label,
			short: shortMoney(value, this.currency),
			accessible: this.exact(value),
		};
	}

	// Star title, e.g. "PINV-2026-0207: ₹1,02,236.00 · 100% of this date's supplier dues".
	star(entry) {
		const top = entry?.payable_concentrated === true ? entry.payable_top_invoice : null;
		if (!top?.voucher_no) return "";
		const amount = this.money.exact(top.remaining);
		const pct = entry.payable_concentration_pct;
		// No "NaN%": the share is shown only when the server sent a plain decimal.
		const share =
			typeof pct === "string" && /^\d+(\.\d+)?$/.test(pct)
				? ` · ${Number(pct).toFixed(0)}% of this date's supplier dues`
				: "";
		return `${top.voucher_no}: ${amount}${share}`;
	}

	// The net comes from the server per day; a missing or null net is never computed.
	net(entry) {
		if (!hasActivity(entry) || entry.net == null) return null;
		return {
			text: `Net ${netLabel(entry.net, this.currency)}`,
			sign: netSign(entry.net),
			title: `Scheduled receipts minus scheduled payments: ${this.exact(
				entry.net
			)}. This is not the closing cash balance.`,
		};
	}

	dash(entry) {
		if (!entry) return this.loading ? "Loading values" : "Data unavailable";
		return entry.net == null ? "Data unavailable" : "No scheduled net flow";
	}

	status(date, entry) {
		const text = this.statusText(date, entry);
		// A date with no data at all shows only the quiet dash.
		if (!entry && text === "Unavailable") return null;
		return Object.hasOwn(STATUS, text) ? STATUS[text] : { text, kind: "neutral" };
	}

	statusText(date, entry) {
		const { projection, snapshot, scope, month } = this;
		if ((this.loading || this.loadError) && !entry && date.startsWith(month + "-"))
			return this.loadError ? "Not loaded" : "Loading…";
		if (scope.month && !date.startsWith(scope.month + "-")) return "Load month";
		const certified =
			projection.payable_settlement_complete === true &&
			projection.reconciliation?.Payable != null &&
			!snapshot.unavailable?.Payable;
		return certified &&
			typeof entry?.settlement === "string" &&
			Object.hasOwn(STATUS, entry.settlement)
			? entry.settlement
			: "Unavailable";
	}
}
