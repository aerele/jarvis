<template>
	<div
		class="group mx-2 my-[1.5px] flex h-7.5 cursor-pointer items-center rounded px-2 text-sm text-ink-gray-8"
		:class="active ? 'bg-surface-selected shadow-sm' : 'hover:bg-surface-gray-2'"
		@click="open"
	>
		<!-- inline rename: the row body swaps to an input (parity with today) -->
		<input
			v-if="renaming"
			ref="renameEl"
			v-model="renameText"
			class="h-6 w-full rounded border border-outline-gray-2 bg-surface-white px-1 text-sm text-ink-gray-8 focus:border-outline-gray-3 focus:outline-none focus:ring-0"
			@click.stop
			@keydown.enter.stop.prevent="commitRename"
			@keydown.esc.stop.prevent="cancelRename"
			@blur="commitRename"
		/>
		<template v-else>
			<FeatherIcon
				v-if="conv.starred"
				name="star"
				class="mr-1.5 size-3 shrink-0 text-ink-gray-5"
			/>
			<span class="flex-1 truncate">{{ conv.title || "New chat" }}</span>
			<FeatherIcon
				v-if="conv.shared_count > 0"
				name="users"
				class="ml-1 size-3 shrink-0 text-ink-gray-5"
				role="img"
				:aria-label="__('Shared with {0} people', [conv.shared_count])"
			/>
			<span
				v-if="activity"
				class="ml-1.5 size-1.5 shrink-0 rounded-full"
				:class="[
					activity.pulse ? 'animate-pulse' : '',
					activity.state === 'recovering' ? 'bg-amber-500' : 'bg-blue-500',
				]"
				role="img"
				:title="activity.label + '…'"
				:aria-label="activity.label"
			/>
			<!-- unread: a finished reply the user hasn't opened yet (global
			     notifier marks, opening clears) — solid + slightly larger, so it
			     reads distinctly from the pulsing streaming dot above -->
			<span
				v-else-if="store.unreadConvs.has(conv.name)"
				class="ml-1.5 size-2 shrink-0 rounded-full bg-blue-500"
				title="New reply"
			/>
			<Dropdown :options="menuOptions" placement="right" @update:open="formatsOpen = false">
				<template #trigger>
					<Button
						variant="ghost"
						icon="more-horizontal"
						class="conversation-more !h-5 !w-5 opacity-0 group-hover:opacity-100 focus-visible:!opacity-100"
						:label="__('Options for {0}', [conv.title || __('chat')])"
						@click.stop
					/>
				</template>
			</Dropdown>
		</template>
	</div>
</template>

<script setup>
// Recent-chats row (DESIGN-V3 §3.4): hover ⋯ menu (Star/Rename/Delete),
// inline rename, streaming + unread dots; click navigates to /c/:id.
import { ref, computed, nextTick, h, defineComponent } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Button, Dropdown, FeatherIcon, confirmDialog } from "frappe-ui";
import { useShellStore } from "@/stores/shell";
import { escapeHtml } from "@/lib/errors";
import { useConversationExport } from "@/composables/useConversationExport";
import { openChatShare } from "@/composables/useChatSharing";
import { __ } from "@/lib/i18n";

const props = defineProps({
	conv: { type: Object, required: true }, // {name, title, starred, last_active_at}
});

const store = useShellStore();
const route = useRoute();
const router = useRouter();
const { downloadMenuOption } = useConversationExport(() => props.conv.name);

const activity = computed(() => store.conversationIndicator(props.conv.name));

const active = computed(() => store.currentConvId === props.conv.name && !!route.meta.chat);

function open() {
	if (renaming.value) return;
	router.push("/c/" + props.conv.name);
}

// ---- inline rename ----------------------------------------------------------
const renaming = ref(false);
const renameText = ref("");
const renameEl = ref(null);

function startRename() {
	renaming.value = true;
	renameText.value = props.conv.title || "";
	nextTick(() => {
		renameEl.value?.focus();
		renameEl.value?.select();
	});
}
function cancelRename() {
	renaming.value = false;
}
function commitRename() {
	if (!renaming.value) return;
	renaming.value = false; // clear first - Enter also fires blur
	const t = renameText.value.trim();
	if (!t || t === (props.conv.title || "")) return;
	store.renameConversation(props.conv.name, t);
}

// ---- ⋯ menu -----------------------------------------------------------------
const formatsOpen = ref(false);
// Keep revealed formats inside this popup. The pinned library's portaled
// submenu cannot escape its parent's focus trap with keyboard or touch.
// The pinned full-row slot renderer creates an anonymous component on every
// update; a stable component preserves this disclosure's focus and handlers.
const DownloadDisclosure = defineComponent({
	name: "ConversationDownloadDisclosure",
	setup: () => () =>
		h(
			"button",
			{
				type: "button",
				class: "flex h-7 w-full items-center gap-2 rounded px-2 text-sm text-ink-gray-7 outline-none focus:bg-surface-gray-2 data-[highlighted]:bg-surface-gray-2",
				"aria-expanded": formatsOpen.value,
			},
			[
				h(FeatherIcon, { name: "download", class: "size-4", "aria-hidden": true }),
				h("span", { class: "flex-1 text-left" }, downloadMenuOption.value.label),
				h(FeatherIcon, {
					name: formatsOpen.value ? "chevron-up" : "chevron-down",
					class: "size-4",
					"aria-hidden": true,
				}),
			]
		),
});
const inlineDownloadOption = computed(() => {
	const option = { ...downloadMenuOption.value };
	delete option.submenu;
	return {
		...option,
		component: DownloadDisclosure,
		onClick: (event) => {
			event.preventDefault();
			formatsOpen.value = !formatsOpen.value;
		},
	};
});
const menuOptions = computed(() => [
	{
		label: props.conv.starred ? "Unstar" : "Star",
		icon: "star",
		onClick: () => store.toggleStar(props.conv.name),
	},
	{ label: "Rename", icon: "edit-3", onClick: startRename },
	...(!props.conv.file_box &&
	!props.conv.whatsapp_assistant &&
	props.conv.origin_page !== "dashboards"
		? [
				{
					label: __("Share…"),
					icon: "users",
					onClick: () => openChatShare(props.conv.name, props.conv.title),
				},
		  ]
		: []),
	inlineDownloadOption.value,
	...(formatsOpen.value
		? downloadMenuOption.value.submenu.map((option) => ({
				...option,
				slots: { label: ({ item }) => h("span", { class: "pl-4" }, item.label) },
		  }))
		: []),
	{ label: "Delete", icon: "trash-2", theme: "red", onClick: confirmDelete },
]);

function confirmDelete() {
	confirmDialog({
		title: "Delete chat?",
		message: `Delete "${escapeHtml(props.conv.title || "this chat")}"? This can't be undone.`,
		onConfirm: ({ hideDialog }) => {
			store.archiveConversation(props.conv.name);
			hideDialog();
		},
	});
}
</script>

<style scoped>
@media (hover: none) {
	:deep(.conversation-more) {
		opacity: 1;
	}
}
</style>
