<template>
	<Popover v-if="visible" placement="top-end">
		<template #target="{ togglePopover }">
			<button
				type="button"
				data-testid="context-ring"
				class="jv-ctx-ring"
				:class="{
					'jv-ctx-warn': warn,
					'jv-ctx-busy': compacting,
					'jv-ctx-done': compacted,
				}"
				:title="title"
				:aria-label="title"
				@click="togglePopover()"
			>
				<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
					<circle
						cx="10"
						cy="10"
						r="7.5"
						fill="none"
						stroke="var(--border-2)"
						stroke-width="2.5"
					/>
					<circle
						v-if="!compacted"
						class="jv-ctx-fillarc"
						:class="{ 'jv-ctx-spin': compacting }"
						cx="10"
						cy="10"
						r="7.5"
						fill="none"
						:stroke="warn ? 'var(--amber)' : 'var(--text-2)'"
						stroke-width="2.5"
						stroke-linecap="round"
						:stroke-dasharray="compacting ? '22 47.12' : dashArray"
					/>
					<path
						v-if="compacted"
						d="M6.5 10.2l2.3 2.3 4.7-4.8"
						fill="none"
						stroke="var(--ok, #16a34a)"
						stroke-width="1.6"
						stroke-linecap="round"
						stroke-linejoin="round"
					/>
				</svg>
				<span v-if="!compacting && !compacted" data-ctx-pct class="jv-ctx-pct"
					>{{ pct }}%</span
				>
			</button>
		</template>
		<template #body="{ close }">
			<div
				class="my-2 min-w-60 rounded-lg bg-surface-modal p-2 shadow-2xl ring-1 ring-black ring-opacity-5 w-72 p-3"
			>
				<div class="flex items-baseline justify-between">
					<h3 class="text-base font-semibold text-ink-gray-9">Context</h3>
					<span class="text-p-sm text-ink-gray-6" :class="{ 'jv-ctx-warn-text': warn }">
						{{ compacting ? "Compacting…" : `${pct}% of ${fmtTokens(capacity)}` }}
					</span>
				</div>

				<div class="mt-3 h-1.5 overflow-hidden rounded-full bg-surface-gray-3">
					<div
						class="h-full rounded-full"
						:class="warn ? 'jv-ctx-bar-warn' : 'bg-surface-gray-7'"
						:style="{ width: (compacted ? 0 : pct) + '%' }"
					/>
				</div>

				<div class="mt-2">
					<KvRow label="In use" :value="inUseLabel" />
					<KvRow
						label="Auto-compacts at"
						:value="`${fmtTokens(autoTokens)} (${autoCompactPct}%)`"
					/>
					<KvRow
						v-if="lastIn || lastOut"
						label="Last reply"
						:value="`${fmtTokens(lastIn)} in · ${fmtTokens(lastOut)} out`"
					/>
					<KvRow label="Compacted" :value="compactedLabel" />
				</div>

				<div class="mt-3 flex justify-end">
					<Button
						variant="solid"
						size="sm"
						label="Compact"
						:disabled="compacting"
						@click="
							close();
							$emit('compact');
						"
					/>
				</div>
			</div>
		</template>
	</Popover>
</template>

<script setup>
// ContextRing: a 20px ring plus the percent, shown from 70% (grey), warning tone from warn_pct.
// Details live in a click-to-open popover. Busy / done keep their own look.
import { computed } from "vue";
import { Popover, Button } from "frappe-ui";
import KvRow from "@/components/settings/KvRow.vue";
import { fmtTokens } from "@/lib/tokens";
import { timeAgo } from "@/utils/datetime";

const props = defineProps({
	context: { type: Object, default: null },
	compacting: { type: Boolean, default: false },
	compacted: { type: Boolean, default: false },
});
defineEmits(["compact"]);

const used = computed(() => Number(props.context?.used || 0));
const capacity = computed(() => Number(props.context?.capacity || 0));
const warnPct = computed(() => Number(props.context?.warn_pct ?? 80));
const autoCompactPct = computed(() => Number(props.context?.auto_compact_pct || 0));
const autoTokens = computed(() => Math.round((capacity.value * autoCompactPct.value) / 100));
const pct = computed(() =>
	Math.round(Math.min(100, Math.max(0, Number(props.context?.pct || 0))))
);
const warn = computed(() => !!props.context && pct.value >= warnPct.value);
// Shown only from 70% full (chat revamp, option C): a ring at every level read as a spinner. A
// compaction under way or just done always shows it, so its progress and tick are never hidden.
const SHOW_FROM_PCT = 70;
const visible = computed(
	() =>
		!!props.context &&
		!!props.context.fresh &&
		(pct.value >= SHOW_FROM_PCT || props.compacting || props.compacted)
);
const lastIn = computed(() => Number(props.context?.last_in || 0));
const lastOut = computed(() => Number(props.context?.last_out || 0));
const compactionCount = computed(() => Number(props.context?.compaction_count || 0));
const lastCompactedAt = computed(() => props.context?.last_compacted_at || null);

// Fraction of the 47.12 (2*pi*7.5) circumference to fill, clockwise from the
// -90deg (12 o'clock) start baked into the .jv-ctx-fillarc CSS transform.
const dashArray = computed(() => `${((pct.value / 100) * 47.12).toFixed(2)} 47.12`);

const inUseLabel = computed(() =>
	props.compacted ? "Compacted, measuring on next reply" : `${fmtTokens(used.value)} tokens`
);

const compactedLabel = computed(() =>
	compactionCount.value > 0
		? `${compactionCount.value}×, ${timeAgo(lastCompactedAt.value)}`
		: "never"
);

const title = computed(() => {
	if (props.compacting) return "Compacting this chat";
	if (props.compacted) return "Context compacted. The meter updates after your next message.";
	return `${fmtTokens(used.value)} of ${fmtTokens(capacity.value)} (${
		pct.value
	}%). Context in use.`;
});
</script>

<style>
/* Unscoped on purpose: frappe-ui's Popover teleports the #body slot out of
   this component's DOM subtree (reka-ui PopoverPortal), so a scoped custom
   property - only inherited within our own tree - would not reach it, and
   .jv-dark (ChatView's root class) is not an ancestor of the teleported
   node either. `data-theme` on <html> (set by theme.js's applyTheme,
   ChatView's own bridge to frappe-ui) IS an ancestor of any teleported
   content, so key the override on that instead of prefers-color-scheme -
   this follows the theme the user actually picked, not the OS setting
   underneath it. .jv-dark is kept alongside it for the ring itself, which
   never leaves ChatView's tree. */
:root {
	--jv-terra: #c9623f;
}
:root[data-theme="dark"],
.jv-dark {
	--jv-terra: #e08a66;
}
</style>

<style scoped>
.jv-ctx-ring {
	height: 28px;
	padding: 0 8px 0 6px;
	display: inline-flex;
	align-items: center;
	gap: 6px;
	font-size: 12px;
	font-weight: 500;
	color: var(--text-2);
	border: 0;
	background: transparent;
	border-radius: 8px;
	cursor: pointer;
}
/* The warning tone: the amber ring, and a darker amber for the 12px number (contrast 4.5:1). */
.jv-ctx-ring.jv-ctx-warn {
	color: color-mix(in srgb, var(--amber) 72%, black);
}
.jv-dark .jv-ctx-ring.jv-ctx-warn {
	color: var(--amber);
}
.jv-ctx-ring:hover {
	background: var(--surface-3);
}
.jv-ctx-ring:focus-visible {
	outline: 2px solid var(--brand-1);
	outline-offset: 1px;
}
.jv-ctx-fillarc {
	transform-origin: 10px 10px;
	transform: rotate(-90deg);
}
.jv-ctx-fillarc.jv-ctx-spin {
	animation: jv-ctx-spin 1.1s linear infinite;
}
@keyframes jv-ctx-spin {
	from {
		transform: rotate(-90deg);
	}
	to {
		transform: rotate(270deg);
	}
}
@media (prefers-reduced-motion: reduce) {
	.jv-ctx-fillarc.jv-ctx-spin {
		animation: none;
	}
}
.jv-ctx-warn-text {
	color: var(--jv-terra);
}
.jv-ctx-bar-warn {
	background: var(--jv-terra);
}
</style>
