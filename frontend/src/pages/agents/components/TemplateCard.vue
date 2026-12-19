<template>
	<div
		class="flex cursor-pointer flex-col gap-3 rounded-xl border border-outline-gray-1 bg-surface-white p-4 hover:border-outline-gray-3"
		role="link"
		tabindex="0"
		:data-template-card="template.name"
		@click="emit('open', template)"
		@keydown.enter="emit('open', template)"
	>
		<div class="flex items-start gap-3">
			<AgentAvatar :avatar="avatar" size="lg" />
			<div class="min-w-0 flex-1">
				<div class="truncate text-base font-semibold text-ink-gray-9" data-name>
					{{ template.template_name }}
				</div>
				<div class="truncate text-p-sm text-ink-gray-6" data-maker>
					{{ makerLine(template) }}
				</div>
			</div>
			<!-- the buttons stop the click, so the card does not open under them -->
			<div class="flex shrink-0 items-center gap-1" @click.stop @keydown.enter.stop>
				<Dropdown v-if="menu.length" placement="right" :options="menu">
					<Button variant="ghost" icon="more-horizontal" label="More" data-more />
				</Dropdown>
				<Button
					label="Use"
					data-use
					class="!rounded-full"
					@click="emit('use', template)"
				/>
			</div>
		</div>
		<p class="line-clamp-2 min-h-[2.5rem] text-p-base text-ink-gray-8" data-job>
			{{ template.summary }}
		</p>
		<div v-if="meta" class="text-p-sm text-ink-gray-6" data-meta>{{ meta }}</div>
	</div>
</template>

<script setup>
// One card of the Templates grid: the agent's face, name, who made it, Use, the job and what it brings.
// Use makes a new agent from it; a click anywhere else opens the detail page. Your own cards also
// get a menu: Share, Edit name, Delete.
import { computed } from "vue";
import { Button, Dropdown } from "frappe-ui";
import { DEFAULT_AVATAR_COLOR } from "@/lib/agentAvatar";
import { makerLine, metaLine } from "@/lib/templateCards";
import AgentAvatar from "./AgentAvatar.vue";

const props = defineProps({ template: { type: Object, required: true } });
const emit = defineEmits(["open", "use", "share", "rename", "delete", "remove"]);

const avatar = computed(() => ({
	shape: props.template.avatar?.shape || "circle",
	color: props.template.avatar?.color || DEFAULT_AVATAR_COLOR,
}));
const meta = computed(() => metaLine(props.template));
// Yours: Share, Edit name, Delete. A Jarvis admin (may_remove, the server's own answer) can take
// down one that is not theirs.
const menu = computed(() => {
	const t = props.template;
	if (t.mine)
		return [
			{ label: "Share", icon: "users", onClick: () => emit("share", t) },
			{ label: "Edit name", icon: "edit-2", onClick: () => emit("rename", t) },
			{ label: "Delete", icon: "trash-2", theme: "red", onClick: () => emit("delete", t) },
		];
	return t.may_remove
		? [{ label: "Remove", icon: "trash-2", theme: "red", onClick: () => emit("remove", t) }]
		: [];
});
</script>
