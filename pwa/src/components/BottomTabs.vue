<script setup>
// The phone's bottom tab bar. It shows on the screens a tab leads to, so it never
// vanishes under a thumb that just tapped it. "More" opens the existing drawer
// (Business, Settings, Account, past chats). index.css hides it while a text field
// has focus: the keyboard needs the room, and the composer must sit right on it.
import { computed } from "vue";
import { useRoute } from "vue-router";
import { store } from "../store";
import { feed } from "../lib/notifications";
import { sessionUser } from "../router";

const TABS = [
	{ key: "chat", label: "Chat", to: "/c/new", routes: ["NewChat", "Chat"] },
	{ key: "history", label: "History", to: "/chats", routes: ["Chats"] },
	{ key: "inbox", label: "Inbox", to: "/notifications", routes: ["Notifications"] },
	{ key: "files", label: "Files", to: "/files", routes: ["FileBox"] },
];
const ICONS = {
	chat: "M4 5h16v11H9l-5 4z",
	history: "M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5M12 7v5l3 2",
	inbox: "M4 13l2-8h12l2 8v6H4zM4 13h5l1 2h4l1-2h5",
	files: "M6 3h8l4 4v14H6zM14 3v4h4",
};

const route = useRoute();
const visible = computed(
	() => !!sessionUser() && TABS.some((t) => t.routes.includes(route.name))
);
const unread = computed(() => feed.unread);
const unreadLabel = computed(() => (unread.value > 99 ? "99+" : String(unread.value)));

function isActive(tab) {
	return tab.routes.includes(route.name);
}
</script>

<template>
	<nav v-if="visible" class="jv-tabs" aria-label="Main">
		<router-link
			v-for="tab in TABS"
			:key="tab.key"
			:to="tab.to"
			class="jv-tab"
			:class="{ 'is-active': isActive(tab) }"
			:aria-current="isActive(tab) ? 'page' : undefined"
			:aria-label="tab.key === 'inbox' && unread ? `Inbox, ${unread} unread` : undefined"
		>
			<span class="jv-tab-icon">
				<svg viewBox="0 0 24 24" aria-hidden="true"><path :d="ICONS[tab.key]" /></svg>
				<span
					v-if="tab.key === 'inbox' && unread"
					class="jv-tab-badge"
					aria-hidden="true"
				>
					{{ unreadLabel }}
				</span>
			</span>
			{{ tab.label }}
		</router-link>
		<button type="button" class="jv-tab" @click="store.drawerOpen = true">
			<span class="jv-tab-icon">
				<svg viewBox="0 0 24 24" aria-hidden="true">
					<circle cx="5" cy="12" r="1.2" />
					<circle cx="12" cy="12" r="1.2" />
					<circle cx="19" cy="12" r="1.2" />
				</svg>
			</span>
			More
		</button>
	</nav>
</template>

<style scoped>
.jv-tabs {
	flex: none;
	display: flex;
	background: var(--menu-bar);
	border-top: 1px solid var(--border);
	padding-bottom: env(safe-area-inset-bottom);
}
.jv-tab {
	flex: 1;
	min-height: 64px;
	display: flex;
	flex-direction: column;
	align-items: center;
	justify-content: center;
	gap: 4px;
	border: 0;
	background: none;
	color: var(--ink5);
	font: inherit;
	font-size: 12px;
	font-weight: 500;
	text-decoration: none;
	cursor: pointer;
	transition: color 150ms ease-out;
}
.jv-tab.is-active {
	color: var(--accent);
}
.jv-tab:active {
	color: var(--ink9);
}
.jv-tab-icon {
	position: relative;
	display: grid;
	place-items: center;
}
.jv-tab-icon svg {
	width: 24px;
	height: 24px;
	fill: none;
	stroke: currentColor;
	stroke-width: 1.8;
	stroke-linecap: round;
	stroke-linejoin: round;
}
.jv-tab-badge {
	position: absolute;
	top: -6px;
	left: 14px;
	min-width: 18px;
	height: 18px;
	padding: 0 4px;
	box-sizing: border-box;
	display: grid;
	place-items: center;
	border-radius: 9px;
	background: var(--red);
	color: var(--on-accent);
	font-size: 11px;
	font-weight: 700;
	line-height: 1;
}
</style>
