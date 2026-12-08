// A template routine's "when" in plain words. The template API sends the routine's trigger
// ({type, cron, event_doctype, event}) and, today, no ready sentence. So: the server's own words
// win when a trigger carries them (`when`, as agentRoutineWhen.js reads them), and otherwise the
// schedule is said here in the SAME words as jarvis/agents/schedule_text.py (the routine card's).
// This is a copy of that table's wording, pinned by agentTemplateWhen.spec.js to the same
// sentences as SCHEDULE_WORDS in jarvis/tests/test_agents_builder.py. A server-written `when` on
// each template routine would remove it. Not copied: the 24-hour clock of a site that chose it and
// the "(time zone)" suffix; this copy always reads 12-hour and names no zone.

const CUSTOM = "On a custom schedule";
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const NUMBER = /^\d{1,2}$/;
const DAY_LIST = /^[0-7](,[0-7])+$/;
const STEP = /^\*\/(\d{1,2})$/;
const EVENT_WORDS = {
	after_insert: "created",
	on_update: "saved",
	on_submit: "submitted",
	on_cancel: "cancelled",
};

const inRange = (field, top) => NUMBER.test(field) && Number(field) <= top;

function ordinal(n) {
	if (n % 100 > 10 && n % 100 < 14) return `${n}th`;
	return `${n}${{ 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th"}`;
}

function clock(hour, minute) {
	return `${hour % 12 || 12}:${String(minute).padStart(2, "0")} ${hour < 12 ? "AM" : "PM"}`;
}

function describe(f) {
	const [minute, hour, dom, month, dow] = f;
	const rest = [dom, month, dow];
	const allStar = (xs) => xs.every((x) => x === "*");
	if (allStar(f)) return "Every minute";
	let step = STEP.exec(minute);
	if (step && allStar(f.slice(1))) {
		const n = Number(step[1]);
		return n >= 2 && n <= 59 ? `Every ${n} minutes` : null;
	}
	if (!inRange(minute, 59)) return null;
	if (hour === "*" && allStar(rest) && minute === "0") return "Every hour";
	step = STEP.exec(hour);
	if (step && minute === "0" && allStar(rest)) {
		const n = Number(step[1]);
		return n >= 2 && n <= 23 ? `Every ${n} hours` : null;
	}
	if (!inRange(hour, 23)) return null;
	const at = clock(Number(hour), Number(minute));
	if (month !== "*") return null;
	if (dom === "*") {
		if (dow === "*") return `Every day at ${at}`;
		if (dow === "1-5") return `Every weekday at ${at}`;
		if (inRange(dow, 7)) return `Every ${DAYS[Number(dow) % 7]} at ${at}`;
		if (DAY_LIST.test(dow)) {
			const names = dow.split(",").map((d) => DAYS[Number(d) % 7]);
			if (new Set(names).size === names.length) {
				return `Every ${names.slice(0, -1).join(", ")} and ${
					names[names.length - 1]
				} at ${at}`;
			}
		}
		return null;
	}
	if (dow === "*" && inRange(dom, 31) && Number(dom) >= 1) {
		return `On the ${ordinal(Number(dom))} of every month at ${at}`;
	}
	return null;
}

// A five field cron in plain words; "On a custom schedule" when it cannot be said.
export function cronWords(cron) {
	const fields = String(cron || "")
		.split(/\s+/)
		.filter(Boolean);
	return (fields.length === 5 && describe(fields)) || CUSTOM;
}

export function templateRoutineWhen(routine) {
	const t = (routine && routine.trigger) || {};
	if (t.when) return t.when;
	if (t.type === "schedule") return cronWords(t.cron);
	if (t.type === "document_event" && t.event_doctype) {
		return `When a ${t.event_doctype} is ${EVENT_WORDS[t.event] || "saved"}`;
	}
	return "When you run it";
}
