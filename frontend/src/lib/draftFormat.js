// How the draft card and the Review panel write a value: money as "₹ 76,000.00", a date as
// "16 Dec 2026". Pure; relative imports only (the phone shares it).
import { exactMoney } from "./paymentCalendar/format.js";

// The record's currency, provided by the edit form to the money cells below it.
export const DRAFT_CURRENCY = "jvDraftCurrency";

const CODE = /^[A-Z]{3}$/;

// "76000" + "INR" -> "₹ 76,000.00" (Indian grouping for INR). No currency: grouped number only.
// Anything that is not a plain number comes back as it was.
export function money(value, currency) {
	const raw =
		value === null || value === undefined ? "" : String(value).trim().replace(/,/g, "");
	if (raw === "" || !Number.isFinite(Number(raw)))
		return value === null || value === undefined ? "" : String(value);
	const fixed = Number(raw).toFixed(2);
	if (!currency) {
		return Number(fixed).toLocaleString("en-IN", {
			minimumFractionDigits: 2,
			maximumFractionDigits: 2,
		});
	}
	const out = exactMoney(fixed, currency, 2);
	return out === "—" ? `${currency} ${fixed}` : out.replace(/^(-?)([^\d\s]+)(\d)/, "$1$2 $3");
}

// The currency of one money field: the code its own currency field holds on this record, else a
// code written in `options`, else the record's `fallback` (the company's / the site's).
export function currencyOf(field, values, fallback) {
	const opt =
		field && (field.currency_field || (field.fieldtype === "Currency" ? field.options : ""));
	const held = opt && values ? String(values[opt] ?? "").trim() : "";
	if (CODE.test(held)) return held;
	if (CODE.test(String(opt || ""))) return opt;
	return fallback || "";
}

// What a money input types back: "₹ 4,72,780.50", "4,72,780.5" or "4472780.5" -> "4472780.5" (a plain
// number string, as a number input held it, so the save sends Number(...) as before). Empty stays
// empty. Anything that is not a number comes back as it was, so a half-typed value is not rewritten.
export function parseMoney(input) {
	const raw = input === null || input === undefined ? "" : String(input).trim();
	if (raw === "") return "";
	const plain = raw.replace(/[^\d.\-eE+]/g, "");
	if (plain === "" || !Number.isFinite(Number(plain))) return raw;
	return String(Number(plain));
}

// A money input at rest: "₹ 4,72,780.00" for a number, the text itself for anything else or an empty box.
export const moneyAtRest = (value, currency) => money(value, currency);
