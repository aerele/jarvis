<script setup>
// Renders the server-built "what will change" summary (F9) for a parked gated
// write's confirmation card - replacing the raw-JSON dump. The structured card
// comes from jarvis/chat/confirm_card.py (kind = create | update | bulk_update |
// verb | email | bulk_email | share | assign | skill | wiki | method |
// batch_create | import | change | agent | routine | template) and is already perm-filtered + size-capped server-side.
// All values render through escaped interpolation (no v-html); the raw dry-run
// preview stays available behind a collapsed Details expander.
//
// A kind rendered here ALSO needs an entry in CARD_KINDS (@/lib/actionSummary):
// pendingCardOf returns null for a kind not in that set and the SPA falls back to
// the raw preview, so a branch added here alone is dead code.
//
// Round 2 (J1-cards), on every kind, all optional: the risk banner (sensitive or
// structural change) first, then ONE warning line from the trial; a verb's
// consequence line; and on a sensitive card the record in full (a ``multiline``
// value in its own block, an update's ``lines`` diff beside the full texts).
import { computed, defineAsyncComponent, getCurrentInstance, ref } from "vue";
import { Badge, Button, Checkbox, ErrorMessage, FormControl } from "frappe-ui";
import * as agentsApi from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";

import {
	cardBannerOf,
	cardWarningOf,
	diffLineView,
	diffTablesOf,
	docUrl,
	verbSentence,
} from "@/lib/actionSummary";
import { payLabel } from "@/lib/approvalCardView";
import { isRoutineProposal, proposalLine, proposalRoute } from "@/lib/routineProposal";
import PlanOutline from "./PlanOutline.vue";
import ConnectorWriteCard from "./chat/ConnectorWriteCard.vue";
import SiteLoginDialog from "@/pages/agents/components/SiteLoginDialog.vue";

// BLD-4: loaded only for a card that needs an app (it reads the shell store).
const PendingCardConnect = defineAsyncComponent(() => import("./PendingCardConnect.vue"));
import PatternFillsNote from "./chat/PatternFillsNote.vue";

const props = defineProps({
	card: { type: Object, required: true },
	// Raw preview text (pretty JSON) for the Details expander; "" hides it.
	details: { type: String, default: "" },
	// the token of the pending item: a sign-in card has no id, this is what answers it
	itemId: { type: String, default: "" },
	// The parked confirm card's own token (forwarded to PatternFillsNote, so its
	// "Use it" dismisses only this card).
	token: { type: String, default: null },
});

// The sign-in card (login_request) carries its own buttons and the form: the password
// goes from the form to save_site_login and nowhere else. "Not now" asks the thread to drop
// the card; "I already signed in" asks it to close the card without saying the person declined.
const emit = defineEmits(["dismiss", "signed-in"]);
// "Not now" shows only where the host listens for it (the chat thread does)
const canDismiss = !!getCurrentInstance()?.vnode.props?.onDismiss;
const canSignedIn = !!getCurrentInstance()?.vnode.props?.onSignedIn;
const loginOpen = ref(false);
const loginSaved = ref(false);
const loginContinued = ref(false);
function onLoginSaved(res) {
	loginSaved.value = true;
	loginContinued.value = !!(res && res.continued);
}

// The consent card (login_consent): a saved login this agent may use is typed only after this
// person's own click here, never from the chat, a typed "yes" or a batch approval.
const noAsk = ref(false);
const consentBusy = ref(false);
const consentDone = ref(false);
const consentError = ref("");
// The pay card (pay_approval): the final pay click is made only after this person's own
// Pay press here, never from the chat, a typed "yes" or a batch approval.
const payBusy = ref(false);
const payDone = ref(false);
const payError = ref("");
async function payNow() {
	payBusy.value = true;
	payError.value = "";
	try {
		await agentsApi.confirmPay({
			card: props.itemId,
			conversation: props.card.conversation || "",
		});
		payDone.value = true;
	} catch (e) {
		payError.value = errMessage(e);
	} finally {
		payBusy.value = false;
	}
}
async function signInNow() {
	consentBusy.value = true;
	consentError.value = "";
	try {
		await agentsApi.confirmSiteLogin({
			card: props.itemId,
			conversation: props.card.conversation || "",
			remember: noAsk.value,
		});
		consentDone.value = true;
	} catch (e) {
		consentError.value = errMessage(e);
	} finally {
		consentBusy.value = false;
	}
}

// w71: the model's name for a NEW agent is a suggestion; the person confirms or changes it here
// before Confirm. Only a card that knows its token (the chat) can rename.
const nameEditable = computed(
	() =>
		props.card.kind === "agent" &&
		props.card.action === "create" &&
		props.card.name_suggested &&
		!!props.itemId
);
const nameDraft = ref(props.card.name || "");
const nameShown = ref(props.card.name || "");
const nameBusy = ref(false);
const nameError = ref("");
async function saveName() {
	nameBusy.value = true;
	nameError.value = "";
	try {
		const res = await agentsApi.renameAgentCard({
			token: props.itemId,
			name: nameDraft.value,
		});
		nameShown.value = res.name;
		nameDraft.value = res.name;
	} catch (e) {
		nameError.value = errMessage(e);
	} finally {
		nameBusy.value = false;
	}
}

// A new routine's proposal opens its page; only a card that knows its token (the chat) can.
const reviewRoute = computed(() => proposalRoute(props.card, props.itemId));

const sentence = computed(() => (props.card.kind === "verb" ? verbSentence(props.card) : ""));
// A verb card on ONE record reads as a row: the DocType, then the record's link.
const verbRecord = computed(() =>
	props.card.kind === "verb" && (props.card.count || 1) <= 1
		? (props.card.targets || [])[0] || ""
		: ""
);
const banner = computed(() => cardBannerOf(props.card));
// An update card's diff line for this label (the routine card shows it there, not twice).
const inDiff = (label) =>
	props.card.action === "update" && (props.card.diff || []).some((d) => d && d.label === label);
// A sensitive card opens every record: nothing it changes hides behind a click.
const sensitive = computed(() => props.card.risk === "sensitive");
// The routine card's steps: "<label>: <technical words>" shows the label as the title and
// keeps the technical part behind one "Show details" button. A step without a label is the title.
const stepDetailsOpen = ref(false);
function splitStep(raw) {
	const text = String(raw || "").replace(/^\s*\d+[.)]\s+/, "");
	const at = text.indexOf(": ");
	if (at > 0 && at <= 60 && !text.slice(0, at).includes("(") && text.slice(at + 2).trim()) {
		// Field names read as words; a filter keeps its text, since its value may hold a "_".
		const [, words, filters] = text
			.slice(at + 2)
			.match(/^(.*?)(, (?:with|only records where) .*)?$/s);
		return {
			title: text.slice(0, at),
			detail: words.replace(/([a-z0-9])_(?=[a-z0-9])/gi, "$1 "),
			// always shown: which records the step works on is what the person approves
			filter: filters ? filters[2].toUpperCase() + filters.slice(3) : "",
		};
	}
	return { title: text, detail: "", filter: "" };
}
const routineSteps = computed(() => (props.card.steps || []).map(splitStep));
const hasStepDetails = computed(() => routineSteps.value.some((s) => s.detail));
const warning = computed(() => cardWarningOf(props.card));
// A sensitive update's one title: the verb and the DocType, plus the record when it is not the
// DocType itself (a Single's name is its DocType) and its title when it adds something.
const safetyTitle = computed(() => {
	const c = props.card;
	const parts = [`Change ${c.doctype}`];
	if (c.name && c.name !== c.doctype) parts.push(c.name);
	if (c.title && c.title !== c.doctype && c.title !== c.name) parts.push(c.title);
	return parts.join(" · ");
});
// A Check field reads Off / On, not 0 / 1 (the server marks it with fieldtype "Check").
function safetyValue(d, v) {
	if (d.fieldtype === "Check") return String(v) === "1" ? "On" : "Off";
	return v || "(empty)";
}
// The plain from -> to rows of a diff (no long value, no line diff, no child table).
const simpleDiff = computed(() =>
	(props.card.diff || []).filter(
		(d) => d && !d.from_table && !d.to_table && !(d.lines && d.lines.length) && !d.multiline
	)
);

// The remainder line for a proposed child table. A helper rather than chained
// <template>s: with only extra_columns set, an inline chain renders a dangling
// " · ". unknown_columns MUST surface - the server counts keys it dropped rather
// than rendering them (they are not real child fields, so the save discards
// them), and a count nobody sees makes a silent drop silent again.
// UX-2: a new or changed skill's one-line description, shown under its name.
function skillNote(name) {
	const note = (props.card.skills?.notes || []).find((n) => n && n.name === name);
	return note?.description || "";
}

function tableNote(t) {
	const parts = [];
	if (t.extra > 0) parts.push(`+${t.extra} more rows`);
	if (t.extra_columns > 0) parts.push(`+${t.extra_columns} more columns`);
	if (t.unknown_columns > 0)
		parts.push(
			`${t.unknown_columns} unrecognized field${t.unknown_columns === 1 ? "" : "s"} ignored`
		);
	return parts.join(" · ");
}
</script>

<template>
	<div class="jv-pcard" :class="{ 'jv-pcard-sens': sensitive }">
		<!-- The risk leads (role="note": read with the card, never announced over it),
		     then the trial's one warning line. -->
		<div
			v-if="banner"
			class="jv-pcard-banner"
			:class="'jv-pcard-banner-' + banner.risk"
			role="note"
		>
			<svg class="jv-pcard-banner-icon" viewBox="0 0 16 16" aria-hidden="true">
				<path d="M8 1.6 15 14.2H1L8 1.6Z" />
				<path d="M8 6.2v3.6M8 11.6v.2" />
			</svg>
			<span>{{ banner.text }}</span>
		</div>
		<div v-if="warning" class="jv-pcard-warnline" role="note">{{ warning }}</div>

		<!-- a write to a connected app: files and diffs, pull request, merge, issue, rows -->
		<ConnectorWriteCard v-if="card.kind === 'connector_write'" :card="card" />

		<!-- create: the fields the write will set -->
		<template v-else-if="card.kind === 'create'">
			<div class="jv-pcard-head">
				Create {{ card.doctype }}<template v-if="card.name"> · {{ card.name }}</template>
			</div>
			<dl v-if="card.rows.length" class="jv-pcard-fields">
				<template v-for="(r, i) in card.rows" :key="i">
					<template v-if="r.multiline"
						><dt class="jv-pcard-longlbl">{{ r.label }}</dt>
						<dd class="jv-pcard-longval">
							<div v-if="r.note" class="jv-pcard-diffnote">{{ r.note }}</div>
							<pre class="jv-pcard-body">{{ r.value }}</pre>
						</dd></template
					>
					<template v-else
						><dt>{{ r.label }}</dt>
						<dd>{{ r.value }}</dd></template
					>
				</template>
			</dl>
			<div v-else-if="!(card.tables || []).length" class="jv-pcard-empty">
				No fields set.
			</div>
			<!-- proposed child tables: "5 rows" would hide an invoice's line items -->
			<div v-for="(t, ti) in card.tables || []" :key="'t' + ti" class="jv-pcard-table">
				<div class="jv-pcard-table-head">
					{{ t.label }} · {{ t.count }} row<template v-if="t.count !== 1">s</template>
				</div>
				<div v-if="t.note" class="jv-pcard-diffnote">{{ t.note }}</div>
				<div class="jv-pcard-table-scroll">
					<table>
						<thead>
							<tr>
								<th v-for="(c, ci) in t.columns" :key="'c' + ci">{{ c }}</th>
							</tr>
						</thead>
						<tbody>
							<tr v-for="(r, ri) in t.rows" :key="'r' + ri">
								<td v-for="(cell, di) in r.cells" :key="'d' + di">{{ cell }}</td>
							</tr>
						</tbody>
					</table>
				</div>
				<div v-if="tableNote(t)" class="jv-pcard-more">{{ tableNote(t) }}</div>
			</div>
			<!-- values Behavioural Learning filled / suggests (jarvis.learning.draft_fills) -->
			<PatternFillsNote :card="card" :token="token" />
		</template>

		<!-- update: from -> to diff -->
		<template v-else-if="card.kind === 'update'">
			<div v-if="sensitive" class="jv-pcard-head">{{ safetyTitle }}</div>
			<div v-else class="jv-pcard-head">
				Update {{ card.doctype }}<template v-if="card.name"> · {{ card.name }}</template
				><template v-if="card.title"> · {{ card.title }}</template>
			</div>
			<!-- A sensitive change: the plain field changes read as one Field | Now | New table, the
			     new value bold. Long values, line diffs and child tables keep their own blocks. -->
			<table v-if="sensitive && simpleDiff.length" class="jv-pcard-safetable">
				<thead>
					<tr>
						<th>Field</th>
						<th>Now</th>
						<th>New</th>
					</tr>
				</thead>
				<tbody>
					<tr v-for="(d, i) in simpleDiff" :key="'sd' + i">
						<td>{{ d.label }}</td>
						<td class="jv-pcard-now">{{ safetyValue(d, d.from) }}</td>
						<td class="jv-pcard-new">{{ safetyValue(d, d.to) }}</td>
					</tr>
				</tbody>
			</table>
			<template v-for="(d, i) in card.diff" :key="i">
				<div v-if="d.from_table || d.to_table" class="jv-pcard-diffblock">
					<span class="jv-pcard-lbl">{{ d.label }}</span>
					<div
						v-for="side in diffTablesOf(d)"
						:key="side.name"
						class="jv-pcard-table jv-pcard-difftable"
					>
						<div class="jv-pcard-table-head">
							{{ side.heading }}
						</div>
						<div v-if="side.table && side.table.note" class="jv-pcard-diffnote">
							{{ side.table.note }}
						</div>
						<div v-if="side.table" class="jv-pcard-table-scroll">
							<table>
								<thead>
									<tr>
										<th v-for="(c, ci) in side.table.columns" :key="'c' + ci">
											{{ c }}
										</th>
									</tr>
								</thead>
								<tbody>
									<tr v-for="(r, ri) in side.table.rows" :key="'r' + ri">
										<td v-for="(cell, di) in r.cells" :key="'d' + di">
											{{ cell }}
										</td>
									</tr>
								</tbody>
							</table>
						</div>
					</div>
				</div>
				<div v-else-if="d.lines?.length || d.multiline" class="jv-pcard-diffblock">
					<span class="jv-pcard-lbl">{{ d.label }}</span>
					<div v-if="d.note" class="jv-pcard-diffnote">{{ d.note }}</div>
					<pre v-if="d.lines?.length" class="jv-pcard-ldiff"><span
						v-for="(l, li) in d.lines"
						:key="li"
						:class="'jv-ld-' + diffLineView(l).kind"
						>{{ diffLineView(l).text }}</span></pre>
					<pre v-else class="jv-pcard-body">{{ d.to }}</pre>
					<details v-if="d.lines?.length" class="jv-pcard-fulltext">
						<summary>Full new text</summary>
						<pre class="jv-pcard-body">{{ d.to }}</pre>
					</details>
					<details class="jv-pcard-fulltext">
						<summary>Current text</summary>
						<pre class="jv-pcard-body">{{ d.from }}</pre>
					</details>
				</div>
				<div v-else-if="!sensitive" class="jv-pcard-diffrow">
					<span class="jv-pcard-lbl">{{ d.label }}</span>
					<span class="jv-pcard-vals">
						<span class="jv-pcard-from">{{ d.from || "(empty)" }}</span>
						<span class="jv-pcard-arrow">→</span>
						<span class="jv-pcard-to">{{ d.to || "(empty)" }}</span>
					</span>
				</div>
			</template>
			<div v-if="!card.diff.length" class="jv-pcard-empty">No field changes.</div>
		</template>

		<!-- verb: submit / cancel / delete / amend / apply_workflow_action -->
		<!-- ORDER IS LOAD-BEARING: records div -> targets <ul v-else-if> -> +N more.
		     v-else-if chains to the immediately preceding sibling carrying a v-if, so
		     putting the +N more div between them would chain the <ul> to IT - and with
		     extra === 0 (always, via the F16 batch cap) every bulk card would render
		     its targets twice, once as records and once as the old list. -->
		<template v-else-if="card.kind === 'verb'">
			<div v-if="verbRecord" class="jv-pcard-kv" data-verb-record>
				<span>{{ card.doctype }}</span>
				<b
					><a
						class="jv-pcard-reclink"
						:href="docUrl(card.doctype, verbRecord)"
						target="_blank"
						rel="noopener"
						>{{ verbRecord }}</a
					></b
				>
			</div>
			<div v-else class="jv-pcard-verb">{{ sentence }}</div>
			<div v-if="card.consequence" class="jv-pcard-consequence">{{ card.consequence }}</div>
			<div v-if="(card.records || []).length" class="jv-pcard-recs">
				<template v-for="(r, i) in card.records" :key="'vr' + i">
					<details v-if="r.rows.length" class="jv-rec" :open="i === 0 || sensitive">
						<summary>
							<span class="jv-chev" aria-hidden="true"></span>
							<a
								class="jv-rec-id jv-pcard-reclink"
								:href="docUrl(card.doctype, r.name)"
								target="_blank"
								rel="noopener"
								@click.stop
								>{{ r.name }}</a
							>
							<span v-if="r.title" class="jv-rec-title">{{ r.title }}</span>
						</summary>
						<dl class="jv-pcard-fields">
							<template v-for="(f, j) in r.rows" :key="'vf' + j">
								<template v-if="f.multiline"
									><dt class="jv-pcard-longlbl">{{ f.label }}</dt>
									<dd class="jv-pcard-longval">
										<div v-if="f.note" class="jv-pcard-diffnote">
											{{ f.note }}
										</div>
										<pre class="jv-pcard-body">{{ f.value }}</pre>
									</dd></template
								>
								<template v-else
									><dt>{{ f.label }}</dt>
									<dd>{{ f.value }}</dd></template
								>
							</template>
						</dl>
						<div
							v-for="(t, ti) in r.tables || []"
							:key="'vt' + ti"
							class="jv-pcard-table"
						>
							<div class="jv-pcard-table-head">
								{{ t.label }} · {{ t.count }} row<template v-if="t.count !== 1"
									>s</template
								>
							</div>
							<div v-if="t.note" class="jv-pcard-diffnote">{{ t.note }}</div>
							<div class="jv-pcard-table-scroll">
								<table>
									<thead>
										<tr>
											<th v-for="(c, ci) in t.columns" :key="'vc' + ci">
												{{ c }}
											</th>
										</tr>
									</thead>
									<tbody>
										<tr v-for="(row, ri) in t.rows" :key="'vrw' + ri">
											<td v-for="(cell, di) in row.cells" :key="'vd' + di">
												{{ cell }}
											</td>
										</tr>
									</tbody>
								</table>
							</div>
						</div>
					</details>
					<div v-else class="jv-pcard-kv" data-record-row>
						<span>{{ card.doctype }}</span>
						<b
							><a
								class="jv-pcard-reclink"
								:href="docUrl(card.doctype, r.name)"
								target="_blank"
								rel="noopener"
								>{{ r.name }}</a
							><span v-if="r.title" class="jv-rec-title"> {{ r.title }}</span></b
						>
					</div>
				</template>
			</div>
			<ul v-else-if="card.count > 1 && card.targets.length" class="jv-pcard-list">
				<li v-for="(t, i) in card.targets" :key="i">{{ t }}</li>
				<li v-if="card.extra > 0" class="jv-pcard-more">+{{ card.extra }} more</li>
			</ul>
			<div v-if="(card.records || []).length && card.extra > 0" class="jv-pcard-more">
				+{{ card.extra }} more
			</div>
		</template>

		<!-- email: cc/bcc/print format are v-if'd so an empty one adds no row. Without
		     them "you could not see who was copied" stayed true no matter what the
		     server sent. The body is a _MAX_BODY budget now, so it rides an expander -
		     open by default: this is the one tool that cannot be recalled. -->
		<template v-else-if="card.kind === 'email'">
			<div class="jv-pcard-kv">
				<span>To</span><b>{{ card.to }}</b>
			</div>
			<div v-if="card.cc" class="jv-pcard-kv">
				<span>Cc</span><b>{{ card.cc }}</b>
			</div>
			<div v-if="card.bcc" class="jv-pcard-kv">
				<span>Bcc</span><b>{{ card.bcc }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Subject</span><b>{{ card.subject }}</b>
			</div>
			<div v-if="card.print_format" class="jv-pcard-kv">
				<span>Print format</span><b>{{ card.print_format }}</b>
			</div>
			<div v-if="card.attachments?.length" class="jv-pcard-kv">
				<span>Attachments</span><b>{{ card.attachments.join(", ") }}</b>
			</div>
			<details v-if="card.body" class="jv-pcard-expand" open>
				<summary>Message</summary>
				<pre class="jv-pcard-body">{{ card.body }}</pre>
			</details>
		</template>

		<!-- whatsapp: approved template + filled variables + PDF notice + opt-in check -->
		<template v-else-if="card.kind === 'whatsapp'">
			<div class="jv-pcard-kv">
				<span>To</span>
				<b
					>{{ card.to }}<template v-if="card.contact"> ({{ card.contact }})</template></b
				>
			</div>
			<div v-if="card.doctype || card.name" class="jv-pcard-kv">
				<span>About</span><b>{{ [card.doctype, card.name].filter(Boolean).join(" ") }}</b>
			</div>
			<div v-if="card.template" class="jv-pcard-kv">
				<span>Template</span>
				<b
					>{{ card.template
					}}<template v-if="card.language"> ({{ card.language }})</template></b
				>
			</div>
			<div v-if="card.attachment" class="jv-pcard-kv">
				<span>Attachment</span><b>{{ card.attachment }}</b>
			</div>
			<div v-if="card.opt_in === false" class="jv-pcard-warn">
				No contact with this number has opted in to WhatsApp. Confirm sends it anyway and
				records the override.
			</div>
			<details v-if="card.body" class="jv-pcard-expand" open>
				<summary>Message</summary>
				<pre class="jv-pcard-body">{{ card.body }}</pre>
			</details>
		</template>

		<!-- bulk email: a mail-merge. Every message has its OWN recipient, subject and
		     body, so each gets its own expander - a count cannot stand in for 20
		     distinct irreversible emails. -->
		<template v-else-if="card.kind === 'bulk_email'">
			<div class="jv-pcard-head">
				Send {{ card.count }} email<template v-if="card.count !== 1">s</template>
			</div>
			<p class="jv-pcard-caption">
				Each message has its own recipient and body. Click one to read it.
			</p>
			<div class="jv-pcard-recs">
				<details
					v-for="(m, i) in card.messages"
					:key="'me' + i"
					class="jv-rec"
					:open="i === 0"
				>
					<summary>
						<span class="jv-chev" aria-hidden="true"></span>
						<span class="jv-rec-id">{{ m.recipients }}</span>
						<span v-if="m.subject" class="jv-rec-title">{{ m.subject }}</span>
					</summary>
					<div class="jv-rec-body">
						<div v-if="m.name" class="jv-pcard-kv">
							<span>About</span><b>{{ m.name }}</b>
						</div>
						<div v-if="m.cc" class="jv-pcard-kv">
							<span>Cc</span><b>{{ m.cc }}</b>
						</div>
						<div v-if="m.bcc" class="jv-pcard-kv">
							<span>Bcc</span><b>{{ m.bcc }}</b>
						</div>
						<div v-if="m.attachments?.length" class="jv-pcard-kv">
							<span>Attachments</span><b>{{ m.attachments.join(", ") }}</b>
						</div>
						<pre v-if="m.body" class="jv-pcard-body">{{ m.body }}</pre>
					</div>
				</details>
			</div>
			<!-- a merge from a query (send_email recipients_from) can hold hundreds:
			     every address Confirm will email, readable before confirming -->
			<details v-if="card.all_recipients?.length" class="jv-pcard-expand">
				<summary>All {{ card.all_recipients.length }} recipients</summary>
				<pre class="jv-pcard-body">{{ card.all_recipients.join("\n") }}</pre>
			</details>
			<div v-else-if="card.extra > 0" class="jv-pcard-more">
				+{{ card.extra }} more · full list in Details
			</div>
		</template>

		<!-- share: grantee + the permission flags. "Read for one person" and
		     "everyone + write + share" rendered identically before, and those grants are
		     the exact reason share_doc gates. Flags are filtered IN THE EXPRESSION:
		     v-for + v-if on one element is invalid in Vue 3 (v-if wins and cannot see
		     the loop variable), which only warns at compile and throws at render. -->
		<template v-else-if="card.kind === 'share'">
			<div class="jv-pcard-head">
				Share {{ card.doctype
				}}<template v-if="card.count > 1"> · {{ card.count }} records</template>
			</div>
			<div class="jv-pcard-kv">
				<span>Shared with</span><b>{{ card.grantee }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Grants</span>
				<b>
					<span
						v-for="f in card.flags.filter((x) => x.on)"
						:key="f.label"
						class="jv-chip"
						>{{ f.label }}</span
					>
					<span v-if="!card.flags.some((x) => x.on)" class="jv-pcard-empty">None</span>
				</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Notify by email</span><b>{{ card.notify ? "Yes" : "No" }}</b>
			</div>
			<div v-if="(card.records || []).length" class="jv-pcard-recs">
				<template v-for="(r, i) in card.records" :key="'sr' + i">
					<details v-if="r.rows.length" class="jv-rec" :open="i === 0">
						<summary>
							<span class="jv-chev" aria-hidden="true"></span>
							<a
								class="jv-rec-id jv-pcard-reclink"
								:href="docUrl(card.doctype, r.name)"
								target="_blank"
								rel="noopener"
								@click.stop
								>{{ r.name }}</a
							>
							<span v-if="r.title" class="jv-rec-title">{{ r.title }}</span>
						</summary>
						<dl class="jv-pcard-fields">
							<template v-for="(f, j) in r.rows" :key="'sf' + j"
								><dt>{{ f.label }}</dt>
								<dd>{{ f.value }}</dd></template
							>
						</dl>
					</details>
					<div v-else class="jv-pcard-kv" data-record-row>
						<span>{{ card.doctype }}</span>
						<b
							><a
								class="jv-pcard-reclink"
								:href="docUrl(card.doctype, r.name)"
								target="_blank"
								rel="noopener"
								>{{ r.name }}</a
							><span v-if="r.title" class="jv-rec-title"> {{ r.title }}</span></b
						>
					</div>
				</template>
			</div>
			<div v-if="card.extra > 0" class="jv-pcard-more">+{{ card.extra }} more</div>
		</template>

		<!-- assign: the assignee and the description that gets EMAILED to them -->
		<template v-else-if="card.kind === 'assign'">
			<div class="jv-pcard-head">
				Assign {{ card.doctype
				}}<template v-if="card.count > 1"> · {{ card.count }} records</template>
			</div>
			<div class="jv-pcard-kv">
				<span>Assign to</span><b>{{ card.assignee }}</b>
			</div>
			<div v-if="card.priority" class="jv-pcard-kv">
				<span>Priority</span><b>{{ card.priority }}</b>
			</div>
			<div v-if="card.date" class="jv-pcard-kv">
				<span>Due date</span><b>{{ card.date }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Notify by email</span><b>{{ card.notify ? "Yes" : "No" }}</b>
			</div>
			<pre v-if="card.description" class="jv-pcard-body">{{ card.description }}</pre>
			<div v-if="(card.records || []).length" class="jv-pcard-recs">
				<template v-for="(r, i) in card.records" :key="'ar' + i">
					<details v-if="r.rows.length" class="jv-rec" :open="i === 0">
						<summary>
							<span class="jv-chev" aria-hidden="true"></span>
							<a
								class="jv-rec-id jv-pcard-reclink"
								:href="docUrl(card.doctype, r.name)"
								target="_blank"
								rel="noopener"
								@click.stop
								>{{ r.name }}</a
							>
							<span v-if="r.title" class="jv-rec-title">{{ r.title }}</span>
						</summary>
						<dl class="jv-pcard-fields">
							<template v-for="(f, j) in r.rows" :key="'af' + j"
								><dt>{{ f.label }}</dt>
								<dd>{{ f.value }}</dd></template
							>
						</dl>
					</details>
					<div v-else class="jv-pcard-kv" data-record-row>
						<span>{{ card.doctype }}</span>
						<b
							><a
								class="jv-pcard-reclink"
								:href="docUrl(card.doctype, r.name)"
								target="_blank"
								rel="noopener"
								>{{ r.name }}</a
							><span v-if="r.title" class="jv-rec-title"> {{ r.title }}</span></b
						>
					</div>
				</template>
			</div>
			<div v-if="card.extra > 0" class="jv-pcard-more">+{{ card.extra }} more</div>
		</template>

		<!-- skill: PERSISTENT AGENT INSTRUCTIONS. The card was the literal string
		     "create_custom_skill". Scope is the tool's EFFECTIVE value, not the request. -->
		<template v-else-if="card.kind === 'skill'">
			<div class="jv-pcard-head">
				Create skill<template v-if="card.skill_name"> · {{ card.skill_name }}</template>
			</div>
			<div class="jv-pcard-kv">
				<span>Scope</span><b>{{ card.scope }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>User invocable</span><b>{{ card.user_invocable ? "Yes" : "No" }}</b>
			</div>
			<div v-if="card.description" class="jv-pcard-kv">
				<span>Description</span><b>{{ card.description }}</b>
			</div>
			<details v-if="card.instructions" class="jv-pcard-expand" open>
				<summary>Instructions · shape every future session</summary>
				<pre class="jv-pcard-body">{{ card.instructions }}</pre>
			</details>
		</template>

		<!-- wiki: replace_body_md is a full rewrite and says so -->
		<template v-else-if="card.kind === 'wiki'">
			<div class="jv-pcard-head">
				Update wiki<template v-if="card.slug"> · {{ card.slug }}</template>
			</div>
			<div v-if="card.title" class="jv-pcard-kv">
				<span>Title</span><b>{{ card.title }}</b>
			</div>
			<div v-if="card.scope" class="jv-pcard-kv">
				<span>Scope</span><b>{{ card.scope }}</b>
			</div>
			<div v-if="card.page_type" class="jv-pcard-kv">
				<span>Page type</span><b>{{ card.page_type }}</b>
			</div>
			<div v-if="card.ref" class="jv-pcard-kv">
				<span>About</span><b>{{ card.ref }}</b>
			</div>
			<div v-if="card.summary" class="jv-pcard-kv">
				<span>Summary</span><b>{{ card.summary }}</b>
			</div>
			<div v-if="card.mode === 'replace'" class="jv-pcard-warn">
				Replaces the entire page body
			</div>
			<div v-else-if="card.mode === 'append'" class="jv-pcard-caption">
				Appends a section; nothing already recorded is removed.
			</div>
			<details v-if="card.body" class="jv-pcard-expand" :open="card.mode === 'replace'">
				<summary>{{ card.mode === "replace" ? "New body" : "Added section" }}</summary>
				<pre class="jv-pcard-body">{{ card.body }}</pre>
			</details>
		</template>

		<!-- schedule_run: work set to run once, later, as the user -->
		<template v-else-if="card.kind === 'schedule'">
			<div class="jv-pcard-head">
				Run once<template v-if="card.name"> · {{ card.name }}</template>
			</div>
			<div class="jv-pcard-kv">
				<span>When</span><b>{{ card.when }}</b>
			</div>
			<div v-if="card.macro" class="jv-pcard-kv">
				<span>Macro</span><b>{{ card.macro }}</b>
			</div>
			<details v-if="card.prompt" class="jv-pcard-expand" open>
				<summary>What it will do</summary>
				<pre class="jv-pcard-body">{{ card.prompt }}</pre>
			</details>
			<p class="jv-pcard-caption jv-pcard-caption--after">
				Runs once as you, within a few minutes of that time, then the schedule switches
				itself off. You get a notification when it finishes. If it needs to change
				something, it waits for you to confirm it in that chat. To cancel or move it later,
				open the macro from the receipt.
			</p>
		</template>

		<!-- The agent needs a sign-in: the form opens in a Dialog, the secret never touches the chat. -->
		<template v-else-if="card.kind === 'login_request'">
			<div class="jv-pcard-head">Sign in to {{ card.host }}</div>
			<p v-if="loginSaved" class="jv-pcard-caption">
				{{ loginContinued ? "Saved. The agent is signing in." : "Saved." }}
			</p>
			<template v-else>
				<div v-if="card.origin" class="jv-pcard-site" data-site-check>
					<div class="jv-pcard-origin break-all font-mono font-semibold" data-origin>
						{{ card.origin }}
					</div>
					<div class="jv-pcard-caption">Check that this is the site you expect.</div>
					<div v-if="card.page_title_untrusted" class="jv-pcard-caption" data-page-title>
						Page title: {{ card.page_title_untrusted }}
					</div>
				</div>
				<p class="jv-pcard-caption">
					The agent needs you to sign in. Your password is saved in your private vault,
					not in the chat.
				</p>
				<div class="jv-pcard-actions">
					<Button
						v-if="itemId"
						variant="solid"
						label="Sign in"
						@click="loginOpen = true"
					/>
					<span v-else class="jv-pcard-caption">Sign in from the chat.</span>
					<Button
						v-if="canSignedIn"
						variant="ghost"
						label="I already signed in"
						data-signed-in
						@click="emit('signed-in')"
					/>
					<Button
						v-if="canDismiss"
						variant="ghost"
						label="Not now"
						@click="emit('dismiss')"
					/>
				</div>
			</template>
			<SiteLoginDialog
				v-model="loginOpen"
				:host="card.host"
				:card="itemId"
				:conversation="card.conversation || ''"
				:origin="card.origin || ''"
				:page-title="card.page_title_untrusted || ''"
				@saved="onLoginSaved"
			/>
		</template>

		<!-- A saved login this agent may use: the person says yes here before it is typed. -->
		<template v-else-if="card.kind === 'login_consent'">
			<div class="jv-pcard-head" data-consent-head>{{ card.headline }}</div>
			<p v-if="consentDone" class="jv-pcard-caption">Signing in.</p>
			<template v-else>
				<div v-if="card.origin" class="jv-pcard-site" data-site-check>
					<div class="jv-pcard-origin break-all font-mono font-semibold" data-origin>
						{{ card.origin }}
					</div>
					<div class="jv-pcard-caption">Check that this is the site you expect.</div>
				</div>
				<p class="jv-pcard-caption">
					The agent types your saved login on this page. It never sees your password.
				</p>
				<Checkbox
					v-if="itemId"
					label="Do not ask again for this site and this agent"
					:modelValue="noAsk"
					data-no-ask
					@update:modelValue="(v) => (noAsk = !!v)"
				/>
				<ErrorMessage :message="consentError" />
				<div class="jv-pcard-actions">
					<Button
						v-if="itemId"
						variant="solid"
						label="Sign in"
						:loading="consentBusy"
						data-consent-yes
						@click="signInNow"
					/>
					<span v-else class="jv-pcard-caption">Sign in from the chat.</span>
					<Button
						v-if="canSignedIn"
						variant="ghost"
						label="I already signed in"
						data-signed-in
						@click="emit('signed-in')"
					/>
					<Button
						v-if="canDismiss"
						variant="ghost"
						label="Not now"
						@click="emit('dismiss')"
					/>
				</div>
			</template>
		</template>

		<!-- The final pay click: the person says yes here first. -->
		<template v-else-if="card.kind === 'pay_approval'">
			<div class="jv-pcard-head" data-pay-head>{{ card.headline }}</div>
			<p v-if="payDone" class="jv-pcard-caption">Paying.</p>
			<template v-else>
				<div class="jv-pcard-kv" data-pay-host>
					<span>Site</span><b class="jv-pcard-lines break-all">{{ card.host }}</b>
				</div>
				<div v-if="card.page_title_untrusted" class="jv-pcard-caption" data-pay-title>
					Page title: {{ card.page_title_untrusted }}
				</div>
				<div class="jv-pcard-kv" data-pay-button>
					<span>Button</span><b class="jv-pcard-lines">{{ card.button }}</b>
				</div>
				<p v-if="card.warning" class="jv-pcard-caption" data-pay-warning>
					{{ card.warning }}
				</p>
				<div v-if="card.agent_says" class="jv-pcard-kv" data-pay-says>
					<span>The agent says</span><b class="jv-pcard-lines">{{ card.agent_says }}</b>
				</div>
				<ErrorMessage :message="payError" />
				<div class="jv-pcard-actions">
					<Button
						v-if="itemId"
						variant="solid"
						:label="payLabel(card)"
						:loading="payBusy"
						data-pay-yes
						@click="payNow"
					/>
					<span v-else class="jv-pcard-caption">Pay from the chat card.</span>
					<Button
						v-if="canDismiss"
						variant="ghost"
						label="Not now"
						data-pay-no
						@click="emit('dismiss')"
					/>
				</div>
			</template>
		</template>

		<!-- everyday writes (Amendments 15): a plain headline, the records, and the exact
		     text or tag that will be written, whole. Escaped text only, never v-html. -->
		<template v-else-if="card.kind === 'change'">
			<div class="jv-pcard-head">{{ card.headline }}</div>
			<div v-if="card.count > 1" class="jv-pcard-kv">
				<span>Records</span><b>{{ card.count }}</b>
			</div>
			<ul v-if="card.count > 1" class="jv-pcard-list">
				<li v-for="(t, i) in card.targets" :key="'ct' + i">{{ t }}</li>
			</ul>
			<div v-for="(r, i) in card.rows || []" :key="'cr' + i" class="jv-pcard-kv">
				<span>{{ r.label }}</span
				><b class="jv-pcard-lines">{{ r.value }}</b>
			</div>
			<template v-if="card.old_text">
				<div class="jv-pcard-kv">
					<span>{{ card.old_text.label }}</span>
				</div>
				<pre class="jv-pcard-body">{{ card.old_text.body }}</pre>
			</template>
			<template v-if="card.text">
				<div class="jv-pcard-kv">
					<span>{{ card.text.label }}</span>
				</div>
				<pre class="jv-pcard-body">{{ card.text.body }}</pre>
			</template>
		</template>

		<!-- save_agent (Amendments 9): exactly what is saved. A new agent shows every
		     setting; an update shows what changes and the counts of what stays. -->
		<template v-else-if="card.kind === 'agent'">
			<div class="jv-pcard-head">
				{{ card.action === "update" ? "Update agent" : "Create agent" }} ·
				{{
					card.action === "update"
						? card.current_name
						: nameEditable
						? nameShown
						: card.name
				}}
			</div>
			<!-- w71: a new agent's name, as a suggestion the person can change before Confirm. -->
			<div v-if="nameEditable" class="jv-pcard-name" data-agent-name>
				<FormControl
					type="text"
					label="Agent name"
					v-model="nameDraft"
					:disabled="nameBusy"
					@keydown.enter.prevent="saveName"
				/>
				<Button
					label="Use this name"
					:loading="nameBusy"
					:disabled="nameBusy || !nameDraft.trim() || nameDraft.trim() === nameShown"
					@click="saveName"
				/>
				<ErrorMessage v-if="nameError" :message="nameError" />
			</div>
			<div
				v-if="card.action === 'update' && card.name !== card.current_name"
				class="jv-pcard-kv"
			>
				<span>New name</span><b>{{ card.name }}</b>
			</div>
			<!-- TPL-2 S3: an agent made from a site template, and the person's answers. -->
			<div v-if="card.from_template" class="jv-pcard-kv">
				<span>From template</span
				><b
					>{{ card.from_template.name }} (version
					{{ card.from_template.version }})<template v-if="card.from_template.by">
						by {{ card.from_template.by }}</template
					></b
				>
			</div>
			<template v-if="card.answers?.length">
				<div class="jv-pcard-kv">
					<span>Your answers</span><b>{{ card.answers.length }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="a in card.answers" :key="'ans' + a.key">
						{{ a.text }}
						<div class="jv-pcard-sub">{{ a.answer }}</div>
					</li>
				</ul>
			</template>
			<!-- S3 review F1: what the template sets that the person reads before Confirm. -->
			<template v-if="card.description">
				<div class="jv-pcard-kv"><span>Description</span></div>
				<pre class="jv-pcard-body">{{ card.description }}</pre>
			</template>
			<div v-if="card.money_cap" class="jv-pcard-kv">
				<span>Money cap</span><b>{{ card.money_cap }}</b>
			</div>
			<div v-if="card.routines_allowed !== undefined" class="jv-pcard-kv">
				<span>Can run routines</span><b>{{ card.routines_allowed ? "Yes" : "No" }}</b>
			</div>
			<div v-if="card.shared_with > 0" class="jv-pcard-warn">
				Shared with {{ card.shared_with }} people or roles
			</div>
			<div class="jv-pcard-kv">
				<span>State</span>
				<b
					><Badge
						:label="card.enabled ? 'On' : 'Off'"
						:theme="card.enabled ? 'green' : 'gray'"
						variant="subtle"
						size="sm"
				/></b>
			</div>
			<!-- BLD-1: a new agent is its owner's draft until it goes live. -->
			<div v-if="card.is_draft" class="jv-pcard-kv">
				<span>Draft</span
				><b><Badge label="Only you" theme="blue" variant="subtle" size="sm" /></b>
			</div>
			<div v-else-if="card.goes_live" class="jv-pcard-kv">
				<span>Goes live</span><b>It can be shared; its routines stay off</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Model</span><b>{{ card.model_changed ? card.model : "Unchanged" }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Memory</span><b>{{ card.memory ? "On" : "Off" }}</b>
			</div>
			<div
				v-if="card.web !== undefined && (card.web_changed || card.action === 'create')"
				class="jv-pcard-kv"
			>
				<span>Web search</span><b>{{ card.web ? "On" : "Off" }}</b>
			</div>
			<div v-if="card.avatar?.changed" class="jv-pcard-kv">
				<span>Avatar</span><b>{{ card.avatar.shape }}, {{ card.avatar.color }}</b>
			</div>
			<template v-if="card.apps?.changed && card.apps.count">
				<div class="jv-pcard-kv">
					<span>Apps</span><b>{{ card.apps.count }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="(a, i) in card.apps.items" :key="'p' + i">
						{{ a.label || a.key }}
					</li>
				</ul>
			</template>
			<PendingCardConnect v-if="card.connect?.length" :connect="card.connect" />
			<template v-if="card.tools.changed">
				<!-- A level (Amendments 15): its label and plain lines, never tool names.
				     The level fully determines the tools, and the call carries the level. -->
				<template v-if="card.ability_lines?.length">
					<div
						v-if="card.ability_label && card.ability_label !== 'Standard'"
						class="jv-pcard-kv"
					>
						<span>Can do</span>
						<b
							><Badge
								:label="card.ability_label"
								theme="blue"
								variant="subtle"
								size="sm"
						/></b>
					</div>
					<ul class="jv-pcard-list">
						<li v-for="l in card.ability_lines" :key="'al' + l">{{ l }}</li>
					</ul>
				</template>
				<template v-else>
					<div v-if="!card.tools.count" class="jv-pcard-kv">
						<span>Tools</span><b>None</b>
					</div>
					<template v-if="card.tools.read.length">
						<div class="jv-pcard-kv">
							<span>Can read</span><b>{{ card.tools.read.length }}</b>
						</div>
						<ul class="jv-pcard-list">
							<li v-for="t in card.tools.read" :key="'r' + t">{{ t }}</li>
						</ul>
					</template>
					<template v-if="card.tools.write.length">
						<div class="jv-pcard-kv">
							<span
								><Badge
									label="Can change or send"
									theme="orange"
									variant="subtle"
									size="sm"
							/></span>
							<b>{{ card.tools.write.length }}</b>
						</div>
						<ul class="jv-pcard-list">
							<li v-for="t in card.tools.write" :key="'w' + t">{{ t }}</li>
						</ul>
					</template>
					<template v-if="card.tools.files?.length">
						<div class="jv-pcard-kv">
							<span>Makes files</span><b>{{ card.tools.files.length }}</b>
						</div>
						<ul class="jv-pcard-list">
							<li v-for="t in card.tools.files" :key="'f' + t">{{ t }}</li>
						</ul>
					</template>
					<template v-if="card.tools.routines?.length">
						<div class="jv-pcard-kv">
							<span>Adds routines to itself</span
							><b>{{ card.tools.routines.length }}</b>
						</div>
						<ul class="jv-pcard-list">
							<li v-for="t in card.tools.routines" :key="'o' + t">{{ t }}</li>
						</ul>
					</template>
				</template>
			</template>
			<div v-else class="jv-pcard-kv">
				<span>Tools: unchanged ({{ card.tools.count }})</span>
			</div>
			<template v-if="card.connector_actions.changed && card.connector_actions.count">
				<div class="jv-pcard-kv">
					<span>Connector actions</span>
					<b
						><Badge
							label="Can change or send"
							theme="orange"
							variant="subtle"
							size="sm"
					/></b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="(a, i) in card.connector_actions.items" :key="'a' + i">
						{{ a.label }}: {{ a.action }}
					</li>
				</ul>
			</template>
			<div v-else-if="!card.connector_actions.changed" class="jv-pcard-kv">
				<span>Connector actions: unchanged ({{ card.connector_actions.count }})</span>
			</div>
			<template v-if="card.skills.changed && card.skills.count">
				<div class="jv-pcard-kv">
					<span>Skills</span><b>{{ card.skills.count }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="s in card.skills.items" :key="'s' + s">
						{{ s }}
						<div v-if="skillNote(s)" class="jv-pcard-sub">{{ skillNote(s) }}</div>
					</li>
				</ul>
			</template>
			<div v-else-if="!card.skills.changed" class="jv-pcard-kv">
				<span>Skills: unchanged ({{ card.skills.count }})</span>
			</div>
			<details v-if="card.skill_texts?.items?.length" class="jv-pcard-expand">
				<summary>{{ card.skill_texts.label }}</summary>
				<template v-for="(k, i) in card.skill_texts.items" :key="'sk' + i">
					<div class="jv-pcard-sub">
						<b>{{ k.name }}</b
						><template v-if="k.description">: {{ k.description }}</template>
					</div>
					<pre v-if="k.body" class="jv-pcard-body">{{ k.body }}</pre>
				</template>
			</details>
			<!-- BLD-5: the test questions the owner asks in the draft chat. -->
			<template v-if="card.tests && card.tests.changed && card.tests.count">
				<div class="jv-pcard-kv">
					<span>Test questions</span><b>{{ card.tests.count }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="(t, i) in card.tests.items" :key="'t' + i">
						{{ t.question }}
						<div class="jv-pcard-sub">Expected: {{ t.expect }}</div>
					</li>
				</ul>
			</template>
			<template v-if="card.routines?.length">
				<div class="jv-pcard-kv">
					<span>Routines</span><b>{{ card.routines.length }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="(r, i) in card.routines" :key="'ar' + i">
						{{ r.title }}
						<div v-if="r.when" class="jv-pcard-sub">{{ r.when }}</div>
						<div v-for="(s, j) in r.steps" :key="'ars' + j" class="jv-pcard-sub">
							{{ s }}
						</div>
						<div class="jv-pcard-sub">
							{{ r.ask_first ? "Asks you first" : "Runs without asking"
							}}<template v-if="r.ask_first_forced">
								(the template ran it by itself)</template
							>
						</div>
						<details v-if="r.details_label" class="jv-pcard-expand">
							<summary>{{ r.details_label }}</summary>
							<pre v-if="r.details?.length" class="jv-pcard-body">{{
								r.details.join("\n")
							}}</pre>
							<pre v-if="r.raw" class="jv-pcard-body">{{ r.raw }}</pre>
						</details>
					</li>
				</ul>
				<div v-if="card.routines_off" class="jv-pcard-kv">
					<span>Routines saved switched off</span>
					<b><Badge label="Off" theme="gray" variant="subtle" size="sm" /></b>
				</div>
			</template>
			<details
				v-if="card.instructions.changed && card.instructions.folded"
				class="jv-pcard-expand"
			>
				<summary>{{ card.instructions.label || "Instructions" }}</summary>
				<pre class="jv-pcard-body">{{ card.instructions.text }}</pre>
			</details>
			<template v-else-if="card.instructions.changed">
				<div class="jv-pcard-kv"><span>Instructions</span></div>
				<pre class="jv-pcard-body">{{ card.instructions.text }}</pre>
			</template>
			<div v-else class="jv-pcard-kv"><span>Instructions: unchanged</span></div>
		</template>

		<!-- A new routine is only proposed (2026-12-23): nothing is saved here. Review steps opens
		     its page filled in, and the person saves it there. -->
		<template v-else-if="isRoutineProposal(card)">
			<div class="jv-pcard-head" data-proposal-head>{{ card.title }}</div>
			<p class="jv-pcard-caption" data-proposal-line>{{ proposalLine(card) }}</p>
			<div v-if="reviewRoute || canDismiss" class="jv-pcard-actions">
				<Button
					v-if="reviewRoute"
					variant="solid"
					label="Review steps"
					data-review-steps
					:route="reviewRoute"
				/>
				<Button
					v-if="canDismiss"
					variant="ghost"
					label="Discard"
					data-proposal-discard
					@click="emit('dismiss')"
				/>
			</div>
		</template>

		<!-- save_routine (Amendments 9): the agent, when it runs, every step, what
		     approving its writes will do, the caps. Always saved switched off. -->
		<template v-else-if="card.kind === 'routine'">
			<div class="jv-pcard-head">
				{{ card.action === "update" ? "Change routine" : "Save routine" }} ·
				{{ card.action === "update" ? card.current_title : card.title }}
			</div>
			<!-- An update: what changes, before and after (the server's diff); an older card has
			     no diff and shows the new title and what it was. -->
			<template v-if="card.action === 'update' && card.diff?.length">
				<div v-for="(d, i) in card.diff" :key="'rd' + i" class="jv-pcard-kv">
					<span>{{ d.label }}</span
					><b>{{ d.from }} → {{ d.to }}</b>
				</div>
			</template>
			<template v-else-if="card.action === 'update'">
				<div v-if="card.title !== card.current_title" class="jv-pcard-kv">
					<span>New title</span><b>{{ card.title }}</b>
				</div>
				<div class="jv-pcard-kv">
					<span>Now</span><b>{{ card.before }}</b>
				</div>
			</template>
			<div class="jv-pcard-kv">
				<span>Agent</span><b>{{ card.agent_name }}</b>
			</div>
			<div v-if="card.agent_owner" class="jv-pcard-kv">
				<span>Agent owner</span><b>{{ card.agent_owner }}</b>
			</div>
			<!-- A label the diff already shows (before → after) is not shown again. -->
			<div v-if="!inDiff('When')" class="jv-pcard-kv">
				<span>When</span><b>{{ card.trigger.schedule_text || card.trigger.text }}</b>
			</div>
			<div
				v-if="card.trigger.schedule_custom && card.trigger.cron"
				data-raw-schedule
				class="text-xs text-ink-gray-5"
			>
				{{ card.trigger.cron }}
			</div>
			<div v-if="card.trigger.next_run" class="jv-pcard-kv">
				<span>First run once switched on</span><b>{{ card.trigger.next_run }}</b>
			</div>
			<div v-if="card.trigger.condition" class="jv-pcard-kv">
				<span>Only if</span><b>{{ card.trigger.condition }}</b>
			</div>
			<div v-if="card.trigger.holidays" class="jv-pcard-kv">
				<span>Holidays</span><b>{{ card.trigger.holidays }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Steps · {{ routineSteps.length }}</span>
				<Button
					v-if="hasStepDetails"
					variant="ghost"
					size="sm"
					data-step-details-toggle
					:label="stepDetailsOpen ? 'Hide details' : 'Show details'"
					@click="stepDetailsOpen = !stepDetailsOpen"
				/>
			</div>
			<ol class="jv-pcard-steps">
				<li v-for="(st, i) in routineSteps" :key="'st' + i" data-routine-step>
					<span class="jv-pcard-stepnum">{{ i + 1 }}</span>
					<div class="jv-pcard-stepbody">
						<div class="text-p-sm text-ink-gray-8" data-step-title>{{ st.title }}</div>
						<div
							v-if="st.filter"
							class="break-words text-p-xs text-ink-gray-7"
							data-step-filter
						>
							{{ st.filter }}
						</div>
						<div
							v-if="stepDetailsOpen && st.detail"
							class="text-p-xs text-ink-gray-5"
							data-step-detail
						>
							{{ st.detail }}
						</div>
					</div>
				</li>
			</ol>
			<PendingCardConnect v-if="card.connect?.length" :connect="card.connect" />
			<ul v-if="card.will.length" class="jv-pcard-list">
				<li v-for="(w, i) in card.will" :key="'wl' + i">{{ w }}</li>
			</ul>
			<div class="jv-pcard-kv">
				<span>Each run</span
				><b>Up to {{ card.max_items }} items and {{ card.max_model_calls }} model calls</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Saved switched off</span>
				<b><Badge label="Off" theme="gray" variant="subtle" size="sm" /></b>
			</div>
			<div v-if="card.ask_first_off" class="jv-pcard-warn">
				It asks you first now. After this change it runs by itself. Each run writes exactly
				what its steps say, with no question.
			</div>
		</template>

		<!-- save_agent with template (TPL-2 S2): the agent saved as a site template. What is
		     kept, each question with its value now, what is left out, and the check's limit. -->
		<template v-else-if="card.kind === 'template'">
			<div class="jv-pcard-head">
				{{ card.action === "update" ? "Save new version" : "Save as template" }} ·
				{{ card.action === "update" ? card.current_name : card.name }}
			</div>
			<div
				v-if="card.action === 'update' && card.name !== card.current_name"
				class="jv-pcard-kv"
			>
				<span>New name</span><b>{{ card.name }}</b>
			</div>
			<div v-if="card.action === 'update'" class="jv-pcard-kv">
				<span>Version</span><b>{{ card.version }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>From agent</span><b>{{ card.agent_name }}</b>
			</div>
			<div v-if="card.summary" class="jv-pcard-kv">
				<span>Summary</span><b>{{ card.summary }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Brief</span><b>{{ card.brief ? "Kept" : "None" }}</b>
			</div>
			<template v-if="card.skills?.length">
				<div class="jv-pcard-kv">
					<span>Skills</span><b>{{ card.skills.length }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="s in card.skills" :key="'ts' + s">{{ s }}</li>
				</ul>
			</template>
			<template v-if="card.apps?.length">
				<div class="jv-pcard-kv">
					<span>Apps</span><b>{{ card.apps.length }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="a in card.apps" :key="'tap' + a">{{ a }}</li>
				</ul>
			</template>
			<template v-if="card.connector_actions?.length">
				<div class="jv-pcard-kv">
					<span>Connector actions</span>
					<b
						><Badge
							label="Can change or send"
							theme="orange"
							variant="subtle"
							size="sm"
					/></b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="(c, i) in card.connector_actions" :key="'tca' + i">{{ c }}</li>
				</ul>
			</template>
			<div v-if="card.money_cap" class="jv-pcard-kv">
				<span>Money cap</span><b>{{ card.money_cap }}</b>
			</div>
			<template v-if="card.routines?.length">
				<div class="jv-pcard-kv">
					<span>Routines</span><b>{{ card.routines.length }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="(r, i) in card.routines" :key="'tr' + i">
						{{ r.title }}
						<div v-if="r.when" class="jv-pcard-sub">{{ r.when }}</div>
						<div v-if="r.steps" class="jv-pcard-sub">
							{{ r.steps }} step<template v-if="r.steps !== 1">s</template> ·
							{{ r.ask_first ? "Asks you first" : "Runs without asking" }}
						</div>
					</li>
				</ul>
			</template>
			<template v-if="card.questions?.length">
				<div class="jv-pcard-kv">
					<span>Questions</span><b>{{ card.questions.length }}</b>
				</div>
				<ul class="jv-pcard-list">
					<li v-for="q in card.questions" :key="'tq' + q.key">
						{{ q.text }}
						<div v-if="q.now" class="jv-pcard-sub">Now: {{ q.now }}</div>
						<div v-if="q.choices?.length" class="jv-pcard-sub">
							Choices: {{ q.choices.join(", ") }}
						</div>
						<div v-if="q.range" class="jv-pcard-sub">{{ q.range }}</div>
						<div v-if="q.where" class="jv-pcard-sub">Used in: {{ q.where }}</div>
					</li>
				</ul>
			</template>
			<details v-if="card.stripped?.length" class="jv-pcard-expand">
				<summary>Left out ({{ card.stripped.length }})</summary>
				<ul class="jv-pcard-list">
					<li v-for="(l, i) in card.stripped" :key="'tl' + i">{{ l }}</li>
				</ul>
			</details>
			<div v-if="card.residual" class="jv-pcard-warn">{{ card.residual }}</div>
			<div class="jv-pcard-kv">
				<span>{{ card.sharing }}</span>
				<b
					><Badge
						:label="card.shared_with ? 'Shared' : 'Only you'"
						:theme="card.shared_with ? 'orange' : 'blue'"
						variant="subtle"
						size="sm"
				/></b>
			</div>
		</template>

		<!-- run_method -->
		<template v-else-if="card.kind === 'method'">
			<div class="jv-pcard-kv">
				<span>Method</span><b>{{ card.method }}</b>
			</div>
			<dl v-if="Object.keys(card.args).length" class="jv-pcard-fields">
				<template v-for="(v, k) in card.args" :key="k"
					><dt>{{ k }}</dt>
					<dd>{{ v }}</dd></template
				>
			</dl>
		</template>

		<!-- batch create -->
		<template v-else-if="card.kind === 'batch_create'">
			<div class="jv-pcard-head">
				Create {{ card.count }} record<template v-if="card.count !== 1">s</template>
			</div>
			<div v-if="(card.records || []).length" class="jv-pcard-recs">
				<details
					v-for="(r, i) in card.records"
					:key="'br' + i"
					class="jv-rec"
					:open="i === 0 || sensitive"
				>
					<summary>
						<span class="jv-chev" aria-hidden="true"></span>
						<span class="jv-rec-id"
							>{{ r.doctype }} <b>{{ r.name }}</b></span
						>
					</summary>
					<div class="jv-rec-body">
						<dl v-if="r.rows.length" class="jv-pcard-fields">
							<template v-for="(f, j) in r.rows" :key="'bf' + j">
								<template v-if="f.multiline"
									><dt class="jv-pcard-longlbl">{{ f.label }}</dt>
									<dd class="jv-pcard-longval">
										<div v-if="f.note" class="jv-pcard-diffnote">
											{{ f.note }}
										</div>
										<pre class="jv-pcard-body">{{ f.value }}</pre>
									</dd></template
								>
								<template v-else
									><dt>{{ f.label }}</dt>
									<dd>{{ f.value }}</dd></template
								>
							</template>
						</dl>
						<div v-if="r.extra > 0" class="jv-pcard-more">
							+{{ r.extra }} more fields
						</div>
						<div
							v-for="(t, ti) in r.tables || []"
							:key="'bt' + ti"
							class="jv-pcard-table"
						>
							<div class="jv-pcard-table-head">
								{{ t.label }} · {{ t.count }} row<template v-if="t.count !== 1"
									>s</template
								>
							</div>
							<div v-if="t.note" class="jv-pcard-diffnote">{{ t.note }}</div>
							<div class="jv-pcard-table-scroll">
								<table>
									<thead>
										<tr>
											<th v-for="(c, ci) in t.columns" :key="'bc' + ci">
												{{ c }}
											</th>
										</tr>
									</thead>
									<tbody>
										<tr v-for="(row, ri) in t.rows" :key="'brw' + ri">
											<td v-for="(cell, di) in row.cells" :key="'bd' + di">
												{{ cell }}
											</td>
										</tr>
									</tbody>
								</table>
							</div>
							<div v-if="tableNote(t)" class="jv-pcard-more">{{ tableNote(t) }}</div>
						</div>
					</div>
				</details>
			</div>
			<ul v-else class="jv-pcard-list">
				<li v-for="(r, i) in card.rows" :key="i">
					{{ r.doctype }} <b>{{ r.name }}</b>
				</li>
				<li v-if="card.extra > 0" class="jv-pcard-more">+{{ card.extra }} more</li>
			</ul>
			<div v-if="(card.records || []).length && card.extra > 0" class="jv-pcard-more">
				+{{ card.extra }} more
			</div>
		</template>

		<!-- bulk update: one collapsible from→to preview per record -->
		<template v-else-if="card.kind === 'bulk_update'">
			<div class="jv-pcard-head">
				Update {{ card.count }} {{ card.doctype }} record<template v-if="card.count !== 1"
					>s</template
				><span v-if="card.varying" class="jv-pcard-sub"> · varying changes</span>
			</div>
			<p v-if="!sensitive" class="jv-pcard-caption">Click a record to review its changes.</p>
			<div class="jv-pcard-recs">
				<details
					v-for="(r, i) in card.records"
					:key="i"
					class="jv-rec"
					:open="i === 0 || sensitive"
				>
					<summary>
						<span class="jv-chev" aria-hidden="true"></span>
						<a
							class="jv-rec-id jv-pcard-reclink"
							:href="docUrl(card.doctype, r.name)"
							target="_blank"
							rel="noopener"
							@click.stop
							>{{ r.name }}</a
						>
						<span v-if="r.title" class="jv-rec-title">{{ r.title }}</span>
						<span v-if="r.fields?.length" class="jv-rec-fields">{{
							r.fields.join(" · ")
						}}</span>
					</summary>
					<div class="jv-rec-body">
						<template v-for="(d, j) in r.diff" :key="j">
							<div v-if="d.from_table || d.to_table" class="jv-pcard-diffblock">
								<span class="jv-pcard-lbl">{{ d.label }}</span>
								<div
									v-for="side in diffTablesOf(d)"
									:key="side.name"
									class="jv-pcard-table jv-pcard-difftable"
								>
									<div class="jv-pcard-table-head">
										{{ side.heading }}
									</div>
									<div
										v-if="side.table && side.table.note"
										class="jv-pcard-diffnote"
									>
										{{ side.table.note }}
									</div>
									<div v-if="side.table" class="jv-pcard-table-scroll">
										<table>
											<thead>
												<tr>
													<th
														v-for="(c, ci) in side.table.columns"
														:key="'c' + ci"
													>
														{{ c }}
													</th>
												</tr>
											</thead>
											<tbody>
												<tr
													v-for="(r, ri) in side.table.rows"
													:key="'r' + ri"
												>
													<td
														v-for="(cell, di) in r.cells"
														:key="'d' + di"
													>
														{{ cell }}
													</td>
												</tr>
											</tbody>
										</table>
									</div>
								</div>
							</div>
							<div
								v-else-if="d.lines?.length || d.multiline"
								class="jv-pcard-diffblock"
							>
								<span class="jv-pcard-lbl">{{ d.label }}</span>
								<div v-if="d.note" class="jv-pcard-diffnote">{{ d.note }}</div>
								<pre v-if="d.lines?.length" class="jv-pcard-ldiff"><span
									v-for="(l, li) in d.lines"
									:key="li"
									:class="'jv-ld-' + diffLineView(l).kind"
									>{{ diffLineView(l).text }}</span></pre>
								<pre v-else class="jv-pcard-body">{{ d.to }}</pre>
								<details v-if="d.lines?.length" class="jv-pcard-fulltext">
									<summary>Full new text</summary>
									<pre class="jv-pcard-body">{{ d.to }}</pre>
								</details>
								<details class="jv-pcard-fulltext">
									<summary>Current text</summary>
									<pre class="jv-pcard-body">{{ d.from }}</pre>
								</details>
							</div>
							<div v-else class="jv-pcard-diffrow">
								<span class="jv-pcard-lbl">{{ d.label }}</span>
								<span class="jv-pcard-vals">
									<span class="jv-pcard-from">{{ d.from || "(empty)" }}</span>
									<span class="jv-pcard-arrow">→</span>
									<span class="jv-pcard-to">{{ d.to || "(empty)" }}</span>
								</span>
							</div>
						</template>
						<div v-if="!r.diff.length" class="jv-pcard-empty">No field changes.</div>
					</div>
				</details>
			</div>
			<div v-if="card.extra > 0" class="jv-pcard-more">
				+{{ card.extra }} more · full list in Details
			</div>
		</template>

		<!-- import: run_import (bulk load via Frappe's Data Import). Rows vs records
		     shown distinctly - a flat file with a mapped child table can fan out into
		     more records than sheet rows (confirm_card.py::_import_card). Cells are
		     already secret-masked server-side ("[hidden]"); escaped interpolation
		     only, never v-html. -->
		<template v-else-if="card.kind === 'import'">
			<div class="jv-pcard-head">Import into {{ card.doctype }}</div>
			<div class="jv-pcard-kv">
				<span>Import type</span><b>{{ card.import_type }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>File</span><b>{{ card.file }}</b>
			</div>
			<div class="jv-pcard-kv">
				<span>Rows → records</span><b>{{ card.total_rows }} → {{ card.total_records }}</b>
			</div>
			<div v-if="card.submit_after_import" class="jv-pcard-warn">
				Will submit each record after import
			</div>
			<div v-if="(card.sample?.rows || []).length" class="jv-pcard-table">
				<div class="jv-pcard-table-head">Preview</div>
				<div class="jv-pcard-table-scroll">
					<table>
						<thead>
							<tr>
								<th v-for="(c, ci) in card.sample.columns" :key="'ic' + ci">
									{{ c }}
								</th>
							</tr>
						</thead>
						<tbody>
							<tr v-for="(r, ri) in card.sample.rows" :key="'ir' + ri">
								<td v-for="(cell, di) in r.cells" :key="'id' + di">{{ cell }}</td>
							</tr>
						</tbody>
					</table>
				</div>
				<div v-if="card.sample.extra_cols > 0" class="jv-pcard-more">
					+{{ card.sample.extra_cols }} more columns
				</div>
			</div>
			<div v-else class="jv-pcard-empty">No preview rows.</div>
			<ul v-if="(card.advisory || []).length" class="jv-pcard-list">
				<li v-for="(a, i) in card.advisory" :key="'ia' + i">{{ a }}</li>
			</ul>
			<div v-if="(card.columns?.unmapped || []).length" class="jv-pcard-more">
				Unmapped columns ignored: {{ card.columns.unmapped.join(", ") }}
			</div>
		</template>

		<!-- Full-plan outline (P1, additive `card.plan`, no new CARD_KIND): OUTSIDE
		     the kind switch above so it renders beside whatever kind step 1 is. See
		     PlanOutline.vue's own header comment for the design (§3.5). -->
		<PlanOutline v-if="card.plan?.steps?.length" :plan="card.plan" />

		<details v-if="details" class="jv-pcard-details">
			<summary>Details</summary>
			<pre>{{ details }}</pre>
		</details>
	</div>
</template>

<style scoped>
/* The card's own palette: the chat's variables when it sits inside the chat (its
   container binds them inline), else the same light / dark values, so the card is
   styled wherever it is mounted (the Approval Board detail panes have none). */
.jv-pcard {
	--pc-amber: var(--amber, #d97706);
	--pc-border: var(--border, #e8e8ec);
	--pc-green: var(--green, #16a34a);
	--pc-red: var(--red, #dc2626);
	--pc-surface-1: var(--surface-1, #f7f7f8);
	--pc-surface-2: var(--surface-2, #f1f1f3);
	--pc-text: var(--text, #171717);
	--pc-text-2: var(--text-2, #4a4a4f);
	--pc-text-3: var(--text-3, #6d6d76);
	font-size: 12.5px;
	color: var(--pc-text);
}
html[data-theme="dark"] .jv-pcard {
	--pc-amber: var(--amber, #fbbf24);
	--pc-border: var(--border, #2c2c34);
	--pc-green: var(--green, #34d399);
	--pc-red: var(--red, #f87171);
	--pc-surface-1: var(--surface-1, #1d1d22);
	--pc-surface-2: var(--surface-2, #26262d);
	--pc-text: var(--text, #ededf2);
	--pc-text-2: var(--text-2, #b6b6c0);
	--pc-text-3: var(--text-3, #7e7e8a);
}
.jv-pcard-head {
	font-weight: 600;
	margin-bottom: 6px;
	overflow-wrap: anywhere;
}
.jv-pcard-verb {
	font-weight: 500;
	overflow-wrap: anywhere;
}
/* what the verb does (described card: nothing ran at park) */
.jv-pcard-consequence {
	margin-top: 2px;
	color: var(--pc-text-2);
	overflow-wrap: anywhere;
}
/* risk banner: a sensitive or structural change leads the card */
.jv-pcard-banner {
	display: flex;
	align-items: flex-start;
	gap: 7px;
	margin-bottom: 8px;
	padding: 6px 9px;
	border-radius: 6px;
	background: var(--pc-surface-2);
	border-left: 2px solid var(--pc-red, var(--pc-text-3));
	color: var(--pc-text);
	font-weight: 500;
	overflow-wrap: anywhere;
}
.jv-pcard-banner-icon {
	flex: none;
	width: 14px;
	height: 14px;
	margin-top: 1px;
	fill: none;
	stroke: var(--pc-red, var(--pc-text-3));
	stroke-width: 1.5;
	stroke-linecap: round;
	stroke-linejoin: round;
}
/* A sensitive card: the title first, then the risk sentence as plain grey text (the red lives
   only in SafetyConfirm's top strip), then the rest. */
.jv-pcard-sens {
	display: flex;
	flex-direction: column;
}
.jv-pcard-sens > * {
	order: 2;
}
.jv-pcard-sens > .jv-pcard-head {
	order: 0;
	margin-bottom: 2px;
}
.jv-pcard-sens > .jv-pcard-banner,
.jv-pcard-sens > .jv-pcard-warnline {
	order: 1;
	padding: 0;
	margin-bottom: 8px;
	background: none;
	border-left: 0;
	border-radius: 0;
	font-weight: 400;
	color: var(--pc-text-3);
}
.jv-pcard-sens .jv-pcard-banner-icon {
	display: none;
}
/* the trial's one warning line (jobs to start, a rolled-back hook) */
.jv-pcard-warnline {
	margin-bottom: 8px;
	padding: 5px 9px;
	border-radius: 6px;
	background: var(--pc-surface-2);
	border-left: 2px solid var(--pc-amber, var(--pc-text-3));
	color: var(--pc-text);
	overflow-wrap: anywhere;
}
/* sensitive card: a long value takes the full width in its own block */
.jv-pcard-fields .jv-pcard-longlbl,
.jv-pcard-fields .jv-pcard-longval {
	grid-column: 1 / -1;
}
.jv-pcard-fields .jv-pcard-longval {
	text-align: left;
}
.jv-pcard-longval .jv-pcard-body {
	margin-top: 0;
	max-height: 320px;
}
/* sensitive update: Field | Now | New, the new value bold */
.jv-pcard-safetable {
	width: 100%;
	border-collapse: collapse;
	margin-top: 4px;
}
.jv-pcard-safetable th {
	text-align: left;
	font-weight: 500;
	color: var(--pc-text-3);
	padding: 4px 8px 4px 0;
}
.jv-pcard-safetable td {
	padding: 5px 8px 5px 0;
	border-top: 1px solid var(--pc-border, var(--pc-surface-2));
	overflow-wrap: anywhere;
	vertical-align: top;
}
.jv-pcard-safetable .jv-pcard-now {
	color: var(--pc-text-3);
}
.jv-pcard-safetable .jv-pcard-new {
	font-weight: 700;
	color: var(--pc-text);
}
/* sensitive update: a line diff of a multi-line value, the full texts behind it */
.jv-pcard-diffblock {
	padding: 4px 0;
}
.jv-pcard-ldiff {
	margin: 4px 0 0;
	padding: 6px 0;
	background: var(--pc-surface-2);
	border-radius: 7px;
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 11.5px;
	line-height: 1.5;
	max-height: 320px;
	overflow: auto;
}
.jv-pcard-ldiff > span {
	display: block;
	padding: 0 10px;
	white-space: pre-wrap;
	word-break: break-word;
}
.jv-ld-add {
	background: color-mix(in srgb, var(--pc-green, #2f9e44) 14%, transparent);
}
.jv-ld-del {
	background: color-mix(in srgb, var(--pc-red, #e03131) 14%, transparent);
}
.jv-ld-gap {
	color: var(--pc-text-3);
}
.jv-pcard-diffnote {
	margin-top: 2px;
	color: var(--pc-text-2);
	font-size: 11.5px;
}
.jv-pcard-difftable {
	margin-top: 6px;
}
.jv-pcard-diffblock > .jv-pcard-body {
	max-height: 320px;
}
.jv-pcard-fulltext {
	margin-top: 4px;
}
.jv-pcard-fulltext summary {
	cursor: pointer;
	color: var(--pc-text-3);
	font-size: 11.5px;
	user-select: none;
}
.jv-pcard-fields {
	display: grid;
	grid-template-columns: auto 1fr;
	gap: 3px 12px;
	margin: 0;
}
.jv-pcard-fields dt {
	color: var(--pc-text-3);
}
.jv-pcard-fields dd {
	margin: 0;
	text-align: right;
	overflow-wrap: anywhere;
}
.jv-pcard-diffrow {
	display: grid;
	grid-template-columns: 1fr auto auto auto;
	gap: 8px;
	align-items: baseline;
	padding: 2px 0;
}
.jv-pcard-lbl {
	color: var(--pc-text-3);
}
.jv-pcard-from {
	color: var(--pc-text-3);
	text-decoration: line-through;
	overflow-wrap: anywhere;
}
.jv-pcard-arrow {
	color: var(--pc-text-3);
}
.jv-pcard-to {
	color: var(--pc-text);
	overflow-wrap: anywhere;
}
/* the old and new value of one diff row; a plain pass-through where the row is the old three columns */
.jv-pcard-vals {
	display: contents;
}
.jv-pcard-kv .jv-rec-title {
	margin-left: 8px;
}
.jv-pcard-reclink {
	color: inherit;
	text-decoration: none;
	border-bottom: 1px dashed currentColor;
}
.jv-pcard-empty {
	color: var(--pc-text-3);
	font-style: italic;
}
.jv-pcard-name {
	display: flex;
	flex-direction: column;
	gap: 6px;
	padding: 4px 0 8px;
}
.jv-pcard-kv {
	display: flex;
	justify-content: space-between;
	gap: 12px;
	padding: 2px 0;
}
.jv-pcard-kv span {
	color: var(--pc-text-3);
}
.jv-pcard-kv b {
	font-weight: 500;
	text-align: right;
	overflow-wrap: anywhere;
}
/* a row value with several lines (the sites of a computer) reads one per line */
.jv-pcard-kv b.jv-pcard-lines {
	white-space: pre-line;
}
.jv-pcard-list {
	margin: 4px 0 0;
	padding-left: 18px;
}
.jv-pcard-list li {
	padding: 1px 0;
	overflow-wrap: anywhere;
}
.jv-pcard-steps {
	list-style: none;
	margin: 4px 0 6px;
	padding: 0;
	display: flex;
	flex-direction: column;
	gap: 6px;
}
.jv-pcard-steps li {
	display: flex;
	gap: 8px;
	align-items: flex-start;
}
.jv-pcard-stepnum {
	flex: none;
	width: 18px;
	height: 18px;
	border-radius: 50%;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	font-size: 11px;
	color: var(--pc-text-3);
	border: 1px solid var(--pc-border, currentColor);
}
.jv-pcard-stepbody {
	min-width: 0;
	overflow-wrap: anywhere;
}
.jv-pcard-more {
	list-style: none;
	color: var(--pc-text-3);
}
/* create: a proposed child table, scrolling inside its own box so the card never
   scrolls the page sideways */
.jv-pcard-table {
	margin-top: 10px;
}
.jv-pcard-table-head {
	font-size: 11.5px;
	color: var(--pc-text-3);
	margin-bottom: 4px;
}
.jv-pcard-table-scroll {
	overflow-x: auto;
	max-height: 240px;
	overflow-y: auto;
}
.jv-pcard-table table {
	border-collapse: collapse;
	width: 100%;
	font-size: 12px;
}
.jv-pcard-table th,
.jv-pcard-table td {
	text-align: left;
	padding: 4px 8px;
	border-bottom: 1px solid var(--pc-surface-2);
	white-space: nowrap;
}
.jv-pcard-table th {
	color: var(--pc-text-3);
	font-weight: 500;
}
.jv-pcard-table td {
	font-variant-numeric: tabular-nums;
}
/* scoped: .jv-pcard-more is shared with the verb/batch_create <li>s */
.jv-pcard-table .jv-pcard-more {
	font-size: 11.5px;
	margin-top: 4px;
}
/* bulk update: collapsible per-record from→to list */
.jv-pcard-sub {
	font-weight: 400;
	color: var(--pc-text-3);
}
.jv-pcard-caption {
	font-size: 11.5px;
	color: var(--pc-text-3);
	margin: 0 0 8px;
}
.jv-pcard-origin {
	margin: 4px 0 2px;
}
.jv-pcard-actions {
	display: flex;
	gap: 8px;
	margin-top: 4px;
}
.jv-pcard-caption--after {
	margin-top: 8px;
}
/* The list scrolls past 320px, and its scrollbar takes the right edge: without the
   padding the right-aligned values ran into it (#811). */
.jv-pcard-recs {
	display: flex;
	flex-direction: column;
	max-height: 320px;
	overflow-y: auto;
	padding-right: 10px;
	overscroll-behavior: contain;
	-webkit-overflow-scrolling: touch;
}
.jv-rec {
	border-top: 1px solid var(--pc-surface-2);
}
.jv-rec:first-child {
	border-top: none;
}
.jv-rec > summary {
	list-style: none;
	cursor: pointer;
	display: flex;
	align-items: center;
	gap: 9px;
	min-height: 38px;
	padding: 6px 2px;
	border-radius: 6px;
	user-select: none;
	-webkit-tap-highlight-color: transparent;
}
.jv-rec > summary::-webkit-details-marker {
	display: none;
}
.jv-rec > summary::marker {
	content: "";
}
.jv-rec > summary:hover {
	background: var(--pc-surface-1);
}
.jv-rec > summary:focus-visible {
	outline: 2px solid var(--blue, var(--pc-text));
	outline-offset: -2px;
}
.jv-chev {
	flex: none;
	width: 7px;
	height: 7px;
	border-right: 1.6px solid var(--pc-text-3);
	border-bottom: 1.6px solid var(--pc-text-3);
	transform: rotate(-45deg);
	transition: transform 0.15s ease;
	margin-left: 2px;
}
.jv-rec[open] > summary .jv-chev {
	transform: rotate(45deg);
}
/* verb: a name-only record (missing or unreadable) gets no expander, so it needs
   the <summary> row's metrics by hand to line up with its expandable siblings. */
.jv-rec-bare {
	display: flex;
	align-items: center;
	gap: 9px;
	min-height: 38px;
	padding: 6px 2px 6px 18px;
}
.jv-rec-id {
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 11.5px;
	color: var(--pc-text);
	font-weight: 500;
	flex: none;
}
.jv-rec-title {
	font-size: 11.5px;
	color: var(--pc-text);
	overflow-wrap: anywhere;
}
.jv-rec-fields {
	font-size: 11.5px;
	color: var(--pc-text-3);
	margin-left: auto;
	text-align: right;
	overflow-wrap: anywhere;
}
.jv-rec-body {
	padding: 2px 2px 8px 19px;
}
@media (max-width: 460px) {
	.jv-rec-body .jv-pcard-diffrow {
		grid-template-columns: 1fr auto 1fr;
	}
	.jv-rec-body .jv-pcard-lbl {
		grid-column: 1 / -1;
	}
}
@media (prefers-reduced-motion: reduce) {
	.jv-chev {
		transition: none;
	}
}
.jv-pcard-body {
	margin: 6px 0 0;
	padding: 8px 10px;
	background: var(--pc-surface-2);
	border-radius: 7px;
	white-space: pre-wrap;
	word-break: break-word;
	max-height: 200px;
	overflow-y: auto;
	font-size: 12px;
	line-height: 1.5;
}
/* share: one chip per GRANTED permission (filtered server-side value, not the request) */
.jv-chip {
	display: inline-block;
	margin-left: 4px;
	padding: 1px 7px;
	border-radius: 999px;
	background: var(--pc-surface-2);
	border: 1px solid var(--pc-border);
	font-size: 11px;
	font-weight: 500;
	color: var(--pc-text);
}
/* wiki: a full-body replace is a rewrite, not an edit - it must not read as routine */
.jv-pcard-warn {
	margin-top: 6px;
	padding: 5px 9px;
	border-radius: 6px;
	background: var(--pc-surface-2);
	border-left: 2px solid var(--pc-red, var(--pc-text-3));
	color: var(--pc-text);
	font-weight: 500;
}
/* long-form bodies (skill instructions, wiki body, one email) - an 8k body must not
   dominate the card, so it collapses; the expander itself stays visible */
.jv-pcard-expand {
	margin-top: 8px;
}
.jv-pcard-expand summary {
	cursor: pointer;
	color: var(--pc-text-3);
	font-size: 11.5px;
	user-select: none;
}
.jv-pcard-expand .jv-pcard-body {
	max-height: 260px;
}
.jv-pcard-details {
	margin-top: 8px;
}
.jv-pcard-details summary {
	cursor: pointer;
	color: var(--pc-text-3);
	font-size: 11.5px;
	user-select: none;
}
.jv-pcard-details pre {
	margin: 6px 0 0;
	padding: 9px 11px;
	background: var(--pc-surface-2);
	border: 1px solid var(--pc-border);
	border-radius: 7px;
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 11.5px;
	line-height: 1.5;
	white-space: pre-wrap;
	word-break: break-word;
	max-height: 260px;
	overflow-y: auto;
}
</style>
