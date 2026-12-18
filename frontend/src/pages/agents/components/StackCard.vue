<template>
	<article
		:data-stack-card="stack.name"
		class="flex min-w-0 flex-col gap-2 rounded-[14px] border border-outline-gray-1 bg-surface-white p-4 transition-colors"
		:class="
			stack.unavailable
				? 'opacity-50 select-none'
				: 'cursor-pointer hover:border-outline-gray-2'
		"
		:role="stack.unavailable ? undefined : 'button'"
		:tabindex="stack.unavailable ? undefined : 0"
		@click="!stack.unavailable && emit('open', stack)"
		@keydown.enter="!stack.unavailable && emit('open', stack)"
	>
		<div class="flex min-w-0 items-center justify-between gap-3">
			<div class="flex min-w-0 flex-1 items-center gap-3">
				<div
					class="flex size-9 shrink-0 items-center justify-center rounded-[9px] border border-outline-gray-1 bg-surface-gray-1"
					aria-hidden="true"
				>
					<FeatherIcon name="layers" class="size-4 text-ink-gray-7" />
				</div>
				<div class="min-w-0 flex-1">
					<h3 class="truncate text-base font-medium text-ink-gray-9">
						{{ stack.stack_name }}
					</h3>
					<div class="mt-0.5 flex flex-wrap items-center gap-1.5">
						<Badge
							v-if="stack.aerele"
							variant="subtle"
							size="sm"
							theme="gray"
							label="Ready-made"
						/>
						<span v-if="stack.version" class="text-p-sm text-ink-gray-6">
							{{ stack.version }}
						</span>
					</div>
				</div>
			</div>
			<Badge
				v-if="added"
				class="shrink-0"
				variant="subtle"
				theme="green"
				size="md"
				label="Added"
			>
				<template #prefix><FeatherIcon name="check" class="size-3.5" /></template>
			</Badge>
		</div>
		<p
			v-if="stack.description"
			class="m-0 line-clamp-2 text-p-sm text-ink-gray-6"
		>
			{{ stack.description }}
		</p>
		<p class="m-0 text-p-sm text-ink-gray-6">
			{{ facts }}
		</p>
		<p v-if="stack.unavailable" data-unavailable class="m-0 text-p-sm text-ink-gray-7">
			{{ stack.unavailable }}
		</p>
	</article>
</template>

<script setup>
// One stack in the Browse stacks grid. Copies ConnectorCard: icon tile, name, badge, a
// two-line description. The whole card opens the detail; "Added" shows once the agent has the stack.
import { computed } from "vue";
import { Badge, FeatherIcon } from "frappe-ui";

const props = defineProps({
	stack: { type: Object, required: true },
	added: { type: Boolean, default: false },
});
const emit = defineEmits(["open"]);

const facts = computed(() => {
	const n = props.stack.skill_count || 0;
	const parts = [`${n} ${n === 1 ? "skill" : "skills"}`];
	const apps = props.stack.apps || [];
	if (apps.length) parts.push(`Needs ${apps.join(", ")}`);
	return parts.join(" · ");
});
</script>
