// The words of an approval card (every confirmation that is not a draft card and not a sensitive
// change): its title, the name of the main button, what Cancel is called, the one grey line under
// the title, and whether it is a "can't undo" card. Pure: no Vue, relative imports only.
//
// approvalViewOf(card, { tool, summary }) never throws. A kind it cannot name falls back to
// "Confirm" (no tick), which is the only place that word is used.
import { plainToolLabel } from "./actionSummary.js";

// "Sales Invoice" -> "invoice": the short noun the delete button uses.
function shortNoun(doctype) {
	const words = String(doctype || "").trim().split(/\s+/);
	return (words[words.length - 1] || "record").toLowerCase();
}

function plural(doctype, n) {
	const d = doctype || "record";
	return n === 1 ? d : /s$/i.test(d) ? d : /y$/i.test(d) ? d.replace(/y$/i, "ies") : d + "s";
}

const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : "");

// Always plain "Pay". The card has no server-checked amount, and the agent's own line
// (agent_says) is model text: an amount taken from it must never sit on the button the person
// presses. It stays in the "The agent says" caption only.
export function payLabel() {
	return "Pay";
}

function verbView(card) {
	const dt = card.doctype || "record";
	const n = card.count || 1;
	const verb = String(card.verb || "").toLowerCase();
	const subject = n > 1 ? `${n} ${plural(dt, n)}` : dt;
	if (verb === "delete") {
		return {
			title: `Delete ${subject}`,
			primary: n > 1 ? `Delete ${n} ${plural(shortNoun(dt), n)}` : `Delete ${shortNoun(dt)}`,
			note: "This can't be undone.",
			danger: true,
		};
	}
	if (verb === "cancel") {
		return {
			title: `Cancel ${subject}`,
			primary: n > 1 ? `Cancel ${n} ${plural(dt, n)}` : `Cancel ${dt}`,
			ghost: "Keep it",
			note: "ERPNext reverses its ledger entries.",
			danger: true,
		};
	}
	if (!verb) return { title: `Run on ${subject}`, primary: "Run" };
	return { title: `${cap(verb)} ${subject}`, primary: cap(verb) };
}

function kindView(card) {
	const n = card.count || 1;
	switch (card.kind) {
		case "create":
			return { title: `Create ${card.doctype || "record"}`, primary: "Create" };
		case "update":
			return { title: `Update ${card.doctype || "record"}`, primary: "Update" };
		case "bulk_update":
			return {
				title: `Update ${n} ${plural(card.doctype, n)}`,
				primary: "Update",
			};
		case "batch_create":
			return { title: `Create ${n} record${n === 1 ? "" : "s"}`, primary: "Create" };
		case "verb":
			return verbView(card);
		case "email":
			return { title: "Send email", primary: "Send email" };
		case "bulk_email":
			return { title: `Send ${n} email${n === 1 ? "" : "s"}`, primary: "Send emails" };
		case "share":
			return {
				title: `Share ${n > 1 ? `${n} ${plural(card.doctype, n)}` : card.doctype || "record"}`,
				primary: "Share",
			};
		case "assign":
			return {
				title: `Assign ${n > 1 ? `${n} ${plural(card.doctype, n)}` : card.doctype || "record"}`,
				primary: "Assign",
			};
		case "skill":
			return { title: "Create skill", primary: "Create" };
		case "wiki":
			return { title: "Update wiki", primary: "Update" };
		case "import":
			return { title: "Import records", primary: "Import" };
		case "schedule":
			return { title: "Run once", primary: "Run" };
		case "method":
			return { title: "Run method", primary: "Run" };
		case "agent":
			return card.action === "update"
				? { title: "Update agent", primary: "Update" }
				: { title: "Create agent", primary: "Create" };
		case "routine":
			return card.action === "update"
				? { title: "Change routine", primary: "Save" }
				: { title: "Save routine", primary: "Save" };
		case "template":
			return card.action === "update"
				? { title: "Save new version", primary: "Save" }
				: { title: "Save as template", primary: "Save" };
		case "login_request":
		case "login_consent":
			return {
				title: card.host ? `Sign in to ${card.host}` : "Sign in",
				primary: "Sign in",
				cancel: "Not now",
			};
		case "pay_approval":
			return {
				title: card.host ? `Pay on ${card.host}` : "Pay",
				primary: payLabel(card),
				cancel: "Not now",
			};
		case "change":
			return { title: card.headline || "Make this change", primary: "Confirm" };
		default:
			return null;
	}
}

// How many OTHER steps "Approve all" covers: the plan's steps minus the one this card asks about.
export function approveAllCount(card) {
	const steps = card && card.plan && card.plan.steps;
	return Array.isArray(steps) ? Math.max(0, steps.length - 1) : 0;
}

export function approvalViewOf(card, { tool = "", summary = "" } = {}) {
	const known = card ? kindView(card) : null;
	const base = known || {
		title: plainToolLabel(tool) || summary || "Confirm this action",
		primary: "Confirm",
	};
	const view = {
		title: base.title,
		primary: base.primary,
		ghost: base.ghost || "",
		cancel: base.cancel || "Cancel",
		note: base.note || "",
		danger: !!base.danger,
		approveRun: false,
		approveAll: "",
		runNote: "",
	};
	if (card && card.approve_run) {
		const total = approveAllCount(card);
		view.approveRun = true;
		view.primary = "Approve";
		view.approveAll = total > 0 ? `Approve all ${total}` : "Approve all";
		view.runNote =
			total > 0
				? `Approve all runs the other ${total} step${total === 1 ? "" : "s"} without asking. Delete and cancel still ask.`
				: "Approve all runs the rest of this request without asking. Delete and cancel still ask.";
		view.danger = false;
		view.note = "";
	}
	return view;
}
