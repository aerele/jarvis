<template>
	<div
		ref="root"
		data-agent-greeting
		class="mx-auto flex max-w-xl flex-col items-center gap-3 px-4 py-10 text-center"
	>
		<AgentAvatar ref="face" :avatar="avatar || {}" size="lg" />
		<h2 class="text-xl font-medium text-ink-gray-9">
			Hello. I am {{ name || "your agent" }}.
		</h2>
		<p v-if="job" class="text-p-base text-ink-gray-6">{{ job }}</p>
		<div v-if="!locked" class="mt-2 flex flex-wrap justify-center gap-2">
			<Button v-for="s in SUGGESTIONS" :key="s" :label="s" @click="emit('pick', s)" />
		</div>
	</div>
</template>

<script setup>
// The first thing in an empty agent thread. Static: no backend call, no model. The three
// suggestions put a sentence in the composer; the person sends it.
import { onMounted, ref } from "vue";
import { Button } from "frappe-ui";
import { takeHandoff } from "@/lib/agentWarmup";
import AgentAvatar from "@/pages/agents/components/AgentAvatar.vue";

defineProps({
	avatar: { type: Object, default: null },
	name: { type: String, default: "" },
	// the first sentence of the agent's brief, 140 characters at most
	job: { type: String, default: "" },
	// the person can no longer use the agent: nothing to suggest
	locked: { type: Boolean, default: false },
});
const emit = defineEmits(["pick"]);

// Right after the warm-up's ready screen: its big face shrinks into this one (~400 ms) and the
// text fades in. Reduced motion: only the fade.
const root = ref(null);
const face = ref(null);
onMounted(() => {
	const from = takeHandoff();
	const el = face.value?.$el;
	if (!from || !el?.animate) return;
	const opts = { duration: 400, easing: "ease", fill: "backwards" };
	const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
	for (const child of root.value.children) {
		if (child !== el) child.animate([{ opacity: 0 }, { opacity: 1 }], opts);
	}
	const to = el.getBoundingClientRect();
	if (reduce || !to.width) return;
	const dx = from.left + from.width / 2 - (to.left + to.width / 2);
	const dy = from.top + from.height / 2 - (to.top + to.height / 2);
	const k = from.width / to.width;
	el.animate(
		[{ transform: `translate(${dx}px, ${dy}px) scale(${k})` }, { transform: "none" }],
		opts
	);
});

const SUGGESTIONS = [
	"What can you do for me?",
	"Show me what needs my attention.",
	"Help me add a routine to this agent.",
];
</script>
