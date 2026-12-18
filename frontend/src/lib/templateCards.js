// What the Templates page says about a template card (the server's TemplateCard). Pure words, no
// calls. "Aerele" never shows: a template that ships with the app is "Ready-made".

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

export const isReadyMade = (t) => t.origin === "Aerele";

// The grey line under the name: Ready-made, Yours, or Shared by <full name>.
export function makerLine(t) {
	if (isReadyMade(t)) return "Ready-made";
	if (t.mine) return "Yours";
	return t.by ? `Shared by ${t.by}` : "Shared with you";
}

// "4 routines · 1 stack · Asks 1 question": singular for one, a part with none is left out.
export function metaLine(t) {
	const c = t.counts || {};
	const parts = [];
	if (c.routines) parts.push(plural(c.routines, "routine", "routines"));
	if (c.stacks) parts.push(plural(c.stacks, "stack", "stacks"));
	if (c.questions) parts.push(`Asks ${plural(c.questions, "question", "questions")}`);
	return parts.join(" · ");
}

// filter: "all" | "ready" | "company" (everything that is not ready-made: yours and shared with you)
export function filterTemplates(list, filter, query) {
	const q = (query || "").trim().toLowerCase();
	return list.filter((t) => {
		if (filter === "ready" && !isReadyMade(t)) return false;
		if (filter === "company" && isReadyMade(t)) return false;
		return !q || `${t.template_name} ${t.summary || ""}`.toLowerCase().includes(q);
	});
}

// A stack id ("aerele.stock-control") as a readable name ("Stock control stack").
export function stackName(id) {
	const slug = String(id || "").split(".").pop().replace(/[-_]+/g, " ").trim();
	return slug ? `${slug.charAt(0).toUpperCase()}${slug.slice(1)} stack` : "Stack";
}
