<template>
	<div class="flex flex-col gap-3 border-t pt-3" data-try-verdict>
		<div v-if="detail.compare.length" data-compare>
			<div class="mb-1.5 text-p-sm text-ink-gray-7">
				Its record next to yours<template v-if="detail.yours_ref"
					>, {{ detail.yours_ref }}</template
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
							v-for="c in detail.compare"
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
		<div
			v-if="detail.would_send"
			data-would-send
			class="rounded-lg bg-surface-gray-2 p-3 text-p-base"
		>
			<div class="text-p-sm text-ink-gray-7">{{ wouldSendHead(detail.would_send) }}</div>
			<div data-would-send-body class="mt-1 whitespace-pre-line text-ink-gray-9">
				{{ detail.would_send.body }}
			</div>
		</div>
		<div v-if="failed" data-try-detail-failed class="flex flex-wrap items-center gap-2">
			<span class="flex-1 text-p-base text-ink-red-4">
				Could not load what it would change or send.
			</span>
			<Button data-try-detail-retry label="Try again" variant="subtle" @click="loadDetail" />
		</div>
		<p v-if="empty && !verdict" data-try-empty class="text-sm text-ink-gray-6">
			It found nothing to act on this time, so this try shows little.
		</p>
		<div v-if="verdict === 'right' && !isOn" class="flex flex-wrap items-center gap-2">
			<span data-try-ask-on class="flex-1 text-p-base text-ink-gray-9">
				It is right. Switch it on?
			</span>
			<Button
				data-try-keep-off
				variant="subtle"
				label="Keep it off"
				:disabled="!!busy"
				@click="emit('done')"
			/>
			<Button
				data-try-switch-on
				variant="solid"
				label="Switch on"
				:loading="busy === 'on'"
				@click="switchOn"
			/>
		</div>
		<p v-else-if="verdict === 'right'" data-try-right class="text-p-base text-ink-gray-9">
			It is right.
		</p>
		<div v-else-if="verdict === 'wrong'" data-fix class="flex flex-wrap items-center gap-2">
			<span data-try-wrong class="min-w-40 flex-1 text-p-base text-ink-gray-9">
				Change what it got wrong, then try it again.
			</span>
			<Button
				v-if="rules"
				data-change-rules
				variant="ghost"
				label="Change rules"
				:disabled="!!busy"
				@click="emit('change-rules')"
			/>
			<Button
				data-run-again
				variant="solid"
				iconLeft="rotate-cw"
				label="Run again"
				:loading="busy === 'again'"
				@click="runAgain"
			/>
		</div>
		<div v-else class="flex flex-wrap items-center gap-2">
			<span class="flex-1 text-p-base text-ink-gray-9">Is this how you would do it?</span>
			<Button
				data-mark-wrong
				label="Wrong"
				variant="subtle"
				:disabled="!!busy"
				@click="mark('wrong')"
			/>
			<Button
				data-mark-right
				label="Right"
				variant="subtle"
				:disabled="!!busy || !loaded"
				@click="mark('right')"
			/>
		</div>
	</div>
</template>

<script setup>
// Right or Wrong for one try of a routine, then "Switch it on?" after Right. A try changes and
// sends nothing; the server keeps the mark for the routine version that was tried. Right lets the
// routine act with no question, so before it this shows what the try would do: its record next to
// the person's own latest one, and the mail it would send in full (only for her own routine and try).
import { ref, watch } from "vue";
import { Button, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";

const props = defineProps({
	routine: { type: String, required: true },
	run: { type: String, required: true },
	// the try found nothing to act on: Right proves little, so say so
	empty: { type: Boolean, default: false },
	// the host can open the agent's rules (the agent panel): Wrong then offers Change rules
	rules: { type: Boolean, default: false },
});
// done: Keep it off or Switch on was pressed; the host closes and reads the routine again.
// tried: Run again started a new try (its RunDTO), shown in place of this one.
// change-rules: open the agent's rules, as Wrong in the old practice did.
const emit = defineEmits(["done", "tried", "change-rules"]);

const NONE = { compare: [], yours_ref: "", would_send: null };
const verdict = ref("");
const isOn = ref(false);
const busy = ref("");
const detail = ref(NONE);
// Right lets the routine act with no question: it waits until what the try would do is shown.
const loaded = ref(false);
const failed = ref(false);

// "Would send to <to>: <subject>", on one line.
const wouldSendHead = (w) =>
	`Would send${w.to ? ` to ${w.to}` : ""}${w.subject ? `: ${w.subject}` : ""}`;

async function loadDetail() {
	const asked = props.run;
	failed.value = false;
	try {
		const res = await api.getTryDetail(props.routine, asked);
		if (asked !== props.run) return;
		detail.value = { ...NONE, ...(res || {}) };
		loaded.value = true;
	} catch {
		if (asked === props.run) failed.value = true;
	}
}
watch(
	() => props.run,
	() => {
		verdict.value = "";
		isOn.value = false;
		detail.value = NONE;
		loaded.value = false;
		loadDetail();
	},
	{ immediate: true }
);

async function mark(v) {
	busy.value = v;
	try {
		const res = await api.markTry(props.routine, props.run, v);
		verdict.value = v;
		isOn.value = !!res?.enabled;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function runAgain() {
	busy.value = "again";
	try {
		emit("tried", await api.tryRoutine(props.routine));
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

async function switchOn() {
	busy.value = "on";
	try {
		const res = await api.setRoutineEnabled(props.routine, true);
		// a draft's routine is only put in what starts at go live
		if (res?.practice) toast.success("It starts when the agent goes live.");
		else if (!res?.enabled) {
			toast.error(res?.watch?.text || "Could not switch it on. Try again.");
			return;
		} else toast.success("Switched on.");
		emit("done");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}
</script>
