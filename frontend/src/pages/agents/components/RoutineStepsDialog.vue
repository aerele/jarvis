<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: routine ? routine.title : 'Steps', size: 'xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<p v-if="!steps.length" data-steps-empty class="text-p-base text-ink-gray-7">
				This routine has no steps yet.
			</p>
			<div v-else class="divide-y rounded-lg border">
				<div
					v-for="(s, i) in steps"
					:key="s.step_no"
					class="flex flex-col gap-1 px-3 py-2.5"
					:data-step="s.step_no"
				>
					<div class="text-base text-ink-gray-8">
						{{ i + 1 }}. {{ s.words || s.label }}
					</div>
					<div v-if="s.calc" data-calc class="mt-1 rounded bg-surface-gray-1 p-3">
						<div class="text-base font-medium text-ink-gray-8">{{ s.calc.name }}</div>
						<p class="mt-0.5 text-p-sm text-ink-gray-7">{{ s.calc.sentence }}</p>
						<ul
							v-if="s.calc.settings.length"
							data-calc-settings
							class="mt-1 text-p-sm text-ink-gray-7"
						>
							<li v-for="x in s.calc.settings" :key="x.label">
								{{ x.label }}: {{ x.value }}
							</li>
						</ul>
						<p
							v-if="s.calc.example"
							data-calc-example
							class="mt-1 text-p-sm text-ink-gray-6"
						>
							Example: {{ s.calc.example }}
						</p>
					</div>
				</div>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// STEP-7: what a routine does, step by step, in the plain words the server made (`words`, from
// step_words.py). A calculation step also shows its card: name, sentence, number settings and one
// worked example (U15). Read only: Jarvis changes steps in the chat.
import { computed } from "vue";
import { Dialog } from "frappe-ui";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	routine: { type: Object, default: null },
});
const emit = defineEmits(["update:modelValue"]);

const steps = computed(() => (props.routine && props.routine.steps) || []);
</script>
