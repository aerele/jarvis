<template>
	<div class="flex flex-col gap-4" data-practice-report>
		<div
			v-if="report.status === 'done' || report.status === 'error'"
			class="flex flex-col gap-1"
		>
			<h2 class="text-lg font-semibold text-ink-gray-9">Practice run</h2>
			<p class="text-p-sm text-ink-gray-7">
				On your real records. Nothing was saved or sent.
			</p>
		</div>

		<div
			v-if="purposeRows.length"
			data-purpose
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
		>
			<div
				v-for="row in purposeRows"
				:key="row.label"
				class="grid grid-cols-[7.5rem_1fr] gap-3 px-4 py-2.5 text-p-base"
			>
				<span class="text-ink-gray-7">{{ row.label }}</span>
				<ul class="flex flex-col gap-1 text-ink-gray-9" :data-purpose-list="row.label">
					<li v-for="(item, i) in row.items" :key="i">{{ item }}</li>
				</ul>
			</div>
		</div>

		<div
			v-if="report.status === 'error'"
			data-practice-error
			class="flex flex-col gap-3 rounded-xl bg-surface-gray-2 p-4"
		>
			<span class="flex items-center gap-2 text-p-base text-ink-red-4">
				<FeatherIcon name="alert-circle" class="size-4" />
				{{ report.error?.message || "The practice run stopped." }}
			</span>
			<div class="flex gap-2">
				<Button
					v-if="report.error?.app_connect"
					data-connect-app
					variant="solid"
					:label="`Connect ${report.error.app_connect.label}`"
					:loading="busy === 'connect'"
					@click="emit('connect', report.error.app_connect)"
				/>
				<Button
					v-if="report.error?.agent_settings"
					data-open-settings
					variant="solid"
					label="Open agent settings"
					@click="emit('open-settings')"
				/>
				<Button v-else data-run-again label="Run again" @click="emit('run')" />
			</div>
		</div>

		<div
			v-for="r in routines"
			:key="r.routine"
			data-routine-card
			:data-routine="r.routine"
			class="flex flex-col gap-3 rounded-xl bg-surface-gray-2 p-4"
		>
			<div class="flex items-center gap-3">
				<FeatherIcon name="clock" class="size-4 shrink-0 text-ink-gray-6" />
				<div class="min-w-0 flex-1">
					<div class="text-base font-semibold text-ink-gray-9">{{ r.title }}</div>
					<div class="text-p-sm text-ink-gray-7">{{ r.when_words }}</div>
				</div>
			</div>

			<div class="grid gap-4" :class="r.compare?.length ? 'sm:grid-cols-[1fr_1.25fr]' : ''">
				<div class="flex flex-col gap-2" data-steps>
					<div
						v-for="(s, i) in r.steps || []"
						:key="i"
						class="flex items-start gap-2 text-p-base"
						:data-state="s.state"
					>
						<FeatherIcon
							:name="
								s.state === 'wrong'
									? 'x'
									: s.state === 'stopped'
									? 'minus-circle'
									: 'check'
							"
							class="mt-0.5 size-4 shrink-0"
							:class="s.state === 'wrong' ? 'text-ink-red-4' : 'text-ink-gray-6'"
						/>
						<span :class="s.state === 'wrong' ? 'text-ink-red-4' : 'text-ink-gray-9'">
							{{ s.label }}
						</span>
						<span v-if="s.note" data-step-note class="text-p-sm text-ink-gray-7">
							{{ s.note }}
						</span>
					</div>
				</div>
				<div v-if="r.compare?.length" data-compare>
					<div class="mb-1.5 text-p-sm text-ink-gray-7">
						Its record next to yours<template v-if="r.yours_ref"
							>, {{ r.yours_ref }}</template
						>
					</div>
					<div class="overflow-x-auto rounded-lg">
						<table class="w-full bg-surface-white text-p-sm">
							<thead>
								<tr class="text-left text-ink-gray-7">
									<th class="px-2.5 py-1.5 font-normal"></th>
									<th class="px-2.5 py-1.5 font-normal">Agent</th>
									<th class="px-2.5 py-1.5 font-normal">Yours</th>
								</tr>
							</thead>
							<tbody>
								<tr
									v-for="c in r.compare"
									:key="c.label"
									:data-differs="!!c.differs"
									:class="c.differs ? 'bg-surface-amber-1' : ''"
								>
									<td class="px-2.5 py-1.5 text-ink-gray-7">{{ c.label }}</td>
									<td class="px-2.5 py-1.5 text-ink-gray-9">{{ c.value }}</td>
									<td class="px-2.5 py-1.5 text-ink-gray-9">
										<span class="flex items-center gap-2">
											{{ c.yours }}
											<span
												v-if="c.differs"
												class="text-ink-amber-3"
												data-differs-word
												>differs</span
											>
										</span>
									</td>
								</tr>
							</tbody>
						</table>
					</div>
				</div>
			</div>

			<p
				v-if="r.note && !r.would_send"
				data-outcome-note
				class="text-p-base text-ink-gray-8"
			>
				{{ r.note }}
			</p>
			<p
				v-else-if="r.note && !r.compare?.length"
				data-outcome-note
				class="text-p-sm text-ink-gray-7"
			>
				{{ r.note }}
			</p>

			<div
				v-if="r.would_send"
				data-would-send
				class="rounded-lg bg-surface-white p-3 text-p-base"
			>
				<div class="text-p-sm text-ink-gray-7">
					{{ wouldSendHead(r.would_send) }}
				</div>
				<div class="mt-1 whitespace-pre-line text-ink-gray-9">{{ r.would_send.body }}</div>
			</div>

			<div
				v-if="r.failed"
				data-failed
				class="flex flex-wrap items-center gap-2 rounded-lg bg-surface-white p-3"
			>
				<span data-failed-reason class="min-w-40 flex-1 text-p-base text-ink-red-4">
					{{ r.error || "This practice run did not finish." }}
				</span>
				<Button
					data-turn-off
					variant="ghost"
					label="Turn off"
					:disabled="!!busy"
					@click="emit('turn-off', r.routine)"
				/>
				<Button
					data-run-again
					variant="solid"
					iconLeft="rotate-cw"
					label="Run again"
					:disabled="!!busy"
					@click="emit('run')"
				/>
			</div>

			<div v-else class="flex flex-wrap items-center gap-2 border-t pt-3">
				<span class="flex-1 text-p-base text-ink-gray-9"
					>Is this how you would do it?</span
				>
				<Button
					data-mark-wrong
					label="Wrong"
					variant="subtle"
					:theme="r.verdict === 'wrong' ? 'red' : 'gray'"
					:iconLeft="r.verdict === 'wrong' ? 'x' : undefined"
					:disabled="!!busy"
					@click="emit('mark', r.routine, 'wrong')"
				/>
				<Button
					data-mark-right
					label="Right"
					variant="subtle"
					:theme="r.verdict === 'right' ? 'green' : 'gray'"
					:iconLeft="r.verdict === 'right' ? 'check' : undefined"
					:disabled="!!busy"
					@click="emit('mark', r.routine, 'right')"
				/>
			</div>

			<div
				v-if="!r.failed && r.verdict === 'wrong'"
				data-fix
				class="flex flex-wrap items-center gap-2 rounded-lg bg-surface-white p-3"
			>
				<span class="min-w-40 flex-1 text-p-base text-ink-gray-9">
					Change what it got wrong and run again.
				</span>
				<Button
					data-turn-off
					variant="ghost"
					label="Turn off"
					:disabled="!!busy"
					@click="emit('turn-off', r.routine)"
				/>
				<!-- Change workflow is not here: workflows sit on work parts her other agents share. -->
				<Button
					data-change-rules
					variant="ghost"
					label="Change rules"
					:disabled="!!busy"
					@click="emit('change', 'rules')"
				/>
				<Button
					data-run-again
					variant="solid"
					iconLeft="rotate-cw"
					label="Run again"
					@click="emit('run')"
				/>
			</div>
		</div>
	</div>
</template>

<script setup>
// The report of a practice run: what the agent is for, then one card per routine that is on, with
// the steps it took, its record next to the person's own, and Right or Wrong. The page
// (AgentPractice.vue) owns the calls; this file only draws and says what was pressed.
import { computed } from "vue";
import { Button, FeatherIcon } from "frappe-ui";
import { routinesOn } from "@/lib/agentPractice";

const props = defineProps({
	report: { type: Object, required: true },
	busy: { type: String, default: "" },
});
const emit = defineEmits(["mark", "turn-off", "change", "run", "connect", "open-settings"]);

// "Would send to <to>: <subject>", on one line.
const wouldSendHead = (w) =>
	`Would send${w.to ? ` to ${w.to}` : ""}${w.subject ? `: ${w.subject}` : ""}`;

const routines = computed(() => routinesOn(props.report));

const purposeRows = computed(() => {
	const p = props.report.purpose || {};
	const list = (a) => (Array.isArray(a) ? a : a ? [a] : []).filter(Boolean);
	const approvers = list(p.approvers);
	return [
		{ label: "I will", items: list(p.will) },
		{ label: "I never", items: list(p.never) },
		{ label: "I ask before", items: list(p.asks_before) },
		{ label: approvers.length > 1 ? "Approvers" : "Approver", items: approvers },
	].filter((r) => r.items.length);
});
</script>
