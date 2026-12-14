<template>
	<div class="flex flex-col gap-4" data-step="match">
		<div v-if="agents.length" class="rounded-xl bg-surface-gray-2 p-4" data-have>
			<div class="mb-2 text-base font-medium text-ink-gray-9">You already have</div>
			<div v-for="a in agents" :key="a.agent" class="text-p-base text-ink-gray-8">
				{{ a.agent_name }}
				<span class="text-ink-gray-6">({{ (a.doctypes || []).join(", ") }})</span>
			</div>
		</div>
		<div class="flex flex-col gap-2">
			<div class="text-base font-medium text-ink-gray-9">Start from a template</div>
			<div v-for="t in templates" :key="t.template" class="flex items-center gap-3">
				<Button
					class="!justify-start"
					:variant="pick === key(t) ? 'subtle' : 'outline'"
					:label="t.name || t.template"
					@click="pick = key(t)"
				/>
			</div>
			<Button
				class="!justify-start"
				:variant="pick === '' ? 'subtle' : 'outline'"
				label="Start blank"
				@click="pick = ''"
			/>
		</div>
		<div><Button variant="solid" label="Next" :loading="busy" @click="emit('choose', pick)" /></div>
	</div>
</template>

<script setup>
import { computed, ref } from "vue";
import { Button } from "frappe-ui";

const props = defineProps({
	setup: { type: Object, required: true },
	offers: { type: Object, default: null },
	busy: Boolean,
});
const emit = defineEmits(["choose"]);

const agents = computed(() => (props.offers && props.offers.agents) || []);
const templates = computed(() => (props.offers && props.offers.templates) || []);
const key = (t) => t.template;
const pick = ref(props.setup.template || "");
</script>
