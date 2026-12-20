<script setup>
// The terminal block for a finished computer_shell row, same look as the ```console block in a
// reply (lib/codeBlockHtml.js): header ">_ Terminal" with an exit pill, "$ command", output, and
// stderr in red. Draws one row; the host loads the whole row first when it came compact.
import { computed, ref } from "vue";
import { Badge, Button } from "frappe-ui";
import {
	exitPill,
	terminalCopyText,
	terminalFromRow,
	visibleRows,
} from "../../lib/terminalResult.js";
import { __ } from "../../lib/i18n.js";

const props = defineProps({ row: { type: Object, required: true } });

const term = computed(() => terminalFromRow(props.row));
const pill = computed(() => (term.value ? exitPill(term.value.exit) : null));
const expanded = ref(false);
const shown = computed(() => (term.value ? visibleRows(term.value.rows, expanded.value) : []));
const cut = computed(() => (term.value ? term.value.rows.length - shown.value.length : 0));
const copied = ref(false);

async function copy() {
	try {
		await navigator.clipboard.writeText(terminalCopyText(term.value));
		copied.value = true;
		setTimeout(() => (copied.value = false), 1500);
	} catch {
		copied.value = false;
	}
}
</script>

<template>
	<div v-if="term" class="jv-tr" data-kind="term">
		<div class="jv-tr-head">
			<div class="jv-tr-left">
				<svg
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
					<path d="m5 8 4 4-4 4" />
					<path d="M12 17h7" />
				</svg>
				<span>{{ __("Terminal") }}</span>
				<Badge
					v-if="pill"
					class="jv-tr-pill"
					:data-tone="pill.tone"
					:label="pill.text"
					size="md"
				/>
			</div>
			<Button variant="ghost" size="sm" class="jv-tr-copy" @click="copy">{{
				copied ? __("Copied") : __("Copy")
			}}</Button>
		</div>
		<div v-if="cut > 0 || expanded" class="jv-tr-more jv-tr-more-top">
			<Button variant="subtle" size="sm" @click="expanded = !expanded">{{
				expanded
					? __("Show last {0} lines", [15])
					: __("Show all {0} lines", [term.rows.length])
			}}</Button>
		</div>
		<pre
			class="jv-tr-body"
		><code><span v-if="term.command" class="jv-tr-line"><span class="jv-tr-prompt">$ </span>{{ term.command }}</span><span v-for="(r, i) in shown" :key="i" class="jv-tr-line" :class="{ 'jv-tr-err': r.err }">{{ r.text }}</span></code></pre>
	</div>
</template>

<style scoped>
.jv-tr {
	--jv-code-add: #15803d;
	--jv-code-del: #b91c1c;
	border: 1px solid var(--border-2);
	border-radius: 10px;
	background: var(--surface-1);
	overflow: hidden;
	max-width: 840px;
}
:global(html[data-theme="dark"]) .jv-tr {
	--jv-code-add: #4ade80;
	--jv-code-del: #fca5a5;
}
.jv-tr-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	height: 40px;
	padding: 0 8px 0 16px;
	border-bottom: 1px solid var(--border);
	box-sizing: border-box;
	font-size: 13px;
}
.jv-tr-left {
	display: flex;
	align-items: center;
	gap: 8px;
	color: var(--text-2);
	min-width: 0;
}
.jv-tr-pill[data-tone="ok"] {
	background: var(--green-bg) !important;
	color: var(--jv-code-add) !important;
	font-size: 12px;
	border-radius: 99px;
}
.jv-tr-pill[data-tone="bad"] {
	background: var(--red-bg) !important;
	color: var(--jv-code-del) !important;
	font-size: 12px;
	border-radius: 99px;
}
.jv-tr-head :deep(button) {
	font-size: 12.5px;
	color: var(--text-3);
}
.jv-tr-more {
	display: flex;
	justify-content: center;
	padding: 8px 0 0;
}
.jv-tr-body {
	margin: 0;
	padding: 8px 0;
	overflow-x: auto;
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	font-size: 13px;
	line-height: 21px;
	color: var(--text);
	background: transparent;
}
.jv-tr-body code {
	display: block;
	width: max-content;
	min-width: 100%;
	white-space: pre;
}
.jv-tr-line {
	display: block;
	min-height: 21px;
	padding: 0 16px;
}
.jv-tr-prompt {
	color: var(--text-3);
	user-select: none;
}
.jv-tr-err {
	color: var(--jv-code-del);
}
</style>
