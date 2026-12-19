<template>
	<div
		class="relative flex h-full flex-col ease-in-out"
		:class="[resizing ? '' : 'transition-all duration-300', collapsed ? 'w-12' : '']"
		:style="widthStyle"
	>
		<!-- 1. brand + user menu: as tall as the chat header (52px with its line), so the line
		     under the logo runs on with the header's line -->
		<div
			data-brand
			class="flex h-[52px] shrink-0 items-center border-b px-2"
		>
			<UserMenu class="w-full" :is-collapsed="collapsed" />
		</div>

		<!-- 1b. Agents, pinned under the logo and its line: outside the reorderable list, so everyone
		     sees it first. A dot while an agent has an unread reply; "New" until the first visit. -->
		<div class="relative mt-1 flex flex-col">
			<SidebarLink
				:label="AGENTS_LINK.label"
				:icon="AGENTS_LINK.icon"
				:to="AGENTS_LINK.to"
				:is-active="AGENTS_LINK.isActive()"
				class="mx-2 my-[1.5px]"
				:is-collapsed="collapsed"
			>
				<template v-if="!collapsed && (anyAgentUnread || !agentsVisited)" #right>
					<span
						v-if="anyAgentUnread"
						class="size-1.5 rounded-full bg-blue-500"
						role="img"
						:aria-label="__('New agent replies')"
					/>
					<Badge v-else data-agents-new label="New" theme="blue" variant="subtle" />
				</template>
			</SidebarLink>
			<div
				v-if="collapsed && (anyAgentUnread || !agentsVisited)"
				class="absolute size-1.5 translate-x-6 translate-y-1 rounded-full bg-blue-500"
				role="img"
				:aria-label="anyAgentUnread ? __('New agent replies') : __('New')"
			/>
		</div>

		<!-- 2. action links -->
		<nav class="flex flex-col">
			<SidebarLink
				label="New Chat"
				icon="plus"
				class="mx-2 my-[1.5px]"
				:is-collapsed="collapsed"
				:on-click="() => store.requestNewChat(router)"
			>
				<template v-if="!collapsed" #right>
					<KeyboardShortcut combo="Ctrl+Shift+O" />
				</template>
			</SidebarLink>
			<SidebarLink
				label="Search Chat"
				icon="search"
				class="mx-2 my-[1.5px]"
				:is-collapsed="collapsed"
				:on-click="() => (store.paletteOpen = true)"
			>
				<template v-if="!collapsed" #right>
					<KeyboardShortcut combo="Mod+K" />
				</template>
			</SidebarLink>
		</nav>

		<!-- 3. nav links -->
		<nav
			class="flex flex-col rounded-lg transition-colors"
			:class="editing ? 'bg-surface-gray-1 ring-1 ring-outline-gray-2' : ''"
		>
			<div
				v-for="(link, index) in navLinks"
				:key="link.label"
				class="relative flex flex-col"
				@dragover.prevent
				@drop.prevent="onDrop('top', index)"
				:class="
					dragging && dragging.group === 'top' && dragging.index === index
						? 'opacity-40'
						: ''
				"
			>
				<!-- the six-dot grip is the only drag source; the row is the drop target -->
				<span
					v-if="editing"
					class="lucide-grip-vertical absolute right-1.5 top-1/2 z-10 size-4 -translate-y-1/2 cursor-grab text-ink-gray-4 hover:text-ink-gray-7"
					draggable="true"
					:title="`Drag to move ${link.label}`"
					@dragstart="onDragStart('top', index, $event)"
					@dragend="onDragEnd"
				/>
				<SidebarLink
					:label="link.label"
					:icon="link.icon"
					:to="linkTo(link)"
					:is-active="link.isActive()"
					class="mx-2 my-[1.5px]"
					:is-collapsed="collapsed"
				>
					<template v-if="!collapsed && badgeCount(link)" #right>
						<span
							v-if="link.badge === 'shared'"
							class="size-1.5 rounded-full bg-blue-500"
							role="img"
							:aria-label="__('Unseen shared chats')"
						/><Badge v-else :label="badgeLabel(link)" theme="red" variant="subtle" />
					</template>
				</SidebarLink>
				<!-- collapsed badge → floating dot (HD pattern; red = pending action;
				     semantic token so the dot tracks data-theme: #CC2929 light / #E43838 dark) -->
				<div
					v-if="collapsed && badgeCount(link)"
					class="absolute size-1.5 translate-x-6 translate-y-1 rounded-full"
					:class="link.badge === 'shared' ? 'bg-blue-500' : 'bg-surface-red-5'"
					:aria-label="link.badge === 'shared' ? __('Unseen shared chats') : undefined"
				/>
			</div>
			<!-- trailing drop zone: the only way to drop an item into the LAST slot
			     (items insert BEFORE themselves) or into an emptied group. Only shown
			     mid-drag so edit mode has no empty gaps otherwise. -->
			<div
				v-if="editing && dragging"
				class="mx-2 my-[1.5px] h-7 rounded-md border border-dashed border-outline-gray-3 bg-surface-gray-1"
				@dragover.prevent
				@drop.prevent="onDrop('top', navLinks.length)"
			/>
		</nav>

		<!-- 3b. "More" group: a collapsible section of overflow destinations
		     (Macros, Triggers). The "More" row toggles the group inline (moreOpen),
		     it does NOT open a palette. It lights up when the user is on one of its
		     destinations, so a page reached via More still reads as a section. -->
		<nav
			class="flex flex-col rounded-lg transition-colors"
			:class="editing ? 'bg-surface-gray-1 ring-1 ring-outline-gray-2' : ''"
		>
			<div class="relative flex flex-col">
				<SidebarLink
					label="More"
					icon="more-horizontal"
					class="mx-2 my-[1.5px]"
					:is-collapsed="collapsed"
					:is-active="onMoreDestination"
					:on-click="() => (moreOpen = !moreOpen)"
				>
					<template v-if="!collapsed" #right>
						<div class="flex items-center gap-1.5">
							<!-- a badged item folded away inside More still nudges -->
							<div
								v-if="!moreOpen && moreBadged"
								class="size-1.5 rounded-full"
								:class="
									moreLinks.some((l) => l.badge !== 'shared' && badgeCount(l))
										? 'bg-surface-red-5'
										: 'bg-blue-500'
								"
							/>
							<FeatherIcon
								:name="moreOpen ? 'chevron-down' : 'chevron-right'"
								class="size-3.5 text-ink-gray-4"
							/>
						</div>
					</template>
				</SidebarLink>
				<div
					v-if="collapsed && !moreOpen && moreBadged"
					class="absolute size-1.5 translate-x-6 translate-y-1 rounded-full"
					:class="
						moreLinks.some((l) => l.badge !== 'shared' && badgeCount(l))
							? 'bg-surface-red-5'
							: 'bg-blue-500'
					"
				/>
			</div>
			<template v-if="moreOpen">
				<div
					v-for="(link, index) in moreLinks"
					:key="link.label"
					class="relative flex flex-col"
					@dragover.prevent
					@drop.prevent="onDrop('more', index)"
					:class="
						dragging && dragging.group === 'more' && dragging.index === index
							? 'opacity-40'
							: ''
					"
				>
					<!-- the six-dot grip is the only drag source; the row is the drop target -->
					<span
						v-if="editing"
						class="lucide-grip-vertical absolute right-1.5 top-1/2 z-10 size-4 -translate-y-1/2 cursor-grab text-ink-gray-4 hover:text-ink-gray-7"
						draggable="true"
						:title="`Drag to move ${link.label}`"
						@dragstart="onDragStart('more', index, $event)"
						@dragend="onDragEnd"
					/>
					<SidebarLink
						:label="link.label"
						:icon="link.icon"
						:to="linkTo(link)"
						:is-active="link.isActive()"
						class="mx-2 my-[1.5px]"
						:is-collapsed="collapsed"
					>
						<template v-if="!collapsed && badgeCount(link)" #right>
							<span
								v-if="link.badge === 'shared'"
								class="size-1.5 rounded-full bg-blue-500"
								role="img"
								:aria-label="__('Unseen shared chats')"
							/><Badge
								v-else
								:label="badgeLabel(link)"
								theme="red"
								variant="subtle"
							/>
						</template>
					</SidebarLink>
					<div
						v-if="collapsed && badgeCount(link)"
						class="absolute size-1.5 translate-x-6 translate-y-1 rounded-full"
						:class="link.badge === 'shared' ? 'bg-blue-500' : 'bg-surface-red-5'"
						:aria-label="
							link.badge === 'shared' ? __('Unseen shared chats') : undefined
						"
					/>
				</div>
				<!-- trailing drop zone (see the top group). onDragStart forces
				     moreOpen open, so this is reachable even when More is empty. -->
				<div
					v-if="editing && dragging"
					class="mx-2 my-[1.5px] h-7 rounded-md border border-dashed border-outline-gray-3 bg-surface-gray-1"
					@dragover.prevent
					@drop.prevent="onDrop('more', moreLinks.length)"
				/>
			</template>
		</nav>

		<section
			v-if="!collapsed && store.sharedConversations?.length"
			class="mt-2 max-h-48 shrink-0 overflow-y-auto"
			:aria-label="__('Shared with me')"
		>
			<h2 class="px-4 pb-1 text-sm text-ink-gray-5">{{ __("Shared with me") }}</h2>
			<SharedConversationRow
				v-for="row in store.sharedConversations.slice(0, 10)"
				:key="row.name"
				:conv="row"
			/><router-link
				to="/shared"
				class="mx-4 my-2 inline-block text-xs text-ink-gray-5 underline"
				>{{ __("View all") }}</router-link
			>
		</section>
		<!-- 4. recent chats (hidden entirely when collapsed, D6) -->
		<template v-if="!collapsed">
			<div class="px-4 pb-2.5 pt-[11px] text-sm text-ink-gray-5">Recent chats</div>
			<div class="min-h-0 flex-1 overflow-y-auto pb-2">
				<template v-if="starred.length">
					<div
						class="px-4 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-gray-4"
					>
						Starred
					</div>
					<ConversationRow v-for="c in starred" :key="c.name" :conv="c" />
				</template>
				<template v-if="recent.length">
					<div
						v-if="starred.length"
						class="px-4 pb-1 pt-2 text-2xs font-medium uppercase tracking-wide text-ink-gray-4"
					>
						Recent
					</div>
					<ConversationRow v-for="c in recent" :key="c.name" :conv="c" />
				</template>
				<div
					v-if="!store.conversations.length && !store.conversationsLoading"
					class="px-4 py-3 text-sm text-ink-gray-4"
				>
					No chats yet
				</div>
				<!-- tail row: beyond the 50-row cap, retrieval moves to the palette -->
				<nav v-if="store.conversations.length > 50" class="flex flex-col">
					<SidebarLink
						label="Search chats…"
						icon="search"
						class="mx-2 my-[1.5px]"
						:is-collapsed="false"
						:on-click="() => (store.paletteOpen = true)"
					/>
				</nav>
			</div>
		</template>
		<div v-else class="flex-1" />

		<!-- 5. Add-ons (apps + stacks) shortcut + collapse toggle -->
		<SidebarLink
			label="Add-ons"
			class="mx-2 mt-1"
			:is-collapsed="collapsed"
			:is-active="store.settingsOpen && store.settingsSection === 'connectors'"
			:on-click="openConnectors"
		>
			<template #icon>
				<svg
					class="size-4 shrink-0 text-ink-gray-8"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="1.7"
					stroke-linecap="round"
					stroke-linejoin="round"
				>
					<!-- Marketplace: tiles + a shine (4 straight rays, empty centre; never the Jarvis star) -->
					<rect x="3" y="3" width="7.5" height="7.5" rx="2" />
					<rect x="3" y="13.5" width="7.5" height="7.5" rx="2" />
					<rect x="13.5" y="13.5" width="7.5" height="7.5" rx="2" />
					<path d="M17.25 3v2.25M17.25 8.25v2.25M13.5 6.75h2.25M18.75 6.75H21" />
				</svg>
			</template>
		</SidebarLink>
		<div v-if="!store.mobile" class="m-2 mt-1 flex items-center gap-1">
			<SidebarLink
				label="Collapse"
				class="min-w-0 flex-1"
				:is-collapsed="collapsed"
				:on-click="toggleCollapse"
			>
				<template #icon>
					<FeatherIcon
						name="chevrons-left"
						class="size-4 text-ink-gray-8 duration-300 ease-in-out"
						:class="{ '[transform:rotateY(180deg)]': collapsed }"
					/>
				</template>
			</SidebarLink>
			<button
				v-if="!collapsed && editing"
				class="jv-focus-ring flex size-8 shrink-0 items-center justify-center rounded-md text-ink-gray-5 hover:bg-surface-gray-2 hover:text-ink-gray-8"
				title="Reset to default order"
				@click="resetOrder"
			>
				<FeatherIcon name="rotate-ccw" class="size-4" />
			</button>
			<button
				v-if="!collapsed"
				class="jv-focus-ring flex size-8 shrink-0 items-center justify-center rounded-md hover:bg-surface-gray-2"
				:class="editing ? 'text-ink-blue-link' : 'text-ink-gray-5 hover:text-ink-gray-8'"
				:title="editing ? 'Done' : 'Edit sidebar order'"
				@click="editing = !editing"
			>
				<FeatherIcon :name="editing ? 'check' : 'edit-2'" class="size-4" />
			</button>
		</div>

		<!-- 6. drag-to-resize handle (expanded only): grab the right edge to set
		     the width, double-click to reset. The collapsed rail is a fixed 48px,
		     so the handle is hidden there. -->
		<div
			v-if="!collapsed && !store.mobile"
			class="group absolute inset-y-0 right-0 z-20 flex w-2.5 translate-x-1/2 cursor-col-resize items-center justify-center"
			role="separator"
			aria-orientation="vertical"
			title="Drag to resize · double-click to reset"
			@mousedown.prevent="startResize"
			@dblclick="resetWidth"
		>
			<!-- full-height hairline: appears on hover / while dragging -->
			<span
				class="absolute inset-y-0 left-1/2 w-px -translate-x-1/2 transition-colors"
				:class="
					resizing ? 'bg-surface-gray-4' : 'bg-transparent group-hover:bg-surface-gray-4'
				"
			/>
			<!-- grip pill: always faintly visible so the edge reads as adjustable,
			     solid on hover / while dragging -->
			<span
				class="relative h-7 w-1 rounded-full bg-surface-gray-4 transition-opacity"
				:class="resizing ? 'opacity-100' : 'opacity-30 group-hover:opacity-100'"
			/>
		</div>
	</div>
</template>

<script setup>
// App-shell sidebar (DESIGN-V3 §3.2): 220px expanded / 48px rail (D5),
// user menu · New Chat/Search · nav links (Approvals badge, D12) · recent
// chats (starred pinned, capped 50, D6/D7) · collapse toggle (persisted via
// the store; ≤820px auto-collapse, D8).
import { computed, markRaw, ref, onBeforeUnmount, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Badge, FeatherIcon, KeyboardShortcut } from "frappe-ui";
import { useShellStore } from "@/stores/shell";
import { getMySettings, setSidebarOrder } from "@/api";
import { reconcileOrder, moveOrderItem } from "@/lib/sidebarOrder";
import UserMenu from "./UserMenu.vue";
import SidebarLink from "./SidebarLink.vue";
import AgentsLineIcon from "./AgentsLineIcon.vue";
import ConversationRow from "./ConversationRow.vue";
import SharedConversationRow from "./SharedConversationRow.vue";
import { __ } from "@/lib/i18n";
import { isAgentThreadOn } from "@/lib/agentThread";
import { anyAgentUnread, loadAgentSignals } from "@/lib/agentUnread";

const store = useShellStore();
const route = useRoute();
const router = useRouter();

// Inside the phone drawer the rail makes no sense (there is no chat beside it
// to reclaim width for), so force the expanded layout regardless of the
// persisted/auto-collapse preference.
const collapsed = computed(() => (store.mobile ? false : store.sidebarCollapsed));

// Desktop honours the drag-resized width; the drawer takes most of the screen
// but is capped so it never exceeds a small phone's viewport.
const widthStyle = computed(() => {
	if (store.mobile) return { width: "min(84vw, 320px)" };
	return collapsed.value ? undefined : { width: store.sidebarWidth + "px" };
});

// The "More" overflow row lights up on any of its destinations (currently the
// Dashboards page + detail). Extend the prefix list as destinations are added.
const onMoreDestination = computed(
	() => route.path.startsWith("/macros") || route.path.startsWith("/triggers")
);
function toggleCollapse() {
	store.sidebarCollapsed = !store.sidebarCollapsed;
}

// ── drag-to-resize (expanded width, persisted in the store, D5-adjacent) ──────
// The store getter/setter clamps to [SIDEBAR_MIN_W, SIDEBAR_MAX_W], so we can
// feed it raw deltas. `resizing` suppresses the width transition mid-drag so the
// edge tracks the cursor 1:1 instead of lagging behind the 300ms ease.
const resizing = ref(false);
let startX = 0;
let startW = 0;

function startResize(e) {
	if (e.button !== 0 || collapsed.value) return;
	resizing.value = true;
	startX = e.clientX;
	startW = store.sidebarWidth;
	window.addEventListener("mousemove", onResize);
	window.addEventListener("mouseup", stopResize);
	document.body.style.userSelect = "none";
	document.body.style.cursor = "col-resize";
}
function onResize(e) {
	store.sidebarWidth = startW + (e.clientX - startX);
}
function stopResize() {
	if (!resizing.value) return;
	resizing.value = false;
	window.removeEventListener("mousemove", onResize);
	window.removeEventListener("mouseup", stopResize);
	document.body.style.userSelect = "";
	document.body.style.cursor = "";
}
function resetWidth() {
	store.sidebarWidth = 220;
}
onBeforeUnmount(stopResize);

// Agents is pinned under the logo, not in the reorderable list. An agent thread lives at /c/:id:
// Agents stays highlighted while it is open.
const AGENTS_LINK = {
	label: "Agents",
	icon: markRaw(AgentsLineIcon),
	to: { name: "AgentsList" },
	isActive: () => route.path.startsWith("/agents") || isAgentThreadOn(route.params?.id),
};
// "New" on the Agents link until the person has opened it once (kept in this browser).
const VISITED_KEY = "jarvis-agents-visited";
const readVisited = () => {
	try {
		return localStorage.getItem(VISITED_KEY) === "1";
	} catch {
		return true; // no storage: no pill that could never go away
	}
};
const agentsVisited = ref(readVisited());
watch(
	() => AGENTS_LINK.isActive(),
	(on) => {
		if (!on || agentsVisited.value) return;
		agentsVisited.value = true;
		try {
			localStorage.setItem(VISITED_KEY, "1");
		} catch {
			// storage can be blocked: the pill then goes for this visit only
		}
	},
	{ immediate: true }
);

const TOP_DEFS = [
	{
		label: "File Box",
		icon: "inbox",
		to: { name: "FilesList" },
		isActive: () => route.path.startsWith("/files"),
	},
	{
		label: "Approval Board",
		icon: "check-square",
		to: { name: "ApprovalsList" },
		isActive: () => route.path.startsWith("/approvals"),
		badge: "approvals",
	},
	{
		label: "Dashboard",
		icon: "bar-chart-2",
		to: { name: "DashboardsPage" },
		isActive: () => route.path.startsWith("/dashboards"),
	},
	{
		label: "Skills",
		icon: "zap",
		to: { name: "SkillsList" },
		isActive: () => route.path.startsWith("/skills"),
		badge: "review",
	},
	{
		label: __("Shared with me"),
		icon: "users",
		to: { name: "SharedChats" },
		isActive: () => route.path.startsWith("/shared"),
		badge: "shared",
	},
];
// "More" group: macros + triggers are created from the main chat.
const MORE_DEFS = [
	{
		label: "Macros",
		icon: "layers",
		to: { name: "MacrosList" },
		isActive: () => route.path.startsWith("/macros"),
	},
	{
		label: "Triggers",
		icon: "git-branch",
		to: { name: "TriggersPage" },
		isActive: () => route.path.startsWith("/triggers"),
	},
];
// Pending-action badge per def `badge` key (red = something waits on you).
// "review" is only ever non-zero for skill reviewers (store gates the poll).
const BADGE_COUNTS = {
	shared: () => (store.hasUnseenShares ? 1 : 0),
	approvals: () => store.approvalsCount,
	review: () => store.reviewCount,
};
function badgeCount(link) {
	return (link.badge && BADGE_COUNTS[link.badge]?.()) || 0;
}
function badgeLabel(link) {
	const n = badgeCount(link);
	return n > 9 ? "9+" : String(n);
}
// A badged Skills link opens straight on the tab whose queue has items (the store
// picks it: Behavioural learning, Skill sharing or Wiki sharing).
function linkTo(link) {
	return link.badge === "review" && badgeCount(link) && store.reviewHash
		? { ...link.to, hash: store.reviewHash }
		: link.to;
}
// Reactive, drag-reorderable order (persisted per user in Jarvis User Settings).
const navLinks = ref([...TOP_DEFS]);
const moreLinks = ref([...MORE_DEFS]);
const moreOpen = ref(false);
const moreBadged = computed(() => moreLinks.value.some((l) => badgeCount(l)));

// Reconcile the saved {top, more} order against the current defs
// (lib/sidebarOrder keeps the "a stale label can never hide a nav item" rule).
function applySaved(saved) {
	const { top, more } = reconcileOrder(saved, TOP_DEFS, MORE_DEFS);
	navLinks.value = top;
	moreLinks.value = more;
}

// The Agents dot is right before the Agents screen is ever opened (best-effort, once).
loadAgentSignals();

// Load the saved order once (best-effort; defaults stand on any failure).
getMySettings()
	.then((r) => {
		const raw = (r && r.data && r.data.sidebar_order) || "";
		if (!raw) return;
		applySaved(JSON.parse(raw));
	})
	.catch(() => {});

let _saveTimer = null;
function persistOrder() {
	clearTimeout(_saveTimer);
	_saveTimer = setTimeout(() => {
		setSidebarOrder({
			top: navLinks.value.map((l) => l.label),
			more: moreLinks.value.map((l) => l.label),
		}).catch(() => {});
	}, 400);
}

// Native drag-to-reorder. The move happens on DROP (not dragover) so an item can
// cross between the top and More groups without the drag source node being
// destroyed mid-drag. Items can move within a group OR between groups.
const editing = ref(false);
const dragging = ref(null);
let _dragStartTimer = null;
function onDragStart(group, index, e) {
	// Set the drag state after the drag is under way: the drop zones it shows push the
	// More rows down, and Chrome ends a drag at once if its source moves in dragstart.
	clearTimeout(_dragStartTimer);
	_dragStartTimer = setTimeout(() => {
		dragging.value = { group, index };
		moreOpen.value = true; // expose the More group as a drop target during a drag
	});
	if (e && e.dataTransfer) {
		e.dataTransfer.effectAllowed = "move";
		// drag the whole row's picture, not only the small grip, and keep it under the
		// pointer where it was taken (the grip), not at the row's left edge
		const row = e.currentTarget && e.currentTarget.parentElement;
		if (row && e.dataTransfer.setDragImage) {
			const r = row.getBoundingClientRect();
			e.dataTransfer.setDragImage(row, e.clientX - r.left, e.clientY - r.top);
		}
		try {
			e.dataTransfer.setData("text/plain", String(index));
		} catch (_) {
			/* some browsers require setData; ignore if it throws */
		}
	}
}
function onDrop(group, index) {
	const d = dragging.value;
	dragging.value = null;
	if (!d) return;
	const { top, more } = moveOrderItem(
		navLinks.value,
		moreLinks.value,
		d.group,
		d.index,
		group,
		index
	);
	navLinks.value = top;
	moreLinks.value = more;
	persistOrder();
}
function onDragEnd() {
	clearTimeout(_dragStartTimer);
	dragging.value = null;
}
function resetOrder() {
	navLinks.value = [...TOP_DEFS];
	moreLinks.value = [...MORE_DEFS];
	persistOrder();
}

function openConnectors() {
	if (store.mobile) store.mobileDrawerOpen = false;
	store.openSettings("connectors");
}

// Starred pinned on top; starred + recent capped at 50 rows total (D6).
const starred = computed(() => store.conversations.filter((c) => c.starred).slice(0, 50));
const recent = computed(() =>
	store.conversations.filter((c) => !c.starred).slice(0, Math.max(0, 50 - starred.value.length))
);
</script>
