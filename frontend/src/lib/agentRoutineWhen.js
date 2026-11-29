// "When" of a routine in plain words, from RoutineDTO.trigger. Plain function so a node test
// can load it. Anything it cannot say simply is "On a schedule".
const DAYS = ["Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays"];

function clock(h, m) {
	const hour = Number(h);
	const min = String(m).padStart(2, "0");
	return `${hour % 12 || 12}:${min} ${hour < 12 ? "am" : "pm"}`;
}

export function routineWhen(routine) {
	const t = (routine && routine.trigger) || {};
	if (t.type === "manual" || !t.type) return "When you run it";
	if (t.type === "document_event") return "When a record changes";
	if (t.type === "schedule" || t.cron) {
		const f = String(t.cron || "")
			.trim()
			.split(/\s+/);
		if (f.length === 5 && /^\d+$/.test(f[0]) && /^\d+$/.test(f[1])) {
			const at = clock(f[1], f[0]);
			if (f[2] === "*" && f[3] === "*" && f[4] === "*") return `Every day at ${at}`;
			if (f[2] === "*" && f[3] === "*" && f[4] === "1-5") return `Weekdays at ${at}`;
			if (f[2] === "*" && f[3] === "*" && /^[0-6]$/.test(f[4]))
				return `${DAYS[Number(f[4])]} at ${at}`;
		}
		return "On a schedule";
	}
	return "On a schedule";
}
