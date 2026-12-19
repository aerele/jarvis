<script setup>
// The ONE panel of a server draft: it shows the draft the way an ERPNext form does (every field,
// the empty required ones marked, the fields ERPNext sets on save marked, child tables as grids) and
// the same panel edits it. `mode="read"` draws the read view; `mode="edit"` draws the host's form (the
// `edit` slot) in the same place. The host owns every call: this component only draws and emits.
//   create    Create (or Save changes): off while a required value is empty
//   edit      the read view asks to be edited
//   done      the edit form goes back to the read view
//   cancel    Cancel draft (throws the draft away)
//   close     the X, the scrim or Escape: hides the panel only, nothing is thrown away
// "desktop" is the resizable side panel over the chat column; "phone" is the content of the phone's
// full-screen sheet (the sheet draws the chrome, so no scrim and no resize handle).
// Relative imports only (see draftFormImportGraph.spec.js): the phone resolves `@/` elsewhere.
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { Badge, Button } from "frappe-ui";
import { lineItemSummary } from "../../lib/actionSummary";
import { draftTotals } from "../../lib/draftTotals";
import {
	fillLine,
	isNumeric,
	missingCount,
	reviewCells,
	reviewSections,
	reviewTotal,
	showAllLabel,
	visibleRows,
} from "../../lib/draftReview";

const props = defineProps({
	model: { type: Object, required: true },
	mode: { type: String, default: "read" },
	surface: { type: String, default: "desktop" },
	// Create's words ("Create" or "Save changes") and the host's reasons to switch it off
	// (a reply is running, the card is busy, the card is gone).
	createLabel: { type: String, default: "Create" },
	createDisabled: { type: Boolean, default: false },
	createTitle: { type: String, default: "" },
	// Cancel draft is off while a decision is in flight.
	cancelDisabled: { type: Boolean, default: false },
	// A question that replaces the footer's buttons (the phone asks before it throws edits or the draft
	// away; its words come in the `ask` slot), and one line about the last failed action.
	asking: { type: Boolean, default: false },
	status: { type: Object, default: null },
});
const emit = defineEmits(["close", "create", "edit", "done", "cancel"]);
const phone = computed(() => props.surface === "phone");
const editing = computed(() => props.mode === "edit");

const isUpdate = computed(() => props.model.verb === "update");
const title = computed(() => {
	const m = props.model;
	return `${isUpdate.value ? "Update" : "New"} ${m.doctype}${
		m.docName ? " · " + m.docName : ""
	}`;
});
const badge = computed(() => (editing.value ? "Draft, editing" : "Draft, not saved"));

const sections = computed(() => reviewSections(props.model));
const missing = computed(() => missingCount(props.model));
const fill = computed(() => fillLine(missing.value));
const total = computed(() => reviewTotal(props.model));
const estimate = computed(() => {
	const t = draftTotals(props.model);
	return t && t.hasAmt && !total.value ? `Est. total ${t.amount}` : "";
});
const tables = computed(() =>
	(props.model.tables || []).map((t) => {
		const view = lineItemSummary(t, (props.model.computed || {})[t.fieldname]);
		return {
			fieldname: t.fieldname,
			label: t.label,
			count: view.count,
			columns: t.columns.map((c) => ({ label: c.label, numeric: isNumeric(c) })),
			rows: view.rows.map((r, ri) => ({
				...r,
				cells: reviewCells(props.model, t, (t.rows || [])[ri], r.cells),
			})),
			showAll: showAllLabel(view.count),
			computedLabels: view.computedLabels,
		};
	})
);
// Tables the person opened to all their rows.
const expanded = ref({});
const tableOf = (name) => tables.value.find((t) => t.fieldname === name);
const rowsOf = (t) => visibleRows(t.rows, !!expanded.value[t.fieldname]);

// ---- the desktop's width: drag the left edge (as the side panels of the chat do) -----------------
const DEFAULT_WIDTH = 720;
const MIN_WIDTH = 440;
const STORAGE_KEY = "jarvis-draftpreview-width";
const panelEl = ref(null);
const hostWidth = () => panelEl.value?.parentElement?.clientWidth || window.innerWidth;
const clampWidth = (w) =>
	Math.min(Math.min(1100, Math.round(hostWidth() * 0.92)), Math.max(MIN_WIDTH, w));
const stored = phone.value ? 0 : Number(localStorage.getItem(STORAGE_KEY));
const panelWidth = ref(clampWidth(stored || DEFAULT_WIDTH));
const resizing = ref(false);
let panelRight = 0;
onMounted(() => {
	panelWidth.value = clampWidth(panelWidth.value);
});
function onMove(e) {
	resizing.value = true;
	let w = panelRight - e.clientX;
	if (w > DEFAULT_WIDTH - 10 && w < DEFAULT_WIDTH + 10) w = DEFAULT_WIDTH;
	panelWidth.value = clampWidth(w);
}
function onUp() {
	document.body.classList.remove("rp-resizing-body");
	localStorage.setItem(STORAGE_KEY, String(panelWidth.value));
	resizing.value = false;
	document.removeEventListener("mousemove", onMove);
	document.removeEventListener("mouseup", onUp);
}
function startResize() {
	panelRight = panelEl.value ? panelEl.value.getBoundingClientRect().right : window.innerWidth;
	document.body.classList.add("rp-resizing-body");
	document.addEventListener("mousemove", onMove);
	document.addEventListener("mouseup", onUp);
}
// A drag that starts on the handle and ends over the scrim must not close the panel.
let pressOnScrim = false;
const onScrimDown = (e) => {
	pressOnScrim = e.target === e.currentTarget;
};
const onScrimClick = () => {
	if (pressOnScrim) emit("close");
};
onBeforeUnmount(() => {
	document.removeEventListener("mousemove", onMove);
	document.removeEventListener("mouseup", onUp);
});
const bodyEl = ref(null);
defineExpose({ panelEl, bodyEl });
</script>

<template>
	<component
		:is="phone ? 'div' : 'transition'"
		v-bind="phone ? {} : { name: 'rp-slide', appear: true }"
	>
		<div
			class="rp-overlay"
			:class="{ 'rp-phone': phone }"
			@mousedown="onScrimDown"
			@click.self="onScrimClick"
		>
			<aside
				ref="panelEl"
				class="rp-panel"
				:class="{ 'rp-resizing': resizing }"
				:style="phone ? undefined : { width: panelWidth + 'px' }"
				:aria-label="title"
				tabindex="-1"
			>
				<div
					v-if="!phone"
					class="rp-resizer"
					:class="{ 'rp-resizer-active': resizing }"
					title="Drag to resize"
					@mousedown.prevent="startResize"
				/>
				<header class="rp-head">
					<span class="rp-title">{{ title }}</span>
					<Badge theme="gray" variant="subtle" :label="badge" />
					<button
						type="button"
						class="rp-close"
						title="Hide (the draft stays in the chat)"
						aria-label="Hide panel"
						@click="emit('close')"
					>
						<svg
							width="17"
							height="17"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.9"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="M18 6 6 18M6 6l12 12" />
						</svg>
					</button>
				</header>
				<div ref="bodyEl" class="rp-body">
					<slot name="notices" />
					<!-- Edit: the host's form, in this same place. -->
					<slot v-if="editing" name="edit" />
					<template v-else>
						<section v-for="sec in sections" :key="sec.key" class="rp-sec">
							<h3 v-if="sec.label" class="rp-sec-title">{{ sec.label }}</h3>
							<dl v-if="sec.fields.length" class="rp-fields">
								<div v-for="f in sec.fields" :key="f.fieldname" class="rp-fld">
									<dt>
										{{ f.label
										}}<span
											v-if="f.required"
											class="rp-star"
											aria-hidden="true"
										>
											*</span
										>
										<span v-if="f.required" class="rp-sr">(required)</span>
									</dt>
									<dd>
										<span
											v-if="f.missing"
											class="rp-box rp-box-missing"
											role="img"
											aria-label="Required, empty"
										></span>
										<template v-else-if="f.changed">
											<s class="rp-old">{{ f.old || "-" }}</s>
											<b class="rp-new">{{ f.value || "-" }}</b>
										</template>
										<span v-else-if="f.href" class="rp-box"
											><a
												:href="f.href"
												target="_blank"
												rel="noopener"
												class="rp-link"
												>{{ f.value }}</a
											></span
										>
										<span v-else-if="f.setOnSave" class="rp-set"
											>set on save</span
										>
										<span
											v-else
											class="rp-box"
											:class="{ 'rp-empty': !f.value }"
											>{{ f.value }}</span
										>
									</dd>
								</div>
							</dl>
							<section
								v-for="t in sec.tables.map(tableOf).filter(Boolean)"
								:key="t.fieldname"
								class="rp-table"
							>
								<h4 class="rp-table-title">{{ t.label }} ({{ t.count }})</h4>
								<div class="rp-scroll">
									<table>
										<thead>
											<tr>
												<th class="rp-num-col">#</th>
												<th
													v-for="c in t.columns"
													:key="c.label"
													:class="{ 'rp-right': c.numeric }"
												>
													{{ c.label }}
												</th>
											</tr>
										</thead>
										<tbody>
											<tr v-for="(r, ri) in rowsOf(t)" :key="ri">
												<td class="rp-num-col">{{ ri + 1 }}</td>
												<td
													v-for="(cell, ci) in r.cells"
													:key="ci"
													:class="{
														'rp-right': t.columns[ci].numeric,
														'rp-computed': r.computed[ci],
													}"
												>
													{{ cell }}
												</td>
											</tr>
										</tbody>
									</table>
								</div>
								<div v-if="t.showAll" class="rp-more">
									<Button
										variant="ghost"
										size="sm"
										:label="expanded[t.fieldname] ? 'Show first 5' : t.showAll"
										@click="expanded[t.fieldname] = !expanded[t.fieldname]"
									/>
									<span v-if="total || estimate" class="rp-total">{{
										total || estimate
									}}</span>
								</div>
								<p v-else-if="total || estimate" class="rp-more rp-total-only">
									<span class="rp-total">{{ total || estimate }}</span>
								</p>
								<p v-if="t.computedLabels.length" class="rp-calc">
									{{ t.computedLabels.join(", ") }}: calculated by ERPNext, saved
									when you create.
								</p>
							</section>
						</section>
					</template>
				</div>
				<footer class="rp-foot">
					<slot v-if="asking" name="ask" />
					<template v-else>
						<p
							v-if="status"
							class="rp-status"
							:class="{ 'is-error': status.tone === 'error' }"
							role="status"
						>
							{{ status.text }}
						</p>
						<Button
							variant="solid"
							:size="phone ? 'lg' : 'md'"
							:label="createLabel"
							:disabled="createDisabled || missing > 0"
							:title="createTitle"
							@click="emit('create')"
						/>
						<Button
							v-if="editing"
							variant="subtle"
							:size="phone ? 'lg' : 'md'"
							label="Done"
							@click="emit('done')"
						/>
						<Button
							v-else
							variant="subtle"
							:size="phone ? 'lg' : 'md'"
							label="Edit"
							@click="emit('edit')"
						/>
						<span v-if="fill" class="rp-fill" role="status">{{ fill }}</span>
						<Button
							class="rp-cancel"
							variant="ghost"
							:size="phone ? 'lg' : 'md'"
							label="Cancel draft"
							:disabled="cancelDisabled"
							@click="emit('cancel')"
						/>
					</template>
				</footer>
			</aside>
		</div>
	</component>
</template>

<style scoped>
.rp-overlay {
	position: absolute;
	inset: 0;
	z-index: 61;
	background: rgba(15, 15, 22, 0.32);
	display: flex;
	justify-content: flex-end;
}
.jv-dark .rp-overlay {
	background: rgba(0, 0, 0, 0.5);
}
/* In the phone's sheet there is no scrim: the panel is the sheet's content. */
.rp-phone {
	position: static;
	background: none;
	flex: 1;
	min-height: 0;
	display: flex;
}
.rp-panel {
	position: relative;
	max-width: 92%;
	height: 100%;
	background: var(--surface, var(--card, #fff));
	color: var(--text, var(--ink9, #171717));
	border-left: 1px solid var(--border, #eaeaea);
	display: flex;
	flex-direction: column;
	box-shadow: -14px 0 44px rgba(20, 20, 30, 0.14);
	font-size: 14px;
}
.rp-phone .rp-panel {
	max-width: none;
	width: 100%;
	border-left: 0;
	box-shadow: none;
}
.rp-panel:focus {
	outline: none;
}
.rp-resizer {
	position: absolute;
	left: 0;
	top: 0;
	z-index: 3;
	height: 100%;
	width: 8px;
	margin-left: -4px;
	cursor: col-resize;
}
.rp-resizer::before {
	content: "";
	position: absolute;
	left: 4px;
	top: 0;
	height: 100%;
	width: 1px;
	background: var(--cta, #171717);
	opacity: 0;
	transition: opacity 0.15s ease;
}
.rp-resizer:hover::before,
.rp-resizer-active::before {
	opacity: 1;
}
.rp-resizing {
	user-select: none;
}
:global(body.rp-resizing-body) {
	cursor: col-resize;
	user-select: none;
}
.rp-head {
	display: flex;
	align-items: center;
	gap: 9px;
	padding: 11px 12px 11px 16px;
	border-bottom: 1px solid var(--border, #eaeaea);
	flex: none;
}
.rp-title {
	font-size: 15px;
	font-weight: 600;
	min-width: 0;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
	flex: 0 1 auto;
}
.rp-close {
	margin-left: auto;
	background: none;
	border: none;
	color: var(--text-3, #7c7c7c);
	cursor: pointer;
	padding: 4px;
	border-radius: 6px;
	display: inline-flex;
}
.rp-close:hover {
	color: var(--text, #171717);
	background: var(--surface-2, #f1f1f3);
}
.rp-body {
	flex: 1;
	min-height: 0;
	overflow-y: auto;
	padding: 14px 16px 18px;
}
/* A section of the DocType's form: its heading, then its fields and tables. */
.rp-sec + .rp-sec {
	margin-top: 22px;
	padding-top: 16px;
	border-top: 1px solid var(--border-2, #dfdfe4);
}
.rp-sec-title {
	margin: 0 0 12px;
	font-size: 14px;
	font-weight: 600;
	color: var(--text, #171717);
}
/* The read view: two columns, like an ERPNext form. */
.rp-fields {
	display: grid;
	grid-template-columns: repeat(2, minmax(0, 1fr));
	gap: 14px 20px;
	margin: 0;
}
.rp-fld {
	min-width: 0;
}
.rp-fld dt {
	font-size: 12px;
	font-weight: 400;
	color: var(--text-2, #4a4a4f);
	margin-bottom: 4px;
}
/* Edit draws the host's form in the same place: no second padding, same grid as the read view. */
.rp-body :deep(.jv-draft-body) {
	padding: 0;
	overflow: visible;
}
.rp-star {
	color: var(--red, #dc2626);
}
.rp-fld dd {
	font-size: 14px;
	margin: 0;
	overflow-wrap: anywhere;
}
/* The read view is plain text: no filled box. Same 28px row as an Edit input, so nothing jumps. */
.rp-box {
	display: block;
	min-height: 28px;
	padding: 4px 0;
	border: 1px solid transparent;
	line-height: 20px;
	white-space: pre-line;
}
.rp-empty {
	color: var(--text-3, #7c7c7c);
}
/* An empty required value: a red-bordered empty box, no words in it. */
.rp-box-missing {
	border-radius: 6px;
	border-color: var(--red, #dc2626);
}
.rp-set {
	display: block;
	padding: 4px 0;
	line-height: 20px;
	font-size: 12px;
	color: var(--text-3, #7c7c7c);
}
.rp-old {
	color: var(--text-3, #7c7c7c);
	margin-right: 6px;
}
.rp-link {
	color: var(--cta, #171717);
	font-weight: 500;
	text-decoration: none;
	border-bottom: 1px dashed color-mix(in srgb, var(--cta, #171717) 40%, transparent);
}
.rp-link:hover {
	border-bottom-color: var(--cta, #171717);
}
.rp-sr {
	position: absolute;
	width: 1px;
	height: 1px;
	overflow: hidden;
	clip: rect(0 0 0 0);
	white-space: nowrap;
}
.rp-table {
	margin-top: 20px;
}
.rp-table-title {
	margin: 0 0 6px;
	font-size: 13px;
	font-weight: 600;
}
.rp-scroll {
	overflow-x: auto;
	border: 1px solid var(--border-2, #dfdfe4);
	border-radius: 10px;
}
.rp-table table {
	border-collapse: collapse;
	width: 100%;
	font-size: 13px;
}
.rp-table th,
.rp-table td {
	text-align: left;
	padding: 6px 10px;
	border-bottom: 1px solid var(--border-2, #dfdfe4);
	white-space: nowrap;
}
.rp-table th {
	font-weight: 500;
	color: var(--text-3, #7c7c7c);
	background: color-mix(in srgb, var(--surface-2, #f1f1f3) 50%, var(--surface, #fff));
}
.rp-table tbody tr:last-child td {
	border-bottom: 0;
}
.rp-table .rp-right {
	text-align: right;
	font-variant-numeric: tabular-nums;
}
.rp-num-col {
	width: 1%;
	color: var(--text-3, #7c7c7c);
}
.rp-computed {
	color: var(--text-3, #7c7c7c);
}
.rp-more {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin: 6px 0 0;
}
.rp-total {
	font-weight: 600;
	font-variant-numeric: tabular-nums;
}
.rp-total-only {
	justify-content: flex-end;
}
.rp-calc {
	margin: 6px 0 0;
	font-size: 12px;
	color: var(--text-3, #7c7c7c);
}
.rp-foot {
	flex: none;
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
	padding: 12px 16px;
	border-top: 1px solid var(--border, #eaeaea);
	background: var(--surface, #fff);
}
.rp-status {
	flex: 1 1 100%;
	margin: 0;
	font-size: 12.5px;
	color: var(--text-2, #4a4a4f);
}
.rp-status.is-error {
	color: var(--red, #dc2626);
}
.rp-fill {
	font-size: 12.5px;
	color: var(--red, #dc2626);
}
.rp-cancel {
	margin-left: auto;
}
.rp-phone .rp-fields {
	grid-template-columns: minmax(0, 1fr);
}
@media (max-width: 520px) {
	.rp-fields {
		grid-template-columns: minmax(0, 1fr);
	}
}
.rp-slide-enter-active,
.rp-slide-leave-active {
	transition: opacity 0.18s ease;
}
.rp-slide-enter-active .rp-panel,
.rp-slide-leave-active .rp-panel {
	transition: transform 0.22s cubic-bezier(0.4, 0, 0.2, 1);
}
.rp-slide-enter-from,
.rp-slide-leave-to {
	opacity: 0;
}
.rp-slide-enter-from .rp-panel,
.rp-slide-leave-to .rp-panel {
	transform: translateX(100%);
}
@media (prefers-reduced-motion: reduce) {
	.rp-resizer::before,
	.rp-slide-enter-active,
	.rp-slide-leave-active,
	.rp-slide-enter-active .rp-panel,
	.rp-slide-leave-active .rp-panel {
		transition: none;
	}
}
</style>
