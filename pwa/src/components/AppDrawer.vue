<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { store } from "../store";
import { feed } from "../lib/notifications";
import { agentName } from "@/branding";
import BrandMark from "./BrandMark.vue";
import { registerSheet } from "../lib/sheetFocus";

// The app's only navigation (there is no tab bar): a New chat button, four
// destinations, then your starred and recent chats, and a bottom bar with your
// profile and a gear. Nothing else — macros, approvals, agents and the wiki are
// desk work, and a link out to the desktop workspace is not a phone feature.
const router = useRouter();
const route = useRoute();

const user = computed(() => window.frappe_user_id || "");
const fullName = computed(() => window.frappe_full_name || user.value);
const initials = computed(
	() =>
		(fullName.value || user.value || "?")
			.split(/\s+/)
			.map((w) => w[0])
			.slice(0, 2)
			.join("")
			.toUpperCase() || "?"
);

// New chat is the drawer's one button; these are the places you go.
const NAV = [
	{
		label: "Chats",
		to: "/chats",
		icon: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z",
	},
	{
		label: "Inbox",
		to: "/notifications",
		icon: "M22 12h-6l-2 3h-4l-2-3H2M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z",
	},
	{
		label: "File Box",
		to: "/files",
		icon: "M6 3h8l4 4v14H6zM14 3v4h4",
	},
	{
		label: "Business",
		to: "/business",
		icon: "M20 7H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2zM16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16",
	},
];

const unread = computed(() => feed.unread || 0);
const CHAT_ICON = "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z";

const isActive = (l) => route.path.startsWith(l.to);
const isOpenChat = (c) => route.path === `/c/${c.name}`;

// The chats you actually reach for. Starred first, then recent — the same 6/8
// split the native drawer uses, because a phone drawer is a shortcut, not a list.
const starred = computed(() => store.conversations.filter((c) => c.starred).slice(0, 6));
const recent = computed(() => store.conversations.filter((c) => !c.starred).slice(0, 8));

// Load the list when the drawer opens, not on every screen: the drawer is the
// only thing here that needs it.
watch(
	() => store.drawerOpen,
	(open) => {
		if (open && !store.loaded) store.loadConversations();
	}
);

// The drawer is modal, like a sheet: Escape closes it, focus stays inside it and
// returns to the menu button after. Leaving the page (the back button included)
// closes it too.
const panel = ref(null);
let release;
watch(
	panel,
	(el) => {
		release?.();
		release = el ? registerSheet(el, () => (store.drawerOpen = false)) : null;
	},
	{ flush: "post" }
);
onBeforeUnmount(() => release?.());
watch(
	() => route.fullPath,
	() => (store.drawerOpen = false)
);

const navLabel = (l) =>
	l.to === "/notifications" && unread.value ? `${l.label}, ${unread.value} unread` : undefined;

function go(to) {
	store.drawerOpen = false;
	if (route.fullPath !== to) router.push(to);
}
</script>

<template>
	<Transition name="jv-drawer">
		<div v-if="store.drawerOpen" class="jv-drawer-root">
			<div class="jv-scrim" @click="store.drawerOpen = false" />
			<aside
				ref="panel"
				class="jv-drawer jv-safe-top"
				role="dialog"
				aria-modal="true"
				:aria-label="`${agentName} menu`"
				tabindex="-1"
			>
				<div class="jv-drawer-head">
					<BrandMark :size="32" />
					<span class="jv-drawer-brand">{{ agentName }}</span>
					<button
						class="jv-drawer-x"
						aria-label="Close menu"
						@click="store.drawerOpen = false"
					>
						<svg viewBox="0 0 24 24" aria-hidden="true">
							<path d="M18 6 6 18M6 6l12 12" />
						</svg>
					</button>
				</div>

				<button class="jv-drawer-new" @click="go('/c/new')">
					<svg viewBox="0 0 24 24" aria-hidden="true">
						<path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
						<path d="M18.4 2.6a2.1 2.1 0 1 1 3 3L12 15l-4 1 1-4z" />
					</svg>
					New chat
				</button>

				<nav class="jv-drawer-nav" aria-label="Main">
					<button
						v-for="l in NAV"
						:key="l.to"
						class="jv-nav"
						:class="{ 'is-active': isActive(l) }"
						:aria-current="isActive(l) ? 'page' : undefined"
						:aria-label="navLabel(l)"
						@click="go(l.to)"
					>
						<svg viewBox="0 0 24 24" aria-hidden="true"><path :d="l.icon" /></svg>
						<span class="jv-nav-label">{{ l.label }}</span>
						<span
							v-if="l.to === '/notifications' && unread"
							class="jv-nav-badge"
							aria-hidden="true"
							>{{ unread > 99 ? "99+" : unread }}</span
						>
					</button>

					<template v-if="starred.length">
						<h2 class="jv-drawer-label">Starred</h2>
						<button
							v-for="c in starred"
							:key="c.name"
							class="jv-chat"
							:class="{ 'is-active': isOpenChat(c) }"
							@click="go(`/c/${c.name}`)"
						>
							<svg class="jv-star" viewBox="0 0 24 24" aria-hidden="true">
								<path
									d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1z"
								/>
							</svg>
							<span>{{ c.title || "New chat" }}</span>
						</button>
					</template>

					<template v-if="recent.length">
						<h2 class="jv-drawer-label">Recent</h2>
						<button
							v-for="c in recent"
							:key="c.name"
							class="jv-chat"
							:class="{ 'is-active': isOpenChat(c) }"
							@click="go(`/c/${c.name}`)"
						>
							<svg viewBox="0 0 24 24" aria-hidden="true">
								<path :d="CHAT_ICON" />
							</svg>
							<span>{{ c.title || "New chat" }}</span>
						</button>
						<button class="jv-drawer-all" @click="go('/chats')">See all chats</button>
					</template>
				</nav>

				<div class="jv-drawer-foot jv-safe-bottom">
					<button class="jv-me" @click="go('/account')">
						<span class="jv-avatar" aria-hidden="true">{{ initials }}</span>
						<span class="jv-me-text">
							<span class="jv-me-name">{{ fullName }}</span>
							<span class="jv-me-mail">{{ user }}</span>
						</span>
					</button>
					<button class="jv-gear" aria-label="Settings" @click="go('/settings')">
						<svg viewBox="0 0 24 24" aria-hidden="true">
							<circle cx="12" cy="12" r="3" />
							<path
								d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1A1.7 1.7 0 0 0 8.9 19a1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1A1.7 1.7 0 0 0 5 8.9a1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"
							/>
						</svg>
					</button>
				</div>
			</aside>
		</div>
	</Transition>
</template>

<style scoped>
.jv-drawer-root {
	position: fixed;
	inset: 0;
	z-index: 40;
}
.jv-scrim {
	position: absolute;
	inset: 0;
	background: var(--scrim);
}
.jv-drawer {
	position: absolute;
	inset: 0 auto 0 0;
	width: 304px;
	max-width: 86vw;
	display: flex;
	flex-direction: column;
	background: var(--menu-bar);
	border-radius: 0 16px 16px 0;
	box-shadow: 2px 0 24px rgba(0, 0, 0, 0.18);
}
/* One icon style for the whole drawer: 22px line icons, stroked like the app bar. */
.jv-drawer svg {
	width: 22px;
	height: 22px;
	flex: none;
	fill: none;
	stroke: currentColor;
	stroke-width: 1.8;
	stroke-linecap: round;
	stroke-linejoin: round;
}

.jv-drawer-head {
	display: flex;
	align-items: center;
	gap: 12px;
	flex: none;
	padding: 12px 8px 8px 16px;
}
.jv-drawer-brand {
	flex: 1;
	min-width: 0;
	font-size: 18px;
	font-weight: 600;
	color: var(--ink9);
}
.jv-drawer-x,
.jv-gear {
	display: grid;
	place-items: center;
	width: 44px;
	height: 44px;
	flex: none;
	border: 0;
	border-radius: 999px;
	background: transparent;
	color: var(--ink6);
	cursor: pointer;
	transition: background-color 150ms ease-out;
}
.jv-drawer-x:active,
.jv-gear:active {
	background: var(--card2);
}

/* The drawer's one primary action: a compact tinted pill, so it leads without
   shouting. Auto width; 44px tall for the thumb. */
.jv-drawer-new {
	display: inline-flex;
	align-items: center;
	align-self: flex-start;
	gap: 8px;
	flex: none;
	min-height: 44px;
	margin: 4px 16px 8px;
	padding: 0 20px 0 16px;
	border: 0;
	border-radius: 999px;
	background: var(--accent-bg);
	color: var(--accent);
	font: inherit;
	font-size: 15px;
	font-weight: 600;
	cursor: pointer;
	transition: background-color 150ms ease-out;
}
.jv-drawer-new:active {
	background: var(--card3);
}
.jv-drawer-new svg {
	width: 18px;
	height: 18px;
	stroke-width: 2;
}

.jv-drawer-nav {
	flex: 1;
	min-height: 0;
	overflow-y: auto;
	overscroll-behavior: contain;
	padding: 8px 8px 16px;
}
.jv-nav,
.jv-chat,
.jv-drawer-all {
	display: flex;
	align-items: center;
	width: 100%;
	border: 0;
	background: transparent;
	font: inherit;
	text-align: left;
	cursor: pointer;
	transition: background-color 150ms ease-out;
}
.jv-nav {
	gap: 16px;
	min-height: 48px;
	padding: 0 12px;
	border-radius: 12px;
	font-size: 16px;
	color: var(--ink9);
}
.jv-nav svg {
	color: var(--ink6);
}
.jv-nav-label {
	flex: 1;
}
.jv-nav:active,
.jv-chat:active,
.jv-drawer-all:active {
	background: var(--card2);
}
.jv-nav.is-active,
.jv-chat.is-active {
	background: var(--accent-bg);
	color: var(--accent);
	font-weight: 600;
}
.jv-nav.is-active svg,
.jv-chat.is-active svg {
	color: var(--accent);
}
.jv-nav-badge {
	min-width: 22px;
	height: 22px;
	padding: 0 6px;
	box-sizing: border-box;
	display: grid;
	place-items: center;
	border-radius: 999px;
	background: var(--red);
	color: var(--on-accent);
	font-size: 12px;
	font-weight: 600;
}

.jv-drawer-label {
	margin: 24px 12px 4px;
	font-size: 13px;
	font-weight: 600;
	color: var(--ink5);
}
.jv-chat {
	gap: 12px;
	min-height: 44px;
	padding: 0 12px;
	border-radius: 12px;
	color: var(--ink7);
}
.jv-chat svg {
	width: 18px;
	height: 18px;
	color: var(--ink5);
}
.jv-chat span {
	flex: 1;
	min-width: 0;
	font-size: 15px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-chat .jv-star {
	fill: var(--amber-dot);
	stroke: var(--amber-dot);
}
.jv-drawer-all {
	min-height: 44px;
	padding: 0 12px;
	border-radius: 12px;
	font-size: 15px;
	font-weight: 600;
	color: var(--accent);
}

.jv-drawer-foot {
	display: flex;
	align-items: center;
	gap: 8px;
	flex: none;
	padding: 8px;
	border-top: 1px solid var(--border);
}
.jv-me {
	flex: 1;
	min-width: 0;
	display: flex;
	align-items: center;
	gap: 12px;
	min-height: 56px;
	padding: 8px;
	border: 0;
	border-radius: 12px;
	background: transparent;
	font: inherit;
	text-align: left;
	cursor: pointer;
	transition: background-color 150ms ease-out;
}
.jv-me:active {
	background: var(--card2);
}
.jv-avatar {
	display: grid;
	place-items: center;
	width: 40px;
	height: 40px;
	flex: none;
	border-radius: 999px;
	background: var(--accent-solid);
	color: var(--on-accent);
	font-size: 14px;
	font-weight: 600;
}
.jv-me-text {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
	gap: 2px;
}
.jv-me-name,
.jv-me-mail {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-me-name {
	font-size: 15px;
	font-weight: 600;
	color: var(--ink9);
}
.jv-me-mail {
	font-size: 13px;
	color: var(--ink5);
}
.jv-drawer :focus-visible {
	outline: 2px solid var(--accent);
	outline-offset: -2px;
}

.jv-drawer-enter-active,
.jv-drawer-leave-active {
	transition: opacity 0.2s ease;
}
.jv-drawer-enter-active .jv-drawer,
.jv-drawer-leave-active .jv-drawer {
	transition: transform 0.26s cubic-bezier(0.32, 0.72, 0, 1);
}
.jv-drawer-enter-from,
.jv-drawer-leave-to {
	opacity: 0;
}
.jv-drawer-enter-from .jv-drawer,
.jv-drawer-leave-to .jv-drawer {
	transform: translateX(-100%);
}
@media (prefers-reduced-motion: reduce) {
	.jv-drawer-enter-active .jv-drawer,
	.jv-drawer-leave-active .jv-drawer {
		transition: none;
	}
}
</style>
