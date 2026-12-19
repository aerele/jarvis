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

// The ERPNext modules, in the order their pills show.
export const MODULES = [
	"Accounts",
	"Selling",
	"Buying",
	"Stock",
	"Manufacturing",
	"Projects",
	"CRM",
	"Support",
	"HR",
	"Assets",
];

// The pills: All, Your templates (made in this company: yours and shared with you), then one pill
// per module that has at least one template.
export function filterButtons(list) {
	const have = new Set(list.map((t) => t.module).filter(Boolean));
	return [
		{ label: "All", value: "all" },
		{ label: "Your templates", value: "mine" },
		...MODULES.filter((m) => have.has(m)).map((m) => ({ label: m, value: m })),
	];
}

// filter: "all" | "mine" (everything that is not ready-made) | a module name
export function filterTemplates(list, filter, query) {
	const q = (query || "").trim().toLowerCase();
	return list.filter((t) => {
		if (filter === "mine" && isReadyMade(t)) return false;
		if (filter !== "all" && filter !== "mine" && t.module !== filter) return false;
		return !q || `${t.template_name} ${t.summary || ""}`.toLowerCase().includes(q);
	});
}

// A stack id ("aerele.stock-control") as a readable name ("Stock control").
export function stackName(id) {
	const slug = String(id || "")
		.split(".")
		.pop()
		.replace(/[-_]+/g, " ")
		.trim();
	return slug ? `${slug.charAt(0).toUpperCase()}${slug.slice(1)}` : "Stack";
}
