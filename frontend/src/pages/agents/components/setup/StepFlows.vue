<template>
	<div class="flex flex-col gap-4" data-step="flows">
		<p v-if="!parts.length" class="text-p-base text-ink-gray-7">
			No work is picked. Go back and pick at least one.
		</p>
		<Tabs v-else v-model="tab" :tabs="parts.map((p) => ({ label: p.doctype || p.title }))">
			<template #tab-panel="{ tab: t }">
				<div v-if="part" class="flex flex-col gap-3 pt-4" :data-flow="part.doctype">
					<p class="text-p-base text-ink-gray-7">
						This is how a {{ part.doctype || part.title }} moves in your company today. Your
						agent can help with the steps that are yours.
					</p>
					<p v-if="!(part.transitions || []).length" class="text-p-base text-ink-gray-7" data-no-steps>
						Jarvis found no steps for {{ part.doctype || part.title }} yet. Your agent can help with it in
						chat.
					</p>
					<div v-else class="flex flex-col">
						<template v-for="(s, i) in timeline.states" :key="s">
							<div v-if="i > 0" class="flex items-stretch gap-4">
								<span class="ml-[5px] w-0.5 shrink-0 bg-surface-gray-3" />
								<div class="flex min-w-0 flex-1 flex-col gap-2">
									<div
										v-for="t in timeline.into[s]"
										:key="t.key"
										class="my-1 flex items-center gap-3 rounded-lg bg-surface-gray-2 px-3 py-2.5"
										:data-transition="t.key"
									>
										<div class="min-w-0 flex-1">
											<div class="text-base text-ink-gray-9">{{ t.action }}</div>
											<div class="text-p-sm text-ink-gray-7">{{ note(t) }}</div>
											<div
												v-if="needsApprover(t)"
												class="mt-2 flex flex-col gap-1"
												data-approver
												@focusin="people.prime()"
												@click="people.prime()"
											>
												<span class="text-p-sm text-ink-gray-7">Approved by</span>
												<Autocomplete
													class="w-64"
													placeholder="Pick a person"
													:options="approverOptions(t)"
													:modelValue="approverValue(t)"
													@update:query="people.onQuery"
													@update:modelValue="(o) => o && o.value !== t.approver && change(t, t.agent_may, o.value)"
												/>
											</div>
										</div>
										<Badge v-if="kind(t) === 'chat'" theme="orange" label="Chat only" />
										<Badge
											v-else-if="kind(t) === 'fixed'"
											theme="gray"
											:label="`Only ${t.approver_label || t.approver || t.who}`"
										/>
										<template v-else>
											<Dropdown :options="menu(t)" placement="right">
												<template #default>
													<button
														type="button"
														class="flex items-center gap-1 disabled:opacity-50"
														:disabled="busy"
														:data-chooser="t.key"
														:aria-label="`${t.action}: ${BADGE[t.agent_may] || 'Never'}`"
													>
														<Badge
															:theme="t.agent_may === 'prepare' ? 'green' : 'gray'"
															:label="BADGE[t.agent_may] || 'Never'"
														/>
														<FeatherIcon name="chevron-down" class="size-3.5 text-ink-gray-6" />
													</button>
												</template>
											</Dropdown>
										</template>
									</div>
								</div>
							</div>
							<div class="flex h-8 items-center gap-3" data-state>
								<span
									class="ml-[1px] size-3 shrink-0 rounded-full border-2 bg-surface-white"
									:class="i === timeline.states.length - 1 ? 'border-outline-gray-3' : 'border-ink-gray-9'"
								/>
								<span class="text-base font-medium text-ink-gray-9">{{ s }}</span>
							</div>
						</template>
					</div>
					<p v-if="foot" class="text-p-sm text-ink-gray-7" data-footnote>{{ foot }}</p>
				</div>
			</template>
		</Tabs>
	</div>
</template>

<script setup>
// Step 3, Your workflows: one tab per included DocType, a timeline of its states. Each transition
// has ONE badge: green "Agent prepares" (the badge is the chooser: a Dropdown), grey "Only <approver>" (fixed), or orange
// "Chat only" (Jarvis has no step for it yet, fixed). A step the agent prepares or asks about also
// shows "Approved by". A change is saved at once.
import { computed, ref } from "vue";
import { Autocomplete, Badge, Dropdown, FeatherIcon, Tabs } from "frappe-ui";
import { searchApprovers } from "@/api/agentCreation";
import { useLinkSearch } from "@/composables/useLinkSearch";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["change"]);

const MAY = [
	{ label: "Agent prepares", value: "prepare" },
	{ label: "Ask me first", value: "ask" },
	{ label: "Never", value: "never" },
];
const BADGE = { prepare: "Agent prepares", ask: "Ask me first", never: "Never" };
const menu = (t) => MAY.map((o) => ({ label: o.label, onClick: () => change(t, o.value) }));

// A step the agent prepares or asks about needs a person who approves it. Her own name is already
// there when the step is hers; she can pick someone else (the search lists the people she may name).
const needsApprover = (t) => kind(t) !== "fixed" && ["prepare", "ask"].includes(t.agent_may);
const people = useLinkSearch((q) => searchApprovers(q), { debounceMs: 200 });
const approverValue = (t) =>
	t.approver ? { label: t.approver_label || t.approver, value: t.approver } : null;
function approverOptions(t) {
	const found = people.options.value.map((u) => ({
		value: u.name,
		label: u.full_name || u.name,
	}));
	const now = approverValue(t);
	return now && !found.some((o) => o.value === now.value) ? [now, ...found] : found;
}

const tab = ref(0);
const parts = computed(() => (props.setup.parts || []).filter((p) => p.included));
const part = computed(() => parts.value[Math.min(tab.value, parts.value.length - 1)] || null);

const kind = (t) => {
	if (t.readiness && t.readiness !== "ready") return "chat";
	if (t.agent_may === "never" && t.approver) return "fixed";
	return "choose";
};
const note = (t) => {
	return [t.who || "You", t.condition].filter(Boolean).join(" · ");
};

// States in the order they first appear; a step goes before the state it leads to. A step that
// leads to an earlier (or the same) state is a back-step: it goes in the footnote.
const timeline = computed(() => {
	const ts = (part.value && part.value.transitions) || [];
	const states = [];
	ts.forEach((t) => [t.state, t.next_state].forEach((s) => s && !states.includes(s) && states.push(s)));
	const into = {};
	const back = [];
	ts.forEach((t) => {
		if (states.indexOf(t.next_state) > states.indexOf(t.state)) (into[t.next_state] ||= []).push(t);
		else back.push(t);
	});
	return { states, into, back };
});
const foot = computed(() => {
	const back = timeline.value.back;
	if (!back.length) return "";
	const dt = part.value.doctype || part.value.title;
	const to = [...new Set(back.map((t) => t.next_state))].join(" or ");
	const who = [...new Set(back.map((t) => t.who).filter(Boolean))].join(" or ") || "Someone";
	return `${who} can also send a ${dt} back to ${to}. Your agent never does that.`;
});

function change(t, v, approver) {
	if (v === t.agent_may && approver === undefined) return;
	emit(
		"change",
		part.value.work_part,
		part.value.transitions.map((x) => ({
			key: x.key,
			agent_may: x.key === t.key ? v : x.agent_may,
			approver: x.key === t.key && approver !== undefined ? approver : x.approver,
			condition: x.condition,
		}))
	);
}
</script>
