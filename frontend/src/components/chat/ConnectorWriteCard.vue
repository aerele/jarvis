<script setup>
// The body of the approval card for a connected-app write (kind "connector_write", built by
// jarvis/chat/connector_write_card.py): what will be pushed, opened, merged or sent. The title and
// the buttons belong to ApprovalCard; this is only the facts, as escaped text. File diffs reuse the
// chat's diff body (lib/codeBlockHtml.js), so they look like a diff in a reply. Paths, branches and
// diffs use the code font (the card exception); everything else uses the UI font.
import { computed, ref } from "vue";
import { Badge, Button } from "frappe-ui";
import { codeBlockHtml } from "../../lib/codeBlockHtml.js";
import { __ } from "../../lib/i18n.js";

const props = defineProps({ card: { type: Object, required: true } });

const MINUS = "\u2212";
const BODY_LINES = 4;

const target = computed(() => props.card.target || null);
const repo = computed(() => {
	const t = target.value;
	return t && t.owner && t.repo ? `${t.owner}/${t.repo}` : "";
});
const files = computed(() => (Array.isArray(props.card.files) ? props.card.files : []));
const filesTotal = computed(() => props.card.files_total ?? files.value.length);
const moreFiles = computed(() =>
	Math.max(0, filesTotal.value - (props.card.files_shown ?? files.value.length))
);
const pr = computed(() => props.card.pull_request || null);
const merge = computed(() => props.card.merge || null);
const issue = computed(() => props.card.issue || null);
const rows = computed(() => (Array.isArray(props.card.rows) ? props.card.rows : []));
const isPush = computed(() => files.value.length > 0 || props.card.files !== undefined);

const prHead = computed(
	() => (pr.value && (pr.value.head || (target.value && target.value.branch))) || ""
);
const prBase = computed(
	() => (pr.value && (pr.value.base || (target.value && target.value.base))) || ""
);
// The branch chip of the target line is for pushes and branch actions; a PR shows head and base instead.
const branchChip = computed(() =>
	pr.value || merge.value ? "" : (target.value && target.value.branch) || ""
);

const hasTotals = computed(() => props.card.additions != null || props.card.deletions != null);

// ---- files ---------------------------------------------------------------------------------
const STATUS = {
	added: { label: "Added", theme: "green" },
	modified: { label: "Modified", theme: "gray" },
	deleted: { label: "Deleted", theme: "red" },
	unknown: { label: "Unknown", theme: "gray" },
};
function statusOf(f) {
	const s = String((f && f.status) || "").toLowerCase();
	if (STATUS[s]) return STATUS[s];
	return { label: s ? s.charAt(0).toUpperCase() + s.slice(1) : "Unknown", theme: "gray" };
}
const splitPath = (p) => {
	const s = String(p || "");
	const cut = s.lastIndexOf("/") + 1;
	return { dir: s.slice(0, cut), name: s.slice(cut) };
};
const hasCount = (n) => typeof n === "number";

function noDiffText(f) {
	if (String(f.status).toLowerCase() === "unknown" && f.diff_reason === "fetch_failed")
		return __("Status unknown, no diff");
	switch (f.diff_reason) {
		case "too_large": {
			const kb = typeof f.size === "number" ? Math.max(1, Math.round(f.size / 1024)) : null;
			return kb ? __("Too large to show ({0} KB)", [kb]) : __("Too large to show");
		}
		case "binary":
			return __("Binary file");
		case "fetch_failed":
		case "timeout":
			return __("Could not read the current file");
		case "not_fetched":
		case "card_limit":
			return __("Not shown, too many changes");
		default:
			return __("No preview");
	}
}

const open = ref(new Set());
function initialOpen() {
	const s = new Set();
	if (filesTotal.value <= 3 && files.value.length) s.add(0);
	return s;
}
open.value = initialOpen();
function toggle(i) {
	const s = new Set(open.value);
	if (s.has(i)) s.delete(i);
	else s.add(i);
	open.value = s;
}
const hasDiff = (f) => typeof f.diff === "string" && f.diff !== "";
const diffHtml = (f) =>
	codeBlockHtml({ code: f.diff, lang: "diff", path: f.path || "", open: false });

// ---- long text (PR and issue bodies) ---------------------------------------------------------
const expanded = ref({});
const longText = (t) =>
	String(t || "").split("\n").length > BODY_LINES || String(t || "").length > 280;

// ---- merge checks and reviews ----------------------------------------------------------------
// merge.checks {available, total, passed, failed, pending, items[{name,status,conclusion}]} and
// merge.reviews {available, approved, changes_requested, items[{user,state}]}; a bare array of
// {name, state} is read too. Each is {available: false} when the read failed.
const BAD = [
	"failure",
	"failed",
	"error",
	"changes_requested",
	"timed_out",
	"cancelled",
	"action_required",
];
function stateOf(x) {
	const raw = String((x && (x.conclusion || x.state || x.status)) || "").toLowerCase();
	const word = raw.replace(/_/g, " ");
	const label = word ? word.charAt(0).toUpperCase() + word.slice(1) : "Unknown";
	if (["success", "passed", "approved"].includes(raw))
		return { label: raw === "approved" ? "Approved" : "Passed", theme: "green" };
	if (BAD.includes(raw)) return { label: raw === "failure" ? "Failed" : label, theme: "red" };
	return { label, theme: "gray" };
}
const nameOf = (x) => String((x && (x.name || x.user || x.author || x.context)) || "");
const mergeChecks = computed(
	() => (merge.value && merge.value.checks) || props.card.checks || null
);
const mergeReviews = computed(
	() => (merge.value && merge.value.reviews) || props.card.reviews || null
);
function groupOf(g) {
	if (!g) return null;
	if (Array.isArray(g)) return g.length ? { available: true, items: g, counts: null } : null;
	if (typeof g !== "object") return null;
	return {
		available: g.available !== false,
		items: Array.isArray(g.items) ? g.items : [],
		counts: g,
	};
}
function line(counts, parts) {
	const out = parts
		.filter(([n]) => Number(counts && counts[n]) > 0)
		.map(([n, word]) => `${counts[n]} ${word}`);
	return out.join(", ");
}
const checksView = computed(() => {
	const g = groupOf(mergeChecks.value);
	if (!g) return null;
	if (!g.available) return { text: __("Checks not available"), items: [], failed: 0 };
	const sum = g.counts
		? line(g.counts, [
				["passed", "passed"],
				["failed", "failed"],
				["pending", "pending"],
		  ])
		: "";
	return {
		text: sum ? __("Checks: {0}", [sum]) : __("No checks"),
		items: g.items,
		failed: Number(g.counts && g.counts.failed) || 0,
		tone:
			Number(g.counts && g.counts.failed) > 0
				? "red"
				: Number(g.counts && g.counts.passed) > 0 && !(Number(g.counts.pending) > 0)
				? "green"
				: "gray",
	};
});
const reviewsView = computed(() => {
	const g = groupOf(mergeReviews.value);
	if (!g) return null;
	if (!g.available) return { text: __("Reviews not available"), items: [] };
	const sum = g.counts
		? line(g.counts, [
				["approved", "approved"],
				["changes_requested", "changes requested"],
		  ])
		: "";
	return {
		text: sum ? __("Reviews: {0}", [sum]) : __("No reviews yet"),
		items: g.items,
		tone:
			Number(g.counts && g.counts.changes_requested) > 0
				? "red"
				: Number(g.counts && g.counts.approved) > 0
				? "green"
				: "gray",
	};
});
const showItems = ref({});
const issueMethod = computed(() => {
	const m = issue.value && issue.value.method;
	return m === "create" ? __("Create issue") : m === "update" ? __("Update issue") : "";
});
</script>

<template>
	<div class="cwc" data-connector-write>
		<!-- target -->
		<div v-if="repo || branchChip || prHead || merge" class="cwc-target" data-cwc-target>
			<span v-if="repo" class="cwc-repo">{{ repo }}</span>
			<template v-if="merge && target && target.number">
				<span class="cwc-num">#{{ target.number }}</span>
				<Badge
					v-if="merge.method"
					theme="gray"
					variant="subtle"
					:label="merge.method"
					data-cwc-method
				/>
			</template>
			<code v-if="branchChip" class="cwc-chip" data-cwc-branch>{{ branchChip }}</code>
			<template v-if="pr && prHead && prBase">
				<code class="cwc-chip" data-cwc-head>{{ prHead }}</code>
				<span class="cwc-arrow" aria-hidden="true">&rarr;</span>
				<span class="cwc-sr">{{ __("into") }}</span>
				<code class="cwc-chip" data-cwc-base>{{ prBase }}</code>
			</template>
			<Badge
				v-if="pr && pr.draft"
				theme="gray"
				variant="subtle"
				:label="__('Draft')"
				data-cwc-draft
			/>
		</div>

		<!-- files -->
		<template v-if="isPush">
			<p v-if="card.commit_message" class="cwc-msg" data-cwc-commit>
				{{ card.commit_message }}
			</p>
			<div v-if="files.length" class="cwc-files" data-cwc-files>
				<div class="cwc-filehead" data-cwc-totals>
					<span class="cwc-filehead-l">
						<b>{{ filesTotal }}</b> {{ filesTotal === 1 ? __("file") : __("files") }}
					</span>
					<span v-if="hasTotals" class="cwc-stat">
						<span class="cwc-add">+{{ card.additions ?? 0 }}</span>
						<span class="cwc-del">{{ MINUS }}{{ card.deletions ?? 0 }}</span>
					</span>
				</div>
				<div v-for="(f, i) in files" :key="i" class="cwc-file" data-cwc-file>
					<button
						type="button"
						class="cwc-row"
						:aria-expanded="open.has(i) ? 'true' : 'false'"
						@click="toggle(i)"
					>
						<svg
							class="cwc-chev"
							:class="{ 'is-open': open.has(i) }"
							width="14"
							height="14"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="m9 6 6 6-6 6" />
						</svg>
						<svg
							class="cwc-fico"
							width="14"
							height="14"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" />
							<path d="M14 3v6h6" />
						</svg>
						<span class="cwc-path" :title="f.path"
							><span class="cwc-dir">{{ splitPath(f.path).dir }}</span
							><span class="cwc-name">{{ splitPath(f.path).name }}</span></span
						>
						<Badge
							class="cwc-status"
							:theme="statusOf(f).theme"
							variant="subtle"
							:label="__(statusOf(f).label)"
							data-cwc-status
						/>
						<span
							v-if="hasCount(f.additions) || hasCount(f.deletions)"
							class="cwc-stat"
						>
							<span v-if="hasCount(f.additions)" class="cwc-add"
								>+{{ f.additions }}</span
							>
							<span v-if="hasCount(f.deletions)" class="cwc-del"
								>{{ MINUS }}{{ f.deletions }}</span
							>
						</span>
					</button>
					<div v-if="open.has(i)" class="cwc-panel" data-cwc-panel>
						<div
							v-if="hasDiff(f)"
							class="cwc-diff"
							data-cwc-diff
							v-html="diffHtml(f)"
						></div>
						<p v-else class="cwc-nodiff" data-cwc-nodiff>{{ noDiffText(f) }}</p>
						<p v-if="hasDiff(f) && f.diff_truncated" class="cwc-nodiff" data-cwc-cut>
							{{ __("Diff cut at 400 lines") }}
						</p>
						<p v-if="f.diff_redacted" class="cwc-nodiff" data-cwc-redacted>
							{{ __("Secrets hidden") }}
						</p>
					</div>
				</div>
				<div v-if="moreFiles > 0" class="cwc-more" data-cwc-more>
					{{ __("and {0} more files", [moreFiles]) }}
				</div>
			</div>
		</template>

		<!-- pull request -->
		<div v-if="pr" class="cwc-block" data-cwc-pr>
			<p class="cwc-title">{{ pr.title }}</p>
			<template v-if="pr.body">
				<p
					class="cwc-text"
					:class="{ 'is-clamped': longText(pr.body) && !expanded.pr }"
					data-cwc-body
				>
					{{ pr.body }}
				</p>
				<Button
					v-if="longText(pr.body)"
					variant="ghost"
					size="sm"
					:label="expanded.pr ? __('Show less') : __('Show more')"
					data-cwc-toggle
					@click="expanded = { ...expanded, pr: !expanded.pr }"
				/>
			</template>
		</div>

		<!-- merge -->
		<div v-if="merge" class="cwc-block" data-cwc-merge>
			<p v-if="merge.commit_title" class="cwc-title">{{ merge.commit_title }}</p>
			<div
				v-for="g in [
					['checks', checksView],
					['reviews', reviewsView],
				].filter((x) => x[1])"
				:key="g[0]"
				class="cwc-group"
				:data-cwc-group="g[0]"
			>
				<div class="cwc-sum">
					<span class="cwc-sumtext" :class="g[1].tone && 'is-' + g[1].tone">{{
						g[1].text
					}}</span>
					<Button
						v-if="g[1].items.length"
						variant="ghost"
						size="sm"
						:label="showItems[g[0]] ? __('Hide') : __('Show')"
						@click="showItems = { ...showItems, [g[0]]: !showItems[g[0]] }"
					/>
				</div>
				<ul
					v-if="showItems[g[0]] && g[1].items.length"
					class="cwc-list"
					:data-cwc-items="g[0]"
				>
					<li v-for="(c, i) in g[1].items" :key="i" class="cwc-li">
						<span class="cwc-liname">{{ nameOf(c) }}</span>
						<Badge
							:theme="stateOf(c).theme"
							variant="subtle"
							:label="stateOf(c).label"
						/>
					</li>
				</ul>
			</div>
		</div>

		<!-- issue -->
		<div v-if="issue" class="cwc-block" data-cwc-issue>
			<Badge
				v-if="issueMethod"
				theme="gray"
				variant="subtle"
				:label="issueMethod"
				data-cwc-issue-method
			/>
			<p class="cwc-title">{{ issue.title }}</p>
			<template v-if="issue.body">
				<p
					class="cwc-text"
					:class="{ 'is-clamped': longText(issue.body) && !expanded.issue }"
					data-cwc-body
				>
					{{ issue.body }}
				</p>
				<Button
					v-if="longText(issue.body)"
					variant="ghost"
					size="sm"
					:label="expanded.issue ? __('Show less') : __('Show more')"
					data-cwc-toggle
					@click="expanded = { ...expanded, issue: !expanded.issue }"
				/>
			</template>
		</div>

		<!-- anything else: label and value rows -->
		<template v-if="rows.length">
			<dl class="cwc-rows" data-cwc-rows>
				<template v-for="(r, i) in rows" :key="i">
					<dt>{{ r.label }}</dt>
					<dd>{{ r.value }}</dd>
				</template>
			</dl>
			<div v-if="card.rows_more > 0" class="cwc-more" data-cwc-rows-more>
				{{ __("and {0} more", [card.rows_more]) }}
			</div>
		</template>
	</div>
</template>

<style scoped>
.cwc {
	--cwc-add: #15803d;
	--cwc-del: #b91c1c;
	--jv-code-kw: #6d28d9;
	--jv-code-str: #9a5b0b;
	--jv-code-com: var(--text-3, #6d6d76);
	--jv-code-add: var(--cwc-add);
	--jv-code-del: var(--cwc-del);
	display: flex;
	flex-direction: column;
	gap: 8px;
	min-width: 0;
	font-size: 13px;
	line-height: 21px;
	color: var(--text, #171717);
}
html[data-theme="dark"] .cwc {
	--cwc-add: #4ade80;
	--cwc-del: #fca5a5;
	--jv-code-kw: #c4b5fd;
	--jv-code-str: #e3b341;
	--jv-code-com: #9090a0;
}
.cwc-target {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
	color: var(--text-2, #4a4a4f);
}
.cwc-repo,
.cwc-num {
	color: var(--text, #171717);
	font-weight: 500;
}
.cwc-chip,
.cwc-path {
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.cwc-chip {
	padding: 0 8px;
	border: 1px solid var(--border, #e8e8ec);
	border-radius: 6px;
	background: var(--surface-3, #ececef);
	color: var(--text, #171717);
	font-size: 12px;
	overflow-wrap: anywhere;
}
.cwc-arrow {
	color: var(--text-3, #6d6d76);
}
.cwc-sr {
	position: absolute;
	width: 1px;
	height: 1px;
	overflow: hidden;
	clip: rect(0 0 0 0);
}
.cwc-msg {
	margin: 0;
	color: var(--text-2, #4a4a4f);
	overflow-wrap: anywhere;
}
.cwc-files {
	border: 1px solid var(--border-2, #dfdfe4);
	border-radius: 10px;
	background: var(--surface, #fff);
	overflow: hidden;
}
.cwc-filehead {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	min-height: 40px;
	padding: 0 16px;
	box-sizing: border-box;
	color: var(--text-2, #4a4a4f);
}
.cwc-filehead b {
	color: var(--text, #171717);
	font-weight: 600;
}
.cwc-stat {
	display: inline-flex;
	gap: 8px;
	flex: none;
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	font-size: 12.5px;
}
.cwc-add {
	color: var(--cwc-add);
}
.cwc-del {
	color: var(--cwc-del);
}
.cwc-file {
	border-top: 1px solid var(--border, #e8e8ec);
}
.cwc-row {
	display: flex;
	align-items: center;
	gap: 8px;
	width: 100%;
	min-height: 40px;
	padding: 0 16px 0 12px;
	box-sizing: border-box;
	border: 0;
	background: transparent;
	color: inherit;
	font: inherit;
	text-align: left;
	cursor: pointer;
}
.cwc-row:hover {
	background: var(--surface-1, #f7f7f8);
}
.cwc-row:focus-visible {
	outline: 2px solid var(--text-3, #6d6d76);
	outline-offset: -2px;
}
.cwc-chev {
	flex: none;
	color: var(--text-3, #6d6d76);
	transition: transform 0.12s;
}
.cwc-chev.is-open {
	transform: rotate(90deg);
}
.cwc-fico {
	flex: none;
	color: var(--text-3, #6d6d76);
}
.cwc-path {
	flex: 1;
	min-width: 0;
	font-size: 13px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.cwc-dir {
	color: var(--text-3, #6d6d76);
}
.cwc-name {
	color: var(--text, #171717);
}
.cwc-status {
	flex: none;
}
.cwc-panel {
	border-top: 1px solid var(--border, #e8e8ec);
}
.cwc-nodiff {
	margin: 0;
	padding: 8px 16px;
	color: var(--text-3, #6d6d76);
	font-size: 13px;
}
.cwc-more {
	padding: 8px 16px;
	border-top: 1px solid var(--border, #e8e8ec);
	color: var(--text-3, #6d6d76);
}
.cwc-rows + .cwc-more {
	padding: 0;
	border: 0;
}
.cwc-block {
	display: flex;
	flex-direction: column;
	align-items: flex-start;
	gap: 4px;
}
.cwc-title {
	margin: 0;
	font-size: 14px;
	font-weight: 600;
	overflow-wrap: anywhere;
}
.cwc-text {
	margin: 0;
	color: var(--text-2, #4a4a4f);
	white-space: pre-wrap;
	overflow-wrap: anywhere;
}
.cwc-text.is-clamped {
	display: -webkit-box;
	-webkit-line-clamp: 4;
	-webkit-box-orient: vertical;
	overflow: hidden;
}
.cwc-list {
	align-self: stretch;
	margin: 0;
	padding: 0;
	list-style: none;
}
.cwc-li {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	min-height: 32px;
}
.cwc-group {
	align-self: stretch;
}
.cwc-sum {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	min-height: 32px;
}
.cwc-sumtext {
	color: var(--text-2, #4a4a4f);
}
.cwc-sumtext.is-green {
	color: var(--cwc-add);
}
.cwc-sumtext.is-red {
	color: var(--cwc-del);
}
.cwc-liname {
	min-width: 0;
	overflow-wrap: anywhere;
}
.cwc-rows {
	display: grid;
	grid-template-columns: minmax(96px, max-content) 1fr;
	gap: 4px 16px;
	margin: 0;
}
.cwc-rows dt {
	color: var(--text-3, #6d6d76);
}
.cwc-rows dd {
	margin: 0;
	color: var(--text, #171717);
	overflow-wrap: anywhere;
}

/* The diff body: the same look as a diff in a reply (Message.vue), minus its header. */
.cwc-diff :deep(.jv-md-codeblock) {
	border: 0;
	border-radius: 0;
	margin: 0;
	background: var(--surface, #fff);
}
.cwc-diff :deep(.jv-code-head),
.cwc-diff :deep(.jv-code-fadex),
.cwc-diff :deep(.jv-code-fadey) {
	display: none;
}
.cwc-diff :deep(.jv-l.jv-df-meta) {
	display: none;
}
.cwc-diff :deep(.jv-md-pre) {
	margin: 0;
	padding: 8px 0;
	overflow-x: auto;
	overflow-y: hidden;
	background: transparent;
	border: 0;
}
.cwc-diff :deep(.jv-md-pre code) {
	display: block;
	width: max-content;
	min-width: 100%;
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	font-size: 13px;
	line-height: 21px;
	color: var(--text, #171717);
	white-space: pre;
}
.cwc-diff :deep(.jv-l) {
	display: block;
	min-height: 21px;
	padding: 0;
}
.cwc-diff :deep(.jv-dn) {
	display: inline-block;
	box-sizing: border-box;
	width: 40px;
	padding-right: 8px;
	color: var(--text-3, #6d6d76);
	font-style: normal;
	text-align: right;
	user-select: none;
}
.cwc-diff :deep(.jv-dn::before) {
	content: attr(data-n);
}
.cwc-diff :deep(.jv-ds) {
	display: inline-block;
	width: 16px;
	color: var(--text-3, #6d6d76);
	font-weight: 600;
}
.cwc-diff :deep(.jv-df-add) {
	background: var(--green-bg, #edf8f0);
}
.cwc-diff :deep(.jv-df-add .jv-ds) {
	color: var(--cwc-add);
}
.cwc-diff :deep(.jv-df-del) {
	background: var(--red-bg, #fdf0ef);
}
.cwc-diff :deep(.jv-df-del .jv-ds) {
	color: var(--cwc-del);
}
.cwc-diff :deep(.jv-df-hunk) {
	margin-bottom: 4px;
	padding: 4px 16px;
	background: var(--surface-2, #f1f1f3);
	color: var(--text-3, #6d6d76);
}
.cwc-diff :deep(.jv-df-note) {
	padding-left: 96px;
	color: var(--text-3, #6d6d76);
}
.cwc-diff :deep(.jv-tk-kw) {
	color: var(--jv-code-kw);
}
.cwc-diff :deep(.jv-tk-str) {
	color: var(--jv-code-str);
}
.cwc-diff :deep(.jv-tk-com) {
	color: var(--jv-code-com);
	font-style: italic;
}
.cwc-diff :deep(.jv-tk-fn) {
	color: var(--text, #171717);
	font-weight: 600;
}
</style>
