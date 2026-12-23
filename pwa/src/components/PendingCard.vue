<script setup>
// Renders the server-built "what will change" summary (F9) for a parked write's
// approval sheet - replacing the raw-JSON dump. The structured card comes from
// jarvis/chat/confirm_card.py (kind = create | update | bulk_update | verb | email |
// bulk_email | share | assign | skill | wiki | method | batch_create | import |
// change | agent | routine | template),
// already perm-filtered + size-capped + secret-masked server-side. Logic
// (verbSentence) is the SAME helper the desktop uses (@shared). All values render
// as escaped text; the raw dry-run JSON stays behind a Details expander.
//
// A kind rendered here ALSO needs an entry in CARD_KINDS
// (@shared/lib/actionSummary.js): pendingCardOf returns null for a kind not in that
// set and the sheet falls back to the raw preview, so a branch added here alone is
// dead code.
//
// Round 2 (J1-cards), the same as the desktop card and from the same @shared
// helpers, all optional: the risk banner first, then ONE warning line from the
// trial; a verb's consequence line; and on a sensitive card the record in full (a
// ``multiline`` value in its own block, an update's ``lines`` diff beside the full
// texts).
import { computed, ref } from "vue";
import { Badge, Button, FormControl } from "frappe-ui";
import * as api from "../api.js";

import {
	cardBannerOf,
	cardWarningOf,
	diffLineView,
	diffTablesOf,
	verbSentence,
} from "@shared/lib/actionSummary.js";
import PlanOutline from "./PlanOutline.vue";

const props = defineProps({
	card: { type: Object, required: true },
	details: { type: String, default: "" },
	// the token of the pending item: a new agent's name can be changed only on a card that has it
	itemId: { type: String, default: "" },
});

// BLD-4: the apps a builder card needs that are not connected yet (server: card.connect).
const needsApps = computed(() =>
	(props.card.connect || [])
		.filter((c) => !c.ready)
		.map((c) => c.label)
		.join(", ")
);
// w71: the model's name for a NEW agent is a suggestion; the person confirms or changes it here
// before Confirm (same as the desktop card).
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
		const res = await api.renameAgentCard(props.itemId, nameDraft.value);
		const data = (res && res.data) || (res && res.message && res.message.data) || {};
		nameShown.value = data.name || nameDraft.value;
		nameDraft.value = nameShown.value;
	} catch (e) {
		nameError.value =
			(e && e.messages && e.messages[0]) || (e && e.message) || "The name was not saved.";
	} finally {
		nameBusy.value = false;
	}
}

const sentence = computed(() => (props.card.kind === "verb" ? verbSentence(props.card) : ""));
const banner = computed(() => cardBannerOf(props.card));
// An update card's diff line for this label (the routine card shows it there, not twice).
const inDiff = (label) =>
	props.card.action === "update" && (props.card.diff || []).some((d) => d && d.label === label);
// A sensitive card opens every record: nothing it changes hides behind a click.
const sensitive = computed(() => props.card.risk === "sensitive");
const warning = computed(() => cardWarningOf(props.card));

// The remainder line for a proposed child table. Duplicated from the desktop card
// rather than shared: the two TEMPLATES are deliberately separate (different class
// and token vocabularies), and only @shared lib logic crosses. unknown_columns MUST
// surface - the server counts keys it dropped rather than rendering them, and a
// count nobody sees makes a silent drop silent again.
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
	<div class="jv-pc">
		<!-- The risk leads (role="note"), then the trial's one warning line. -->
		<div v-if="banner" class="jv-pc-banner" :class="'jv-pc-banner-' + banner.risk" role="note">
			<svg class="jv-pc-banner-icon" viewBox="0 0 16 16" aria-hidden="true">
				<path d="M8 1.6 15 14.2H1L8 1.6Z" />
				<path d="M8 6.2v3.6M8 11.6v.2" />
			</svg>
			<span>{{ banner.text }}</span>
		</div>
		<div v-if="warning" class="jv-pc-warnline" role="note">{{ warning }}</div>

		<template v-if="card.kind === 'create'">
			<div class="jv-pc-head">
				Create {{ card.doctype }}<template v-if="card.name"> · {{ card.name }}</template>
			</div>
			<div
				v-for="(r, i) in card.rows"
				:key="i"
				:class="r.multiline ? 'jv-pc-long' : 'jv-pc-kv'"
			>
				<template v-if="r.multiline"
					><span class="jv-pc-lbl">{{ r.label }}</span>
					<div v-if="r.note" class="jv-pc-diffnote">{{ r.note }}</div>
					<pre class="jv-pc-body">{{ r.value }}</pre>
				</template>
				<template v-else
					><span>{{ r.label }}</span
					><b>{{ r.value }}</b></template
				>
			</div>
			<div v-if="!card.rows.length && !(card.tables || []).length" class="jv-pc-empty">
				No fields set.
			</div>
			<div v-for="(t, ti) in card.tables || []" :key="'t' + ti" class="jv-pc-table">
				<div class="jv-pc-table-head">
					{{ t.label }} · {{ t.count }} row<template v-if="t.count !== 1">s</template>
				</div>
				<div v-if="t.note" class="jv-pc-diffnote">{{ t.note }}</div>
				<div class="jv-pc-table-scroll">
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
				<div v-if="tableNote(t)" class="jv-pc-more">{{ tableNote(t) }}</div>
			</div>
		</template>

		<template v-else-if="card.kind === 'update'">
			<div class="jv-pc-head">
				Update {{ card.doctype }}<template v-if="card.name"> · {{ card.name }}</template
				><template v-if="card.title"> · {{ card.title }}</template>
			</div>
			<template v-for="(d, i) in card.diff" :key="i">
				<div v-if="d.from_table || d.to_table" class="jv-pc-diffblock">
					<span class="jv-pc-lbl">{{ d.label }}</span>
					<div
						v-for="side in diffTablesOf(d)"
						:key="side.name"
						class="jv-pc-table jv-pc-difftable"
					>
						<div class="jv-pc-table-head">
							{{ side.heading }}
						</div>
						<div v-if="side.table && side.table.note" class="jv-pc-diffnote">
							{{ side.table.note }}
						</div>
						<div v-if="side.table" class="jv-pc-table-scroll">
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
				<div v-else-if="d.lines?.length || d.multiline" class="jv-pc-diffblock">
					<span class="jv-pc-lbl">{{ d.label }}</span>
					<div v-if="d.note" class="jv-pc-diffnote">{{ d.note }}</div>
					<pre v-if="d.lines?.length" class="jv-pc-ldiff"><span
						v-for="(l, li) in d.lines"
						:key="li"
						:class="'jv-pc-ld-' + diffLineView(l).kind"
						>{{ diffLineView(l).text }}</span></pre>
					<pre v-else class="jv-pc-body">{{ d.to }}</pre>
					<details v-if="d.lines?.length" class="jv-pc-expand">
						<summary>Full new text</summary>
						<pre class="jv-pc-body">{{ d.to }}</pre>
					</details>
					<details class="jv-pc-expand">
						<summary>Current text</summary>
						<pre class="jv-pc-body">{{ d.from }}</pre>
					</details>
				</div>
				<div v-else class="jv-pc-diff">
					<span class="jv-pc-lbl">{{ d.label }}</span>
					<span class="jv-pc-from">{{ d.from || "(empty)" }}</span>
					<span class="jv-pc-arrow">→</span>
					<span class="jv-pc-to">{{ d.to || "(empty)" }}</span>
				</div>
			</template>
			<div v-if="!card.diff.length" class="jv-pc-empty">No field changes.</div>
		</template>

		<!-- ORDER IS LOAD-BEARING: records div -> targets <ul v-else-if> -> +N more.
		     v-else-if chains to the immediately preceding sibling carrying a v-if, so
		     putting the +N more div between them would chain the <ul> to IT - and with
		     extra === 0 (always, via the F16 batch cap) every bulk card would render
		     its targets twice, once as records and once as the old list. -->
		<template v-else-if="card.kind === 'verb'">
			<div class="jv-pc-verb">{{ sentence }}</div>
			<div v-if="card.consequence" class="jv-pc-consequence">{{ card.consequence }}</div>
			<div v-if="(card.records || []).length" class="jv-pc-recs">
				<template v-for="(r, i) in card.records" :key="'vr' + i">
					<details v-if="r.rows.length" class="jv-pc-rec" :open="i === 0 || sensitive">
						<summary>
							<span class="jv-pc-chev" aria-hidden="true"></span>
							<span class="jv-pc-rid">{{ r.name }}</span>
							<span v-if="r.title" class="jv-pc-rtitle">{{ r.title }}</span>
						</summary>
						<div class="jv-pc-rbody">
							<div
								v-for="(f, j) in r.rows"
								:key="'vf' + j"
								:class="f.multiline ? 'jv-pc-long' : 'jv-pc-kv'"
							>
								<template v-if="f.multiline"
									><span class="jv-pc-lbl">{{ f.label }}</span>
									<div v-if="f.note" class="jv-pc-diffnote">{{ f.note }}</div>
									<pre class="jv-pc-body">{{ f.value }}</pre>
								</template>
								<template v-else
									><span>{{ f.label }}</span
									><b>{{ f.value }}</b></template
								>
							</div>
							<div
								v-for="(t, ti) in r.tables || []"
								:key="'vt' + ti"
								class="jv-pc-table"
							>
								<div class="jv-pc-table-head">
									{{ t.label }} · {{ t.count }} row<template v-if="t.count !== 1"
										>s</template
									>
								</div>
								<div v-if="t.note" class="jv-pc-diffnote">{{ t.note }}</div>
								<div class="jv-pc-table-scroll">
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
												<td
													v-for="(cell, di) in row.cells"
													:key="'vd' + di"
												>
													{{ cell }}
												</td>
											</tr>
										</tbody>
									</table>
								</div>
							</div>
						</div>
					</details>
					<div v-else class="jv-pc-rec jv-pc-rec-bare">
						<span class="jv-pc-rid">{{ r.name }}</span>
						<span v-if="r.title" class="jv-pc-rtitle">{{ r.title }}</span>
					</div>
				</template>
			</div>
			<ul v-else-if="card.count > 1 && card.targets.length" class="jv-pc-list">
				<li v-for="(t, i) in card.targets" :key="i">{{ t }}</li>
				<li v-if="card.extra > 0" class="jv-pc-more">+{{ card.extra }} more</li>
			</ul>
			<div v-if="(card.records || []).length && card.extra > 0" class="jv-pc-more">
				+{{ card.extra }} more
			</div>
		</template>

		<!-- email: cc/bcc/print format are v-if'd so an empty one adds no row. Without
		     them "you could not see who was copied" stayed true no matter what the
		     server sent. The body rides an expander (a _MAX_BODY budget now), open by
		     default: this is the one tool that cannot be recalled. -->
		<template v-else-if="card.kind === 'email'">
			<div class="jv-pc-kv">
				<span>To</span><b>{{ card.to }}</b>
			</div>
			<div v-if="card.cc" class="jv-pc-kv">
				<span>Cc</span><b>{{ card.cc }}</b>
			</div>
			<div v-if="card.bcc" class="jv-pc-kv">
				<span>Bcc</span><b>{{ card.bcc }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>Subject</span><b>{{ card.subject }}</b>
			</div>
			<div v-if="card.print_format" class="jv-pc-kv">
				<span>Print format</span><b>{{ card.print_format }}</b>
			</div>
			<details v-if="card.body" class="jv-pc-expand" open>
				<summary>Message</summary>
				<pre class="jv-pc-body">{{ card.body }}</pre>
			</details>
		</template>

		<!-- whatsapp: approved template, the message filled from the document, PDF notice,
		     and the opt-in check. Same fields as the desktop card. -->
		<template v-else-if="card.kind === 'whatsapp'">
			<div class="jv-pc-kv">
				<span>To</span>
				<b
					>{{ card.to }}<template v-if="card.contact"> ({{ card.contact }})</template></b
				>
			</div>
			<div v-if="card.doctype || card.name" class="jv-pc-kv">
				<span>About</span><b>{{ [card.doctype, card.name].filter(Boolean).join(" ") }}</b>
			</div>
			<div v-if="card.template" class="jv-pc-kv">
				<span>Template</span>
				<b
					>{{ card.template
					}}<template v-if="card.language"> ({{ card.language }})</template></b
				>
			</div>
			<div v-if="card.attachment" class="jv-pc-kv">
				<span>Attachment</span><b>{{ card.attachment }}</b>
			</div>
			<div v-if="card.opt_in === false" class="jv-pc-warn">
				No contact with this number has opted in to WhatsApp. Confirm sends it anyway and
				records the override.
			</div>
			<details v-if="card.body" class="jv-pc-expand" open>
				<summary>Message</summary>
				<pre class="jv-pc-body">{{ card.body }}</pre>
			</details>
		</template>

		<!-- bulk email: a mail-merge. Every message has its OWN recipient, subject and
		     body, so each gets its own expander - a count cannot stand in for 20
		     distinct irreversible emails. -->
		<template v-else-if="card.kind === 'bulk_email'">
			<div class="jv-pc-head">
				Send {{ card.count }} email<template v-if="card.count !== 1">s</template>
			</div>
			<p class="jv-pc-cap">
				Each message has its own recipient and body. Tap one to read it.
			</p>
			<div class="jv-pc-recs">
				<details
					v-for="(m, i) in card.messages"
					:key="'me' + i"
					class="jv-pc-rec"
					:open="i === 0"
				>
					<summary>
						<span class="jv-pc-chev" aria-hidden="true"></span>
						<span class="jv-pc-rid">{{ m.recipients }}</span>
						<span v-if="m.subject" class="jv-pc-rtitle">{{ m.subject }}</span>
					</summary>
					<div class="jv-pc-rbody">
						<div v-if="m.name" class="jv-pc-kv">
							<span>About</span><b>{{ m.name }}</b>
						</div>
						<div v-if="m.cc" class="jv-pc-kv">
							<span>Cc</span><b>{{ m.cc }}</b>
						</div>
						<div v-if="m.bcc" class="jv-pc-kv">
							<span>Bcc</span><b>{{ m.bcc }}</b>
						</div>
						<pre v-if="m.body" class="jv-pc-body">{{ m.body }}</pre>
					</div>
				</details>
			</div>
			<!-- a merge from a query (send_email recipients_from) can hold hundreds:
			     every address Confirm will email, readable before confirming -->
			<details v-if="card.all_recipients?.length" class="jv-pc-expand">
				<summary>All {{ card.all_recipients.length }} recipients</summary>
				<pre class="jv-pc-body">{{ card.all_recipients.join("\n") }}</pre>
			</details>
			<div v-else-if="card.extra > 0" class="jv-pc-more">
				+{{ card.extra }} more · full list in Details
			</div>
		</template>

		<!-- share: grantee + the permission flags. "Read for one person" and
		     "everyone + write + share" rendered identically before, and those grants are
		     the exact reason share_doc gates. Flags are filtered IN THE EXPRESSION:
		     v-for + v-if on one element is invalid in Vue 3 (v-if wins and cannot see
		     the loop variable), which only warns at compile and throws at render. -->
		<template v-else-if="card.kind === 'share'">
			<div class="jv-pc-head">
				Share {{ card.doctype
				}}<template v-if="card.count > 1"> · {{ card.count }} records</template>
			</div>
			<div class="jv-pc-kv">
				<span>Shared with</span><b>{{ card.grantee }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>Grants</span>
				<b>
					<span
						v-for="f in card.flags.filter((x) => x.on)"
						:key="f.label"
						class="jv-pc-chip"
						>{{ f.label }}</span
					>
					<span v-if="!card.flags.some((x) => x.on)" class="jv-pc-empty">None</span>
				</b>
			</div>
			<div class="jv-pc-kv">
				<span>Notify by email</span><b>{{ card.notify ? "Yes" : "No" }}</b>
			</div>
			<div v-if="(card.records || []).length" class="jv-pc-recs">
				<template v-for="(r, i) in card.records" :key="'sr' + i">
					<details v-if="r.rows.length" class="jv-pc-rec" :open="i === 0">
						<summary>
							<span class="jv-pc-chev" aria-hidden="true"></span>
							<span class="jv-pc-rid">{{ r.name }}</span>
							<span v-if="r.title" class="jv-pc-rtitle">{{ r.title }}</span>
						</summary>
						<div class="jv-pc-rbody">
							<div v-for="(f, j) in r.rows" :key="'sf' + j" class="jv-pc-kv">
								<span>{{ f.label }}</span
								><b>{{ f.value }}</b>
							</div>
						</div>
					</details>
					<div v-else class="jv-pc-rec jv-pc-rec-bare">
						<span class="jv-pc-rid">{{ r.name }}</span>
						<span v-if="r.title" class="jv-pc-rtitle">{{ r.title }}</span>
					</div>
				</template>
			</div>
			<div v-if="card.extra > 0" class="jv-pc-more">+{{ card.extra }} more</div>
		</template>

		<!-- assign: the assignee and the description that gets EMAILED to them -->
		<template v-else-if="card.kind === 'assign'">
			<div class="jv-pc-head">
				Assign {{ card.doctype
				}}<template v-if="card.count > 1"> · {{ card.count }} records</template>
			</div>
			<div class="jv-pc-kv">
				<span>Assign to</span><b>{{ card.assignee }}</b>
			</div>
			<div v-if="card.priority" class="jv-pc-kv">
				<span>Priority</span><b>{{ card.priority }}</b>
			</div>
			<div v-if="card.date" class="jv-pc-kv">
				<span>Due date</span><b>{{ card.date }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>Notify by email</span><b>{{ card.notify ? "Yes" : "No" }}</b>
			</div>
			<pre v-if="card.description" class="jv-pc-body">{{ card.description }}</pre>
			<div v-if="(card.records || []).length" class="jv-pc-recs">
				<template v-for="(r, i) in card.records" :key="'ar' + i">
					<details v-if="r.rows.length" class="jv-pc-rec" :open="i === 0">
						<summary>
							<span class="jv-pc-chev" aria-hidden="true"></span>
							<span class="jv-pc-rid">{{ r.name }}</span>
							<span v-if="r.title" class="jv-pc-rtitle">{{ r.title }}</span>
						</summary>
						<div class="jv-pc-rbody">
							<div v-for="(f, j) in r.rows" :key="'af' + j" class="jv-pc-kv">
								<span>{{ f.label }}</span
								><b>{{ f.value }}</b>
							</div>
						</div>
					</details>
					<div v-else class="jv-pc-rec jv-pc-rec-bare">
						<span class="jv-pc-rid">{{ r.name }}</span>
						<span v-if="r.title" class="jv-pc-rtitle">{{ r.title }}</span>
					</div>
				</template>
			</div>
			<div v-if="card.extra > 0" class="jv-pc-more">+{{ card.extra }} more</div>
		</template>

		<!-- skill: PERSISTENT AGENT INSTRUCTIONS. The card was the literal string
		     "create_custom_skill". Scope is the tool's EFFECTIVE value, not the request. -->
		<template v-else-if="card.kind === 'skill'">
			<div class="jv-pc-head">
				Create skill<template v-if="card.skill_name"> · {{ card.skill_name }}</template>
			</div>
			<div class="jv-pc-kv">
				<span>Scope</span><b>{{ card.scope }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>User invocable</span><b>{{ card.user_invocable ? "Yes" : "No" }}</b>
			</div>
			<div v-if="card.description" class="jv-pc-kv">
				<span>Description</span><b>{{ card.description }}</b>
			</div>
			<details v-if="card.instructions" class="jv-pc-expand" open>
				<summary>Instructions · shape every future session</summary>
				<pre class="jv-pc-body">{{ card.instructions }}</pre>
			</details>
		</template>

		<!-- wiki: replace_body_md is a full rewrite and says so -->
		<template v-else-if="card.kind === 'wiki'">
			<div class="jv-pc-head">
				Update wiki<template v-if="card.slug"> · {{ card.slug }}</template>
			</div>
			<div v-if="card.title" class="jv-pc-kv">
				<span>Title</span><b>{{ card.title }}</b>
			</div>
			<div v-if="card.scope" class="jv-pc-kv">
				<span>Scope</span><b>{{ card.scope }}</b>
			</div>
			<div v-if="card.page_type" class="jv-pc-kv">
				<span>Page type</span><b>{{ card.page_type }}</b>
			</div>
			<div v-if="card.ref" class="jv-pc-kv">
				<span>About</span><b>{{ card.ref }}</b>
			</div>
			<div v-if="card.summary" class="jv-pc-kv">
				<span>Summary</span><b>{{ card.summary }}</b>
			</div>
			<div v-if="card.mode === 'replace'" class="jv-pc-warn">
				Replaces the entire page body
			</div>
			<div v-else-if="card.mode === 'append'" class="jv-pc-cap">
				Appends a section; nothing already recorded is removed.
			</div>
			<details v-if="card.body" class="jv-pc-expand" :open="card.mode === 'replace'">
				<summary>{{ card.mode === "replace" ? "New body" : "Added section" }}</summary>
				<pre class="jv-pc-body">{{ card.body }}</pre>
			</details>
		</template>

		<!-- The agent needs a sign-in. The form lives in the web app, so the phone only says so;
		     the card never carries a secret. -->
		<template v-else-if="card.kind === 'login_request'">
			<div class="jv-pc-head">Sign in to {{ card.host }}</div>
			<p class="jv-pc-consequence">
				Open Jarvis on the web to sign in. Your password stays out of the chat.
			</p>
		</template>

		<!-- everyday writes (Amendments 15): a plain headline, the records, and the exact
		     text or tag that will be written, whole. Escaped text only, never v-html. -->
		<template v-else-if="card.kind === 'change'">
			<div class="jv-pc-head">{{ card.headline }}</div>
			<div v-if="card.count > 1" class="jv-pc-kv">
				<span>Records</span><b>{{ card.count }}</b>
			</div>
			<ul v-if="card.count > 1" class="jv-pc-list">
				<li v-for="(t, i) in card.targets" :key="'ct' + i">{{ t }}</li>
			</ul>
			<div v-for="(r, i) in card.rows || []" :key="'cr' + i" class="jv-pc-kv">
				<span>{{ r.label }}</span
				><b style="white-space: pre-line">{{ r.value }}</b>
			</div>
			<template v-if="card.old_text">
				<div class="jv-pc-kv">
					<span>{{ card.old_text.label }}</span>
				</div>
				<pre class="jv-pc-body">{{ card.old_text.body }}</pre>
			</template>
			<template v-if="card.text">
				<div class="jv-pc-kv">
					<span>{{ card.text.label }}</span>
				</div>
				<pre class="jv-pc-body">{{ card.text.body }}</pre>
			</template>
		</template>

		<!-- save_agent (Amendments 9): exactly what is saved. A new agent shows every
		     setting; an update shows what changes and the counts of what stays. -->
		<template v-else-if="card.kind === 'agent'">
			<div class="jv-pc-head">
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
			<div v-if="nameEditable" class="jv-pc-name" data-agent-name>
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
				<div v-if="nameError" class="jv-pc-warn">{{ nameError }}</div>
			</div>
			<div
				v-if="card.action === 'update' && card.name !== card.current_name"
				class="jv-pc-kv"
			>
				<span>New name</span><b>{{ card.name }}</b>
			</div>
			<!-- TPL-2 S3: an agent made from a site template, and the person's answers. -->
			<div v-if="card.from_template" class="jv-pc-kv">
				<span>From template</span
				><b
					>{{ card.from_template.name }} (version
					{{ card.from_template.version }})<template v-if="card.from_template.by">
						by {{ card.from_template.by }}</template
					></b
				>
			</div>
			<template v-if="card.answers?.length">
				<div class="jv-pc-kv">
					<span>Your answers</span><b>{{ card.answers.length }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="a in card.answers" :key="'ans' + a.key">
						{{ a.text }}
						<div class="jv-pc-sub">{{ a.answer }}</div>
					</li>
				</ul>
			</template>
			<!-- S3 review F1: what the template sets that the person reads before Confirm. -->
			<template v-if="card.description">
				<div class="jv-pc-kv"><span>Description</span></div>
				<pre class="jv-pc-body">{{ card.description }}</pre>
			</template>
			<div v-if="card.money_cap" class="jv-pc-kv">
				<span>Money cap</span><b>{{ card.money_cap }}</b>
			</div>
			<div v-if="card.routines_allowed !== undefined" class="jv-pc-kv">
				<span>Can run routines</span><b>{{ card.routines_allowed ? "Yes" : "No" }}</b>
			</div>
			<div v-if="card.shared_with > 0" class="jv-pc-warn">
				Shared with {{ card.shared_with }} people or roles
			</div>
			<div class="jv-pc-kv">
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
			<div v-if="card.is_draft" class="jv-pc-kv">
				<span>Draft</span
				><b><Badge label="Only you" theme="blue" variant="subtle" size="sm" /></b>
			</div>
			<div v-else-if="card.goes_live" class="jv-pc-kv">
				<span>Goes live</span><b>It can be shared; its routines stay off</b>
			</div>
			<div class="jv-pc-kv">
				<span>Model</span><b>{{ card.model_changed ? card.model : "Unchanged" }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>Memory</span><b>{{ card.memory ? "On" : "Off" }}</b>
			</div>
			<div
				v-if="card.web !== undefined && (card.web_changed || card.action === 'create')"
				class="jv-pc-kv"
			>
				<span>Web search</span><b>{{ card.web ? "On" : "Off" }}</b>
			</div>
			<div v-if="card.avatar?.changed" class="jv-pc-kv">
				<span>Avatar</span><b>{{ card.avatar.shape }}, {{ card.avatar.color }}</b>
			</div>
			<template v-if="card.apps?.changed && card.apps.count">
				<div class="jv-pc-kv">
					<span>Apps</span><b>{{ card.apps.count }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="(a, i) in card.apps.items" :key="'p' + i">
						{{ a.label || a.key }}
					</li>
				</ul>
			</template>
			<!-- BLD-4: the phone has no Connect button; it says where to connect. -->
			<div v-if="needsApps" class="jv-pc-kv">
				<span>Needs {{ needsApps }}</span
				><b>Connect it in Jarvis</b>
			</div>
			<template v-if="card.tools.changed">
				<!-- A level (Amendments 15): its label and plain lines, never tool names.
				     The level fully determines the tools, and the call carries the level. -->
				<template v-if="card.ability_lines?.length">
					<div class="jv-pc-kv">
						<span>Can do</span>
						<b
							><Badge
								:label="card.ability_label"
								theme="blue"
								variant="subtle"
								size="sm"
						/></b>
					</div>
					<ul class="jv-pc-list">
						<li v-for="l in card.ability_lines" :key="'al' + l">{{ l }}</li>
					</ul>
				</template>
				<template v-else>
					<div v-if="!card.tools.count" class="jv-pc-kv">
						<span>Tools</span><b>None</b>
					</div>
					<template v-if="card.tools.read.length">
						<div class="jv-pc-kv">
							<span>Can read</span><b>{{ card.tools.read.length }}</b>
						</div>
						<ul class="jv-pc-list">
							<li v-for="t in card.tools.read" :key="'r' + t">{{ t }}</li>
						</ul>
					</template>
					<template v-if="card.tools.write.length">
						<div class="jv-pc-kv">
							<span
								><Badge
									label="Can change or send"
									theme="orange"
									variant="subtle"
									size="sm"
							/></span>
							<b>{{ card.tools.write.length }}</b>
						</div>
						<ul class="jv-pc-list">
							<li v-for="t in card.tools.write" :key="'w' + t">{{ t }}</li>
						</ul>
					</template>
					<template v-if="card.tools.files?.length">
						<div class="jv-pc-kv">
							<span>Makes files</span><b>{{ card.tools.files.length }}</b>
						</div>
						<ul class="jv-pc-list">
							<li v-for="t in card.tools.files" :key="'f' + t">{{ t }}</li>
						</ul>
					</template>
					<template v-if="card.tools.routines?.length">
						<div class="jv-pc-kv">
							<span>Adds routines to itself</span
							><b>{{ card.tools.routines.length }}</b>
						</div>
						<ul class="jv-pc-list">
							<li v-for="t in card.tools.routines" :key="'o' + t">{{ t }}</li>
						</ul>
					</template>
				</template>
			</template>
			<div v-else class="jv-pc-kv">
				<span>Tools: unchanged ({{ card.tools.count }})</span>
			</div>
			<template v-if="card.connector_actions.changed && card.connector_actions.count">
				<div class="jv-pc-kv">
					<span>Connector actions</span>
					<b
						><Badge
							label="Can change or send"
							theme="orange"
							variant="subtle"
							size="sm"
					/></b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="(a, i) in card.connector_actions.items" :key="'a' + i">
						{{ a.label }}: {{ a.action }}
					</li>
				</ul>
			</template>
			<div v-else-if="!card.connector_actions.changed" class="jv-pc-kv">
				<span>Connector actions: unchanged ({{ card.connector_actions.count }})</span>
			</div>
			<template v-if="card.skills.changed && card.skills.count">
				<div class="jv-pc-kv">
					<span>Skills</span><b>{{ card.skills.count }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="s in card.skills.items" :key="'s' + s">
						{{ s }}
						<div v-if="skillNote(s)" class="jv-pc-sub">{{ skillNote(s) }}</div>
					</li>
				</ul>
			</template>
			<div v-else-if="!card.skills.changed" class="jv-pc-kv">
				<span>Skills: unchanged ({{ card.skills.count }})</span>
			</div>
			<details v-if="card.skill_texts?.items?.length" class="jv-pc-expand">
				<summary>{{ card.skill_texts.label }}</summary>
				<template v-for="(k, i) in card.skill_texts.items" :key="'sk' + i">
					<div class="jv-pc-sub">
						<b>{{ k.name }}</b
						><template v-if="k.description">: {{ k.description }}</template>
					</div>
					<pre v-if="k.body" class="jv-pc-body">{{ k.body }}</pre>
				</template>
			</details>
			<!-- BLD-5: the test questions the owner asks in the draft chat. -->
			<template v-if="card.tests && card.tests.changed && card.tests.count">
				<div class="jv-pc-kv">
					<span>Test questions</span><b>{{ card.tests.count }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="(t, i) in card.tests.items" :key="'t' + i">
						{{ t.question }}
						<div class="jv-pc-sub">Expected: {{ t.expect }}</div>
					</li>
				</ul>
			</template>
			<template v-if="card.routines?.length">
				<div class="jv-pc-kv">
					<span>Routines</span><b>{{ card.routines.length }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="(r, i) in card.routines" :key="'ar' + i">
						{{ r.title }}
						<div v-if="r.when" class="jv-pc-sub">{{ r.when }}</div>
						<div v-for="(s, j) in r.steps" :key="'ars' + j" class="jv-pc-sub">
							{{ s }}
						</div>
						<div class="jv-pc-sub">
							{{ r.ask_first ? "Asks you first" : "Runs without asking"
							}}<template v-if="r.ask_first_forced">
								(the template ran it by itself)</template
							>
						</div>
						<details v-if="r.details_label" class="jv-pc-expand">
							<summary>{{ r.details_label }}</summary>
							<pre v-if="r.details?.length" class="jv-pc-body">{{
								r.details.join("\n")
							}}</pre>
							<pre v-if="r.raw" class="jv-pc-body">{{ r.raw }}</pre>
						</details>
					</li>
				</ul>
				<div v-if="card.routines_off" class="jv-pc-kv">
					<span>Routines saved switched off</span>
					<b><Badge label="Off" theme="gray" variant="subtle" size="sm" /></b>
				</div>
			</template>
			<details
				v-if="card.instructions.changed && card.instructions.folded"
				class="jv-pc-expand"
			>
				<summary>{{ card.instructions.label || "Instructions" }}</summary>
				<pre class="jv-pc-body">{{ card.instructions.text }}</pre>
			</details>
			<template v-else-if="card.instructions.changed">
				<div class="jv-pc-kv"><span>Instructions</span></div>
				<pre class="jv-pc-body">{{ card.instructions.text }}</pre>
			</template>
			<div v-else class="jv-pc-kv"><span>Instructions: unchanged</span></div>
		</template>

		<!-- save_routine (Amendments 9): the agent, when it runs, every step, what
		     approving its writes will do, the caps. Always saved switched off. -->
		<template v-else-if="card.kind === 'routine'">
			<div class="jv-pc-head">
				{{
					card.action === "update"
						? "Change routine"
						: card.action === "propose"
						? "New routine, not saved yet"
						: "Save routine"
				}}
				·
				{{ card.action === "update" ? card.current_title : card.title }}
			</div>
			<!-- An update: what changes, before and after (the server's diff); an older card has
			     no diff and shows the new title and what it was. -->
			<template v-if="card.action === 'update' && card.diff?.length">
				<div v-for="(d, i) in card.diff" :key="'rd' + i" class="jv-pc-kv">
					<span>{{ d.label }}</span
					><b>{{ d.from }} → {{ d.to }}</b>
				</div>
			</template>
			<template v-else-if="card.action === 'update'">
				<div v-if="card.title !== card.current_title" class="jv-pc-kv">
					<span>New title</span><b>{{ card.title }}</b>
				</div>
				<div class="jv-pc-kv">
					<span>Now</span><b>{{ card.before }}</b>
				</div>
			</template>
			<div class="jv-pc-kv">
				<span>Agent</span><b>{{ card.agent_name }}</b>
			</div>
			<div v-if="card.agent_owner" class="jv-pc-kv">
				<span>Agent owner</span><b>{{ card.agent_owner }}</b>
			</div>
			<!-- A label the diff already shows (before → after) is not shown again. -->
			<div v-if="!inDiff('When')" class="jv-pc-kv">
				<span>When</span><b>{{ card.trigger.schedule_text || card.trigger.text }}</b>
			</div>
			<div
				v-if="card.trigger.schedule_custom && card.trigger.cron"
				data-raw-schedule
				class="text-xs text-ink-gray-5"
			>
				{{ card.trigger.cron }}
			</div>
			<div v-if="card.trigger.next_run" class="jv-pc-kv">
				<span>First run once switched on</span><b>{{ card.trigger.next_run }}</b>
			</div>
			<div v-if="card.trigger.condition" class="jv-pc-kv">
				<span>Only if</span><b>{{ card.trigger.condition }}</b>
			</div>
			<div v-if="card.trigger.holidays" class="jv-pc-kv">
				<span>Holidays</span><b>{{ card.trigger.holidays }}</b>
			</div>
			<div class="jv-pc-kv"><span>Steps</span></div>
			<ol class="jv-pc-list">
				<li v-for="(s, i) in card.steps" :key="'st' + i">{{ s }}</li>
			</ol>
			<!-- BLD-4: the phone has no Connect button; it says where to connect. -->
			<div v-if="needsApps" class="jv-pc-kv">
				<span>Needs {{ needsApps }}</span
				><b>Connect it in Jarvis</b>
			</div>
			<ul v-if="card.will.length" class="jv-pc-list">
				<li v-for="(w, i) in card.will" :key="'wl' + i">{{ w }}</li>
			</ul>
			<div class="jv-pc-kv">
				<span>Each run</span
				><b>Up to {{ card.max_items }} items and {{ card.max_model_calls }} model calls</b>
			</div>
			<div class="jv-pc-kv">
				<span>Saved switched off</span>
				<b><Badge label="Off" theme="gray" variant="subtle" size="sm" /></b>
			</div>
			<div v-if="card.ask_first_off" class="jv-pc-warn">
				It asks you first now. After this change it runs by itself. Each run writes exactly
				what its steps say, with no question.
			</div>
		</template>

		<!-- save_agent with template (TPL-2 S2): the agent saved as a site template. What is
		     kept, each question with its value now, what is left out, and the check's limit. -->
		<template v-else-if="card.kind === 'template'">
			<div class="jv-pc-head">
				{{ card.action === "update" ? "Save new version" : "Save as template" }} ·
				{{ card.action === "update" ? card.current_name : card.name }}
			</div>
			<div
				v-if="card.action === 'update' && card.name !== card.current_name"
				class="jv-pc-kv"
			>
				<span>New name</span><b>{{ card.name }}</b>
			</div>
			<div v-if="card.action === 'update'" class="jv-pc-kv">
				<span>Version</span><b>{{ card.version }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>From agent</span><b>{{ card.agent_name }}</b>
			</div>
			<div v-if="card.summary" class="jv-pc-kv">
				<span>Summary</span><b>{{ card.summary }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>Brief</span><b>{{ card.brief ? "Kept" : "None" }}</b>
			</div>
			<template v-if="card.skills?.length">
				<div class="jv-pc-kv">
					<span>Skills</span><b>{{ card.skills.length }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="s in card.skills" :key="'ts' + s">{{ s }}</li>
				</ul>
			</template>
			<template v-if="card.apps?.length">
				<div class="jv-pc-kv">
					<span>Apps</span><b>{{ card.apps.length }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="a in card.apps" :key="'tap' + a">{{ a }}</li>
				</ul>
			</template>
			<template v-if="card.connector_actions?.length">
				<div class="jv-pc-kv">
					<span>Connector actions</span>
					<b
						><Badge
							label="Can change or send"
							theme="orange"
							variant="subtle"
							size="sm"
					/></b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="(c, i) in card.connector_actions" :key="'tca' + i">{{ c }}</li>
				</ul>
			</template>
			<div v-if="card.money_cap" class="jv-pc-kv">
				<span>Money cap</span><b>{{ card.money_cap }}</b>
			</div>
			<template v-if="card.routines?.length">
				<div class="jv-pc-kv">
					<span>Routines</span><b>{{ card.routines.length }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="(r, i) in card.routines" :key="'tr' + i">
						{{ r.title }}
						<div v-if="r.when" class="jv-pc-sub">{{ r.when }}</div>
						<div v-if="r.steps" class="jv-pc-sub">
							{{ r.steps }} step<template v-if="r.steps !== 1">s</template> ·
							{{ r.ask_first ? "Asks you first" : "Runs without asking" }}
						</div>
					</li>
				</ul>
			</template>
			<template v-if="card.questions?.length">
				<div class="jv-pc-kv">
					<span>Questions</span><b>{{ card.questions.length }}</b>
				</div>
				<ul class="jv-pc-list">
					<li v-for="q in card.questions" :key="'tq' + q.key">
						{{ q.text }}
						<div v-if="q.now" class="jv-pc-sub">Now: {{ q.now }}</div>
						<div v-if="q.choices?.length" class="jv-pc-sub">
							Choices: {{ q.choices.join(", ") }}
						</div>
						<div v-if="q.range" class="jv-pc-sub">{{ q.range }}</div>
						<div v-if="q.where" class="jv-pc-sub">Used in: {{ q.where }}</div>
					</li>
				</ul>
			</template>
			<details v-if="card.stripped?.length" class="jv-pc-expand">
				<summary>Left out ({{ card.stripped.length }})</summary>
				<ul class="jv-pc-list">
					<li v-for="(l, i) in card.stripped" :key="'tl' + i">{{ l }}</li>
				</ul>
			</details>
			<div v-if="card.residual" class="jv-pc-warn">{{ card.residual }}</div>
			<div class="jv-pc-kv">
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

		<template v-else-if="card.kind === 'method'">
			<div class="jv-pc-kv">
				<span>Method</span><b>{{ card.method }}</b>
			</div>
			<div v-for="(v, k) in card.args" :key="k" class="jv-pc-kv">
				<span>{{ k }}</span
				><b>{{ v }}</b>
			</div>
		</template>

		<template v-else-if="card.kind === 'batch_create'">
			<div class="jv-pc-head">
				Create {{ card.count }} record<template v-if="card.count !== 1">s</template>
			</div>
			<div v-if="(card.records || []).length" class="jv-pc-recs">
				<details
					v-for="(r, i) in card.records"
					:key="'br' + i"
					class="jv-pc-rec"
					:open="i === 0 || sensitive"
				>
					<summary>
						<span class="jv-pc-chev" aria-hidden="true"></span>
						<span class="jv-pc-rid"
							>{{ r.doctype }} <b>{{ r.name }}</b></span
						>
					</summary>
					<div class="jv-pc-rbody">
						<div
							v-for="(f, j) in r.rows"
							:key="'bf' + j"
							:class="f.multiline ? 'jv-pc-long' : 'jv-pc-kv'"
						>
							<template v-if="f.multiline"
								><span class="jv-pc-lbl">{{ f.label }}</span>
								<div v-if="f.note" class="jv-pc-diffnote">{{ f.note }}</div>
								<pre class="jv-pc-body">{{ f.value }}</pre>
							</template>
							<template v-else
								><span>{{ f.label }}</span
								><b>{{ f.value }}</b></template
							>
						</div>
						<div v-if="r.extra > 0" class="jv-pc-more">+{{ r.extra }} more fields</div>
						<div
							v-for="(t, ti) in r.tables || []"
							:key="'bt' + ti"
							class="jv-pc-table"
						>
							<div class="jv-pc-table-head">
								{{ t.label }} · {{ t.count }} row<template v-if="t.count !== 1"
									>s</template
								>
							</div>
							<div v-if="t.note" class="jv-pc-diffnote">{{ t.note }}</div>
							<div class="jv-pc-table-scroll">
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
							<div v-if="tableNote(t)" class="jv-pc-more">{{ tableNote(t) }}</div>
						</div>
					</div>
				</details>
			</div>
			<ul v-else class="jv-pc-list">
				<li v-for="(r, i) in card.rows" :key="i">
					{{ r.doctype }} <b>{{ r.name }}</b>
				</li>
				<li v-if="card.extra > 0" class="jv-pc-more">+{{ card.extra }} more</li>
			</ul>
			<div v-if="(card.records || []).length && card.extra > 0" class="jv-pc-more">
				+{{ card.extra }} more
			</div>
		</template>

		<template v-else-if="card.kind === 'bulk_update'">
			<div class="jv-pc-head">
				Update {{ card.count }} {{ card.doctype }} record<template v-if="card.count !== 1"
					>s</template
				><span v-if="card.varying" class="jv-pc-sub"> · varying changes</span>
			</div>
			<p class="jv-pc-cap">Tap a record to review its changes.</p>
			<div class="jv-pc-recs">
				<details
					v-for="(r, i) in card.records"
					:key="i"
					class="jv-pc-rec"
					:open="i === 0 || sensitive"
				>
					<summary>
						<span class="jv-pc-chev" aria-hidden="true"></span>
						<span class="jv-pc-rid">{{ r.name }}</span>
						<span v-if="r.title" class="jv-pc-rtitle">{{ r.title }}</span>
						<span v-if="r.fields?.length" class="jv-pc-rfields">{{
							r.fields.join(" · ")
						}}</span>
					</summary>
					<div class="jv-pc-rbody">
						<template v-for="(d, j) in r.diff" :key="j">
							<div v-if="d.from_table || d.to_table" class="jv-pc-diffblock">
								<span class="jv-pc-lbl">{{ d.label }}</span>
								<div
									v-for="side in diffTablesOf(d)"
									:key="side.name"
									class="jv-pc-table jv-pc-difftable"
								>
									<div class="jv-pc-table-head">
										{{ side.heading }}
									</div>
									<div
										v-if="side.table && side.table.note"
										class="jv-pc-diffnote"
									>
										{{ side.table.note }}
									</div>
									<div v-if="side.table" class="jv-pc-table-scroll">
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
								class="jv-pc-diffblock"
							>
								<span class="jv-pc-lbl">{{ d.label }}</span>
								<div v-if="d.note" class="jv-pc-diffnote">{{ d.note }}</div>
								<pre v-if="d.lines?.length" class="jv-pc-ldiff"><span
									v-for="(l, li) in d.lines"
									:key="li"
									:class="'jv-pc-ld-' + diffLineView(l).kind"
									>{{ diffLineView(l).text }}</span></pre>
								<pre v-else class="jv-pc-body">{{ d.to }}</pre>
								<details v-if="d.lines?.length" class="jv-pc-expand">
									<summary>Full new text</summary>
									<pre class="jv-pc-body">{{ d.to }}</pre>
								</details>
								<details class="jv-pc-expand">
									<summary>Current text</summary>
									<pre class="jv-pc-body">{{ d.from }}</pre>
								</details>
							</div>
							<div v-else class="jv-pc-diff">
								<span class="jv-pc-lbl">{{ d.label }}</span>
								<span class="jv-pc-from">{{ d.from || "(empty)" }}</span>
								<span class="jv-pc-arrow">→</span>
								<span class="jv-pc-to">{{ d.to || "(empty)" }}</span>
							</div>
						</template>
						<div v-if="!r.diff.length" class="jv-pc-empty">No field changes.</div>
					</div>
				</details>
			</div>
			<div v-if="card.extra > 0" class="jv-pc-more">
				+{{ card.extra }} more · full list in Details
			</div>
		</template>

		<!-- import: run_import (bulk load via Frappe's Data Import). Rows vs records
		     shown distinctly - a flat file with a mapped child table can fan out into
		     more records than sheet rows (confirm_card.py::_import_card). Cells are
		     already secret-masked server-side ("[hidden]"); escaped text only, never
		     v-html. -->
		<template v-else-if="card.kind === 'import'">
			<div class="jv-pc-head">Import into {{ card.doctype }}</div>
			<div class="jv-pc-kv">
				<span>Import type</span><b>{{ card.import_type }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>File</span><b>{{ card.file }}</b>
			</div>
			<div class="jv-pc-kv">
				<span>Rows → records</span><b>{{ card.total_rows }} → {{ card.total_records }}</b>
			</div>
			<div v-if="card.submit_after_import" class="jv-pc-warn">
				Will submit each record after import
			</div>
			<div v-if="(card.sample?.rows || []).length" class="jv-pc-table">
				<div class="jv-pc-table-head">Preview</div>
				<div class="jv-pc-table-scroll">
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
				<div v-if="card.sample.extra_cols > 0" class="jv-pc-more">
					+{{ card.sample.extra_cols }} more columns
				</div>
			</div>
			<div v-else class="jv-pc-empty">No preview rows.</div>
			<ul v-if="(card.advisory || []).length" class="jv-pc-list">
				<li v-for="(a, i) in card.advisory" :key="'ia' + i">{{ a }}</li>
			</ul>
			<div v-if="(card.columns?.unmapped || []).length" class="jv-pc-more">
				Unmapped columns ignored: {{ card.columns.unmapped.join(", ") }}
			</div>
		</template>

		<!-- Full-plan outline (P1, additive `card.plan`, no new CARD_KIND): OUTSIDE
		     the kind switch above so it renders beside whatever kind step 1 is. -->
		<PlanOutline v-if="card.plan?.steps?.length" :plan="card.plan" />

		<details v-if="details" class="jv-pc-details">
			<summary>Details</summary>
			<pre>{{ details }}</pre>
		</details>
	</div>
</template>

<style scoped>
.jv-pc {
	font-size: 13px;
	color: var(--ink7);
	line-height: 1.5;
}
.jv-pc-head {
	font-weight: 600;
	color: var(--ink9);
	margin-bottom: 6px;
	overflow-wrap: anywhere;
}
.jv-pc-verb {
	font-weight: 500;
	color: var(--ink9);
	overflow-wrap: anywhere;
}
/* what the verb does (described card: nothing ran at park) */
.jv-pc-consequence {
	margin-top: 2px;
	color: var(--ink6);
	overflow-wrap: anywhere;
}
/* risk banner: a sensitive or structural change leads the sheet */
.jv-pc-banner {
	display: flex;
	align-items: flex-start;
	gap: 8px;
	margin-bottom: 10px;
	padding: 8px 10px;
	border-radius: 8px;
	background: var(--red-bg, var(--card2));
	border-left: 2px solid var(--red, var(--ink5));
	color: var(--ink9);
	font-weight: 500;
	overflow-wrap: anywhere;
}
.jv-pc-banner-icon {
	flex: none;
	width: 16px;
	height: 16px;
	margin-top: 1px;
	fill: none;
	stroke: var(--red, var(--ink5));
	stroke-width: 1.5;
	stroke-linecap: round;
	stroke-linejoin: round;
}
/* the trial's one warning line (jobs to start, a rolled-back hook) */
.jv-pc-warnline {
	margin-bottom: 10px;
	padding: 7px 10px;
	border-radius: 8px;
	background: var(--amber-bg, var(--card2));
	border-left: 2px solid var(--amber, var(--ink5));
	color: var(--ink9);
	overflow-wrap: anywhere;
}
/* sensitive card: a long value in its own full-width block */
.jv-pc-long {
	padding: 4px 0;
	border-bottom: 1px solid var(--border);
}
.jv-pc-long .jv-pc-body {
	margin-top: 4px;
	max-height: 320px;
}
/* sensitive update: a line diff of a multi-line value, the full texts behind it */
.jv-pc-diffblock {
	padding: 4px 0;
}
.jv-pc-diffnote {
	margin-top: 2px;
	color: var(--ink6);
	font-size: 12px;
}
.jv-pc-difftable {
	margin-top: 6px;
}
.jv-pc-diffblock > .jv-pc-body {
	max-height: 320px;
}
.jv-pc-ldiff {
	margin: 4px 0 0;
	padding: 6px 0;
	border-radius: 8px;
	background: var(--card2);
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 12px;
	line-height: 1.5;
	max-height: 320px;
	overflow: auto;
}
.jv-pc-ldiff > span {
	display: block;
	padding: 0 10px;
	white-space: pre-wrap;
	overflow-wrap: anywhere;
}
.jv-pc-ld-add {
	background: var(--green-bg, transparent);
}
.jv-pc-ld-del {
	background: var(--red-bg, transparent);
}
.jv-pc-ld-gap {
	color: var(--ink5);
}
.jv-pc-name {
	display: flex;
	flex-direction: column;
	gap: 6px;
	padding: 4px 0 8px;
}
.jv-pc-kv {
	display: flex;
	justify-content: space-between;
	gap: 12px;
	padding: 4px 0;
	border-bottom: 1px solid var(--border);
}
.jv-pc-kv:last-child {
	border-bottom: 0;
}
.jv-pc-kv span {
	color: var(--ink5);
}
.jv-pc-kv b {
	font-weight: 500;
	color: var(--ink8);
	text-align: right;
	overflow-wrap: anywhere;
}
.jv-pc-diff {
	display: grid;
	grid-template-columns: 1fr auto auto auto;
	gap: 8px;
	align-items: baseline;
	padding: 3px 0;
}
.jv-pc-lbl {
	color: var(--ink5);
}
.jv-pc-from {
	color: var(--ink5);
	text-decoration: line-through;
	overflow-wrap: anywhere;
}
.jv-pc-arrow {
	color: var(--ink5);
}
.jv-pc-to {
	color: var(--green, var(--ink9));
	font-weight: 500;
	overflow-wrap: anywhere;
}
.jv-pc-empty {
	color: var(--ink5);
	font-style: italic;
}
.jv-pc-list {
	margin: 5px 0 0;
	padding-left: 18px;
}
.jv-pc-list li {
	padding: 1px 0;
	overflow-wrap: anywhere;
}
.jv-pc-more {
	list-style: none;
	color: var(--ink5);
}
/* create: a proposed child table, scrolling inside its own box so the card never
   scrolls the page sideways */
.jv-pc-table {
	margin-top: 10px;
}
.jv-pc-table-head {
	font-size: 12px;
	color: var(--ink5);
	margin-bottom: 4px;
}
.jv-pc-table-scroll {
	overflow-x: auto;
	max-height: 240px;
	overflow-y: auto;
	-webkit-overflow-scrolling: touch;
	overscroll-behavior: contain;
}
.jv-pc-table table {
	border-collapse: collapse;
	width: 100%;
	font-size: 12px;
}
.jv-pc-table th,
.jv-pc-table td {
	text-align: left;
	padding: 4px 8px;
	white-space: nowrap;
}
.jv-pc-table th {
	color: var(--ink5);
	font-weight: 500;
}
.jv-pc-table td {
	color: var(--ink8);
	font-variant-numeric: tabular-nums;
}
/* scoped: .jv-pc-more is shared with the verb/batch_create <li>s */
.jv-pc-table .jv-pc-more {
	font-size: 12px;
	margin-top: 4px;
}
/* bulk update: collapsible per-record from→to list (touch-first) */
.jv-pc-sub {
	font-weight: 400;
	color: var(--ink5);
}
.jv-pc-cap {
	font-size: 12px;
	color: var(--ink5);
	margin: 0 0 8px;
}
.jv-pc-recs {
	display: flex;
	flex-direction: column;
	max-height: 320px;
	overflow-y: auto;
	overscroll-behavior: contain;
	-webkit-overflow-scrolling: touch;
}
.jv-pc-rec {
	border-top: 1px solid var(--border);
}
.jv-pc-rec:first-child {
	border-top: 0;
}
.jv-pc-rec > summary {
	list-style: none;
	cursor: pointer;
	display: flex;
	align-items: center;
	gap: 10px;
	min-height: 44px;
	padding: 8px 2px;
	user-select: none;
	-webkit-tap-highlight-color: transparent;
}
.jv-pc-rec > summary::-webkit-details-marker {
	display: none;
}
.jv-pc-rec > summary::marker {
	content: "";
}
.jv-pc-rec > summary:active {
	background: var(--card2);
}
.jv-pc-chev {
	flex: none;
	width: 8px;
	height: 8px;
	border-right: 1.7px solid var(--ink5);
	border-bottom: 1.7px solid var(--ink5);
	transform: rotate(-45deg);
	transition: transform 0.15s ease;
	margin-left: 2px;
}
.jv-pc-rec[open] > summary .jv-pc-chev {
	transform: rotate(45deg);
}
/* verb: a name-only record (missing or unreadable) gets no expander, so it needs
   the <summary> row's touch metrics by hand to line up with its expandable siblings. */
.jv-pc-rec-bare {
	display: flex;
	align-items: center;
	gap: 10px;
	min-height: 44px;
	padding: 8px 2px 8px 20px;
}
.jv-pc-rid {
	font-family: ui-monospace, Menlo, monospace;
	font-size: 12px;
	color: var(--ink9);
	font-weight: 500;
	flex: none;
}
.jv-pc-rtitle {
	font-size: 12px;
	color: var(--ink7);
	overflow-wrap: anywhere;
}
.jv-pc-rfields {
	font-size: 12px;
	color: var(--ink5);
	margin-left: auto;
	text-align: right;
	overflow-wrap: anywhere;
}
.jv-pc-rbody {
	padding: 2px 2px 10px 20px;
}
@media (max-width: 460px) {
	.jv-pc-rbody .jv-pc-diff {
		grid-template-columns: 1fr auto 1fr;
	}
	.jv-pc-rbody .jv-pc-lbl {
		grid-column: 1 / -1;
	}
}
@media (prefers-reduced-motion: reduce) {
	.jv-pc-chev {
		transition: none;
	}
}
.jv-pc-body {
	margin: 8px 0 0;
	padding: 10px;
	border-radius: 8px;
	background: var(--card2);
	color: var(--ink7);
	font-size: 12.5px;
	white-space: pre-wrap;
	overflow-wrap: anywhere;
	max-height: 220px;
	overflow-y: auto;
}
/* share: one chip per GRANTED permission (the effective value, not the request) */
.jv-pc-chip {
	display: inline-block;
	margin-left: 4px;
	padding: 2px 8px;
	border-radius: 999px;
	background: var(--card2);
	border: 1px solid var(--border);
	font-size: 11.5px;
	font-weight: 500;
	color: var(--ink8);
}
/* wiki: a full-body replace is a rewrite, not an edit - it must not read as routine */
.jv-pc-warn {
	margin-top: 8px;
	padding: 6px 10px;
	border-radius: 7px;
	background: var(--card2);
	border-left: 2px solid var(--red, var(--ink5));
	color: var(--ink9);
	font-weight: 500;
}
/* long-form bodies (skill instructions, wiki body, one email) - an 8k body must not
   dominate the sheet, so it collapses; the expander itself stays visible */
.jv-pc-expand {
	margin-top: 10px;
}
.jv-pc-expand summary {
	cursor: pointer;
	color: var(--ink5);
	font-size: 12px;
	user-select: none;
}
.jv-pc-expand .jv-pc-body {
	max-height: 260px;
}
.jv-pc-details {
	margin-top: 10px;
}
.jv-pc-details summary {
	cursor: pointer;
	color: var(--ink5);
	font-size: 12px;
}
.jv-pc-details pre {
	margin: 6px 0 0;
	padding: 10px;
	border-radius: 8px;
	background: var(--card2);
	font-size: 12px;
	white-space: pre-wrap;
	overflow-wrap: anywhere;
	max-height: 240px;
	overflow-y: auto;
}
</style>
