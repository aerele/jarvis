// frontend/src/lib/actionSummary.js
// Pure display helpers for the summary-first confirmation card. No Vue, no DOM.
// Summarization is MODEL-DRIVEN: the card renders the fields the model proposed and
// an optional model-written headline. It imposes no opinion on which fields matter
// or what to total - that is the model's job, since it knows the doctype.
// Relative, not "@/": actionSummary.test.js runs under plain `node --test`.
import {
	connectorFailedTitle,
	connectorRowLabel,
	connectorActionPhrase,
	connectorName,
} from "./connectorActionLabels.js";
import { COMPUTER_STEP_LABELS } from "./computerSteps.js";
import { MEMORY_STEP_LABELS } from "./toolLabels.js";

import { checkToYesNo, isFieldMissing, removedSavedRows } from "./draftApply.js";

export function proposedFields(action) {
	return (action.fields || [])
		.filter((f) => String(f.value ?? "").trim() !== "")
		.map((f) => ({ label: f.label, value: f.value }));
}

// Required fields the model put on the card blank. Shown flagged so the person sees
// what Confirm still needs, instead of the row silently vanishing (#603). Only fields
// the model proposed: meta `reqd` alone is not the truth (controllers fill many).
export function requiredBlanks(model) {
	return (model.fields || [])
		.filter(isRequiredBlank)
		.map((f) => ({ label: f.label, value: "", missing: true }));
}

export function isRequiredBlank(field) {
	return !!field.proposed && !!field.reqd && isFieldMissing(field);
}

export function changedFields(model) {
	return model.fields
		.filter((f) => f.changed)
		.map((f) => ({ label: f.label, from: f.orig ?? "", to: f.value ?? "" }));
}

// `computed`: the dry run's rows for this table (index-aligned). A read-only cell
// the model left blank shows ERPNext's value, flagged so the card can mark it as
// calculated; the model's own values and editable blanks are never replaced (#647).
export function lineItemSummary(table, computed) {
	const filled = new Set();
	const rows = table.rows.map((r, i) => {
		const cells = [];
		const flags = [];
		for (const c of table.columns) {
			const own = r[c.fieldname] ?? "";
			const v = computed && computed[i] ? computed[i][c.fieldname] : null;
			const fill = !!c.read_only && String(own) === "" && v != null && v !== "";
			// A Check column reads Yes/No (a blank stays blank), not "1" / "false".
			const shown = c.fieldtype === "Check" && String(own) !== "" ? checkToYesNo(own) : own;
			cells.push(fill ? computedText(c, v) : shown);
			flags.push(fill);
			if (fill) filled.add(c.label);
		}
		return { cells, computed: flags };
	});
	return {
		fieldname: table.fieldname,
		label: table.label,
		count: table.rows.length,
		columns: table.columns.map((c) => c.label),
		rows,
		// Which columns show a calculated value, named in a line under the table so
		// the cue is text, not only the muted colour.
		computedLabels: table.columns.map((c) => c.label).filter((l) => filled.has(l)),
		removed: removedSavedRows(table),
	};
}

function computedText(column, v) {
	if (typeof v !== "number") return String(v);
	if (column.fieldtype === "Currency")
		return v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
	return v.toLocaleString("en-IN");
}

export function summarize(model, action = {}) {
	const headline = String(action.summary ?? "").trim();
	const computed = model.computed || {};
	const tables = (model.tables || [])
		.map((t) => lineItemSummary(t, computed[t.fieldname]))
		.filter((t) => t.count || t.removed.length);
	if (model.verb === "update") {
		return { kind: "update", headline, diff: changedFields(model), tables };
	}
	return {
		kind: "create",
		headline,
		rows: [...proposedFields(action), ...requiredBlanks(model)],
		tables,
	};
}

// A create_docs batch parks one card. Its dry-run preview carries the created
// records ({doctype, name}). Turn that into the flat action lines the pending card
// renders as bullets. Pure; returns null when the preview is not a batch (a
// single-doc dry-run, or a described-intent card).
//
// ``would.notes`` is deliberately NOT returned. It is a tool argument the MODEL
// writes (jarvis/tools/create_doc.py), and this is the rendering that runs when the
// server built no card - including when build_card FAILS. Rendered here as
// unattributed bullets it reads as system truth, letting a prompt-injected or simply
// confused agent caption its own confirmation ("these already exist - confirming
// changes nothing") above a write that inserts 20 rows. The card is the human's
// INDEPENDENT check on the agent; escaped rendering stops XSS, not lying. The agent
// can still say what it likes in chat, where the claim is attributed to it.
export function batchFromPreview(preview) {
	const would = preview && preview.would;
	if (!would || typeof would !== "object" || !Array.isArray(would.created)) return null;
	return {
		actions: would.created.map((d) => ({ doctype: d.doctype, name: d.name })),
	};
}

// ── Pending-confirmation card (F9/F15) ──────────────────────────────────────
// The write-safety gate attaches a render-ready ``card`` object to a parked
// write's preview (server side: jarvis/chat/confirm_card.py) plus a wall-clock
// ``expires_at``. These pure helpers pull the card out for the token confirmation
// card and compute the expiry, so the SPA renders "what will change" + a real
// expiry state instead of the raw dry-run JSON. A missing/unknown card -> null, and
// the card falls back to the summary + raw-preview rendering.

const CARD_KINDS = new Set([
	"create",
	"update",
	"bulk_update",
	"verb",
	"email",
	"whatsapp",
	"method",
	"batch_create",
	"bulk_email",
	"share",
	"assign",
	"skill",
	"wiki",
	"import",
	"schedule",
	// The everyday writes of "Can make changes" (Amendments 15): a plain headline and
	// the exact text, jarvis.chat.confirm_card._change_card.
	"change",
	// The root agent's builder saves (Amendments 9): jarvis.agents.builder.confirm_card.
	"agent",
	"routine",
	// save_agent with template (TPL-2 S2): the agent saved as a site template,
	// jarvis.agents.builder_templates.card. An older client without it shows the raw preview
	// and the summary line ("Save agent X as the template Y, private").
	"template",
	// The agent reached a sign-in page and the person has no saved login for the site:
	// {kind, headline, host, origin, page_title_untrusted, agent, conversation}. It never carries a secret; PendingCard asks in a Dialog.
	"login_request",
	// A saved login the agent may use: "Sign in to <host> as <user>?", answered only by its own
	// Sign in button (confirm_site_login), with "Do not ask again for this site and this agent".
	"login_consent",
	// The agent is at a final pay or place-order button: {kind, headline, what, amount, host,
	// origin, agent, conversation}. Answered only by its own Pay button (confirm_pay).
	"pay_approval",
	// A write to a connected app (GitHub files, pull requests, merges, issues, other apps):
	// jarvis/chat/connector_write_card.py. Title and button name come from the card.
	"connector_write",
]);

// The structured card for a parked action ({kind, ...}), or null when the server
// built none (an older token, or an uncovered tool shape).
export function pendingCardOf(pa) {
	const card = pa && pa.preview && pa.preview.card;
	if (!card || typeof card !== "object" || !CARD_KINDS.has(card.kind)) return null;
	return card;
}

// The plain label of a tool for a card that has no structured kind: the fallback
// headline reads "Add a comment", never "add_comment". A tool with no label here reads
// as its id with spaces and a capital ("Run method").
const TOOL_LABEL = {
	...COMPUTER_STEP_LABELS,
	...MEMORY_STEP_LABELS,
	add_comment: "Add a comment",
	update_comment: "Change a comment",
	add_tag: "Add a tag",
	remove_tag: "Remove a tag",
	assign_to: "Assign to someone",
	unassign_from: "Take someone off",
	attach_to_doc: "Attach a file",
	create_doc: "Create a record",
	update_doc: "Update a record",
	submit_doc: "Submit a record",
	cancel_doc: "Cancel a record",
	delete_doc: "Delete a record",
	amend_doc: "Amend a record",
	send_email: "Send an email",
	share_doc: "Share a record",
	apply_workflow_action: "Apply a workflow action",
	run_import: "Import records",
	schedule_run: "Schedule a run",
};

export function plainToolLabel(tool) {
	const id = String(tool || "").replace(/^jarvis__/, "");
	if (TOOL_LABEL[id]) return TOOL_LABEL[id];
	const words = id.replace(/_/g, " ").trim();
	return words ? words.charAt(0).toUpperCase() + words.slice(1) : "";
}

// The one-line summary of a parked write with the tool id replaced by its plain label
// and the identity keys dropped: "add_comment doctype=Sales Order name=SO-1" reads
// "Add a comment: Sales Order SO-1". Anything that does not lead with the tool id is
// returned as it is.
const IDENTITY_KEYS = /\b(doctype|name|docname|target_doctype|target_name)=/g;
export function plainSummary(summary, tool) {
	const text = String(summary || "");
	const id = String(tool || "").replace(/^jarvis__/, "");
	if (!id || !(text === id || text.startsWith(id + " "))) return text || plainToolLabel(tool);
	const rest = text.slice(id.length).trim().replace(IDENTITY_KEYS, "");
	return rest ? `${plainToolLabel(id)}: ${rest}` : plainToolLabel(id);
}

// One-line sentence for a verb card (submit/cancel/delete/amend/apply): "Will
// submit this Sales Order SO-0001" / "Will cancel 6 Sales Orders".
export function verbSentence(card) {
	const verb = card.verb || "run";
	const dt = card.doctype || "record";
	const act = card.action ? ` "${card.action}" to` : "";
	if ((card.count || 1) > 1) {
		return `Will ${verb}${act} ${card.count} ${pluralize(dt, card.count)}`;
	}
	const name = (card.targets && card.targets[0]) || "";
	return `Will ${verb}${act} this ${dt}${name ? " " + name : ""}`;
}

// ── Risk banner + trial warning (round 2, J1-cards) ─────────────────────────
// Two optional card keys the server adds (jarvis/chat/confirm_card.py and the
// gate in jarvis/api.py), read the same way by the desktop card, the phone card
// and the Approval Board. Both tolerate a card parked before they existed. The
// card renders the banner first, then the warning, so the risk always leads.
// Wording fits every surface's button (Confirm in chat, Approve on the board).
const SENSITIVE_LINE = "This changes sensitive settings.";

// {risk, text} for a card that changes sensitive configuration, else null. The
// text is the server's ``risk_line`` ("This runs code for every user."), with a
// plain fallback when an older card carries none. The guarded structure changes
// chat may make (one new Custom Field or a column-free edit of one, J1b-cf; a
// Workflow create or update, CRM Settings with the data sync on, Domain Settings,
// J1c) ride the same banner: the server sends them as ``risk: "sensitive"`` with
// ``structural: true`` and a ``risk_line`` of several sentences, which leads with
// "Confirming changes the database structure for every user and cannot be
// undone." when a column is added and otherwise with what the change is, then
// says what it does (the workflow it replaces, the records it fills, code,
// access ...). Every other structure change is refused from chat and never carded.
export function cardBannerOf(card) {
	if (!card || card.risk !== "sensitive") return null;
	const line = typeof card.risk_line === "string" ? card.risk_line.trim() : "";
	return { risk: "sensitive", text: line || SENSITIVE_LINE };
}

const ROLLED_BACK_LINE =
	"During the check, the record's own code stopped part-way, so the result may differ.";

const count = (n) => (Number.isInteger(n) && n > 0 ? n : 0);

// What a bench-resolved email merge (send_email recipients_from) left out:
// ``warning.merge = {rows, no_email, duplicate, limited}``. The recipients came
// from the query, so these are the only rows the card does not show as emails.
function mergeLine(m) {
	if (!m || typeof m !== "object") return "";
	const parts = [];
	const none = count(m.no_email);
	const dup = count(m.duplicate);
	if (none)
		parts.push(
			`${none} row${none === 1 ? " has" : "s have"} no valid email and ${
				none === 1 ? "is" : "are"
			} left out.`
		);
	if (dup) parts.push(`${dup} repeated address${dup === 1 ? " gets" : "es get"} one email.`);
	if (m.limited === true) parts.push("The query's own limit left more rows out.");
	return parts.join(" ");
}

// The ONE warning line for a card whose check found something, else "": a
// create / update trial (``card.warning = {jobs, rolled_back}``; ``jobs`` is the
// real count of background jobs Confirm will start, not the number of kinds) or
// an email merge (``card.warning.merge``), or the agent's money cap (``card.warning.money_cap``,
// the server's own sentence: the cap, why this change asks, and the next step), which leads, then
// the app taint line (``card.warning.app_taint``: "This came after reading <app>. ...").
export function cardWarningOf(card) {
	const w = card && card.warning;
	if (!w || typeof w !== "object") return "";
	const jobs = count(w.jobs);
	const parts = [];
	if (typeof w.money_cap === "string" && w.money_cap.trim()) parts.push(w.money_cap.trim());
	if (typeof w.app_taint === "string" && w.app_taint.trim()) parts.push(w.app_taint.trim());
	if (w.rolled_back === true) parts.push(ROLLED_BACK_LINE);
	if (jobs) {
		parts.push(`This will also start ${jobs} background job${jobs === 1 ? "" : "s"}.`);
	}
	const merge = mergeLine(w.merge);
	if (merge) parts.push(merge);
	return parts.join(" ");
}

// One line of a sensitive update's line diff (``diff[i].lines``: {op, text} with op
// " " / "-" / "+" / "gap", a gap carrying ``count``), as {kind, text}: kind picks the line's style (same /
// del / add / gap) in each app's own class vocabulary, text is what the line shows.
const DIFF_LINE = new Map([
	["+", ["add", "+ "]],
	["-", ["del", "- "]],
	["gap", ["gap", ""]],
]);
export function diffLineView(line) {
	const [kind, mark] = DIFF_LINE.get(line && line.op) || ["same", "  "];
	if (kind === "gap") {
		const n = Number.isInteger(line.count) && line.count > 0 ? line.count : 0;
		return { kind, text: n ? `… ${n} unchanged line${n === 1 ? "" : "s"}` : "…" };
	}
	return { kind, text: mark + String((line && line.text) ?? "") };
}

// A sensitive update's child-table change (``diff[i].from_table`` / ``to_table``,
// each a full table) as both sides, current first: [{name, table, heading}]. An
// empty side (the server sends no table for zero rows) is still named, "none", so
// emptying a table never reads as only its old rows. [] when neither side is a table.
export function diffTablesOf(row) {
	const sides = [
		["Current", row && row.from_table],
		["New", row && row.to_table],
	].map(([name, t]) => [name, t && typeof t === "object" && Array.isArray(t.rows) ? t : null]);
	if (!sides.some(([, t]) => t)) return [];
	return sides.map(([name, table]) => {
		const n = table ? (Number.isInteger(table.count) ? table.count : table.rows.length) : 0;
		const heading = n ? `${name} · ${n} row${n === 1 ? "" : "s"}` : `${name} · none`;
		return { name, table: n ? table : null, heading };
	});
}

// An error envelope's ``error`` as a PERSON should read it. Some refusals are
// written for the model ("Do not retry it with another tool; tell the user ...")
// and carry a plain twin, ``person_message`` (jarvis/api.py
// _refuse_unshowable_card / _refuse_sensitive_import); every surface a person
// reads shows that instead, and the model still gets ``message``. Tolerates a
// bare string and a missing error.
export function personError(err) {
	if (typeof err === "string") return { message: err };
	if (!err || typeof err !== "object") return {};
	const person = typeof err.person_message === "string" ? err.person_message.trim() : "";
	return person ? { ...err, message: person } : err;
}

// The copy for a failed tool row in the chat transcript ("<tool> didn't run"):
// {message, hint} from the row's stored result (a JSON string or an object),
// in the person's words when the bench wrote them.
export function toolFailureCopy(toolResult) {
	let v = toolResult;
	if (typeof v === "string") {
		try {
			v = JSON.parse(v);
		} catch (e) {
			v = null;
		}
	}
	const err = personError((v && v.error) || {});
	return {
		message:
			(typeof err.message === "string" && err.message.trim()) ||
			"This step couldn't be completed.",
		hint: (typeof err.hint === "string" && err.hint.trim()) || "",
	};
}

// The failure reference (round 2): a failed confirmation's own id, which the bench
// stamps as ``error.reference`` so a person can quote it to support. Read from an
// envelope, its ``error``, or a receipt's stored JSON result; "" when there is none
// (a draft-panel save or a legacy card has no confirmation row to point at).
export function failureReferenceOf(value) {
	let v = value;
	if (typeof v === "string") {
		try {
			v = JSON.parse(v);
		} catch (e) {
			return "";
		}
	}
	if (!v || typeof v !== "object") return "";
	const err = v.error && typeof v.error === "object" ? v.error : v;
	return typeof err.reference === "string" ? err.reference.trim() : "";
}

// Copy ``text`` to the clipboard: true when it took it. False when there is no
// clipboard (an insecure page) or it refused, so the caller can fall back to
// selecting the text for a manual copy.
export async function copyText(text, clipboard = globalThis.navigator?.clipboard) {
	if (!text || !clipboard || typeof clipboard.writeText !== "function") return false;
	try {
		await clipboard.writeText(text);
		return true;
	} catch (e) {
		return false;
	}
}

// Wall-clock expiry for a parked confirmation. ``expiresAt`` is epoch SECONDS (as
// the server stamps it); ``nowMs`` is Date.now(). Returns {expired, secondsLeft}
// (secondsLeft null when there is no expiry stamp — an older token).
export function pendingExpiry(expiresAt, nowMs) {
	if (typeof expiresAt !== "number" || !expiresAt) return { expired: false, secondsLeft: null };
	const secondsLeft = Math.round(expiresAt - nowMs / 1000);
	return { expired: secondsLeft <= 0, secondsLeft };
}

// ── Plan outline (P1 additive `card.plan` field, skill approve-and-run) ────
// A parked card's `plan.steps[]` ({n, verb, doctype, summary}) is agent-DECLARED
// intent, not a fabricated preview - the server's own verb classification is
// what decides which steps still gate, never the model's caption. A step is
// destructive (still cards when reached, even under an approved run) iff its
// verb is one of the three the backend NEVER auto-runs (_SKILL_AUTORUN_NEVER /
// the delete/cancel/amend trio, jarvis/api.py). Pure + shared: both PlanOutline
// templates (SPA + PWA) import this so the destructive cue can't drift between
// them.
const DESTRUCTIVE_PLAN_VERBS = new Set(["delete", "cancel", "amend"]);
export function isDestructivePlanStep(step) {
	return DESTRUCTIVE_PLAN_VERBS.has(String((step && step.verb) || "").toLowerCase());
}
// Client-side display cap, mirroring the server's own F16 batch cap pattern
// (count + "+N more"). The server may already cap steps before it ever reaches
// the wire, but the outline caps again defensively rather than trusting it.
export const PLAN_STEP_CAP = 20;

// ── Post-action receipt chips ───────────────────────────────────────────────
// A gated write, once the user clicks Confirm or Discard, is replaced by a
// DURABLE receipt chip instead of the card vanishing. These pure helpers turn
// the tool + args + structured result into the chip's one-liner + target links,
// for every outcome (confirmed / discarded / failed / auto_applied / cancelled /
// superseded / expired / unknown / partial), single and bulk. An outcome this
// code doesn't recognise renders the same NEUTRAL chip as "unknown" - never the
// confirmed/✓ path (P0b, §4.5 of the unified-pending-action plan). The verb
// table + result shapes mirror jarvis/tools/*.py and api._describe_call.

const RECEIPT_VERB = {
	submit_doc: { past: "Submitted", present: "submit" },
	cancel_doc: { past: "Cancelled", present: "cancel" },
	delete_doc: { past: "Deleted", present: "delete" },
	update_doc: { past: "Updated", present: "update" },
	create_doc: { past: "Created", present: "create" },
	create_docs: { past: "Created", present: "create" },
	amend_doc: { past: "Amended", present: "amend" },
	apply_workflow_action: { past: "Applied", present: "apply" },
	send_email: { past: "Emailed", present: "email" },
	send_whatsapp: { past: "Sent on WhatsApp", present: "send on WhatsApp" },
	// The import is only QUEUED at confirm (form_start_import kicks off a background
	// job) - "Ran"/"Created" would falsely claim it already finished (Slice A ends at
	// the queue; the completion tell is Slice B).
	run_import: { past: "Queued", present: "queue" },
	// A one-time macro: "Scheduled “Review comments” to run once".
	schedule_run: { past: "Scheduled", present: "schedule" },
	// The root agent's builder: the saves ask first, the proposals only describe.
	propose_agent: { past: "Drafted", present: "draft" },
	save_agent: { past: "Saved", present: "save" },
	propose_routine: { past: "Drafted", present: "draft" },
	save_routine: { past: "Saved", present: "save" },
};

// A computer tool's own receipt words, so the chip never reads "Ran a record". Only the
// outcomes named here; the others keep the generic wording.
const COMPUTER_RECEIPT = {
	computer_open: {
		confirmed: "Opened the computer",
		auto_applied: "Opened the computer",
		failed: "Could not open the computer",
		discarded: "Did not open the computer",
	},
	// A page action that asked first: the sign-in card (args.action "login") and the pay card.
	computer_act: {
		confirmed: "Used the page",
		auto_applied: "Used the page",
		failed: "Could not use the page",
		discarded: "Did not use the page",
	},
};
const COMPUTER_LOGIN_RECEIPT = {
	confirmed: (host) => (host ? `Signed in to ${host}` : "Signed in"),
	auto_applied: (host) => (host ? `Signed in to ${host}` : "Signed in"),
	failed: () => "Could not sign in",
	discarded: () => "Sign-in card closed",
};

function pluralize(word, n) {
	if (n === 1 || !word) return word;
	return /[^aeiou]y$/i.test(word) ? word.slice(0, -1) + "ies" : word + "s";
}

// A prompt's start, for a receipt with no name to show: "Check the comments on …".
function shortPrompt(prompt) {
	const text = String(prompt || "")
		.replace(/\s+/g, " ")
		.trim();
	return text.length > 40 ? `${text.slice(0, 40).trimEnd()}…` : text;
}

// "2 Nov 2026, 9:30 am" from a site-time "YYYY-MM-DD HH:MM[:SS]" (read as stored, the
// clock the run fires on), or "" when it is not one.
function scheduleWhen(value) {
	const text = String(value || "");
	// One with its own offset ("...Z", "+05:30") is another clock than the site's the
	// run fires on: say no time rather than the wrong one.
	if (/(Z|[+-]\d{2}:?\d{2})$/.test(text.trim())) return "";
	const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})/.exec(text);
	if (!m) return "";
	const months = [
		"Jan",
		"Feb",
		"Mar",
		"Apr",
		"May",
		"Jun",
		"Jul",
		"Aug",
		"Sep",
		"Oct",
		"Nov",
		"Dec",
	];
	const hour = Number(m[4]);
	const clock = `${hour % 12 || 12}:${m[5]} ${hour < 12 ? "am" : "pm"}`;
	return `${Number(m[3])} ${months[Number(m[2]) - 1]} ${m[1]}, ${clock}`;
}

export function docUrl(doctype, name) {
	if (!doctype || !name) return "";
	return `/app/${String(doctype).toLowerCase().replace(/ /g, "-")}/${encodeURIComponent(name)}`;
}

// How many records the call targeted, read from the args shape (a bulk arg is a
// non-empty list; anything else is a single call).
function argCount(args) {
	for (const k of ["names", "updates", "docs", "messages"]) {
		if (Array.isArray(args[k])) return args[k].length;
	}
	// A single send_email to several addresses: count the recipients so a
	// discarded/failed one-email chip reads "3 recipients", not "1".
	if (Array.isArray(args.recipients)) return args.recipients.length;
	return 1;
}

// Outcomes with no CONFIRMED result to read: discarded/cancelled/superseded/
// expired ran nothing, and unknown/partial's effect is unverified - none of
// these should be trusted over the args the model proposed.
const _NO_CONFIRMED_RESULT = new Set([
	"discarded",
	"cancelled",
	"superseded",
	"expired",
	"unknown",
	"partial",
]);

// The affected record names: from the structured result for a real execution,
// else from the args (discarded/etc — nothing confirmed ran; or a failed write
// whose {ok:false} envelope carried no names).
function receiptNames(tool, args, data, outcome) {
	if (!_NO_CONFIRMED_RESULT.has(outcome)) {
		for (const k of ["submitted", "cancelled", "updated", "deleted"]) {
			if (Array.isArray(data[k])) return data[k].slice();
		}
		if (Array.isArray(data.created))
			return data.created.map((d) => d && d.name).filter(Boolean);
		if (Array.isArray(data.amended))
			return data.amended.map((d) => d && d.name).filter(Boolean);
		if (Array.isArray(data.results))
			return data.results.map((d) => d && d.name).filter(Boolean);
		if (Array.isArray(data.sent))
			return data.sent.map((d) => (d && (d.recipients || d.name)) || "").filter(Boolean);
		if (tool === "send_email" && data.recipients) return [].concat(data.recipients);
		if (data.name) return [data.name];
		if (outcome === "confirmed" || outcome === "auto_applied") return [];
	}
	if (Array.isArray(args.names)) return args.names.slice();
	if (Array.isArray(args.updates)) return args.updates.map((u) => u && u.name).filter(Boolean);
	if (Array.isArray(args.docs)) return args.docs.map((d) => d && d.name).filter(Boolean);
	if (Array.isArray(args.messages))
		return args.messages.map((m) => (m && (m.recipients || m.name)) || "").filter(Boolean);
	if (args.name) return [args.name];
	if (args.recipients) return [].concat(args.recipients);
	return [];
}

// The two doctypes the root chat's builder saves. Everything else keeps its Desk link.
const AGENT_DOCTYPE = "Jarvis User Agent";
const ROUTINE_DOCTYPE = "Jarvis Routine";

// {target, subject} for a saved agent or routine, or null for any other write. The route is
// the result's `spa_route`, else /agents?agent=<row> (a routine: the agents entry).
function savedAgentLink(tool, args, data, doctype, names) {
	const isAgent = tool === "save_agent" || doctype === AGENT_DOCTYPE;
	const isRoutine = tool === "save_routine" || doctype === ROUTINE_DOCTYPE;
	if (!isAgent && !isRoutine) return null;
	if (isAgent && data.template_name) {
		// Saved as a template (TPL-2 S2): the receipt names the template; the link opens the
		// agent it was made from (the Templates list comes later).
		const tname = String(data.template_name).trim();
		const row = data.agent || args.agent || "";
		const label = "Open the agent";
		return {
			subject: `the template ${tname}`,
			target: {
				name: label,
				url: "",
				to:
					data.spa_route ||
					(row ? `/agents?agent=${encodeURIComponent(row)}` : "/agents"),
				label,
			},
		};
	}
	if (isAgent) {
		const who = String(data.agent_name || args.agent_name || "").trim();
		const row = data.agent || data.name || names[0] || args.agent || "";
		const label = `Open ${who || "the agent"}`;
		return {
			subject: who ? `the agent ${who}` : "the agent",
			target: {
				name: label,
				url: "",
				to:
					data.spa_route ||
					(row ? `/agents?agent=${encodeURIComponent(row)}` : "/agents"),
				label,
			},
		};
	}
	const title = String(data.title || args.title || "").trim();
	const row = args.agent || data.agent_row || "";
	// A routine saved on its own page links back to that page.
	const label = data.from_page ? "Open the routine" : "Open the agent";
	return {
		subject: title ? `the routine ${title}` : "a routine",
		target: {
			name: label,
			url: "",
			to: data.spa_route || (row ? `/agents?agent=${encodeURIComponent(row)}` : "/agents"),
			label,
		},
	};
}

// The render-ready receipt: { outcome, icon, tone, title, subject, doctype,
// action, count, targets:[{name,url}], error, reference }.
export function receiptView(tool, args, result, outcome) {
	args = args || {};
	const data = (result && typeof result === "object" && result.data) || {};
	// A save_routine that changed an existing routine (its result says `updated`) reads
	// "Changed the routine <title>", never "Saved", on every outcome that ran.
	const verb =
		tool === "save_routine" && data.updated === true
			? { past: "Changed", present: "change" }
			: RECEIPT_VERB[tool] || { past: "Ran", present: "run" };
	const isEmail = tool === "send_email";
	const names = receiptNames(tool, args, data, outcome);
	const doctype =
		data.doctype ||
		args.doctype ||
		(Array.isArray(data.created) && data.created[0] && data.created[0].doctype) ||
		(Array.isArray(args.docs) && args.docs[0] && args.docs[0].doctype) ||
		"record";
	const action = args.action || data.action || "";
	// auto_applied (an armed macro ran it uncarded) is a real execution, like confirmed.
	const ran = outcome === "confirmed" || outcome === "auto_applied";
	const count =
		ran && typeof data.count === "number"
			? data.count
			: ran
			? names.length || argCount(args)
			: argCount(args);

	// Target links (create keeps each row's own doctype; email targets have no doc).
	// A DELETED record gets no link: the row is gone, so the shortcut would open a
	// 404. Only when it actually ran, though - a discarded or failed delete left the
	// record alive, and that one is worth opening.
	const isGoneDelete = tool === "delete_doc" && outcome === "confirmed";
	let targets;
	if (Array.isArray(data.created)) {
		targets = data.created
			.filter((d) => d && d.name)
			.map((d) => ({ name: d.name, url: docUrl(d.doctype || doctype, d.name) }));
	} else if (isEmail || isGoneDelete) {
		targets = names.map((n) => ({ name: n, url: "" }));
	} else {
		targets = names.map((n) => ({ name: n, url: docUrl(doctype, n) }));
	}

	// A saved agent or routine opens on the Agents page, never the raw Desk record, and its
	// id is never the link text (the person has a name for it).
	const agentLink = savedAgentLink(tool, args, data, doctype, names);
	if (agentLink) targets = ran ? [agentLink.target] : []; // nothing to open when it did not run

	let subject;
	if (agentLink) {
		subject = agentLink.subject;
	} else if (tool === "schedule_run") {
		// The macro it made or scheduled, linked to its page in the app, and when.
		const label =
			data.macro_name || args.title || args.macro || shortPrompt(args.prompt) || "the work";
		const when = scheduleWhen(data.run_at || args.run_at);
		subject = `“${label}” to run once${when ? ` on ${when}` : ""}`;
		targets = data.macro
			? [{ name: data.macro_name || data.macro, url: data.link || "" }]
			: [];
	} else if (isEmail) {
		subject = `${count} ${count === 1 ? "recipient" : "recipients"}`;
	} else if (count === 1 && names.length === 1) {
		subject = `${doctype} ${names[0]}`;
	} else if (count === 1) {
		subject = `a ${doctype}`;
	} else {
		subject = `${count} ${pluralize(doctype, count)}`;
	}
	// A one-card create that made some of its rows ("Created 45 of 47 Tasks"): the rest failed or
	// were left uncreated, and the title must not read as all of them.
	if (
		ran &&
		tool === "create_doc" &&
		typeof data.requested === "number" &&
		data.requested > count
	) {
		subject = `${count} of ${data.requested} ${pluralize(doctype, data.requested)}`;
	}
	const wfPrefix = tool === "apply_workflow_action" && action ? `'${action}' to ` : "";

	let icon, tone, title;
	let error = "";
	if (outcome === "discarded") {
		icon = "discarded";
		tone = "muted";
		title = `Discarded, did not ${verb.present} ${wfPrefix}${subject}`;
	} else if (outcome === "failed") {
		icon = "failed";
		tone = "danger";
		error = (result && result.error && result.error.message) || "";
		const verbPast = verb.past
			? `${verb.past.charAt(0).toLowerCase()}${verb.past.slice(1)}`
			: "";
		title =
			count > 1
				? `Failed, none of the ${count} ${pluralize(doctype, count)} were ${verbPast}`
				: `Failed, ${subject} was not ${verbPast}`;
	} else if (outcome === "cancelled") {
		// The run was stopped before the card was answered - never rendered as a
		// success, and distinct from "discarded" (a discard is the user's own no).
		icon = "cancelled";
		tone = "muted";
		title = "Cancelled: not performed";
	} else if (outcome === "superseded") {
		// A newer proposal replaced this one before it was answered.
		icon = "superseded";
		tone = "muted";
		title = "Not confirmed: replaced by a newer proposal";
	} else if (outcome === "expired") {
		icon = "expired";
		tone = "muted";
		title = "Expired: not performed";
	} else if (outcome === "unknown") {
		// The run was interrupted mid-dispatch; whether it applied is unverified -
		// this must NEVER read as confirmed or as "nothing changed".
		icon = "unknown";
		tone = "warning";
		title = "Outcome unknown: check before retrying";
	} else if (outcome === "partial") {
		icon = "partial";
		tone = "warning";
		title = "Partly applied: check before retrying";
	} else if (outcome === "auto_applied") {
		// An armed macro ran this write WITHOUT a confirmation card. Render a distinct
		// receipt (not an identical "confirmed" chip) so it never reads as a silent run.
		icon = "auto_applied";
		tone = "success";
		title = `${verb.past} ${wfPrefix}${subject}, automatically, no confirmation`;
	} else if (outcome === "confirmed") {
		icon = "confirmed";
		tone = "success";
		// A create that the Create & Submit card also submitted says so: the chip is the
		// receipt, and a ledger-posting document must not read as a draft.
		const createdSubmitted = tool === "create_doc" && Number(data.docstatus) === 1;
		title = `${createdSubmitted ? "Created and submitted" : verb.past} ${wfPrefix}${subject}`;
	} else {
		// A future/unrecognised outcome value - render NEUTRAL, same as "unknown".
		// Never fall back to the confirmed/✓ path for a value this build predates.
		icon = "unknown";
		tone = "warning";
		title = "Outcome unknown: check before retrying";
	}
	const own = COMPUTER_RECEIPT[tool];
	if (own && own[icon]) title = own[icon];
	if (tool === "computer_act" && args.action === "login" && COMPUTER_LOGIN_RECEIPT[icon]) {
		const host = typeof data.host === "string" ? data.host : args.host;
		title = COMPUTER_LOGIN_RECEIPT[icon](typeof host === "string" ? host : "");
	}
	if (tool === "call_connector") {
		const t = args || {};
		if (icon === "confirmed" || icon === "auto_applied") title = connectorRowLabel(t);
		else if (icon === "failed") title = connectorFailedTitle(t);
		else if (icon === "discarded") {
			const phrase = connectorActionPhrase(t.connector, t.action, t.args, "present");
			title = phrase
				? `Did not ${phrase.charAt(0).toLowerCase()}${phrase.slice(1)}`
				: "Did not run";
		}
	}
	// Only a chip whose change did not (fully) go through points at its confirmation.
	const reference = ["failed", "partial", "unknown"].includes(icon)
		? failureReferenceOf(result)
		: "";
	// A routine switch-on that ran but left the routine off (an app check refused it): the
	// result says so in `note` with `enabled: 0`, never a success tick.
	const note = typeof data.note === "string" ? data.note.trim() : "";
	if (
		outcome === "confirmed" &&
		tool === "save_routine" &&
		args.action === "on" &&
		"enabled" in data &&
		!Number(data.enabled) &&
		note
	) {
		icon = "partial";
		tone = "warning";
		title = `Not switched on: ${note}`;
	}
	return {
		outcome,
		icon,
		tone,
		title,
		subject,
		doctype,
		action,
		count,
		targets,
		error,
		reference,
	};
}

// Convenience one-liner (tests / plain-text contexts).
export function receiptText(tool, args, result, outcome) {
	return receiptView(tool, args, result, outcome).title;
}
