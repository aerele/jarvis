<template>
	<div class="flex flex-col gap-4" data-step="start">
		<p class="text-p-base text-ink-gray-7">
			Start from a ready-made job, or from scratch.
		</p>
		<div class="flex flex-col gap-2" role="group" aria-label="Start from">
			<button
				v-for="t in top"
				:key="t.template"
				type="button"
				class="choice"
				data-start="template"
				:disabled="busy"
				@click="emit('pick', t)"
			>
				<div class="min-w-0 flex-1">
					<div class="text-base font-medium text-ink-gray-9">{{ t.title || t.name }}</div>
					<div v-if="t.description || t.summary" class="text-p-sm text-ink-gray-7">
						{{ t.description || t.summary }}
					</div>
				</div>
			</button>
			<Button
				class="self-start"
				variant="ghost"
				label="Browse all templates"
				data-browse-templates
				@click="emit('browse')"
			/>
			<button type="button" class="choice" data-start="scratch" :disabled="busy" @click="emit('scratch')">
				<div class="min-w-0 flex-1">
					<div class="text-base font-medium text-ink-gray-9">Start from scratch</div>
					<div class="text-p-sm text-ink-gray-7">Tell us about you and your day, step by step.</div>
				</div>
			</button>
		</div>
	</div>
</template>

<script setup>
// The first screen of New agent: the top three templates, a link to all of them, and Start from
// scratch, which goes on into step 1.
import { computed } from "vue";
import { Button } from "frappe-ui";

const props = defineProps({ offers: { type: Object, default: null }, busy: Boolean });
const emit = defineEmits(["pick", "scratch", "browse"]);
const top = computed(() => ((props.offers && props.offers.templates) || []).slice(0, 3));
</script>

<style scoped>
.choice {
	display: flex;
	align-items: center;
	gap: 12px;
	text-align: left;
	padding: 14px 16px;
	border-radius: 12px;
	background: var(--surface-gray-2, #f3f3f3);
}
</style>
