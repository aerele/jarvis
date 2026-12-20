<script setup>
// What one opened step shows (K9c), under its row. A command is the terminal block, a read is its
// plain fields (the JSON behind "Show raw result"), a file is its text, a failure is what the app
// said and what to do. The host loads the whole row first when history sent it compact.
import { computed, ref } from "vue";
import { Button } from "frappe-ui";
import TerminalResult from "./TerminalResult.vue";
import { detailKind, fileFromRow, readFields } from "../../lib/replySteps.js";
import { highlightLines, langFromPath } from "../../lib/codeHighlight.js";
import { __ } from "../../lib/i18n.js";

const props = defineProps({
	row: { type: Object, required: true },
	loading: { type: Boolean, default: false },
	// {message, hint} for a failed step, else null
	failure: { type: Object, default: null },
});

const kind = computed(() => detailKind(props.row));
const fields = computed(() => (kind.value === "read" ? readFields(props.row) : []));
const file = computed(() => (kind.value === "file" ? fileFromRow(props.row) : null));
const fileLines = computed(() =>
	file.value && file.value.text
		? highlightLines(file.value.text, langFromPath(file.value.path))
		: []
);
const raw = ref(false);
const copied = ref(false);

const show = (v) => {
	if (v == null || v === "") return "";
	if (typeof v !== "string") return JSON.stringify(v, null, 2);
	try {
		return JSON.stringify(JSON.parse(v), null, 2);
	} catch {
		return v;
	}
};
const rawArgs = computed(() => show(props.row.tool_args));
const rawResult = computed(() => show(props.row.tool_result));
// No plain fields: the raw result is the detail itself, not behind a lone toggle.
const rawOnly = computed(() => !fields.value.length && (rawResult.value || rawArgs.value));
const trimmed = computed(() => {
	const t = rawResult.value || rawArgs.value;
	return t.length > 2000 ? `${t.slice(0, 2000).trimEnd()}\n\u2026` : t;
});

async function copyFile() {
	try {
		await navigator.clipboard.writeText(file.value.text);
		copied.value = true;
		setTimeout(() => (copied.value = false), 1500);
	} catch {
		copied.value = false;
	}
}
</script>

<template>
	<div class="jv-sd" data-step-detail>
		<p v-if="loading" class="jv-sd-note" role="status">{{ __("Loading details…") }}</p>
		<div v-else-if="failure" class="jv-sd-card jv-sd-fail" data-detail="failure">
			<div class="jv-sd-msg">{{ failure.message }}</div>
			<div v-if="failure.hint" class="jv-sd-hint">{{ failure.hint }}</div>
		</div>
		<TerminalResult v-else-if="kind === 'shell'" :row="row" />
		<div v-else-if="file && fileLines.length" class="jv-sd-file" data-detail="file">
			<div class="jv-sd-filehead">
				<span class="jv-sd-path"
					><span class="jv-sd-dir">{{ file.dir }}</span
					><span class="jv-sd-name">{{ file.name }}</span></span
				>
				<Button variant="ghost" size="sm" :aria-label="__('Copy')" @click="copyFile">{{
					copied ? __("Copied") : __("Copy")
				}}</Button>
			</div>
			<pre
				class="jv-sd-code"
			><code><span v-for="(l, i) in fileLines" :key="i" class="jv-sd-line" v-html="l || ' '" /></code></pre>
		</div>
		<template v-else>
			<dl v-if="fields.length" class="jv-sd-card jv-sd-fields" data-detail="fields">
				<template v-for="[k, v] in fields" :key="k">
					<dt>{{ k }}</dt>
					<dd>{{ v }}</dd>
				</template>
			</dl>
			<div v-if="rawOnly" class="jv-sd-card jv-sd-rawbox" data-detail="raw">
				<pre class="jv-sd-pre">{{ trimmed }}</pre>
			</div>
			<div v-else-if="fields.length && (rawArgs || rawResult)" class="jv-sd-raw">
				<Button
					variant="ghost"
					size="sm"
					:aria-expanded="raw"
					data-act="raw"
					@click="raw = !raw"
				>
					<template #prefix>
						<svg
							class="jv-sd-chev"
							:class="{ open: raw }"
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
					</template>
					{{ raw ? __("Hide raw result") : __("Show raw result") }}
				</Button>
				<div v-if="raw" class="jv-sd-card jv-sd-rawbox">
					<template v-if="rawArgs">
						<div class="jv-sd-k">{{ __("Input") }}</div>
						<pre class="jv-sd-pre">{{ rawArgs }}</pre>
					</template>
					<template v-if="rawResult">
						<div class="jv-sd-k">{{ __("Result") }}</div>
						<pre class="jv-sd-pre">{{ rawResult }}</pre>
					</template>
				</div>
			</div>
		</template>
	</div>
</template>

<style scoped>
.jv-sd {
	--jv-code-kw: #6d28d9;
	--jv-code-str: #9a5b0b;
	--jv-code-com: var(--text-3);
	min-width: 0;
	max-width: 100%;
	margin: 4px 0 8px 50px;
	font-size: 13px;
	line-height: 21px;
}
:global(html[data-theme="dark"]) .jv-sd {
	--jv-code-kw: #c4b5fd;
	--jv-code-str: #e3b341;
	--jv-code-com: #9090a0;
}
.jv-sd-raw :deep(button),
.jv-sd-filehead :deep(button) {
	font-size: 12.5px;
	color: var(--text-3);
}
.jv-sd-note {
	margin: 0;
	color: var(--text-3);
}
.jv-sd-card {
	border: 1px solid var(--border-2);
	border-radius: 10px;
	background: var(--surface-1);
	padding: 8px 16px;
}
.jv-sd-fail {
	padding: 12px 16px;
	line-height: 1.5;
}
.jv-sd-msg {
	color: var(--text);
}
.jv-sd-hint {
	margin-top: 2px;
	color: var(--text-3);
}
.jv-sd-fields {
	display: grid;
	grid-template-columns: 160px minmax(0, 1fr);
	gap: 4px 16px;
	margin: 0;
}
.jv-sd-fields dt {
	color: var(--text-3);
}
.jv-sd-fields dd {
	margin: 0;
	color: var(--text);
	overflow-wrap: anywhere;
}
.jv-sd-raw {
	margin-top: 6px;
}
.jv-sd-chev {
	transition: transform 120ms ease;
}
.jv-sd-chev.open {
	transform: rotate(90deg);
}
.jv-sd-rawbox {
	margin-top: 4px;
	background: var(--surface-1);
}
.jv-sd-k {
	font-size: 12.5px;
	color: var(--text-3);
}
.jv-sd-pre {
	margin: 2px 0 8px;
	max-height: 240px;
	overflow: auto;
	white-space: pre-wrap;
	overflow-wrap: anywhere;
	font-family: ui-monospace, SFMono-Regular, Menlo, "DejaVu Sans Mono", monospace;
	font-size: 12.5px;
	line-height: 1.5;
	color: var(--text);
}
.jv-sd-file {
	border: 1px solid var(--border-2);
	border-radius: 10px;
	overflow: hidden;
	background: var(--surface);
}
.jv-sd-filehead {
	display: flex;
	align-items: center;
	justify-content: space-between;
	height: 40px;
	padding: 0 8px 0 16px;
	border-bottom: 1px solid var(--border);
	box-sizing: border-box;
	font-size: 13px;
}
.jv-sd-path {
	min-width: 0;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-sd-dir {
	color: var(--text-3);
}
.jv-sd-name {
	color: var(--text);
	font-weight: 500;
}
.jv-sd-code {
	margin: 0;
	padding: 8px 0;
	max-height: 21rem;
	overflow: auto;
	font-family: ui-monospace, SFMono-Regular, Menlo, "DejaVu Sans Mono", monospace;
	font-size: 13px;
	line-height: 21px;
	color: var(--text);
}
.jv-sd-code code {
	display: block;
	width: max-content;
	min-width: 100%;
}
.jv-sd-line {
	display: block;
	padding: 0 16px;
	white-space: pre;
	min-height: 21px;
}
.jv-sd-line :deep(.jv-tk-kw) {
	color: var(--jv-code-kw);
}
.jv-sd-line :deep(.jv-tk-str) {
	color: var(--jv-code-str);
}
.jv-sd-line :deep(.jv-tk-com) {
	color: var(--jv-code-com);
	font-style: italic;
}
.jv-sd-line :deep(.jv-tk-fn) {
	font-weight: 600;
}
</style>
