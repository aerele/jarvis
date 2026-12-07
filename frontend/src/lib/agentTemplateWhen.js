// A template routine's "when" in plain words. The template API sends the routine's trigger
// ({type, cron, event_doctype, event}) and no ready sentence, so the words are made here.
// The schedule reuses the macro schedule reader, which only reads a cron under a frequency:
// try each one and keep the first that reads as a preset (so the form's own words are used).
import { cronListLabel } from "@/lib/macroCron";

const EVENT_WORDS = {
	after_insert: "created",
	on_update: "saved",
	on_submit: "submitted",
	on_cancel: "cancelled",
};

function scheduleWords(cron) {
	for (const f of ["daily", "weekly", "monthly", "hourly"]) {
		try {
			const label = cronListLabel({ schedule_cron: cron, schedule_frequency: f });
			if (label && !label.startsWith("Custom")) return label;
		} catch {
			// not a cron the reader knows: fall through to the plain line
		}
	}
	return cron ? `On a schedule: ${cron}` : "On a schedule";
}

export function templateRoutineWhen(routine) {
	const t = (routine && routine.trigger) || {};
	if (t.type === "schedule") return scheduleWords(t.cron);
	if (t.type === "document_event" && t.event_doctype) {
		return `When a ${t.event_doctype} is ${EVENT_WORDS[t.event] || "saved"}`;
	}
	return "When you run it";
}
