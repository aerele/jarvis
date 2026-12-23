// The words of an approval card (every confirmation that is not a draft card and not a sensitive
// change): its title, the name of the main button, what Cancel is called, the one grey line under
// the title, and whether it is a "can't undo" card. Pure: no Vue, relative imports only.
//
// approvalViewOf(card, { tool, summary }) never throws. A kind it cannot name falls back to
// "Confirm" (no tick), which is the only place that word is used.
import { docUrl, personError, plainToolLabel } from "./actionSummary.js";

// "Sales Invoice" -> "invoice": the short noun the delete button uses.
function shortNoun(doctype) {
	const words = String(doctype || "")
		.trim()
		.split(/\s+/);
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

// A merge whose checks include a failure says so on the button.
function connectorPrimary(card) {
	const failed = Number(card.merge && card.merge.checks && card.merge.checks.failed) || 0;
	if (card.action === "merge_pull_request" && failed > 0) return "Merge anyway";
	return String(card.confirm_label || "").trim() || "Confirm";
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
				title: `Share ${
					n > 1 ? `${n} ${plural(card.doctype, n)}` : card.doctype || "record"
				}`,
				primary: "Share",
			};
		case "assign":
			return {
				title: `Assign ${
					n > 1 ? `${n} ${plural(card.doctype, n)}` : card.doctype || "record"
				}`,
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
			// A new routine is only proposed: its card carries Review steps in the body.
			if (card.action === "propose")
				return { title: card.title || "New routine", primary: "Review steps" };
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
		case "connector_write":
			return {
				title: String(card.title || "").trim() || "Change in a connected app",
				primary: connectorPrimary(card),
				danger: card.action === "delete_file",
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

// A card whose own buttons sit in its body (pay, sign in, a new routine's Review steps): the shell
// draws no Confirm for it.
export function carriesOwnButtons(card) {
	if (!card) return false;
	if (card.kind === "routine") return card.action === "propose";
	return ["login_request", "login_consent", "pay_approval"].includes(card.kind);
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
		phases: phasesOf(card),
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
				? `Approve all runs the other ${total} step${
						total === 1 ? "" : "s"
				  } without asking. Delete and cancel still ask.`
				: "Approve all runs the rest of this request without asking. Delete and cancel still ask.";
		view.danger = false;
		view.note = "";
		view.phases = {
			...view.phases,
			working: "Approving…",
			done: total > 0 ? `Approved all ${total} steps` : "Approved all steps",
		};
	}
	return view;
}

// ---- what the card says after the click (A6) -------------------------------------------------
// phasesOf(card) -> { working, done, failed, cancelled, nothing }
//   working    the main button while the call runs ("Sending…")
//   done       the past-tense title ("Email sent")
//   failed     the title of a failure ("Couldn't send the email")
//   cancelled  the title after Cancel ("Email cancelled")
//   nothing    the grey footer of a cancelled card ("Nothing was sent.")
// Pure; every string here is fixed text, never taken from the card's own free text.
const lc = (s) => String(s || "record");

function phasesOfVerb(card) {
	const dt = lc(card.doctype);
	const n = card.count || 1;
	const subject = n > 1 ? `${n} ${plural(dt, n)}` : dt;
	switch (String(card.verb || "").toLowerCase()) {
		case "delete":
			return {
				working: "Deleting…",
				done: `${subject} deleted`,
				failed: `delete ${subject}`,
				cancelled: `${subject} kept`,
				nothing: "Nothing was changed.",
			};
		case "cancel":
			return {
				working: "Cancelling…",
				done: `${subject} cancelled`,
				failed: `cancel ${subject}`,
				cancelled: `${subject} kept`,
				nothing: "Nothing was changed.",
			};
		case "submit":
			return {
				working: "Submitting…",
				done: `${subject} submitted`,
				failed: `submit ${subject}`,
			};
		case "amend":
			return {
				working: "Amending…",
				done: `${subject} amended`,
				failed: `amend ${subject}`,
			};
		default:
			return null;
	}
}

export function phasesOf(card) {
	const k = (card && card.kind) || "";
	const dt = lc(card && card.doctype);
	const n = (card && card.count) || 1;
	const subject = n > 1 ? `${n} ${plural(dt, n)}` : dt;
	let p = null;
	switch (k) {
		case "email":
			p = {
				working: "Sending…",
				done: "Email sent",
				failed: "send the email",
				cancelled: "Email cancelled",
				nothing: "Nothing was sent.",
			};
			break;
		case "bulk_email":
			p = {
				working: "Sending…",
				done: "Emails sent",
				failed: "send the emails",
				cancelled: "Emails cancelled",
				nothing: "Nothing was sent.",
			};
			break;
		case "share":
			p = {
				working: "Sharing…",
				done: `${subject} shared`,
				failed: `share ${subject}`,
				cancelled: "Share cancelled",
			};
			break;
		case "assign":
			p = {
				working: "Assigning…",
				done: `${subject} assigned`,
				failed: `assign ${subject}`,
				cancelled: "Assign cancelled",
			};
			break;
		case "create":
			p = {
				working: "Creating…",
				done: `${dt} created`,
				failed: `create ${dt}`,
				cancelled: `${dt} cancelled`,
			};
			break;
		case "update":
		case "bulk_update":
			p = {
				working: "Updating…",
				done: `${subject} updated`,
				failed: `update ${subject}`,
				cancelled: "Update cancelled",
			};
			break;
		case "batch_create":
			p = {
				working: "Creating…",
				done: "Records created",
				failed: "create the records",
				cancelled: "Create cancelled",
			};
			break;
		case "verb":
			p = phasesOfVerb(card);
			break;
		case "pay_approval":
			p = {
				working: "Paying…",
				done: "Payment made",
				failed: "make the payment",
				cancelled: "Not paid",
				nothing: "Nothing was paid.",
			};
			break;
		case "login_request":
		case "login_consent":
			p = {
				working: "Signing in…",
				done: "Signed in",
				failed: "sign in",
				cancelled: "Sign-in card closed",
				nothing: "Nothing was changed.",
			};
			break;
		case "connector_write":
			p = {
				working: "Working…",
				done: "Done",
				failed: "make this change",
				cancelled: "Cancelled",
				nothing: "Nothing was changed.",
			};
			break;
		case "schedule":
		case "method":
			p = {
				working: "Running…",
				done: "Done",
				failed: "run this",
				cancelled: "Run cancelled",
			};
			break;
		default:
			break;
	}
	return {
		working: "Working…",
		done: "Done",
		failed: "do this",
		cancelled: "Cancelled",
		nothing: "Nothing was changed.",
		...(p || {}),
	};
}

// "just now" / "3 min ago" / "2 h ago" / "1 d ago" for a time in ms.
export function agoLabel(at, now = Date.now()) {
	const s = Math.max(0, Math.floor((now - Number(at || now)) / 1000));
	if (s < 60) return "just now";
	const m = Math.floor(s / 60);
	if (m < 60) return `${m} min ago`;
	const h = Math.floor(m / 60);
	return h < 24 ? `${h} h ago` : `${Math.floor(h / 24)} d ago`;
}

// ---- "Approve all" progress (A6) --------------------------------------------------------------
// The run's events ({k, n, label, state}, jarvis/chat/approve_run_progress.py) fold into one
// progress object per approved card: { n, steps: [{ label, state }] } with steps[k - 1] the k-th
// step. The label is the server's fixed phrase, never the agent's own words.
export function foldStepEvent(progress, ev) {
	const k = Math.max(0, Number(ev && ev.k) || 0);
	if (!k) return progress || { n: 0, steps: [] };
	const steps = [...((progress && progress.steps) || [])];
	steps[k - 1] = {
		label: String((ev && ev.label) || ""),
		state: String((ev && ev.state) || "running"),
	};
	return { n: Number(ev && ev.n) || (progress && progress.n) || 0, steps };
}

// What the card shows of that progress: `sub` is the step running now ("Step 2 of 4: Update
// Sales Invoice"; "Step 2: ..." when the card did not say how many), `ticks` the labels of the
// finished steps, `failed` the first step that did not finish.
export function stepViewOf(progress) {
	const raw = (progress && progress.steps) || [];
	const steps = raw.filter(Boolean);
	const n = (progress && progress.n) || 0;
	const k = raw.length;
	const running = k ? raw[k - 1] : null;
	const of = n >= k && n > 0 ? ` of ${n}` : "";
	return {
		sub: running && running.state === "running" ? `Step ${k}${of}: ${running.label}` : "",
		ticks: steps.filter((x) => x.state === "done").map((x) => x.label),
		failed: steps.find((x) => x.state === "failed") || null,
		count: k,
	};
}

// ---- the result line of a finished card, and a failure's reason (A6) --------------------------
// What the done footer says, taken from the card's own structured fields (the server built them;
// never the agent's text): an email "To <recipient>", a cancelled record's name as a link, a
// deleted record's name (the record is gone, so no link), a share "With <name>". Anything else
// falls back to what the server named, else "" (the footer then says "Done").
export function doneResultOf(card, server = {}) {
	const c = card || {};
	const text = (v) => (typeof v === "string" ? v.trim() : "");
	if (c.kind === "email" && text(c.to)) return { label: `To ${text(c.to)}`, href: "" };
	if (c.kind === "share" && text(c.grantee))
		return { label: `With ${text(c.grantee)}`, href: "" };
	if (c.kind === "verb" && (c.count || 1) <= 1) {
		const name = text((c.targets || [])[0]);
		const verb = String(c.verb || "").toLowerCase();
		if (name && verb === "cancel") return { label: name, href: docUrl(c.doctype, name) };
		if (name && verb === "delete") return { label: name, href: "" };
	}
	return { label: text(server.name) || "", href: text(server.href) };
}

// The words a refused or failed answer carries, in the person's form: the envelope's error may be a
// bare string ("The mail server refused the address."), an object, or hold a person_message.
export function failureReasonOf(res) {
	const err = personError(res && res.error);
	return typeof err.message === "string" ? err.message.trim() : "";
}
