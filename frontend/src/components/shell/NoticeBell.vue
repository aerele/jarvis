<template>
	<div v-if="on" class="relative flex flex-col">
		<Popover :placement="store.mobile ? 'bottom-start' : 'right-start'">
			<template #target="{ togglePopover, isOpen }">
				<SidebarLink
					data-testid="notice-bell"
					:label="__('Notifications')"
					icon="bell"
					class="mx-2 my-[1.5px] min-w-0 flex-1"
					:is-collapsed="isCollapsed"
					:aria-label="bellLabel"
					:aria-expanded="isOpen ? 'true' : 'false'"
					:on-click="() => toggle(togglePopover, isOpen)"
				>
					<template v-if="!isCollapsed && unread" #right>
						<Badge :label="countLabel" theme="red" variant="subtle" />
					</template>
				</SidebarLink>
			</template>
			<template #body="{ close }">
				<div
					role="dialog"
					tabindex="-1"
					@vue:mounted="({ el }) => focusPanel(el)"
					:aria-label="__('Notifications')"
					class="z-[60] mx-2 outline-none my-1 flex max-h-[min(480px,80vh)] w-[340px] max-w-[calc(100vw-24px)] flex-col rounded-lg bg-surface-modal border border-outline-gray-2 shadow-2xl"
				>
					<div class="flex items-center justify-between border-b px-3 py-2">
						<h2 class="text-base font-semibold text-ink-gray-9">
							{{ __("Notifications") }}
						</h2>
						<Button
							v-if="unread"
							variant="ghost"
							size="sm"
							:label="__('Mark all as read')"
							@click="readNotices()"
						/>
					</div>
					<div
						v-if="state === 'failed'"
						role="alert"
						class="flex items-center gap-2 px-3 py-2 text-p-sm text-ink-gray-6"
						:class="
							rows.length ? 'border-b' : 'flex-col justify-center py-8 text-center'
						"
					>
						<FeatherIcon
							v-if="!rows.length"
							name="alert-triangle"
							class="size-8 text-ink-gray-4"
						/>
						<span class="min-w-0 flex-1">{{
							rows.length
								? __("This list may be out of date.")
								: __("Notifications could not be loaded.")
						}}</span>
						<Button
							variant="subtle"
							size="sm"
							:label="__('Retry')"
							:loading="reading"
							@click="loadNotices()"
						/>
					</div>
					<p
						v-else-if="!rows.length"
						role="status"
						class="px-3 py-8 text-center text-p-sm text-ink-gray-5"
					>
						{{
							state === "loading"
								? __("Loading…")
								: __("Nothing is waiting for you.")
						}}
					</p>
					<ul v-if="rows.length" class="min-h-0 flex-1 overflow-y-auto p-1">
						<li v-for="row in rows" :key="row.name">
							<button
								class="jv-focus-ring flex w-full items-start gap-2 rounded px-2 py-2 text-left hover:bg-surface-gray-2"
								@click="open(row, close)"
							>
								<span
									class="mt-1.5 size-1.5 shrink-0 rounded-full"
									:class="row.read ? 'bg-transparent' : 'bg-surface-red-5'"
								/>
								<span class="min-w-0 flex-1">
									<span
										class="line-clamp-2 break-words text-sm"
										:class="
											row.read
												? 'text-ink-gray-6'
												: 'font-medium text-ink-gray-9'
										"
										>{{ row.title }}</span
									>
									<span class="mt-0.5 block text-xs text-ink-gray-5">
										{{ __("Waiting for your answer") }} ·
										{{ timeAgo(row.created_at) }}
									</span>
									<span v-if="!row.read" class="sr-only">{{
										__("Unread")
									}}</span>
								</span>
							</button>
						</li>
					</ul>
				</div>
			</template>
		</Popover>
		<span
			v-if="isCollapsed && unread"
			class="pointer-events-none absolute left-0 top-0 size-1.5 translate-x-6 translate-y-1 rounded-full bg-surface-red-5"
		/>
	</div>
</template>

<script setup>
// The sidebar's bell (#3226): every Approval Board item waiting for this user.
// A row leaves when the item is answered by anyone; reading it only clears the dot.
import { computed, onMounted } from "vue";
import { useRouter } from "vue-router";
import { Badge, Button, FeatherIcon, Popover } from "frappe-ui";
import { useShellStore } from "@/stores/shell";
import { timeAgo } from "@/utils/datetime";
import { __ } from "@/lib/i18n";
import { loadNotices, noticesOn, openNoticeLink, readNotices, useNotices } from "@/notify/notices";
import SidebarLink from "./SidebarLink.vue";

defineProps({ isCollapsed: { type: Boolean, default: false } });

const store = useShellStore();
const router = useRouter();
const on = noticesOn();
const { rows, unread, state, reading } = useNotices();
// Not left to the socket: without one the bell still fills, and AppShell re-reads it.
onMounted(loadNotices);

const countLabel = computed(() => (unread.value > 99 ? "99+" : String(unread.value)));
const bellLabel = computed(() =>
	unread.value
		? `${__("Notifications")}, ${countLabel.value} ${__("unread")}`
		: __("Notifications")
);

function toggle(togglePopover, isOpen) {
	if (!isOpen) loadNotices();
	togglePopover();
}
// After the popover's own focus handling, or it lands back on the bell's icon.
const focusPanel = (el) => requestAnimationFrame(() => el.focus({ preventScroll: true }));
function open(row, close) {
	close();
	readNotices(row.name);
	openNoticeLink(router, row.link);
}
</script>
