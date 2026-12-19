<script setup>
// An approval card after the click (A6): the same shell as ApprovalCard, shrunk to its header and
// one footer line, so the chat keeps a record. A finished card carries no badge.
//   state  done | failed | cancelled | expired | running | board
//   board  answered on the Approval Board: verdict "approved" | "rejected", the sub line is "By <name>"
// The host owns every call: Try again and Cancel only emit.
import { Button } from "frappe-ui";
import { agoLabel } from "../../lib/approvalCardView.js";

const props = defineProps({
	state: { type: String, required: true },
	title: { type: String, required: true },
	// one grey line under the title (the failure reason, "To accounts@...", "Step 2 of 5")
	sub: { type: String, default: "" },
	// done: the result, with the record's link when the server named one
	result: { type: Object, default: () => ({ label: "", href: "" }) },
	at: { type: Number, default: 0 },
	now: { type: Number, default: 0 },
	// the grey footer words of a cancelled card, an expired one and a running one
	footer: { type: String, default: "" },
	// failed: a spent card cannot be tried again; the footer says so
	canRetry: { type: Boolean, default: true },
	busy: { type: Boolean, default: false },
	// running: the disabled button's words
	runningLabel: { type: String, default: "Running…" },
	// "Approve all": the labels of the steps that finished, one tick each under the header
	ticks: { type: Array, default: () => [] },
	// board: "approved" | "rejected"
	verdict: { type: String, default: "approved" },
});
defineEmits(["retry", "cancel"]);
</script>

<template>
	<section class="ad" role="group" :aria-label="title" :data-approval-state="state">
		<header class="ad-head">
			<h3 class="ad-title">{{ title }}</h3>
		</header>
		<p v-if="sub" class="ad-sub" data-approval-sub>{{ sub }}</p>
		<ul v-if="ticks.length" class="ad-ticks" data-approval-ticks>
			<li v-for="(label, i) in ticks" :key="i" class="ad-tick">
				<svg
					class="ad-ok"
					width="14"
					height="14"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2.2"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="M5 12.5l4.5 4.5L19 7.5" />
				</svg>
				<span>{{ label }}</span>
			</li>
		</ul>
		<div class="ad-foot" data-approval-foot>
			<template v-if="state === 'done'">
				<svg
					class="ad-ok"
					width="15"
					height="15"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2.2"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="M5 12.5l4.5 4.5L19 7.5" />
				</svg>
				<a
					v-if="result.href"
					:href="result.href"
					target="_blank"
					rel="noopener"
					class="ad-link"
					>{{ result.label }}</a
				>
				<span v-else-if="result.label">{{ result.label }}</span>
				<span v-else>Done</span>
				<span class="ad-time">{{ agoLabel(at, now) }}</span>
			</template>
			<template v-else-if="state === 'board'">
				<svg
					v-if="verdict === 'rejected'"
					class="ad-bad"
					width="15"
					height="15"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<circle cx="12" cy="12" r="9" />
					<path d="M9 9l6 6M15 9l-6 6" />
				</svg>
				<svg
					v-else
					class="ad-ok"
					width="15"
					height="15"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2.2"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="M5 12.5l4.5 4.5L19 7.5" />
				</svg>
				<span :class="verdict === 'rejected' ? 'ad-bad' : ''" data-approval-verdict>{{
					verdict === "rejected" ? "Rejected" : "Approved"
				}}</span>
				<span class="ad-time">{{ agoLabel(at, now) }}</span>
			</template>
			<template v-else-if="state === 'failed'">
				<svg
					class="ad-bad"
					width="15"
					height="15"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<circle cx="12" cy="12" r="9" />
					<path d="M12 7.5v5M12 16v.01" />
				</svg>
				<template v-if="canRetry">
					<Button
						variant="subtle"
						label="Try again"
						:loading="busy"
						data-approval-retry
						@click="$emit('retry')"
					/>
					<Button
						variant="ghost"
						label="Cancel"
						:disabled="busy"
						data-approval-cancel
						@click="$emit('cancel')"
					/>
				</template>
				<span v-else class="ad-grey">{{ footer }}</span>
			</template>
			<template v-else-if="state === 'running'">
				<Button variant="subtle" :label="runningLabel" :loading="true" :disabled="true" />
				<span class="ad-grey">{{ footer }}</span>
			</template>
			<span v-else class="ad-grey">{{ footer }}</span>
		</div>
	</section>
</template>

<style scoped>
.ad {
	margin-top: 12px;
	border: 1px solid var(--border-2, #e2e2e6);
	border-radius: 12px;
	background: var(--surface, #fff);
	color: var(--text, #171717);
	font-size: 14px;
	line-height: 1.45;
	overflow: hidden;
	min-width: 0;
	max-width: 100%;
}
.ad-head {
	padding: 10px 14px;
	background: color-mix(in srgb, var(--surface-2, #f1f1f3) 50%, var(--surface, #fff));
	border-bottom: 1px solid var(--border-2, #e2e2e6);
}
.ad-title {
	margin: 0;
	font-size: 15px;
	font-weight: 600;
	overflow-wrap: anywhere;
}
.ad-sub {
	margin: 0;
	padding: 10px 14px 0;
	font-size: 13px;
	color: var(--text-2, #4a4a4f);
	overflow-wrap: anywhere;
}
.ad-foot {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
	padding: 10px 14px 12px;
}
.ad-ok {
	color: var(--green, #16794c);
	flex: none;
}
.ad-bad {
	color: var(--red, #b42318);
	flex: none;
}
.ad-ticks {
	list-style: none;
	margin: 0;
	padding: 8px 14px 0;
	display: grid;
	gap: 4px;
	font-size: 13px;
	color: var(--text-2, #4a4a4f);
}
.ad-tick {
	display: flex;
	align-items: center;
	gap: 6px;
}
.ad-link {
	color: var(--cta, #171717);
	font-weight: 500;
	text-decoration: none;
	border-bottom: 1px dashed color-mix(in srgb, var(--cta, #171717) 40%, transparent);
}
.ad-time,
.ad-grey {
	font-size: 12.5px;
	color: var(--text-2, #4a4a4f);
}
</style>
