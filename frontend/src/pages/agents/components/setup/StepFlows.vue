<template>
	<div class="flex flex-col gap-4" data-step="flows">
		<p v-if="!parts.length" class="text-p-base text-ink-gray-7">
			No work is picked. Go back and pick at least one.
		</p>
		<template v-else>
			<p class="text-p-base text-ink-gray-8" data-rule>
				Your agent works only on steps marked
				<span
					class="rounded-full bg-surface-gray-7 px-2 py-0.5 text-p-sm font-medium text-ink-white"
					>You</span
				>.
			</p>
			<div class="flex flex-col" :class="many ? 'border-t border-outline-gray-1' : ''">
				<section
					v-for="p in parts"
					:key="p.work_part"
					:class="many ? 'border-b border-outline-gray-1 py-3' : ''"
					:data-flow="p.doctype"
				>
					<button
						v-if="many"
						type="button"
						class="flex w-full items-center gap-3 text-left"
						:aria-expanded="isOpen(p)"
						:data-toggle="p.doctype"
						@click="toggle(p)"
					>
						<FeatherIcon
							:name="isOpen(p) ? 'chevron-down' : 'chevron-right'"
							class="size-4 shrink-0 text-ink-gray-6"
						/>
						<span
							class="min-w-0 flex-1 text-lg font-semibold"
							:class="mySteps(p).length ? 'text-ink-gray-9' : 'text-ink-gray-5'"
						>
							{{ name(p) }}
						</span>
						<span
							class="hidden text-p-sm sm:inline"
							:class="mySteps(p).length ? 'text-ink-gray-7' : 'text-ink-gray-5'"
							data-summary
						>
							{{ summary(p) }}
						</span>
					</button>
					<h3 v-else class="text-lg font-semibold text-ink-gray-9">{{ name(p) }}</h3>
					<div
						v-if="many"
						class="mt-1 pl-7 text-p-sm sm:hidden"
						:class="mySteps(p).length ? 'text-ink-gray-7' : 'text-ink-gray-5'"
					>
						{{ summary(p) }}
					</div>

					<div v-if="!many || isOpen(p)" :class="many ? 'pl-8 pt-3' : 'pt-3'">
						<p
							v-if="!steps(p).length"
							class="text-p-base text-ink-gray-7"
							data-no-steps
						>
							Jarvis found no steps for {{ name(p) }} yet. Your agent can help with
							it in chat.
						</p>
						<ol v-else class="flex flex-col">
							<li
								v-for="(r, i) in rows(p)"
								:key="r.key"
								class="relative grid grid-cols-[1.25rem_minmax(0,1fr)] items-start gap-x-3 gap-y-2 py-2.5 sm:grid-cols-[1.25rem_minmax(0,1fr)_13rem]"
								:data-transition="r.t ? r.t.key : null"
								:data-end="r.end ? '' : null"
							>
								<span
									v-if="i < rows(p).length - 1"
									class="absolute bottom-[-10px] left-[9px] top-[34px] w-px bg-surface-gray-3"
									aria-hidden="true"
								/>
								<span
									class="mt-[3px] flex size-5 shrink-0 items-center justify-center"
									aria-hidden="true"
								>
									<span
										v-if="r.end"
										class="flex size-5 items-center justify-center rounded-full bg-surface-green-2"
									>
										<FeatherIcon
											name="check"
											class="size-3 text-ink-green-3"
										/>
									</span>
									<span
										v-else-if="r.t.mine"
										class="size-3 rounded-full bg-surface-gray-7"
										data-dot="you"
									/>
									<span
										v-else
										class="size-3 rounded-full border-2 border-outline-gray-4 bg-surface-white"
										data-dot="other"
									/>
								</span>
								<div class="min-w-0">
									<div class="flex flex-wrap items-center gap-2">
										<span class="text-base text-ink-gray-9">{{
											r.label
										}}</span>
										<span
											v-if="r.t && r.t.mine"
											class="rounded-full bg-surface-gray-7 px-2 py-0.5 text-p-sm font-medium text-ink-white"
											data-chip="you"
										>
											You
										</span>
										<span
											v-else-if="r.t && r.t.role"
											class="rounded-full border border-outline-gray-3 px-2 py-0.5 text-p-sm text-ink-gray-8"
											data-chip="role"
										>
											{{ r.t.role }}
										</span>
									</div>
									<div
										v-if="r.t && r.t.words"
										class="text-p-sm text-ink-gray-6"
										data-words
									>
										{{ r.t.words }}
									</div>
								</div>
								<div
									v-if="r.t && r.t.mine"
									class="col-start-2 sm:col-start-3 sm:row-start-1"
									:data-mine="r.t.key"
								>
									<Select
										class="w-full"
										size="sm"
										:options="MAY_OPTIONS"
										:modelValue="mayValue(r.t)"
										:disabled="busy"
										:aria-label="`${r.label}: ${mayLabel(r.t)}`"
										@update:modelValue="(v) => setMay(p, r.t, v)"
									/>
								</div>
								<label
									v-else-if="r.t && NOTIFY_ME"
									class="col-start-2 flex items-center gap-2 text-p-base text-ink-gray-8 sm:col-start-3 sm:row-start-1 sm:ml-auto"
									data-notify
								>
									Notify me
									<Switch :modelValue="false" :disabled="true" />
								</label>
							</li>
						</ol>

						<div v-if="prepared(p).length" class="pl-8 pt-2 text-p-base" data-approver>
							<div
								v-if="picking === p.work_part"
								class="flex flex-col gap-1"
								@focusin="people.prime()"
								@click="people.prime()"
							>
								<span class="text-p-sm text-ink-gray-7">Approved by</span>
								<Autocomplete
									class="w-64"
									placeholder="Pick a person"
									:options="approverOptions(p)"
									:modelValue="approverValue(p)"
									@update:query="people.onQuery"
									@update:modelValue="(o) => pick(p, o)"
								/>
							</div>
							<p
								v-else-if="needsApprover(p)"
								class="text-ink-red-3"
								data-approver-missing
							>
								Pick who approves {{ sentenceCase(p.doctype || p.title) }} drafts
								<button
									type="button"
									class="ml-1 underline underline-offset-2"
									data-pick
									@click="startPick(p)"
								>
									Pick a person
								</button>
							</p>
							<p v-else class="text-ink-gray-7" data-approver-line>
								{{ approverText(p) }}
								<span class="whitespace-nowrap"
									><span class="px-1">&middot;</span>
									<button
										type="button"
										class="text-ink-gray-9 underline underline-offset-2"
										data-change
										@click="startPick(p)"
									>
										Change
									</button></span
								>
							</p>
						</div>
					</div>
				</section>
			</div>
			<p class="text-p-sm text-ink-gray-7" data-footnote>
				Your agent never cancels or deletes.
			</p>
		</template>
	</div>
</template>

<script setup>
// Step 3, Your workflows (creation V3). One section per included DocType: its steps as a plain
// list. A step is "You" (dot filled, a Select: Tell me / Prepare for my OK) or someone else's
// (dot ring, their role). Under a document whose steps the agent prepares sits who approves them.
// "Notify me" for other people's steps needs a watcher that is not built yet: NOTIFY_ME stays off.
import { computed, ref, watch } from "vue";
import { Autocomplete, FeatherIcon, Select, Switch } from "frappe-ui";
import { searchApprovers } from "@/api/agentCreation";
import { session } from "@/data/session";
import { useLinkSearch } from "@/composables/useLinkSearch";
import {
	MAY_OPTIONS,
	mayLabel,
	mayValue,
	mySteps,
	needsApprover,
	preparedSteps,
	sentenceCase,
	visibleSteps,
} from "./steps";

const NOTIFY_ME = false;

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["change"]);

const parts = computed(() => (props.setup.parts || []).filter((p) => p.included));
const many = computed(() => parts.value.length > 1);
const name = (p) => p.title || p.doctype;
const steps = visibleSteps;
const prepared = preparedSteps;

// accordion: the first document is open when the page opens
const open = ref({});
const isOpen = (p) => (p.work_part in open.value ? open.value[p.work_part] : parts.value[0] === p);
const toggle = (p) => (open.value = { ...open.value, [p.work_part]: !isOpen(p) });

const summary = (p) => {
	const mine = mySteps(p);
	if (!mine.length) return "No steps for you";
	const modes = [...new Set(mine.map(mayLabel))].sort((a) =>
		a === "Prepare for my OK" ? -1 : 1
	);
	return `${mine.length} ${
		mine.length === 1 ? "step is" : "steps are"
	} yours \u00b7 ${modes.join(", ")}`;
};

// Forward steps in order, the end state they reach, then the back steps that are hers.
function rows(p) {
	const all = steps(p);
	const forward = all.filter((t) => !t.back);
	const out = forward.map((t) => ({ key: t.key, t, label: t.action }));
	if (forward.length) {
		const end = forward[forward.length - 1].next_state;
		out.push({ key: "end:" + end, end: true, label: end });
	}
	all.filter((t) => t.revise).forEach((t) =>
		out.push({ key: t.key, t, label: "Revise when rejected" })
	);
	return out;
}

// A step of hers that was never answered starts as "Tell me": "never" is not offered for her own steps.
const normalised = new Set();
watch(
	parts,
	(list) =>
		list.forEach((p) => {
			const stale = mySteps(p).filter((t) => t.agent_may === "never");
			const sig = p.work_part + stale.map((t) => t.key).join();
			if (!stale.length || normalised.has(sig)) return;
			normalised.add(sig);
			save(p, Object.fromEntries(stale.map((t) => [t.key, { agent_may: "ask" }])));
		}),
	{ immediate: true }
);

// -- who approves what the agent prepares ------------------------------------------------------
const picking = ref("");
let searchPart = "";
const people = useLinkSearch((q) => searchApprovers(q, searchPart), { debounceMs: 200 });
const me = computed(() => session.user);
const approverOf = (p) => prepared(p).find((t) => (t.approver || "").trim()) || {};
const approverValue = (p) => {
	const t = approverOf(p);
	return t.approver ? { label: t.approver_label || t.approver, value: t.approver } : null;
};
const approverText = (p) => {
	const t = approverOf(p);
	return t.approver === me.value
		? "You approve what it prepares"
		: `${t.approver_label || t.approver} approves`;
};
function approverOptions(p) {
	const found = people.options.value.map((u) => ({
		value: u.name,
		label: u.full_name || u.name,
	}));
	const now = approverValue(p);
	return now && !found.some((o) => o.value === now.value) ? [now, ...found] : found;
}
function startPick(p) {
	// the server narrows the list to people who hold a role that may do the step
	searchPart = p.work_part;
	people.reprime();
	picking.value = p.work_part;
}
function pick(p, o) {
	if (!o) return;
	picking.value = "";
	save(p, Object.fromEntries(prepared(p).map((t) => [t.key, { approver: o.value }])));
}

function setMay(p, t, v) {
	if (v === mayValue(t)) return;
	save(p, { [t.key]: { agent_may: v } });
}

// One change saves the part at once: every step keeps what it had, `edits` ({key: {...}}) go over it.
function save(p, edits) {
	emit(
		"change",
		p.work_part,
		p.transitions.map((x) => ({
			key: x.key,
			agent_may: (edits[x.key] || {}).agent_may || x.agent_may,
			approver: (edits[x.key] || {}).approver ?? x.approver,
			condition: x.condition,
		}))
	);
}
</script>
