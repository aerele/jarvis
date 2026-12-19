<template>
	<div class="flex flex-col gap-2" data-changes>
		<ErrorMessage :message="error" />
		<p
			v-if="loaded && !error && !rows.length"
			data-changes-empty
			class="px-1 text-p-sm text-ink-gray-5"
		>
			Nothing changed yet.
		</p>
		<section
			v-for="g in groups"
			:key="g.label"
			class="flex flex-col gap-1.5"
			data-changes-group
			:data-day="g.label"
		>
			<div class="px-1 text-sm font-medium text-ink-gray-7">{{ g.label }}</div>
			<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-1">
				<div
					v-for="r in g.rows"
					:key="r.name"
					class="flex flex-col gap-0.5 px-4 py-2"
					data-change-row
				>
					<div class="truncate text-p-base text-ink-gray-9" data-change-text>
						{{ changeText(r) }}
						<a
							v-if="r.record && r.record.name"
							data-record-link
							class="change-link"
							:href="docUrl(r.record.doctype, r.record.name)"
							target="_blank"
							rel="noopener"
							>{{ r.record.title || r.record.name }}</a
						>
					</div>
					<div
						class="flex min-w-0 items-center gap-1.5 text-p-sm text-ink-gray-5"
						data-change-meta
					>
						<span
							class="size-[7px] shrink-0 rounded-full"
							:class="(OUTCOME[r.outcome] || OUTCOME.applied).dot"
							style="background: currentColor"
							data-dot
						/>
						<span class="min-w-0 truncate">
							<span
								:class="
									r.outcome === 'failed' ? 'text-ink-red-4' : 'text-ink-gray-7'
								"
								data-result
								>{{ (OUTCOME[r.outcome] || {}).label || r.outcome }}</span
							>
							· {{ timeOf(r) }} · {{ who(r)
							}}<template v-if="r.routine_title"> · {{ r.routine_title }}</template>
						</span>
					</div>
				</div>
			</div>
		</section>
		<Button
			v-if="hasMore"
			data-load-more
			label="Load more"
			:loading="loading"
			@click="load(false)"
		/>
	</div>
</template>

<script setup>
// BASE-8: what a user agent changed, newest first (list_agent_activity). A person the agent is
// shared with sees only their own changes (the server decides). Not the catalogue agents' feed.
import { computed, onMounted, ref, watch } from "vue";
import { Button, ErrorMessage } from "frappe-ui";
import { listAgentActivity } from "@/api/agentsFramework";
import { docUrl } from "@/lib/actionSummary";
import { errMessage } from "@/lib/errors";
import { formatDate, toLocalMs } from "@/utils/datetime";

const PAGE = 20;
const OUTCOME = {
	applied: { label: "Done", dot: "text-ink-green-3" },
	partial: { label: "Partly done", dot: "text-ink-amber-3" },
	failed: { label: "Failed", dot: "text-ink-red-4" },
};

const props = defineProps({ agent: { type: String, required: true } });
const rows = ref([]);
const hasMore = ref(false);
const loading = ref(false);
const loaded = ref(false);
const error = ref("");

function who(r) {
	if (r.run_by_itself) return "Run by itself";
	return r.approved_by ? `Approved by ${r.approved_by_name || r.approved_by}` : "-";
}

// "Updated ToDo" then the linked title (or name); no record, just the verb.
const changeText = (r) => [r.change, r.record && r.record.doctype].filter(Boolean).join(" ");
const timeOf = (r) => formatDate(r.at, "h:mm A");

function dayLabel(r) {
	const ms = toLocalMs(r.at);
	if (ms == null) return "Earlier";
	const startOf = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
	const n = Math.round((startOf(new Date()) - startOf(new Date(ms))) / 86400000);
	if (n <= 0) return "Today";
	if (n === 1) return "Yesterday";
	return formatDate(r.at, "D MMM");
}

// Rows are newest first, so a day's rows are next to each other.
const groups = computed(() => {
	const out = [];
	for (const r of rows.value) {
		const label = dayLabel(r);
		const last = out[out.length - 1];
		if (last && last.label === label) last.rows.push(r);
		else out.push({ label, rows: [r] });
	}
	return out;
});

// First page (reset) or the next one.
async function load(reset) {
	loading.value = true;
	error.value = "";
	try {
		const res = await listAgentActivity(props.agent, reset ? 0 : rows.value.length, PAGE);
		rows.value = reset ? res.rows || [] : [...rows.value, ...(res.rows || [])];
		hasMore.value = !!res.has_more;
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
		loaded.value = true;
	}
}
onMounted(() => load(true));
watch(
	() => props.agent,
	() => load(true)
);
</script>

<style scoped>
/* The chat's record-link style (C-19 B). */
.change-link {
	color: var(--cta);
	font-weight: 500;
	text-decoration: none;
	border-bottom: 1px dashed color-mix(in srgb, var(--cta) 40%, transparent);
}
.change-link:hover {
	border-bottom-color: var(--cta);
}
</style>
