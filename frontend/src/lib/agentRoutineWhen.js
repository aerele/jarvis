// "When" of a routine in plain words, from RoutineDTO.trigger. Plain functions so a node test
// can load it. The schedule table is the same as jarvis/agents/schedule_text.py; keep them equal.
// Anything it cannot say is "On a custom schedule" (the raw text belongs on a smaller second line).
export const CUSTOM_SCHEDULE = "On a custom schedule";
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const SAME_ZONE = { "Asia/Calcutta": "Asia/Kolkata" };

export function clock(h, m, hour12 = true) {
	const hour = Number(h);
	const min = String(m).padStart(2, "0");
	if (!hour12) return `${String(hour).padStart(2, "0")}:${min}`;
	return `${hour % 12 || 12}:${min} ${hour < 12 ? "AM" : "PM"}`;
}

function ordinal(n) {
	if (n % 100 > 10 && n % 100 < 14) return `${n}th`;
	return `${n}${{ 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th"}`;
}

const inRange = (v, top) => /^\d{1,2}$/.test(v) && Number(v) <= top;

function describe(f, hour12) {
	const [min, hour, dom, month, dow] = f;
	if (f.every((x) => x === "*")) return "Every minute";
	const restStar = f.slice(1).every((x) => x === "*");
	let step = /^\*\/(\d{1,2})$/.exec(min);
	if (step && restStar) {
		const n = Number(step[1]);
		return n >= 2 && n <= 59 ? `Every ${n} minutes` : null;
	}
	if (!inRange(min, 59)) return null;
	const dayStars = dom === "*" && month === "*" && dow === "*";
	if (hour === "*" && dayStars && min === "0") return "Every hour";
	step = /^\*\/(\d{1,2})$/.exec(hour);
	if (step && min === "0" && dayStars) {
		const n = Number(step[1]);
		return n >= 2 && n <= 23 ? `Every ${n} hours` : null;
	}
	if (!inRange(hour, 23) || month !== "*") return null;
	const at = clock(hour, min, hour12);
	if (dom === "*") {
		if (dow === "*") return `Every day at ${at}`;
		if (dow === "1-5") return `Every weekday at ${at}`;
		if (inRange(dow, 7)) return `Every ${DAYS[Number(dow) % 7]} at ${at}`;
		return null;
	}
	if (dow === "*" && inRange(dom, 31) && Number(dom) >= 1) {
		return `On the ${ordinal(Number(dom))} of every month at ${at}`;
	}
	return null;
}

function offsetOf(tz) {
	const part = new Intl.DateTimeFormat("en-US", { timeZone: tz, timeZoneName: "longOffset" })
		.formatToParts(new Date())
		.find((p) => p.type === "timeZoneName");
	return part ? part.value : tz;
}

export function sameZone(a, b) {
	a = SAME_ZONE[a] || a;
	b = SAME_ZONE[b] || b;
	if (a === b) return true;
	try {
		return offsetOf(a) === offsetOf(b);
	} catch (e) {
		return false;
	}
}

export function ownTimezone() {
	try {
		return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
	} catch (e) {
		return "";
	}
}

// {text, custom} for a cron text. tz is the routine's zone, ownTz the person's (the time zone is
// named only when they differ); hour12 false reads 24-hour.
export function describeSchedule(cron, { tz, ownTz, hour12 = true } = {}) {
	const f = String(cron || "")
		.trim()
		.split(/\s+/);
	const text = f.length === 5 ? describe(f, hour12) : null;
	if (!text) return { text: CUSTOM_SCHEDULE, custom: true };
	const clockBased = /^\d{1,2}$/.test(f[1]);
	if (clockBased && tz && ownTz && !sameZone(tz, ownTz))
		return { text: `${text} (${tz})`, custom: false };
	return { text, custom: false };
}

export function routineWhen(routine, { hour12 = true } = {}) {
	const t = (routine && routine.trigger) || {};
	if (t.type === "manual" || !t.type) return "When you run it";
	if (t.type === "document_event") return "When a record changes";
	// The server writes the words in the site's own clock; the table here is the fallback.
	if (t.schedule_text) return t.schedule_text;
	return describeSchedule(t.cron, { tz: t.timezone, ownTz: ownTimezone(), hour12 }).text;
}
