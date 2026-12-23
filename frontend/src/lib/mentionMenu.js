// The composer's "/" and "@" menus: what each row shows. Inserting uses `value`,
// which stays the raw id (tool name, skill name, DocType, user email).
import { STEP_LABELS } from "./toolLabels.js";

export const SECTION_TITLES = {
	agent: "Agents",
	skill: "Skills",
	tool: "Actions",
	doctype: "DocTypes",
};

// "add_comment" -> "Add comment"
export function humanise(id) {
	const words = String(id || "")
		.replace(/^jarvis__/, "")
		.replace(/[_-]+/g, " ")
		.trim();
	return words ? words.charAt(0).toUpperCase() + words.slice(1) : "";
}

// First sentence of a description, capped, for the one help line.
export function helpLine(text) {
	const t = String(text || "")
		.replace(/\s+/g, " ")
		.trim();
	if (!t) return "";
	const first = t.split(/(?<=[.!?])\s/)[0].replace(/\.$/, "");
	return first.length > 70 ? first.slice(0, 69).trimEnd() + "…" : first;
}

// A tool is its id (string), {name, description}, or a menu row {name, label, help}
// from the server. A menu row's own label and help win; else plain words come from
// the existing step labels, else the id made readable.
export function toolItem(t) {
	const name = typeof t === "string" ? t : t.name;
	const id = String(name).replace(/^jarvis__/, "");
	const known = Object.prototype.hasOwnProperty.call(STEP_LABELS, id);
	const own = typeof t === "string" ? "" : String(t.label || "").trim();
	return {
		value: name,
		sub: "tool",
		label: own || (known ? STEP_LABELS[id] : humanise(id)),
		help: typeof t === "string" ? "" : t.help ? String(t.help) : helpLine(t.description),
	};
}

export function skillItem(s) {
	return {
		value: s.skill_name,
		sub: "skill",
		label: humanise(s.skill_name),
		help: helpLine(s.description),
	};
}

export function doctypeItem(x) {
	return { value: x.value, sub: "doctype", label: x.value, help: "" };
}

// Full name first, email second. Frappe's link search puts the name in
// `description`; with none, the email is the only line.
export function userItem(x) {
	const name = String(x.description || "").trim();
	return {
		value: x.value,
		sub: "user",
		label: name && name !== x.value ? name : x.value,
		help: name && name !== x.value ? x.value : "",
	};
}

// A teammate of the open agent: {name, good_at} from the server.
export function agentItem(t) {
	return { value: t.name, sub: "agent", label: t.name, help: helpLine(t.good_at) };
}

// The "@" rows: the teammates matching what is typed (agent threads only), then the people.
export function atItems(teammates, users, query) {
	const q = String(query || "").toLowerCase();
	const agents = (teammates || []).filter((t) => t.name.toLowerCase().includes(q));
	return [...agents.map(agentItem), ...(users || []).map(userItem)];
}

// Heading shown above row `i`: only when its kind differs from the row before.
export function sectionAt(items, i) {
	// People have no heading of their own; under the agents they need one.
	if (items[i]?.sub === "user") return items[i - 1]?.sub === "agent" ? "Users" : "";
	if (!items[i] || !SECTION_TITLES[items[i].sub]) return "";
	return i === 0 || items[i - 1].sub !== items[i].sub ? SECTION_TITLES[items[i].sub] : "";
}
