import { addDays, addMonths } from "@/lib/paymentCalendar/dates";

const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const EMPTY_MONTH = "0000-00";

export const DISPLAYS = ["month", "week", "list"];

export function isMonth(value) {
	return (
		typeof value === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(value) && value > EMPTY_MONTH
	);
}

export function weekday(date) {
	return new Date(date + "T12:00:00Z").getUTCDay();
}

export function weekDates(date, firstWeekday) {
	const day = weekday(date);
	if (Number.isNaN(day)) return [];
	const first = Math.max(0, WEEKDAYS.indexOf(firstWeekday || "Monday"));
	const offset = (day - first + 7) % 7;
	return Array.from({ length: 7 }, (_, index) => addDays(date, index - offset));
}

export function monthDates(month, firstWeekday) {
	if (!isMonth(month)) return [];
	const start = weekDates(month + "-01", firstWeekday)[0];
	const end = weekDates(addDays(addMonths(month, 1) + "-01", -1), firstWeekday).at(-1);
	const days = [];
	for (let date = start; date && date <= end; date = addDays(date, 1)) days.push(date);
	return days;
}

export function withinMonth(month, nav) {
	return (
		isMonth(month) &&
		(!nav?.min_ym || month >= nav.min_ym) &&
		(!nav?.max_ym || month <= nav.max_ym)
	);
}

export function clampMonth(month, nav) {
	if (nav?.min_ym && month < nav.min_ym) return nav.min_ym;
	if (nav?.max_ym && month > nav.max_ym) return nav.max_ym;
	return month;
}
