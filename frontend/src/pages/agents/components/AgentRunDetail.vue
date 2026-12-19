<template>
	<div class="flex flex-col gap-3" data-run-detail :data-status="run.status">
		<div class="flex items-center gap-2" data-run-status>
			<LoadingIndicator
				v-if="run.status === 'running'"
				class="size-4 shrink-0 text-ink-gray-7"
			/>
			<FeatherIcon
				v-else
				:name="
					run.status === 'failed'
						? 'alert-circle'
						: run.status === 'done'
						? 'check-circle'
						: 'clock'
				"
				class="size-4 shrink-0"
				:class="
					run.status === 'failed'
						? 'text-ink-red-4'
						: run.status === 'done'
						? 'text-ink-green-3'
						: 'text-ink-gray-6'
				"
			/>
			<span class="text-base font-semibold text-ink-gray-9">{{ statusWord }}</span>
			<span v-if="run.headline" class="min-w-0 flex-1 truncate text-p-base text-ink-gray-7">
				{{ run.headline }}
			</span>
			<span v-else class="flex-1" />
			<Button
				v-if="run.status === 'running' && run.can_stop"
				data-stop
				variant="ghost"
				label="Stop"
				:loading="busy === 'stop'"
				@click="emit('stop')"
			/>
			<Button
				v-if="run.status === 'waiting'"
				data-review
				variant="solid"
				label="Review"
				@click="emit('review')"
			/>
		</div>

		<div
			v-if="run.status === 'failed'"
			data-failed
			class="flex flex-col gap-2.5 rounded-xl bg-surface-gray-2 p-4"
		>
			<p data-reason class="text-base text-ink-gray-9">{{ run.reason }}</p>
			<p v-if="run.made_nothing" class="text-p-base text-ink-gray-7">
				Nothing was made or sent.
			</p>
			<div class="flex gap-2">
				<Button
					v-if="run.fix && run.fix.app_connect"
					data-fix
					variant="solid"
					:label="`Connect ${run.fix.app_connect.label}`"
					:loading="busy === 'connect'"
					@click="emit('connect', run.fix.app_connect)"
				/>
				<Button
					v-if="run.can_retry"
					data-run-again
					label="Run again"
					iconLeft="rotate-cw"
					:loading="busy === 'retry'"
					@click="emit('retry')"
				/>
			</div>
		</div>

		<div
			v-if="run.steps && run.steps.length"
			data-steps
			class="flex flex-col gap-2 rounded-xl bg-surface-gray-2 p-4"
		>
			<div
				v-for="(s, i) in run.steps"
				:key="i"
				class="flex items-start gap-2 text-p-base"
				:data-state="s.state"
			>
				<LoadingIndicator
					v-if="s.state === 'running'"
					class="mt-0.5 size-4 shrink-0 text-ink-gray-7"
				/>
				<FeatherIcon
					v-else
					:name="
						s.state === 'wrong' ? 'x' : s.state === 'warn' ? 'minus-circle' : 'check'
					"
					class="mt-0.5 size-4 shrink-0"
					:class="s.state === 'wrong' ? 'text-ink-red-4' : 'text-ink-gray-6'"
				/>
				<span
					:class="
						s.state === 'wrong'
							? 'text-ink-red-4'
							: s.state === 'running'
							? 'text-ink-gray-7'
							: 'text-ink-gray-9'
					"
				>
					{{ s.label }}
				</span>
			</div>
		</div>

		<div
			v-if="run.worked_on && run.worked_on.length"
			data-worked-on
			class="flex flex-col gap-1.5"
		>
			<span class="text-p-sm font-medium text-ink-gray-7">It worked on</span>
			<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
				<a
					v-for="r in run.worked_on"
					:key="r.doctype + r.name"
					:href="r.url"
					target="_blank"
					rel="noopener"
					data-worked-record
					class="flex items-center gap-3 px-3 py-2.5"
				>
					<FeatherIcon name="file-text" class="size-4 shrink-0 text-ink-gray-6" />
					<span class="min-w-0 flex-1 truncate text-base text-ink-gray-9"
						>{{ r.doctype }} · {{ r.name }}</span
					>
					<FeatherIcon name="chevron-right" class="size-3.5 shrink-0 text-ink-gray-4" />
				</a>
			</div>
		</div>

		<div
			v-if="run.would_send"
			data-would-send
			class="flex flex-col gap-2 rounded-xl bg-surface-gray-2 p-4"
		>
			<div class="flex items-center gap-2">
				<span class="min-w-0 flex-1 truncate text-base text-ink-gray-9">
					Would send to {{ run.would_send.to }}
				</span>
				<Button
					data-toggle-email
					size="sm"
					variant="ghost"
					:label="showEmail ? 'Hide email' : 'Show email'"
					@click="showEmail = !showEmail"
				/>
			</div>
			<div v-if="showEmail" data-email class="flex flex-col gap-1.5">
				<span class="text-p-base font-medium text-ink-gray-9">{{
					run.would_send.subject
				}}</span>
				<p class="whitespace-pre-wrap text-p-base text-ink-gray-8">
					{{ run.would_send.body }}
				</p>
			</div>
		</div>

		<div v-if="submittable.length" class="flex items-center gap-2" data-submit-row>
			<span class="min-w-0 flex-1 text-p-sm text-ink-gray-7"
				>{{ submittable.length }} to submit</span
			>
			<Button
				data-submit-all
				size="sm"
				label="Submit all drafts"
				:loading="busy === 'submit'"
				@click="emit('submit-all', submittable)"
			/>
		</div>
		<div
			v-if="run.records && run.records.length"
			data-records
			class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
		>
			<a
				v-for="r in run.records"
				:key="r.doctype + r.name"
				:href="r.url"
				target="_blank"
				rel="noopener"
				data-record
				class="flex items-center gap-3 px-3 py-2.5"
			>
				<FeatherIcon name="file-text" class="size-4 shrink-0 text-ink-gray-6" />
				<span class="min-w-0 flex-1">
					<span class="block truncate text-base text-ink-gray-9">
						{{ r.name }}<template v-if="r.title"> · {{ r.title }}</template>
					</span>
					<span class="block truncate text-p-sm text-ink-gray-7">
						{{ [r.amount, r.status].filter(Boolean).join(" · ") }}
					</span>
				</span>
				<FeatherIcon name="chevron-right" class="size-3.5 shrink-0 text-ink-gray-4" />
			</a>
		</div>
	</div>
</template>

<script setup>
// One run in the Runs view: its status line, a failed run's reason with the one fix, the step
// lines (the practice report's look) and the records it made, each opening in the desk.
import { computed, ref } from "vue";
import { Button, FeatherIcon, LoadingIndicator } from "frappe-ui";

const props = defineProps({
	run: { type: Object, required: true },
	busy: { type: String, default: "" },
});
const emit = defineEmits(["stop", "retry", "connect", "review", "submit-all"]);
const showEmail = ref(false);

// Only a finished run: the drafts it made that this person may still submit from here.
const submittable = computed(() =>
	props.run.status === "done" ? (props.run.records || []).filter((r) => r.can_submit) : []
);

const statusWord = computed(
	() =>
		({
			done: "Done",
			failed: "Failed",
			running: "Running",
			waiting: "Waiting for you",
			stopped: "Stopped",
		}[props.run.status] || "")
);
</script>
