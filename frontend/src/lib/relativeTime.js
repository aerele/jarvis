// The time under a message: "Just now", "5 minutes ago", "1 hour ago", "Yesterday", then
// "16 Dec" (with the year when it is not this year). Pure: epoch ms in, text out.

const MONTHS = [
	"Jan",
	"Feb",
	"Mar",
	"Apr",
	"May",
	"Jun",
	"Jul",
	"Aug",
	"Sep",
	"Oct",
	"Nov",
	"Dec",
];
const MIN = 60 * 1000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;

const dayStart = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

/**
 * @param {number|null} ms  when the message was sent (epoch ms)
 * @param {number} now      the clock (epoch ms)
 * @returns {string} "" when there is no time
 */
export function relativeTime(ms, now = Date.now()) {
	if (!ms || !Number.isFinite(ms)) return "";
	const diff = now - ms;
	if (diff < MIN) return "Just now"; // also a clock a little ahead of the server
	if (diff < HOUR) {
		const n = Math.floor(diff / MIN);
		return n === 1 ? "1 minute ago" : `${n} minutes ago`;
	}
	if (diff < DAY) {
		const n = Math.floor(diff / HOUR);
		return n === 1 ? "1 hour ago" : `${n} hours ago`;
	}
	const then = new Date(ms);
	const today = new Date(now);
	const days = Math.round((dayStart(today) - dayStart(then)) / DAY);
	if (days === 1) return "Yesterday";
	const base = `${then.getDate()} ${MONTHS[then.getMonth()]}`;
	return then.getFullYear() === today.getFullYear() ? base : `${base} ${then.getFullYear()}`;
}
