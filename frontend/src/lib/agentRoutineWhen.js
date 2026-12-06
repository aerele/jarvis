// "When" of a routine in plain words. The server writes it for every kind (RoutineDTO.trigger.when),
// so there is no table here to keep in step with the server's. A routine from an older server has
// no `when`: its schedule text, else "When you run it".
export function routineWhen(routine) {
	const t = (routine && routine.trigger) || {};
	return t.when || t.schedule_text || "When you run it";
}
