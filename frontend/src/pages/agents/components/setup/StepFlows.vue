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
					<div class="flex flex-col">
						<template v-for="(s, i) in timeline.states" :key="s">
							<div v-if="i > 0" class="flex items-stretch gap-4">
								<span class="ml-[5px] w-0.5 shrink-0 bg-outline-gray-2" />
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
										</div>
										<Badge v-if="kind(t) === 'chat'" theme="orange" label="Chat only" />
										<Badge
											v-else-if="kind(t) === 'fixed'"
											theme="gray"
											:label="`Only ${t.approver || t.who}`"
										/>
										<template v-else>
											<Badge
												:theme="t.agent_may === 'prepare' ? 'green' : 'gray'"
												:label="BADGE[t.agent_may] || 'Agent never'"
											/>
											<Select
												class="w-36"
												size="sm"
												:options="MAY"
												:modelValue="t.agent_may"
												:disabled="busy"
												@update:modelValue="(v) => change(t, v)"
											/>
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
// has ONE badge: green "Agent prepares" (with a chooser), grey "Only <approver>" (fixed), or orange
// "Chat only" (Jarvis has no step for it yet, fixed). A change is saved at once.
import { computed, ref } from "vue";
import { Badge, Select, Tabs } from "frappe-ui";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["change"]);

const MAY = [
	{ label: "Prepare it", value: "prepare" },
	{ label: "Ask first", value: "ask" },
	{ label: "Never do this", value: "never" },
];
const BADGE = { prepare: "Agent prepares", ask: "Asks you first" };

const tab = ref(0);
const parts = computed(() => (props.setup.parts || []).filter((p) => p.included));
const part = computed(() => parts.value[Math.min(tab.value, parts.value.length - 1)] || null);

const kind = (t) => {
	if (t.readiness && t.readiness !== "ready") return "chat";
	if (t.agent_may === "never" && t.approver) return "fixed";
	return "choose";
};
const note = (t) => {
	const extra = t.condition || (t.approver && kind(t) !== "fixed" ? `${t.approver} approves` : "");
	return [t.who || "You", extra].filter(Boolean).join(" · ");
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

function change(t, v) {
	if (v === t.agent_may) return;
	emit(
		"change",
		part.value.work_part,
		part.value.transitions.map((x) => ({
			key: x.key,
			agent_may: x.key === t.key ? v : x.agent_may,
			approver: x.approver,
			condition: x.condition,
		}))
	);
}
</script>
