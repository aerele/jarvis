import { __ } from "@/lib/i18n";
import { sign } from "@/lib/paymentCalendar/format";

const MINUS = "−";
const NBSP = " ";
const intl = new Map();

// The one display formatter of the page, the sheet and the list dialog: money, dates, stamps, counts.
// `extra` holds more currency blocks (the list payload sends the party currencies it needs).
export function paymentFormatter(formats, currency, extra) {
	const locale = firstLocale(formats?.language?.intl_chain);
	const block = extra?.[currency] ?? formats?.currency?.[currency];
	const digits = numberFormat(locale, { useGrouping: false });
	return {
		money: (value, options = {}) => money(value, block, digits, locale, options),
		count: (value) => numberFormat(locale).format(value),
		date: (value, options) => dateLabel(value, options, formats?.date, locale),
		reportDate: (value, year = true) => reportDate(value, year, locale),
		stamp: (asOf) => stamp(asOf, formats?.date, locale),
	};
}

// The Intl objects are costly to build and the grid builds one formatter per cell.
function cached(kind, locale, options, make) {
	const key = `${kind}|${locale}|${JSON.stringify(options ?? {})}`;
	if (!intl.has(key)) intl.set(key, make());
	return intl.get(key);
}

function numberFormat(locale, options) {
	return cached("number", locale, options, () => new Intl.NumberFormat(locale, options));
}

function dateFormat(locale, options) {
	return cached("date", locale, options, () => new Intl.DateTimeFormat(locale, options));
}

function money(
	value,
	block,
	digits,
	locale,
	{ compact = false, signed = false, absolute = false } = {}
) {
	const polarity = sign(value);
	if (polarity === null) return __("Hidden");
	if (!block) return __("Unavailable");
	const magnitude = value.replace(/^-/, "");
	const amount = compact
		? compactAmount(magnitude, block, digits, locale)
		: exactAmount(magnitude, block, digits);
	const { symbol, show_symbol, symbol_on_right } = block;
	let formatted = amount;
	if (show_symbol) {
		if (symbol_on_right) formatted = `${amount}${NBSP}${symbol}`;
		else formatted = `${symbol}${symbol.length > 1 ? NBSP : ""}${amount}`;
	}
	// A figure that rounds to zero carries no sign.
	if (absolute || isZero(amount, digits)) return formatted;
	if (polarity < 0) return MINUS + formatted;
	return signed && polarity > 0 ? "+" + formatted : formatted;
}

function isZero(amount, digits) {
	const zero = digits.format(0);
	return [...amount].filter((char) => /\p{Nd}/u.test(char)).every((char) => char === zero);
}

// The value times 10^places as an integer, rounded half away from zero (the sign is not part of it).
function roundedUnits(value, places) {
	const [whole, fraction = ""] = value.split(".");
	const kept = fraction.slice(0, places).padEnd(places, "0");
	return BigInt(whole + kept) + (fraction.charAt(places) >= "5" ? 1n : 0n);
}

function exactAmount(value, block, digits, decimals = block.decimals) {
	const rounded = roundedUnits(value, decimals)
		.toString()
		.padStart(decimals + 1, "0");
	const integer = rounded.slice(0, rounded.length - decimals);
	const sizes = block.group_sizes ?? [];
	const groups = [];
	let end = integer.length;
	while (end > 0) {
		// A missing or zero group size leaves the digits in one group.
		const width = sizes[Math.min(groups.length, sizes.length - 1)] || end;
		const start = Math.max(0, end - width);
		groups.unshift(
			digits
				.format(BigInt(integer.slice(start, end)))
				.padStart(end - start, digits.format(0))
		);
		end = start;
	}
	const tail = decimals
		? rounded.slice(-decimals).replace(/\d/g, (digit) => digits.format(Number(digit)))
		: "";
	return groups.join(block.group_mark) + (tail ? block.decimal_mark + tail : "");
}

// Lakh = 10^5, Crore = 10^7. `next` is the rounded figure at which the next scale reads better.
const INDIAN_SCALES = [{ places: 5, next: 100n }, { places: 7 }];

// Below 1,000 the figure keeps its decimals. Indian formats read Lakh and Crore, others use Intl units.
function compactAmount(value, block, digits, locale) {
	const integerDigits = value.split(".")[0].replace(/^0+(?=\d)/, "").length;
	if (integerDigits <= 3) return exactAmount(value, block, digits);
	if (block.compact !== "indian") return internationalAmount(value, block, locale);
	// 99,999.6 rounds to 1,00,000, which reads 1L.
	if (integerDigits <= 5 && roundedUnits(value, 0) < 100000n)
		return exactAmount(value, block, digits, 0);
	return indianAmount(value, block, digits, integerDigits > 7 ? 1 : 0);
}

// The scale follows the ROUNDED figure: 99,99,999.6 reads 1Cr, not 100L.
function indianAmount(value, block, digits, index) {
	const { places, next } = INDIAN_SCALES[index];
	const [whole, fraction = ""] = value.split(".");
	const padded = whole.padStart(places + 1, "0");
	const scaled = `${padded.slice(0, -places)}.${padded.slice(-places)}${fraction}`;
	if (next && roundedUnits(scaled, 2) >= next * 100n) {
		return indianAmount(value, block, digits, index + 1);
	}
	const [integer, tail] = exactAmount(scaled, block, digits, 2).split(block.decimal_mark);
	const trimmed = tail.replace(new RegExp(`${digits.format(0)}+$`), "");
	const suffix = places === 5 ? __("L") : __("Cr");
	return integer + (trimmed ? block.decimal_mark + trimmed : "") + suffix;
}

function internationalAmount(value, block, locale) {
	const magnitude = Number(value);
	const formatter = numberFormat(locale, {
		notation: "compact",
		maximumFractionDigits: magnitude >= 1000000 ? 2 : 1,
	});
	return formatter
		.formatToParts(magnitude)
		.map(({ type, value: part }) => {
			if (type === "decimal") return block.decimal_mark;
			return type === "group" ? block.group_mark : part;
		})
		.join("");
}

// YYYY-MM-DD as a Date at noon UTC; null for anything that is not a real date.
function parseDay(value) {
	if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
	const date = new Date(value + "T12:00:00Z");
	return Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== value ? null : date;
}

function dateLabel(value, options, formats, locale) {
	const date = parseDay(value);
	if (!date) return "";
	if (!options && formats?.date_format) {
		const [year, month, day] = value.split("-");
		const tokens = {
			yyyy: year,
			yy: year.slice(-2),
			mmmm: intlDate(date, locale, { month: "long" }),
			mmm: intlDate(date, locale, { month: "short" }),
			mm: month,
			m: String(Number(month)),
			dd: day,
			d: String(Number(day)),
		};
		return formats.date_format.replace(
			/yyyy|yy|mmmm|mmm|mm|m|dd|d/gi,
			(token) => tokens[token.toLowerCase()]
		);
	}
	return intlDate(date, locale, options ?? { year: "numeric", month: "short", day: "numeric" });
}

function stamp(asOf, formats, locale) {
	if (!asOf?.at) return "";
	const wallTime = new Date(asOf.at + "Z");
	if (Number.isNaN(wallTime.getTime())) return "";
	const time = intlDate(wallTime, locale, {
		hour: "2-digit",
		minute: "2-digit",
		hourCycle: /h/.test(formats?.time_format ?? "") ? "h12" : "h23",
	});
	if (asOf.is_today) return time;
	return __("{0}, {1}", [reportDate(asOf.at.slice(0, 10), false, locale), time]);
}

function reportDate(value, year, locale) {
	const date = parseDay(value);
	if (!date) return "";
	const parts = dateFormat(locale, {
		timeZone: "UTC",
		calendar: "gregory",
		day: "numeric",
		month: "short",
		year: "numeric",
	}).formatToParts(date);
	const part = (type) => parts.find((item) => item.type === type)?.value;
	return year
		? __("{0} {1} {2}", [part("day"), part("month"), part("year")])
		: __("{0} {1}", [part("day"), part("month")]);
}

function intlDate(date, locale, options) {
	return dateFormat(locale, { ...options, timeZone: "UTC", calendar: "gregory" }).format(date);
}

function firstLocale(chain = ["en"]) {
	for (const tag of chain) {
		try {
			const [locale] = Intl.NumberFormat.supportedLocalesOf(tag);
			if (locale) return locale;
		} catch {
			// A Frappe language code can contain a locale that Intl does not accept.
		}
	}
	return "en";
}
