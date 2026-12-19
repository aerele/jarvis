<script setup>
// "Pull request opened" / "Issue opened": a small card for a confirmed GitHub write, drawn from
// githubResultFromRow(). No status, checks or review rows: the link opens GitHub for those.
import { computed } from "vue";
import { Button } from "frappe-ui";
import { __ } from "../../lib/i18n.js";

const props = defineProps({ result: { type: Object, required: true } });

const isPr = computed(() => props.result.kind === "pr");
const second = computed(() =>
	[props.result.repo, props.result.number ? `#${props.result.number}` : ""]
		.filter(Boolean)
		.join(" ")
);

function open() {
	if (props.result.url) window.open(props.result.url, "_blank", "noopener,noreferrer");
}
</script>

<template>
	<div class="jv-ghc" :data-kind="result.kind">
		<span class="jv-ghc-ico" aria-hidden="true">
			<svg
				v-if="isPr"
				width="18"
				height="18"
				viewBox="0 0 24 24"
				fill="none"
				stroke="currentColor"
				stroke-width="1.7"
				stroke-linecap="round"
				stroke-linejoin="round"
			>
				<circle cx="6" cy="6" r="2.5" />
				<circle cx="6" cy="18" r="2.5" />
				<circle cx="18" cy="18" r="2.5" />
				<path d="M6 8.5v7M18 15.5V9a3 3 0 0 0-3-3h-3" />
				<path d="m14 3-2 3 2 3" />
			</svg>
			<svg
				v-else
				width="18"
				height="18"
				viewBox="0 0 24 24"
				fill="none"
				stroke="currentColor"
				stroke-width="1.7"
				stroke-linecap="round"
				stroke-linejoin="round"
			>
				<circle cx="12" cy="12" r="9" />
				<circle cx="12" cy="12" r="1.5" />
			</svg>
		</span>
		<div class="jv-ghc-main">
			<div class="jv-ghc-title" :title="result.title">{{ result.title }}</div>
			<div class="jv-ghc-meta">
				<span v-if="second" class="jv-ghc-repo">{{ second }}</span>
				<template v-if="isPr && result.head && result.base">
					<code class="jv-ghc-chip">{{ result.head }}</code>
					<span class="jv-ghc-arrow" aria-hidden="true">&rarr;</span>
					<span class="sr-only">{{ __("into") }}</span>
					<code class="jv-ghc-chip">{{ result.base }}</code>
				</template>
			</div>
		</div>
		<Button v-if="result.url" variant="subtle" size="sm" class="jv-ghc-open" @click="open">{{
			__("Open on GitHub")
		}}</Button>
	</div>
</template>

<style scoped>
.jv-ghc {
	display: flex;
	align-items: center;
	gap: 12px;
	min-height: 64px;
	max-height: 72px;
	padding: 0 16px;
	box-sizing: border-box;
	max-width: 840px;
	border: 1px solid var(--border-2);
	border-radius: 10px;
	background: var(--surface-1);
	margin: 6px 0 12px;
}
.jv-ghc-ico {
	display: inline-flex;
	flex: none;
	color: var(--text-2);
}
.jv-ghc-main {
	flex: 1;
	min-width: 0;
}
.jv-ghc-title {
	font-size: 14px;
	font-weight: 500;
	line-height: 21px;
	color: var(--text);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.jv-ghc-meta {
	display: flex;
	align-items: center;
	gap: 6px;
	min-width: 0;
	font-size: 13px;
	color: var(--text-2);
	overflow: hidden;
}
.jv-ghc-repo {
	flex: none;
}
.jv-ghc-chip {
	padding: 1px 6px;
	border: 1px solid var(--border);
	border-radius: 6px;
	background: var(--surface-3);
	color: var(--text);
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	font-size: 12px;
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
	min-width: 0;
}
.jv-ghc-open {
	flex: none;
}
.sr-only {
	position: absolute;
	width: 1px;
	height: 1px;
	overflow: hidden;
	clip: rect(0 0 0 0);
	white-space: nowrap;
}
</style>
