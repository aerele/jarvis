<script setup>
// One card for many records: the agent drafted every record at once (create_doc docs=[...]) and the
// person reviews them in one scrolling list. Sizes and words follow the canvas page "Chat: many
// records" (B0 math, B1 review, B3 open row, B4 creating, B5 done / some failed); lib/recordsCardView
// holds the counts and the words, this file draws them and owns the calls.
//
// Each row is created on its own call (confirm_rows), under the same checks as Confirm, and no model
// call runs between rows. The server keeps the state of every row on the card, so a reload reads it
// back (rows_state). The card ends once on the server (the last row made, "Leave them"); that reply
// is emitted as `ended` and the host settles the card like any other confirm. Stop only stops this
// screen's loop: the rest keep waiting.
//
// More rows than card.background_over: one start_rows call and the server makes them in a background
// job (the page may close). The card then only polls rows_state (data.run) and shows the progress; a
// reload with a live run goes straight to it. Stop asks the job to stop (stop_rows).
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Badge, Button, Checkbox, Dropdown, FeatherIcon, FormControl, Progress } from "frappe-ui";
import * as api from "@/api";
import { thrownCardError } from "@/lib/chatCardActions";
import { docUrl } from "@/lib/actionSummary";
import { foldedOf, rowHeight, viewOf } from "@/lib/recordsCardView";
import { useRowPreviews } from "@/composables/useRowPreviews";
import RecordPreviewPanel from "./RecordPreviewPanel.vue";

const props = defineProps({
	card: { type: Object, required: true },
	token: { type: String, required: true },
	conversation: { type: String, default: "" },
	// the parent turn is still streaming: nothing is created meanwhile
	disabled: { type: Boolean, default: false },
});
// started: the first row is about to be made (the host takes the place the done card will sit at)
const emit = defineEmits(["started", "ended", "discard", "error"]);

const POLL_MS = 1500;
const server = ref({ rows: {}, counts: null, run: null });
const ticked = ref(null); // null: every open row; else a Set of row numbers
const running = ref(false);
const current = ref(null);
const search = ref("");
const open = ref(null);
const foldOpen = ref(false);
const error = ref("");
let stopping = false;
const calling = ref(false);
const starting = ref(false); // between the click and the reply of start_rows
const listEl = ref(null);
let following = true; // the list follows the newest row until the person scrolls it
const unfollow = () => (following = false);
let pollTimer = null;
let gone = false;

// The side preview (docked beside the chat when there is room, else the row opens in the list).
const { previews, totals, dock, dockWidth, load, loadTotals } = useRowPreviews(props, listEl);
const side = computed(() => (dock.value ? open.value : null));
const sideRow = computed(() => (side.value === null ? null : view.value.rows[side.value]));
// the arrows walk the rows as the list shows them (search, failed first)
const order = computed(() => [...parts.value.top, ...parts.value.folded].map((r) => r.i));
function step(by) {
	const next = order.value[order.value.indexOf(open.value) + by];
	if (next === undefined) return;
	open.value = next;
	nextTick(() => {
		const row = listEl.value && listEl.value.querySelector(`[data-row="${next}"]`);
		if (row && row.scrollIntoView) row.scrollIntoView({ block: "nearest" });
	});
}
watch(open, (i) => i !== null && dock.value && load(i));
const onKey = (e) => {
	if (e.key === "Escape" && side.value !== null) open.value = null;
};
onMounted(() => window.addEventListener("keydown", onKey));
onBeforeUnmount(() => window.removeEventListener("keydown", onKey));

const view = computed(() =>
	viewOf(props.card, server.value, {
		ticked: ticked.value,
		running: running.value,
		starting: starting.value,
		current: current.value,
		search: search.value,
		totals: totals.value,
	})
);
const parts = computed(() => foldedOf(view.value));
// the collapsed row says it carries child tables, so nothing approved is hidden behind a click
const tablesLabel = (row) => `${row.tables.length} table${row.tables.length === 1 ? "" : "s"}`;
const locked = computed(
	() => props.disabled || calling.value || running.value || view.value.background
);

onMounted(async () => {
	try {
		const r = await api.rowsState(props.token, props.conversation);
		if (r && r.ok && r.data) take(r);
		// a run the server already makes: straight to the progress, and the host keeps the card's place
		if (server.value.run) {
			emit("started");
			schedulePoll();
		}
	} catch (e) {
		// the card still works from its own rows; a failed read only shows every row as waiting
	}
});
onBeforeUnmount(() => {
	gone = true;
	clearTimeout(pollTimer);
});
watch(
	() => props.token,
	() => {
		server.value = { rows: {}, counts: null, run: null };
		ticked.value = null;
		open.value = null;
	}
);
// the Total column: the rows in view, a few at a time, and never while rows are being made
watch(
	() => [props.card, search.value, locked.value, dockWidth.value],
	() => props.card.summary && !locked.value && nextTick(loadTotals),
	{ immediate: true }
);

function take(r) {
	if (r && r.ok !== false && r.data && r.data.rows) {
		server.value = { rows: r.data.rows, counts: r.data.counts, run: r.data.run || null };
	} else if (r && r.rows) {
		server.value = { rows: r.rows, counts: r.counts, run: null };
	}
}

// Poll while the server has a run. The run ends on the server between two polls (the last row made,
// the card settled): that reply carries pa_status, or the card is gone for good; either way it is
// handed to the host like the reply of the last confirm, so the receipt and the follow-up appear.
function schedulePoll() {
	clearTimeout(pollTimer);
	if (gone) return;
	pollTimer = setTimeout(poll, POLL_MS);
}
async function poll() {
	if (gone) return;
	let r = null;
	try {
		r = await api.rowsState(props.token, props.conversation);
	} catch (e) {
		return schedulePoll(); // a dropped request: the job goes on, read again
	}
	if (gone) return;
	if (r && r.ok === false) {
		if (r.pa_status || r.error?.type === "InvalidConfirmation") {
			take(r);
			server.value = { ...server.value, run: null };
			return emit("ended", r);
		}
		return schedulePoll();
	}
	take(r);
	if (finished(r)) return emit("ended", r);
	if (server.value.run) return schedulePoll();
	await settleIfComplete();
}
// The run is over and every row is made, yet the reply did not say the card ended: close it as
// "Leave them" does, so the done card and the follow-up still come.
async function settleIfComplete() {
	const v = view.value;
	if (gone || !v.created || v.waiting || v.failed) return;
	const r = await call(() => api.finishRows(props.token, props.conversation));
	if (r && (r.ok !== false || r.pa_status)) {
		take(r);
		emit("ended", r);
	}
}
watch(
	() => view.value.created + view.value.failed,
	async () => {
		if (!view.value.background || !following) return;
		await nextTick();
		const list = listEl.value;
		const row = list && list.querySelector(`[data-row-state="creating"]`);
		if (row) list.scrollTop = row.offsetTop + row.offsetHeight - list.clientHeight;
	}
);
function finished(r) {
	return !!(r && r.pa_status);
}
function refuse(r) {
	const err = r && r.error;
	return (err && (err.message || err)) || "This could not be done. Try again.";
}

// One call at a time, so a double click and a click during a run never overlap.
async function call(fn) {
	if (calling.value) return null;
	calling.value = true;
	error.value = "";
	try {
		return await fn();
	} catch (e) {
		const out = thrownCardError(e, "confirm");
		error.value = (out && out.message) || "This could not be done. Try again.";
		emit("error", out);
		return null;
	} finally {
		calling.value = false;
	}
}

function toggle(row) {
	if (locked.value) return;
	const set = new Set(
		ticked.value || view.value.rows.filter((r) => r.state === "waiting").map((r) => r.i)
	);
	if (set.has(row.i)) set.delete(row.i);
	else set.add(row.i);
	ticked.value = set;
}
function toggleAll() {
	if (locked.value) return;
	const v = view.value;
	ticked.value = v.allTicked
		? new Set()
		: new Set(v.rows.filter((r) => r.state === "waiting").map((r) => r.i));
}

async function run(indexes, { leaveOut = [] } = {}) {
	if (locked.value || !indexes.length) return;
	const over = Number(props.card.background_over);
	const background = over > 0 && indexes.length > over;
	running.value = !background;
	starting.value = background;
	stopping = false;
	emit("started");
	try {
		if (leaveOut.length) {
			const r = await call(() =>
				api.markRows(props.token, props.conversation, leaveOut, "removed")
			);
			if (!r) return;
			if (r.ok === false) {
				error.value = refuse(r);
				return;
			}
			take(r);
			if (finished(r)) return emit("ended", r);
		}
		if (background) return await startInBackground(indexes);
		for (const i of indexes) {
			if (stopping) break;
			current.value = i;
			const r = await call(() => api.confirmRows(props.token, props.conversation, [i]));
			if (!r) break;
			if (r.ok === false) {
				error.value = refuse(r);
				take(r); // the rows made before the refusal
				// a card that is gone for good is ended by the host; a busy one just stops the run
				if (r.pa_status || r.error?.type === "InvalidConfirmation") emit("ended", r);
				break;
			}
			take(r);
			if (finished(r)) {
				emit("ended", r);
				break;
			}
		}
	} finally {
		running.value = false;
		starting.value = false;
		current.value = null;
	}
}

async function startInBackground(indexes) {
	following = true;
	const r = await call(() => api.startRows(props.token, props.conversation, indexes));
	if (!r) return;
	if (r.ok === false) {
		error.value = refuse(r);
		take(r);
		if (r.pa_status || r.error?.type === "InvalidConfirmation") emit("ended", r);
		return;
	}
	take(r);
	if (finished(r)) return emit("ended", r);
	if (server.value.run) schedulePoll();
}

const openRows = (v) => v.rows.filter((r) => r.state === "waiting");

function createAll() {
	const v = view.value;
	const mine = openRows(v).filter((r) => r.ticked);
	const out = openRows(v)
		.filter((r) => !r.ticked)
		.map((r) => r.i);
	return run(
		mine.map((r) => r.i),
		{ leaveOut: out }
	);
}
const createOne = (row) => run([row.i]);
function retryFailed() {
	return run(view.value.rows.filter((r) => r.state === "failed").map((r) => r.i));
}
async function stop() {
	stopping = true;
	if (!view.value.background) return;
	// the job stops after the row in flight; the poll shows "Stopping", then the card back in review
	const r = await call(() => api.stopRows(props.token, props.conversation));
	if (r && r.ok !== false) take(r);
	else if (r) error.value = refuse(r);
	schedulePoll();
}

async function mark(row, to) {
	if (locked.value) return;
	const r = await call(() => api.markRows(props.token, props.conversation, [row.i], to));
	if (!r) return;
	if (r.ok === false) {
		error.value = refuse(r);
		return;
	}
	take(r);
	if (finished(r)) emit("ended", r);
}
async function leave() {
	if (locked.value) return;
	const r = await call(() => api.finishRows(props.token, props.conversation));
	if (!r) return;
	if (r.ok === false) {
		error.value = refuse(r);
		return;
	}
	take(r);
	emit("ended", r);
}
function cancel() {
	// nothing made: the host discards the card as any other; something made: the card ends with it
	if (view.value.created > 0) leave();
	else emit("discard");
}

const menuOptions = (row) => [
	{ label: "Open", onClick: () => (open.value = open.value === row.i ? null : row.i) },
	{ label: "Remove", onClick: () => mark(row, "removed") },
];
const rowLink = (row) => docUrl(row.doctype, row.name);
const rowMinHeight = (row) => rowHeight(row) + "px";

const primaryAction = computed(() => (view.value.phase === "failed" ? retryFailed : createAll));
const primaryOff = computed(() => {
	const v = view.value;
	if (props.disabled) return true;
	if (v.phase === "running") return true;
	if (v.phase === "failed") return v.failed === 0;
	return v.selected === 0;
});
</script>

<template>
	<section
		class="rc"
		:class="{ 'rc-sum': card.summary }"
		role="group"
		:aria-label="view.title"
		data-records-card
		:data-phase="view.phase"
	>
		<header class="rc-head">
			<div class="rc-headrow">
				<h3 class="rc-title" data-records-title>{{ view.title }}</h3>
				<Badge
					v-if="view.phase === 'review'"
					theme="gray"
					variant="subtle"
					label="Draft"
				/>
				<Badge
					v-else-if="view.phase === 'failed'"
					theme="red"
					variant="subtle"
					:label="view.badge"
					data-records-badge
				/>
				<span class="rc-flex"></span>
				<!-- the paused title already says "87 of 200 Tasks created", and the button says "Starting" -->
				<span
					v-if="view.phase === 'running' && !view.starting"
					class="rc-count"
					data-records-count
					>{{ view.created }} of {{ view.requested }} created</span
				>
			</div>
			<Progress
				v-if="(view.phase === 'running' || view.phase === 'idle') && !view.starting"
				class="rc-progress"
				size="md"
				:value="view.progress"
			/>
		</header>

		<div
			v-if="view.banner"
			class="rc-banner"
			:class="'rc-banner-' + view.banner.risk"
			role="note"
			data-records-banner
		>
			{{ view.banner.text }}
		</div>
		<div v-if="view.warning" class="rc-warn" role="note" data-records-warning>
			{{ view.warning }}
		</div>

		<div class="rc-bar">
			<span class="rc-status" data-records-status>{{ view.status }}</span>
			<FormControl
				v-if="view.total > 1"
				v-model="search"
				class="rc-search jv-fui"
				type="text"
				size="sm"
				variant="subtle"
				:placeholder="
					view.what.length > 8 ? 'Search' : `Search ${view.total} ${view.what}`
				"
				data-records-search
			>
				<template #prefix>
					<FeatherIcon name="search" class="h-3.5 w-3.5" />
				</template>
			</FormControl>
		</div>

		<div class="rc-table">
			<div class="rc-row rc-headrow-cols" role="row">
				<span class="rc-col rc-tick">
					<Checkbox
						v-if="view.selectable"
						size="sm"
						:model-value="view.allTicked"
						:disabled="locked"
						aria-label="Select all"
						@update:model-value="toggleAll"
					/>
				</span>
				<span class="rc-col rc-subject">{{ view.columns.subject }}</span>
				<span
					v-for="d in view.columns.details"
					:key="d.label"
					class="rc-col"
					:class="{ 'rc-right': d.right }"
					:style="{ width: d.width + 'px' }"
					>{{ d.label }}</span
				>
				<span class="rc-col rc-act"></span>
			</div>

			<div
				ref="listEl"
				class="rc-list"
				:class="{ 'rc-list-many': view.shown.length > 12 }"
				data-records-list
				@wheel.passive="unfollow"
				@touchmove.passive="unfollow"
				@scroll.passive="card.summary && !locked && loadTotals()"
			>
				<template v-for="row in parts.top" :key="row.i">
					<div
						class="rc-row"
						:class="[
							'rc-' + row.state,
							{ 'rc-open': open === row.i, 'rc-side': side === row.i },
						]"
						:style="{ minHeight: rowMinHeight(row) }"
						:data-row="row.i"
						:data-row-state="row.state"
					>
						<span class="rc-col rc-tick">
							<Checkbox
								v-if="row.state === 'waiting'"
								size="sm"
								:model-value="row.ticked"
								:disabled="locked"
								:aria-label="`Include ${row.title}`"
								@update:model-value="toggle(row)"
							/>
							<FeatherIcon
								v-else-if="row.state === 'created'"
								name="check"
								class="rc-ok h-4 w-4"
							/>
							<FeatherIcon
								v-else-if="row.state === 'failed'"
								name="x"
								class="rc-bad h-4 w-4"
							/>
							<span
								v-else-if="row.state === 'creating'"
								class="rc-spin"
								aria-label="Creating"
							></span>
							<span v-else class="rc-ghostbox" aria-hidden="true"></span>
						</span>
						<span
							class="rc-col rc-subject"
							@click="open = open === row.i ? null : row.i"
						>
							<span class="rc-name">
								<span class="rc-line">
									<span
										class="rc-text"
										:class="{ 'rc-struck': row.state === 'removed' }"
										>{{ row.title }}</span
									>
									<span
										v-if="row.hidden && !card.summary"
										class="rc-more"
										data-row-more
										>{{
											row.tables.length ? tablesLabel(row) : "more fields"
										}}</span
									>
								</span>
								<span
									v-if="row.state === 'failed'"
									class="rc-reason"
									data-row-error
									>{{ row.error }}</span
								>
							</span>
						</span>
						<span
							v-for="(d, k) in view.columns.details"
							:key="d.label"
							class="rc-col"
							:class="{ 'rc-right': d.right }"
							:style="{ width: d.width + 'px' }"
						>
							<span
								v-if="d.pill && row.cells[k] && row.state !== 'removed'"
								class="rc-pill"
								>{{ row.cells[k] }}</span
							>
							<span
								v-else
								class="rc-cell"
								:class="{ 'rc-dim': row.state === 'removed' }"
								>{{ row.cells[k] }}</span
							>
						</span>
						<span class="rc-col rc-act">
							<template v-if="row.state === 'created'">
								<a
									v-if="rowLink(row)"
									class="rc-id"
									:href="rowLink(row)"
									target="_blank"
									rel="noopener"
									>{{ row.name
									}}<FeatherIcon name="arrow-up-right" class="h-3 w-3"
								/></a>
							</template>
							<template v-else-if="row.state === 'failed'">
								<Button
									size="sm"
									variant="subtle"
									label="Retry"
									:disabled="locked"
									data-row-retry
									@click="createOne(row)"
								>
									<template #prefix
										><FeatherIcon name="rotate-ccw" class="h-3 w-3"
									/></template>
								</Button>
							</template>
							<template v-else-if="row.state === 'creating'">
								<span class="rc-creating">Creating</span>
							</template>
							<template v-else-if="row.state === 'removed'">
								<Button
									size="sm"
									variant="ghost"
									label="Undo"
									:disabled="locked"
									data-row-undo
									@click="mark(row, 'waiting')"
								>
									<template #prefix
										><FeatherIcon name="corner-up-left" class="h-3 w-3"
									/></template>
								</Button>
							</template>
							<template v-else>
								<span class="rc-hover">
									<Button
										size="sm"
										variant="subtle"
										label="Create"
										:disabled="locked"
										data-row-create
										@click="createOne(row)"
									/>
									<Dropdown :options="menuOptions(row)" placement="right">
										<Button
											icon="more-horizontal"
											size="sm"
											variant="ghost"
											label="More actions"
											:disabled="locked"
										/>
									</Dropdown>
								</span>
							</template>
						</span>
					</div>
					<dl v-if="open === row.i && side === null" class="rc-detail" data-row-detail>
						<template v-for="f in row.fields" :key="f.label">
							<dt>{{ f.label }}</dt>
							<dd>{{ f.value }}</dd>
						</template>
						<div v-if="row.more" class="rc-detail-more" data-row-extra>
							+{{ row.more }} more fields
						</div>
						<div
							v-for="(t, ti) in row.tables"
							:key="'t' + ti"
							class="rc-table-block"
							data-row-table
						>
							<div class="rc-table-head">
								{{ t.label }} · {{ t.count }} row{{ t.count === 1 ? "" : "s" }}
							</div>
							<div v-if="t.note" class="rc-detail-more">{{ t.note }}</div>
							<div class="rc-table-scroll">
								<table>
									<thead>
										<tr>
											<th v-for="(c, ci) in t.columns" :key="'c' + ci">
												{{ c }}
											</th>
										</tr>
									</thead>
									<tbody>
										<tr v-for="(tr, ri) in t.rows" :key="'r' + ri">
											<td v-for="(cell, di) in tr.cells" :key="'d' + di">
												{{ cell }}
											</td>
										</tr>
									</tbody>
								</table>
							</div>
							<div v-if="t.remainder" class="rc-detail-more" data-row-table-note>
								{{ t.remainder }}
							</div>
						</div>
						<div v-if="row.state === 'waiting'" class="rc-detail-act">
							<Button
								size="sm"
								variant="subtle"
								label="Create this one"
								:disabled="locked"
								@click="createOne(row)"
							/>
						</div>
					</dl>
				</template>

				<template v-if="parts.folded.length">
					<button
						type="button"
						class="rc-fold"
						data-records-fold
						@click="foldOpen = !foldOpen"
					>
						<FeatherIcon
							:name="foldOpen ? 'chevron-down' : 'chevron-right'"
							class="h-3.5 w-3.5"
						/>
						{{ foldOpen ? "Hide" : "Show" }} the {{ parts.folded.length }} created
					</button>
					<template v-if="foldOpen">
						<div
							v-for="row in parts.folded"
							:key="row.i"
							class="rc-row"
							:class="'rc-' + row.state"
							:data-row="row.i"
							:data-row-state="row.state"
						>
							<span class="rc-col rc-tick"
								><FeatherIcon
									v-if="row.state === 'created'"
									name="check"
									class="rc-ok h-4 w-4"
							/></span>
							<span class="rc-col rc-subject"
								><span class="rc-name"
									><span class="rc-text">{{ row.title }}</span></span
								></span
							>
							<span
								v-for="(d, k) in view.columns.details"
								:key="d.label"
								class="rc-col"
								:style="{ width: d.width + 'px' }"
								><span class="rc-cell">{{ row.cells[k] }}</span></span
							>
							<span class="rc-col rc-act"
								><a
									v-if="rowLink(row)"
									class="rc-id"
									:href="rowLink(row)"
									target="_blank"
									rel="noopener"
									>{{ row.name
									}}<FeatherIcon name="arrow-up-right" class="h-3 w-3" /></a
							></span>
						</div>
					</template>
				</template>
			</div>
		</div>

		<p v-if="error" class="rc-error" role="alert" data-records-error>{{ error }}</p>

		<footer class="rc-foot">
			<template v-if="view.phase === 'running'">
				<Button
					variant="solid"
					theme="gray"
					:label="view.primary"
					:loading="true"
					:disabled="true"
					data-records-primary
				/>
				<Button
					variant="ghost"
					label="Stop"
					:disabled="view.stopping"
					data-records-stop
					@click="stop"
				/>
			</template>
			<template v-else-if="view.phase === 'failed'">
				<Button
					variant="solid"
					theme="gray"
					:label="view.primary"
					:disabled="primaryOff || locked"
					data-records-primary
					@click="retryFailed"
				/>
				<Button
					variant="ghost"
					label="Leave them"
					:disabled="locked"
					data-records-leave
					@click="leave"
				/>
			</template>
			<template v-else>
				<Button
					variant="solid"
					theme="gray"
					:label="view.primary"
					:disabled="primaryOff || locked"
					data-records-primary
					@click="createAll"
				/>
				<Button
					variant="ghost"
					:label="view.phase === 'review' ? 'Cancel' : 'Leave the rest'"
					:disabled="locked"
					data-records-cancel
					@click="cancel"
				/>
			</template>
			<span v-if="view.hint" class="rc-hint" data-records-hint>{{ view.hint }}</span>
		</footer>
		<Teleport v-if="sideRow" :to="dock">
			<RecordPreviewPanel
				:row="sideRow"
				:unit="view.unit"
				:preview="previews[side]"
				:position="order.indexOf(side) + 1"
				:total="order.length"
				:width="dockWidth"
				:locked="locked"
				@close="open = null"
				@step="step"
				@create="createOne(sideRow)"
				@remove="mark(sideRow, 'removed')"
				@undo="mark(sideRow, 'waiting')"
			/>
		</Teleport>
	</section>
</template>

<style scoped>
/* Sizes: see lib/recordsCardView (B0 math). Row 40 = 5 x 8; list 480 = 12 rows; inner width 806. */
.rc {
	margin-top: 12px;
	border: 1px solid var(--border-2, #dfdfe4);
	border-radius: 12px;
	background: var(--surface, #fff);
	color: var(--text, #171717);
	font-size: 14px;
	line-height: 1.45;
	overflow: hidden;
	min-width: 0;
	max-width: 100%;
}
.rc-head {
	background: var(--surface-1, #f7f7f8);
	border-bottom: 1px solid var(--border, #e8e8ec);
	padding: 12px 16px;
}
.rc-headrow {
	display: flex;
	align-items: center;
	gap: 8px;
}
.rc-title {
	margin: 0;
	font-size: 16px;
	font-weight: 600;
	overflow-wrap: anywhere;
}
.rc-flex {
	flex: 1;
}
.rc-count {
	font-size: 13px;
	font-weight: 500;
	color: var(--green, #16a34a);
}
.rc-progress {
	margin-top: 12px;
}
.rc-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 16px;
	padding: 12px 16px 8px;
}
.rc-status {
	font-size: 13px;
	color: var(--text-2, #4a4a4f);
}
.rc-search {
	width: 200px;
	flex: none;
}
.rc-table {
	position: relative;
}
.rc-row {
	display: flex;
	align-items: center;
	min-height: 40px;
	padding: 0 16px;
	border-bottom: 1px solid var(--border, #e8e8ec);
	font-size: 14px;
	box-sizing: border-box;
}
.rc-headrow-cols {
	height: 40px;
	font-size: 12.5px;
	color: var(--text-3, #6d6d76);
	background: var(--surface, #fff);
}
.rc-col {
	flex: none;
	box-sizing: border-box;
	display: flex;
	align-items: center;
	min-width: 0;
	overflow: hidden;
}
.rc-tick {
	width: 32px;
}
.rc-subject {
	flex: 1 1 0;
	padding-right: 16px;
	cursor: pointer;
}
.rc-act {
	width: 146px;
	justify-content: flex-end;
}
/* a totalled card: room for "ACC-SINV-2026-00038" (148) and 16 clear of the total, on the 8 px grid */
.rc-sum .rc-act {
	width: 168px;
	padding-left: 16px;
}
.rc-name {
	display: flex;
	flex-direction: column;
	min-width: 0;
	line-height: 1.3;
}
.rc-line {
	display: flex;
	align-items: center;
	min-width: 0;
}
.rc-text {
	min-width: 0;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.rc-struck {
	text-decoration: line-through;
	color: var(--text-3, #6d6d76);
}
.rc-reason {
	font-size: 12.5px;
	color: var(--red, #dc2626);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.rc-cell {
	font-size: 13px;
	color: var(--text-2, #4a4a4f);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.rc-dim {
	color: var(--text-3, #6d6d76);
}
.rc-pill {
	font-size: 12px;
	font-weight: 500;
	padding: 1px 8px;
	border-radius: 99px;
	background: var(--surface-3, #ececef);
	color: var(--text-2, #4a4a4f);
	white-space: nowrap;
}
.rc-list {
	max-height: 480px;
	overflow-y: auto;
	scrollbar-width: thin;
	scrollbar-color: var(--border-2, #dfdfe4) transparent;
}
.rc-list::-webkit-scrollbar {
	width: 4px;
}
.rc-list::-webkit-scrollbar-thumb {
	border-radius: 2px;
	background: var(--border-2, #dfdfe4);
}
.rc-list > .rc-row:hover:not(.rc-removed) {
	background: var(--surface-1, #f7f7f8);
}
.rc-failed {
	background: var(--red-bg, #fdf0ef);
}
.rc-list > .rc-failed:hover {
	background: var(--red-bg, #fdf0ef);
}
.rc-hover {
	display: none;
	align-items: center;
	gap: 4px;
}
.rc-row:hover .rc-hover,
.rc-row:focus-within .rc-hover {
	display: inline-flex;
}
.rc-list > .rc-side,
.rc-list > .rc-side:hover:not(.rc-removed) {
	background: var(--surface-2, #f1f1f3);
}
.rc-right {
	justify-content: flex-end;
	font-variant-numeric: tabular-nums;
}
.rc-ok {
	color: var(--green, #16a34a);
}
.rc-bad {
	color: var(--red, #dc2626);
}
.rc-ghostbox {
	width: 16px;
	height: 16px;
	border-radius: 4px;
	border: 1.5px solid var(--border-2, #dfdfe4);
	background: var(--surface, #fff);
	opacity: 0.45;
	box-sizing: border-box;
}
.rc-spin {
	width: 12px;
	height: 12px;
	border-radius: 50%;
	border: 2px solid var(--border-2, #dfdfe4);
	border-top-color: var(--text-2, #4a4a4f);
	display: inline-block;
	animation: rc-spin 0.8s linear infinite;
}
@keyframes rc-spin {
	to {
		transform: rotate(360deg);
	}
}
@media (prefers-reduced-motion: reduce) {
	.rc-spin {
		animation: none;
	}
}
.rc-act .rc-creating {
	font-size: 12.5px;
	color: var(--text-3, #6d6d76);
}
.rc-id {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	font-size: 12px;
	color: var(--text-2, #4a4a4f);
	text-decoration: none;
	white-space: nowrap;
}
.rc-id:hover {
	color: var(--text, #171717);
}
.rc-banner,
.rc-warn {
	margin: 0;
	padding: 8px 16px;
	border-bottom: 1px solid var(--border, #e8e8ec);
	font-size: 13px;
	line-height: 1.45;
	color: var(--text, #171717);
	overflow-wrap: anywhere;
}
.rc-banner {
	background: var(--red-bg, #fdf0ef);
	border-left: 2px solid var(--red, #dc2626);
	font-weight: 500;
}
.rc-warn {
	background: var(--surface-1, #f7f7f8);
	border-left: 2px solid var(--amber, #d97706);
}
.rc-more {
	flex: none;
	margin-left: 8px;
	padding: 0 6px;
	border-radius: 4px;
	background: var(--surface-2, #f1f1f3);
	color: var(--text-2, #4a4a4f);
	font-size: 11.5px;
	white-space: nowrap;
}
.rc-detail-more {
	grid-column: 1 / -1;
	color: var(--text-2, #4a4a4f);
	font-size: 12px;
}
.rc-table-block {
	grid-column: 1 / -1;
	margin-top: 4px;
}
.rc-table-head {
	margin-bottom: 4px;
	color: var(--text-2, #4a4a4f);
	font-size: 12px;
	font-weight: 500;
}
.rc-table-scroll {
	overflow-x: auto;
}
.rc-table-scroll table {
	border-collapse: collapse;
	width: 100%;
	font-size: 12.5px;
}
.rc-table-scroll th,
.rc-table-scroll td {
	padding: 3px 8px;
	border-bottom: 1px solid var(--border, #e8e8ec);
	text-align: left;
	white-space: nowrap;
}
.rc-table-scroll th {
	color: var(--text-2, #4a4a4f);
	font-weight: 500;
}
.rc-detail {
	display: grid;
	grid-template-columns: 120px minmax(0, 1fr);
	gap: 4px 12px;
	margin: 0;
	padding: 8px 16px 12px 48px;
	background: var(--surface-1, #f7f7f8);
	border-bottom: 1px solid var(--border, #e8e8ec);
	font-size: 13px;
}
.rc-detail dt {
	color: var(--text-2, #4a4a4f);
	font-size: 12px;
}
.rc-detail dd {
	margin: 0;
	overflow-wrap: anywhere;
}
.rc-detail-act {
	grid-column: 2;
	padding-top: 4px;
}
.rc-fold {
	display: flex;
	align-items: center;
	gap: 6px;
	width: 100%;
	height: 40px;
	padding: 0 16px;
	border: 0;
	border-bottom: 1px solid var(--border, #e8e8ec);
	background: transparent;
	color: var(--text-2, #4a4a4f);
	font-size: 13px;
	cursor: pointer;
}
.rc-error {
	margin: 0;
	padding: 8px 16px 0;
	font-size: 13px;
	color: var(--red, #dc2626);
}
.rc-foot {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 16px;
}
.rc-hint {
	margin-left: auto;
	font-size: 12.5px;
	color: var(--text-3, #6d6d76);
}
</style>
