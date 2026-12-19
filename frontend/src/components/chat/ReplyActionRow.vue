<!--
  The row under a finished assistant reply (Jarvis chat and agent chat). Left to right:
  Copy, Read aloud, Good, Bad, Share, Retry, then the time. Grey ghost icons, no labels,
  a tooltip and an aria-label each. Presentational: the parent owns every action.
-->
<template>
	<div class="jv-msgbar jv-rowbar">
		<template v-if="final">
			<Tooltip :text="copyLabel">
				<Button
					variant="ghost"
					class="jv-rbtn"
					data-act="copy"
					:disabled="!canCopy"
					:label="copyLabel"
					@click="emit('copy')"
				>
					<template #icon>
						<svg
							v-if="copyState === 'copied'"
							v-bind="SVG"
							stroke="var(--green)"
							stroke-width="2.2"
						>
							<path d="M20 6 9 17l-5-5" />
						</svg>
						<svg
							v-else-if="copyState === 'failed'"
							v-bind="SVG"
							stroke="var(--red)"
							stroke-width="2"
						>
							<circle cx="12" cy="12" r="9" />
							<path d="M12 8v5M12 16h.01" />
						</svg>
						<svg v-else v-bind="SVG">
							<rect x="9" y="9" width="13" height="13" rx="2" />
							<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
						</svg>
					</template>
				</Button>
			</Tooltip>
			<Tooltip v-if="canRead" :text="readLabel">
				<Button
					variant="ghost"
					class="jv-rbtn"
					:class="{ 'jv-msgbtn-on': reading }"
					data-act="read"
					:label="readLabel"
					@click="emit('read', $event)"
				>
					<template #icon>
						<svg v-if="reading" v-bind="SVG" fill="currentColor">
							<rect x="6" y="6" width="12" height="12" rx="2" />
						</svg>
						<svg v-else v-bind="SVG">
							<path d="M11 4.7 6.7 9H3v6h3.7l4.3 4.3z" />
							<path d="M15.5 8.5a5 5 0 0 1 0 7" />
							<path d="M19 5a10 10 0 0 1 0 14" />
						</svg>
					</template>
				</Button>
			</Tooltip>
			<Tooltip text="Good reply">
				<Button
					variant="ghost"
					class="jv-rbtn"
					:class="{ 'jv-rbtn-on': reaction === 'good' }"
					data-act="good"
					label="Good reply"
					:aria-pressed="String(reaction === 'good')"
					@click="emit('react', 'good')"
				>
					<template #icon>
						<svg v-bind="SVG" :fill="reaction === 'good' ? 'currentColor' : 'none'">
							<path d="M7 10v12" />
							<path
								d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"
							/>
						</svg>
					</template>
				</Button>
			</Tooltip>
			<Tooltip text="Bad reply">
				<Button
					variant="ghost"
					class="jv-rbtn"
					:class="{ 'jv-rbtn-on': reaction === 'bad' }"
					data-act="bad"
					label="Bad reply"
					:aria-pressed="String(reaction === 'bad')"
					@click="emit('react', 'bad')"
				>
					<template #icon>
						<svg v-bind="SVG" :fill="reaction === 'bad' ? 'currentColor' : 'none'">
							<path d="M17 14V2" />
							<path
								d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"
							/>
						</svg>
					</template>
				</Button>
			</Tooltip>
			<Tooltip v-if="canShare" text="Share this chat">
				<Button
					variant="ghost"
					class="jv-rbtn"
					data-act="share"
					label="Share this chat"
					@click="emit('share')"
				>
					<template #icon>
						<svg v-bind="SVG">
							<path d="M12 2v13" />
							<path d="m16 6-4-4-4 4" />
							<path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8" />
						</svg>
					</template>
				</Button>
			</Tooltip>
			<Tooltip v-if="canRetry" text="Retry">
				<Button
					variant="ghost"
					class="jv-rbtn"
					data-act="retry"
					label="Retry"
					:disabled="retryBusy"
					@click="emit('retry')"
				>
					<template #icon>
						<svg v-bind="SVG">
							<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
							<path d="M3 3v5h5" />
						</svg>
					</template>
				</Button>
			</Tooltip>
		</template>
		<span v-if="time" class="jv-msgtime" :title="timeFull">{{ time }}</span>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { Button, Tooltip } from "frappe-ui";

const props = defineProps({
	// The reply's text is final (copying half a reply is wrong; before that only the time shows).
	final: { type: Boolean, default: true },
	canCopy: { type: Boolean, default: true },
	copyLabel: { type: String, default: "Copy" },
	// "" | "copied" | "failed"
	copyState: { type: String, default: "" },
	canRead: { type: Boolean, default: false },
	reading: { type: Boolean, default: false },
	// "" | "good" | "bad": the one choice stored on the reply.
	reaction: { type: String, default: "" },
	canShare: { type: Boolean, default: false },
	// Only the last reply of the thread offers Retry.
	canRetry: { type: Boolean, default: false },
	retryBusy: { type: Boolean, default: false },
	time: { type: String, default: "" },
	timeFull: { type: String, default: "" },
});
const emit = defineEmits(["copy", "read", "react", "share", "retry"]);

const readLabel = computed(() => (props.reading ? "Stop reading" : "Read aloud"));

const SVG = {
	width: 16,
	height: 16,
	viewBox: "0 0 24 24",
	fill: "none",
	stroke: "currentColor",
	"stroke-width": 1.8,
	"stroke-linecap": "round",
	"stroke-linejoin": "round",
	"aria-hidden": "true",
};
</script>

<style scoped>
.jv-rowbar {
	display: flex;
	align-items: center;
	gap: 2px;
}
.jv-rbtn {
	color: var(--text-3);
}
.jv-rbtn:hover {
	color: var(--text);
}
.jv-rbtn-on {
	color: var(--text) !important;
}
.jv-rowbar .jv-msgtime {
	margin-left: 6px;
}
</style>
