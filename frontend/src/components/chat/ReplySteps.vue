<script setup>
// The steps of a finished reply (K9): one quiet line, "Worked 42 s · 6 steps", that opens into the
// step list; a step with details opens under its row. Presentational: the host owns the data, the
// open state and the details (#detail slot), so a closed line costs nothing.
// 8 px grid, column 840: rows 32 px; label at 50 px = 16 state + 10 gap + 14 tool icon + 10 gap.
import { __ } from "../../lib/i18n.js";

defineProps({
	// {text, failed, expandable} from replyStepsLine
	line: { type: Object, required: true },
	open: { type: Boolean, default: false },
	// [{key, kind: "note"|"tool", text?, label?, icon?, tag?, state?, meta?, openable?, open?}]
	items: { type: Array, default: () => [] },
});
const emit = defineEmits(["toggle", "toggle-item"]);

const ICONS = {
	file: ["M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z", "M14 3v6h6"],
	term: ["m5 8 4 4-4 4", "M12 17h7"],
	db: [
		"M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6",
		"M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3",
		"M19 6c0 1.7-3.1 3-7 3S5 7.7 5 6s3.1-3 7-3 7 1.3 7 3z",
	],
	git: [
		"M6 8.5v7",
		"M18 15.5V9a3 3 0 0 0-3-3h-4",
		"m13 4-2 2 2 2",
		"M8.5 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0z",
		"M8.5 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0z",
		"M20.5 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0z",
	],
	search: ["M20 20l-3.5-3.5", "M17 11a6 6 0 1 1-12 0 6 6 0 0 1 12 0z"],
	tool: [
		"M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.4 2.4-2.6-.6-.6-2.6z",
	],
};
</script>

<template>
	<div class="jv-rs" data-reply-steps>
		<component
			:is="line.expandable ? 'button' : 'div'"
			:type="line.expandable ? 'button' : null"
			:aria-expanded="line.expandable ? open : null"
			class="jv-rs-line"
			:class="{ 'jv-rs-plain': !line.expandable }"
			@click="line.expandable && emit('toggle')"
		>
			<svg
				v-if="line.expandable"
				class="jv-rs-chev"
				:class="{ open }"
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
			<span>{{ line.text }}</span>
			<span v-if="line.failed" class="jv-rs-failed" data-failed
				><span class="jv-rs-dot" aria-hidden="true" />{{
					line.failed === 1
						? __("1 failed")
						: __("{0} failed").replace("{0}", line.failed)
				}}</span
			>
		</component>
		<div v-if="open && line.expandable" class="jv-rs-list" data-steps-list>
			<template v-for="it in items" :key="it.key">
				<div v-if="it.kind === 'note'" class="jv-rs-note">{{ it.text }}</div>
				<template v-else>
					<component
						:is="it.openable ? 'button' : 'div'"
						:type="it.openable ? 'button' : null"
						:aria-expanded="it.openable ? !!it.open : null"
						class="jv-rs-row"
						@click="it.openable && emit('toggle-item', it)"
					>
						<span class="jv-rs-state" :class="`is-${it.state}`" aria-hidden="true">
							<svg
								width="14"
								height="14"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.7"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path v-if="it.state === 'ok'" d="m5 12 5 5 9-10" />
								<path v-else-if="it.state === 'err'" d="M6 6l12 12M18 6 6 18" />
								<circle v-else cx="12" cy="12" r="3" />
							</svg>
						</span>
						<span class="jv-rs-icon" aria-hidden="true">
							<svg
								width="14"
								height="14"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.7"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path v-for="d in ICONS[it.icon] || ICONS.tool" :key="d" :d="d" />
							</svg>
						</span>
						<span class="jv-rs-label">{{ it.label }}</span>
						<code v-if="it.tag" class="jv-rs-tag" data-step-tag>{{ it.tag }}</code>
						<span v-if="it.meta" class="jv-rs-meta">{{ it.meta }}</span>
						<span v-if="it.openable" class="jv-rs-more" aria-hidden="true">
							<svg
								class="jv-rs-chev"
								:class="{ open: it.open }"
								width="14"
								height="14"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.7"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path d="m9 6 6 6-6 6" />
							</svg>
						</span>
					</component>
					<slot v-if="it.open" name="detail" :item="it" />
				</template>
			</template>
		</div>
	</div>
</template>

<style scoped>
.jv-rs {
	min-width: 0;
	max-width: 840px;
	font-size: 13px;
	color: var(--text-3);
}
.jv-rs-line {
	display: flex;
	align-items: center;
	gap: 6px;
	height: 32px;
	margin: 0;
	padding: 0;
	border: 0;
	background: transparent;
	font: inherit;
	font-size: 13px;
	color: var(--text-3);
	cursor: pointer;
	text-align: left;
}
.jv-rs-line:hover {
	color: var(--text-2);
}
.jv-rs-line:focus-visible,
.jv-rs-row:focus-visible {
	outline: 2px solid var(--link, #1579d0);
	outline-offset: 2px;
	border-radius: 6px;
}
.jv-rs-plain {
	cursor: default;
}
.jv-rs-chev {
	flex: none;
	transition: transform 120ms ease;
}
.jv-rs-chev.open {
	transform: rotate(90deg);
}
.jv-rs-failed {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	color: var(--red);
}
:global(html[data-theme="dark"]) .jv-rs-failed {
	color: #fca5a5;
}
.jv-rs-dot {
	width: 6px;
	height: 6px;
	border-radius: 50%;
	background: currentColor;
}
.jv-rs-list {
	margin: 0 0 16px 7px;
	padding: 0 0 0 13px;
	border-left: 2px solid var(--border);
}
.jv-rs-note {
	display: flex;
	align-items: center;
	min-height: 32px;
	padding: 0 8px 0 50px;
	font-size: 13.5px;
	line-height: 1.5;
	color: var(--text-2);
}
.jv-rs-row {
	display: flex;
	align-items: center;
	gap: 10px;
	width: 100%;
	height: 32px;
	margin: 0;
	padding: 0 8px 0 0;
	border: 0;
	background: transparent;
	font: inherit;
	font-size: 13.5px;
	color: var(--text);
	text-align: left;
	cursor: default;
}
button.jv-rs-row {
	cursor: pointer;
}
.jv-rs-state {
	display: flex;
	justify-content: center;
	flex: none;
	width: 16px;
	color: var(--text-3);
}
.jv-rs-state.is-ok {
	color: #15803d;
}
.jv-rs-state.is-err {
	color: #b91c1c;
}
:global(html[data-theme="dark"]) .jv-rs-state.is-ok {
	color: #4ade80;
}
:global(html[data-theme="dark"]) .jv-rs-state.is-err {
	color: #fca5a5;
}
.jv-rs-icon {
	display: flex;
	flex: none;
	color: var(--text-3);
}
.jv-rs-label {
	flex: 1;
	min-width: 0;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-rs-tag {
	flex: none;
	box-sizing: border-box;
	display: inline-flex;
	align-items: center;
	height: 20px;
	padding: 0 6px;
	border: 1px solid var(--border-2, var(--border));
	border-radius: 6px;
	background: var(--surface-2);
	font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
	font-size: 12px;
	line-height: 1;
	color: var(--text-2);
	white-space: nowrap;
}
.jv-rs-meta {
	flex: none;
	font-size: 12.5px;
	color: var(--text-3);
	white-space: nowrap;
}
.jv-rs-more {
	display: flex;
	flex: none;
	width: 16px;
	color: var(--text-3);
}
.jv-rs-more .jv-rs-chev.open {
	transform: rotate(90deg);
}
@media (prefers-reduced-motion: reduce) {
	.jv-rs-chev {
		transition: none;
	}
}
</style>
