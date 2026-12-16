// How the draft card and the Review panel write a value: money as "₹ 76,000.00", a date as
// "16 Dec 2026". Pure; relative imports only (the phone shares it).
import { exactMoney } from "./paymentCalendar/format.js";

const CODE = /^[A-Z]{3}$/;

// "76000" + "INR" -> "₹ 76,000.00" (Indian grouping for INR). No currency: grouped number only.
// Anything that is not a plain number comes back as it was.
export function money(value, currency) {
	const raw = value === null || value === undefined ? "" : String(value).trim().replace(/,/g, "");
	if (raw === "" || !Number.isFinite(Number(raw))) return value === null || value === undefined ? "" : String(value);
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
	const opt = field && (field.currency_field || (field.fieldtype === "Currency" ? field.options : ""));
	const held = opt && values ? String(values[opt] ?? "").trim() : "";
	if (CODE.test(held)) return held;
	if (CODE.test(String(opt || ""))) return opt;
	return fallback || "";
}
