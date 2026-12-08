// Stand-in for the nine methods, using the contract fixtures (section 13).
// The API client loads the stub only when import.meta.env.DEV is true and VITE_PCAL_V2_STUB === "1".
// In frontend/, run `VITE_PCAL_V2_STUB=1 npx vite`, or set `VITE_PCAL_V2_STUB=1` in frontend/.env.local.
import fixtures from "./paymentCalendarV2Fixtures.json";
import { createListStub } from "./paymentCalendarV2ListStub.js";
import { addDays, addMonths } from "@/lib/paymentCalendar/dates";

const defaults = {
	list_companies: "F01",
	get_context: "F02",
	get_preferences: "F06",
	set_preferences: "F08",
	get_overview: "F10",
};
const groups = [
	{ get_context: "F03", get_overview: "F15", get_calendar: "F26" },
	{ get_context: "F04", get_overview: "F16", get_calendar: "F27" },
	{ get_overview: "F11", get_calendar: "F25", get_list: "F46" },
	{ get_overview: "F12", get_calendar: "F25", get_list: "F46" },
	{ get_overview: "F13", get_calendar: "F23", get_list: "F45" },
	{ get_overview: "F13", get_calendar: "F24", get_list: "F45" },
	{ get_overview: "F14", get_calendar: "F20" },
	{ get_overview: "F17", get_calendar: "F29" },
];
const postingFixtures = ["F21", "F22", "F28", "F29", "F31", "F32"];
const journalEntryFixtures = ["F19", "F32", "F33"];
const pageErrors = ["F60", "F61", "F62", "F65", "F66"];
const listErrors = [...pageErrors, "F68", "F69"];
const exportErrors = [...listErrors, "F64", "F67"];
const lists = createListStub(expandFixture);

// The fixture the URL asks for (?pcal_stub=F27); the contract also names ?pcalStub.
function selectedFixture() {
	const params = new URLSearchParams(window.location.search);
	return (params.get("pcal_stub") ?? params.get("pcalStub") ?? "").toUpperCase();
}

export function stubRequest(method, args = {}, selected = selectedFixture()) {
	if (pageErrors.includes(selected) && ["get_overview", "get_calendar"].includes(method))
		return expandFixture(selected);

	const related = groups.find((group) => Object.values(group).includes(selected));
	const company =
		args.company && expandFixture("F01").data.rows.find((row) => row.name === args.company);
	const currency = company?.currency ?? "INR";
	switch (method) {
		case "list_companies": {
			const result = expandFixture(defaults[method]);
			const query = (args.txt ?? "").toLowerCase();
			result.data.rows = result.data.rows.filter((row) =>
				row.name.toLowerCase().includes(query)
			);
			return result;
		}
		case "get_context": {
			const id = related?.get_context ?? defaults[method];
			const result = expandFixture(id);
			if (selected === "F05" || currency !== "INR") {
				merge(result.data, expandFixture("F05").data);
			}
			if (company) result.data.company = company;
			return result;
		}
		case "get_preferences": {
			const result = expandFixture(selected === "F07" ? selected : defaults[method]);
			if (postingFixtures.includes(selected)) result.data.view = "posting";
			return result;
		}
		case "set_preferences":
			return { ...expandFixture(defaults[method]), data: { ...args } };
		case "get_overview":
			return readFixture(
				overviewFixture(selected, related) ?? defaults[method],
				args,
				currency
			);
		case "get_calendar":
			return calendarFixture(calendarId(selected, related, args), args, currency);
		case "get_list":
			return listResponse(args, selected, currency);
		case "export_list":
			if (exportErrors.includes(selected)) return expandFixture(selected);
			return (
				listRefusal(args, selected, currency) ??
				lists.startExport(args, lists.listSample(args, pinnedList(selected)), selected)
			);
		case "get_export_status":
			return lists.exportStatus(selected, args.export_id);
	}
}

// The fixture a page read answers with: the one the URL names, or the one of its group.
function overviewFixture(selected, related) {
	if (journalEntryFixtures.includes(selected)) return "F19";
	const number = Number(selected.slice(1));
	return number >= 10 && number <= 18 ? selected : related?.get_overview;
}

function calendarId(selected, related, args) {
	if (journalEntryFixtures.includes(selected)) return args.view === "posting" ? "F32" : "F33";
	const number = Number(selected.slice(1));
	return number >= 20 && number <= 31 ? selected : related?.get_calendar;
}

export function expandFixture(id) {
	const fixture = fixtures[id];
	if (!fixture.$base) return structuredClone(fixture);
	const result = merge(expandFixture(fixture.$base), fixture.$merge ?? {});
	for (const [path, value] of Object.entries(fixture.$set ?? {})) {
		const keys = path.split(".");
		const key = keys.pop();
		const parent = keys.reduce((object, part) => object[part], result);
		parent[key] = structuredClone(value);
	}
	for (const [key, patch] of Object.entries(fixture.$map ?? {})) {
		result.data[key] = result.data[key].map((row) => merge(row, patch));
	}
	return result;
}

function calendarFixture(id, args, currency) {
	const isPosting = args.view === "posting";
	const defaultId = isPosting ? "F21" : "F20";
	if (id === "F27" && isPosting) id = defaultId;
	const result = readFixture(id ?? defaultId, args, currency);
	const { data } = result;
	const sourceMonth = data.period.from.slice(0, 7);
	const requestedEnd = addDays(addMonths(args.ym, 1) + "-01", -1);
	const length = Number(requestedEnd.slice(-2));
	if (data.days && args.ym !== sourceMonth) {
		// Copy supplied amounts only. Use the empty fixture for a shorter month
		// when moving the book would drop a day from the server's totals.
		if (
			!id &&
			(length < data.days.length || ![2026, 2027].includes(Number(args.ym.slice(0, 4))))
		) {
			return calendarFixture("F30", args, currency);
		}
		const zeroDay = fixtures.F30.data.days[0];
		const blank = data.is_empty ? data.days[0] : structuredClone(zeroDay);
		for (const side of ["payable", "receivable"]) {
			if (!data.month[side] || data.month[side].count == null) {
				blank[side] = data.month[side];
				blank.difference = { net: null, grand: null };
			} else if (data.open_state === "preparing" || data.month[side].outstanding == null) {
				Object.assign(blank[side], { outstanding: null, updating: null });
			}
		}
		data.days = Array.from({ length }, (_, index) => ({
			...(data.days[index] ?? blank),
			date: addDays(args.ym + "-01", index),
		}));
	}
	data.period = { from: args.ym + "-01", to: requestedEnd };
	return result;
}

function readFixture(id, args, currency) {
	const result = expandFixture(id);
	const { data } = result;
	for (const key of ["company", "view", "ym", "kind", "side", "date", "bucket"]) {
		if (args[key] && key in data) data[key] = args[key];
	}
	if ("currency" in data) data.currency = currency;
	return result;
}

// A list the server refuses (contract 4.3): its side is forbidden, or the page fixture masks its set.
function listRefusal(args, selected, currency) {
	const related = groups.find((group) => Object.values(group).includes(selected));
	if (args.kind === "day" || args.kind === "month") {
		const id = calendarId(selected, related, args);
		if (!id) return null;
		const ym = args.ym || args.date?.slice(0, 7);
		const { data } = calendarFixture(id, { ...args, ym }, currency);
		if (data.access[args.side]?.status === "forbidden") return expandFixture("F68");
		if (data.month?.[args.side]?.count === null) return expandFixture("F69");
		return null;
	}
	const id = overviewFixture(selected, related);
	if (!id) return null;
	const { data } = expandFixture(id);
	if (data.access[args.side]?.status === "forbidden") return expandFixture("F68");
	const figures =
		args.kind === "overdue_and_today"
			? data.cards?.[args.side]?.total
			: data.outstanding?.[args.side]?.[
					args.kind === "adjustments" ? "adjustments" : args.bucket
			  ]?.count;
	return figures === null ? expandFixture("F69") : null;
}

// The list fixture the URL names, or the one that belongs to the page fixture (F45, F46).
function pinnedList(selected) {
	if (/^F4\d$/.test(selected)) return selected;
	return groups.find((group) => Object.values(group).includes(selected))?.get_list;
}

function listResponse(args, selected, currency) {
	if (listErrors.includes(selected) || (selected === "F63" && args.cursor))
		return expandFixture(selected);
	const pinned = pinnedList(selected);
	const refused = pinned ? null : listRefusal(args, selected, currency);
	if (refused) return refused;
	return lists.pageList(lists.listSample(args, pinned), args, pinned);
}

function merge(target, patch) {
	for (const [key, value] of Object.entries(patch)) {
		const previous = target[key];
		target[key] =
			isObject(value) && isObject(previous)
				? merge(previous, value)
				: structuredClone(value);
	}
	return target;
}

function isObject(value) {
	return value != null && typeof value === "object" && !Array.isArray(value);
}
