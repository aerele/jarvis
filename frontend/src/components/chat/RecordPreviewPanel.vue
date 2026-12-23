<script setup>
// The side preview of one record of a many-records card, docked beside the chat. View only: the
// values and totals are what a save would leave (rows_preview); the card owns every call.
// Width = the chat page / 2.618, so chat : preview = 1.618 : 1. Gaps on the 8 px grid.
import { computed } from "vue";
import { Badge, Button, FeatherIcon } from "frappe-ui";
import { docUrl } from "@/lib/actionSummary";

const props = defineProps({
	row: { type: Object, required: true },
	unit: { type: String, default: "Record" },
	preview: { type: Object, default: null },
	position: { type: Number, required: true },
	total: { type: Number, required: true },
	width: { type: Number, required: true },
	locked: { type: Boolean, default: false },
});
const emit = defineEmits(["close", "step", "create", "remove", "undo"]);

const NUMERIC = new Set(["Int", "Float", "Currency", "Percent"]);
const BADGES = {
	waiting: ["gray", "Draft, not saved"],
	creating: ["gray", "Creating"],
	created: ["green", "Created"],
	failed: ["red", "Not created"],
	removed: ["gray", "Removed"],
};
const badge = computed(() => BADGES[props.row.state] || BADGES.waiting);
const ready = computed(() => !!props.preview && !props.preview.failed);
// until the reply (or without one) the panel shows what the card already holds
const fields = computed(() => (ready.value ? props.preview.fields : props.row.fields));
const tables = computed(() => (ready.value ? props.preview.tables : props.row.tables) || []);
const more = computed(() => (ready.value ? props.preview.more : props.row.more));
const right = (t, i) => NUMERIC.has((t.fieldtypes || [])[i]);
const problem = computed(() =>
	props.row.state === "failed"
		? props.row.error
		: props.row.state === "waiting" && ready.value
		? props.preview.error
		: ""
);
const note = computed(() => {
	if (props.row.state !== "waiting") return "";
	if (!props.preview) return "Working out the totals";
	return props.preview.failed ? "The totals could not be worked out." : "";
});
const link = computed(() => docUrl(props.row.doctype, props.row.name));
</script>

<template>
	<aside
		class="rv"
		:style="{ width: width + 'px' }"
		:aria-label="`${unit} preview`"
		data-record-preview
	>
		<header class="rv-head">
			<span class="rv-title">{{ unit }}</span>
			<Badge :theme="badge[0]" variant="subtle" :label="badge[1]" />
			<span class="rv-flex"></span>
			<span class="rv-pos" data-preview-position>{{ position }} of {{ total }}</span>
			<Button
				icon="chevron-up"
				variant="ghost"
				size="sm"
				label="Previous"
				:disabled="position <= 1"
				data-preview-prev
				@click="emit('step', -1)"
			/>
			<Button
				icon="chevron-down"
				variant="ghost"
				size="sm"
				label="Next"
				:disabled="position >= total"
				data-preview-next
				@click="emit('step', 1)"
			/>
			<Button
				icon="x"
				variant="ghost"
				size="sm"
				label="Close preview"
				data-preview-close
				@click="emit('close')"
			/>
		</header>
		<div class="rv-body">
			<p v-if="problem" class="rv-problem" role="alert" data-preview-problem>
				{{ problem }}
			</p>
			<dl class="rv-fields">
				<div v-for="f in fields" :key="f.label">
					<dt>{{ f.label }}</dt>
					<dd>{{ f.value }}</dd>
				</div>
			</dl>
			<p v-if="more" class="rv-note">+{{ more }} more fields</p>
			<section v-for="(t, ti) in tables" :key="ti">
				<h4>{{ t.label }} ({{ t.count }})</h4>
				<div class="rv-grid">
					<table>
						<thead>
							<tr>
								<th
									v-for="(c, ci) in t.columns"
									:key="ci"
									:class="{ 'rv-right': right(t, ci) }"
								>
									{{ c }}
								</th>
							</tr>
						</thead>
						<tbody>
							<tr v-for="(r, ri) in t.rows" :key="ri">
								<td
									v-for="(cell, ci) in r.cells"
									:key="ci"
									:class="{ 'rv-right': right(t, ci) }"
								>
									{{ cell }}
								</td>
							</tr>
						</tbody>
					</table>
				</div>
				<p v-if="t.extra" class="rv-note">+{{ t.extra }} more rows</p>
			</section>
			<div v-if="ready && preview.totals.length" class="rv-totals" data-preview-totals>
				<template v-for="(t, i) in preview.totals" :key="i">
					<span :class="{ 'rv-grand': i === preview.totals.length - 1 }">{{
						t.label
					}}</span>
					<span :class="{ 'rv-grand': i === preview.totals.length - 1 }">{{
						t.value
					}}</span>
				</template>
			</div>
			<p v-if="note" class="rv-note" role="status" data-preview-note>{{ note }}</p>
		</div>
		<footer class="rv-foot">
			<a v-if="row.state === 'created' && link" :href="link" target="_blank" rel="noopener"
				>{{ row.name }}<FeatherIcon name="arrow-up-right" class="h-3 w-3"
			/></a>
			<Button
				v-else-if="row.state === 'removed'"
				variant="subtle"
				size="md"
				label="Undo"
				:disabled="locked"
				data-preview-undo
				@click="emit('undo')"
			/>
			<template v-else>
				<Button
					variant="subtle"
					size="md"
					:label="row.state === 'failed' ? 'Retry' : 'Create this one'"
					:disabled="locked"
					data-preview-create
					@click="emit('create')"
				/>
				<Button
					variant="ghost"
					size="md"
					label="Remove"
					:disabled="locked"
					data-preview-remove
					@click="emit('remove')"
				/>
			</template>
		</footer>
	</aside>
</template>

<style scoped>
.rv {
	display: flex;
	flex-direction: column;
	height: 100%;
	box-sizing: border-box;
	border-left: 1px solid var(--border, #e8e8ec);
	background: var(--surface, #fff);
	color: var(--text, #171717);
	font-size: 14px;
}
.rv-head {
	display: flex;
	align-items: center;
	gap: 8px;
	flex: none;
	height: 52px; /* the chat header's height */
	box-sizing: border-box;
	padding: 0 8px 0 16px;
	border-bottom: 1px solid var(--border, #e8e8ec);
	white-space: nowrap;
}
.rv-title {
	min-width: 0;
	overflow: hidden;
	text-overflow: ellipsis;
	font-size: 15px;
	font-weight: 600;
}
.rv-flex {
	flex: 1;
}
.rv-pos {
	font-size: 13px;
	color: var(--text-2, #4a4a4f);
}
.rv-body {
	flex: 1;
	min-height: 0;
	overflow-y: auto;
	padding: 16px;
}
.rv-fields {
	display: grid;
	grid-template-columns: repeat(2, minmax(0, 1fr));
	gap: 16px;
	margin: 0;
}
.rv-fields dt {
	margin-bottom: 4px;
	font-size: 12px;
	color: var(--text-2, #4a4a4f);
}
.rv-fields dd {
	margin: 0;
	overflow-wrap: anywhere;
}
.rv h4 {
	margin: 24px 0 8px;
	font-size: 13px;
	font-weight: 600;
}
.rv-grid {
	overflow-x: auto;
	border: 1px solid var(--border-2, #dfdfe4);
	border-radius: 10px;
}
.rv table {
	width: 100%;
	border-collapse: collapse;
	font-size: 13px;
}
.rv th,
.rv td {
	padding: 8px 10px;
	border-bottom: 1px solid var(--border-2, #dfdfe4);
	text-align: left;
	white-space: nowrap;
}
.rv tbody tr:last-child td {
	border-bottom: 0;
}
.rv th {
	font-weight: 500;
	color: var(--text-3, #6d6d76);
	background: var(--surface-1, #f7f7f8);
}
.rv .rv-right {
	text-align: right;
	font-variant-numeric: tabular-nums;
}
.rv-totals {
	display: grid;
	grid-template-columns: auto auto;
	justify-content: end;
	gap: 8px 24px;
	margin: 16px 11px 0;
	font-size: 13px;
	font-variant-numeric: tabular-nums;
}
.rv-totals > :nth-child(odd) {
	color: var(--text-2, #4a4a4f);
}
.rv-totals > :nth-child(even) {
	text-align: right;
}
.rv-totals > .rv-grand {
	font-size: 14px;
	font-weight: 600;
	color: var(--text, #171717);
}
.rv-note {
	margin: 16px 0 0;
	font-size: 13px;
	color: var(--text-3, #6d6d76);
}
.rv-problem {
	margin: 0 0 16px;
	padding: 8px 12px;
	border-radius: 8px;
	background: var(--red-bg, #fdf0ef);
	color: var(--red, #dc2626);
	font-size: 13px;
	overflow-wrap: anywhere;
}
.rv-foot {
	display: flex;
	align-items: center;
	gap: 8px;
	flex: none;
	padding: 12px 16px;
	border-top: 1px solid var(--border, #e8e8ec);
}
.rv-foot a {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	min-height: 32px;
	color: var(--text, #171717);
	text-decoration: none;
}
</style>
