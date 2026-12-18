<script setup>
import { computed, onMounted, ref } from "vue";
import BrandMark from "../components/BrandMark.vue";
import { agentName } from "@/branding";
import { useRouter } from "vue-router";
import { store } from "../store";
import { groupConversations, rowTime } from "../lib/chatGroups";

const router = useRouter();
const search = ref("");

// New chat = navigate to the thread with no id. send_message creates (or
// focuses) the empty conversation server-side on the first send, so we don't
// spend a round-trip creating one the user might never type into.
function newChat() {
	router.push("/c/new");
}

// Starred chats pin to the top — the same order list_conversations returns, kept
// explicitly so a client-side filter can't quietly reshuffle it.
const rows = computed(() => {
	const q = search.value.trim().toLowerCase();
	const list = q
		? store.conversations.filter((c) => (c.title || "New chat").toLowerCase().includes(q))
		: store.conversations;
	return [...list].sort((a, b) => (b.starred || 0) - (a.starred || 0));
});

// Starred, Today, Yesterday, Previous 7 days, Earlier.
const groups = computed(() => groupConversations(rows.value));

const isUnread = (c) => store.unread.has(c.name);

// Times read `last_active_at`, NOT `modified`: list_conversations doesn't return
// `modified`, so reading it (as this screen used to) printed an empty timestamp.
const timeOf = (c) => rowTime(c.last_active_at);
const subtitle = (c) => {
	const n = Number(c.message_count || 0);
	if (!n) return "Empty chat";
	return `${n} message${n === 1 ? "" : "s"}`;
};

const SKELETON_ROWS = 6;

onMounted(() => {
	if (!store.loaded) store.loadConversations();
});
</script>

<template>
	<div class="jv-bar">
		<button class="jv-icon-btn" aria-label="Menu" @click="store.drawerOpen = true">
			<svg viewBox="0 0 24 24" width="22" height="22" class="jv-ico" aria-hidden="true">
				<path d="M3 6h18M3 12h18M3 18h18" />
			</svg>
		</button>
		<h1 class="jv-title">Chats</h1>
		<button class="jv-icon-btn" aria-label="New chat" @click="newChat">
			<svg viewBox="0 0 24 24" width="22" height="22" class="jv-ico" aria-hidden="true">
				<path d="M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z" />
			</svg>
		</button>
	</div>

	<div class="jv-scroll">
		<label v-if="store.conversations.length > 4" class="jv-searchbar">
			<svg viewBox="0 0 24 24" width="18" height="18" class="jv-ico" aria-hidden="true">
				<circle cx="11" cy="11" r="7" />
				<path d="m21 21-4.3-4.3" />
			</svg>
			<input
				v-model="search"
				type="search"
				placeholder="Search chats"
				aria-label="Search chats"
			/>
		</label>

		<!-- Skeleton shaped like the rows, so the list does not jump when it lands. -->
		<div v-if="!store.loaded" class="jv-group" aria-busy="true" aria-label="Loading chats">
			<div v-for="i in SKELETON_ROWS" :key="i" class="jv-row is-skeleton">
				<span class="jv-avatar" />
				<span class="jv-row-main">
					<span class="jv-bone" style="width: 60%" />
					<span class="jv-bone is-short" />
				</span>
			</div>
		</div>

		<div v-else-if="!store.conversations.length" class="jv-empty">
			<BrandMark :size="52" />
			<div class="jv-empty-title">Ask {{ agentName }} anything</div>
			<div class="jv-empty-body">
				Invoices, stock, customers, reports, all in plain language.
			</div>
			<button type="button" class="jv-empty-cta" @click="newChat">Start a chat</button>
		</div>

		<div v-else-if="!rows.length" class="jv-empty">No chat matches “{{ search }}”.</div>

		<template v-else>
			<section v-for="g in groups" :key="g.key" class="jv-section" :aria-label="g.label">
				<h2 class="jv-section-label">{{ g.label }}</h2>
				<ul class="jv-group">
					<li v-for="c in g.rows" :key="c.name">
						<button class="jv-row" @click="router.push(`/c/${c.name}`)">
							<span
								class="jv-avatar"
								:class="{ 'is-starred': c.starred }"
								aria-hidden="true"
							>
								<svg
									v-if="c.starred"
									viewBox="0 0 24 24"
									width="20"
									height="20"
									class="jv-ico is-fill"
								>
									<path
										d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1z"
									/>
								</svg>
								<svg
									v-else-if="c.file_box"
									viewBox="0 0 24 24"
									width="20"
									height="20"
									class="jv-ico"
								>
									<path d="M6 3h8l4 4v14H6zM14 3v4h4" />
								</svg>
								<svg
									v-else
									viewBox="0 0 24 24"
									width="20"
									height="20"
									class="jv-ico"
								>
									<path d="M4 5h16v11H9l-5 4z" />
								</svg>
							</span>
							<span class="jv-row-main">
								<span class="jv-row-title" :class="{ 'is-unread': isUnread(c) }">
									{{ c.title || "New chat" }}
								</span>
								<span class="jv-row-sub">{{ subtitle(c) }}</span>
							</span>
							<span class="jv-row-end">
								<span class="jv-row-time" :class="{ 'is-unread': isUnread(c) }">
									{{ timeOf(c) }}
								</span>
								<span
									class="jv-row-dot"
									:class="{ 'is-unread': isUnread(c) }"
									:role="isUnread(c) ? 'img' : undefined"
									:aria-label="isUnread(c) ? 'New reply' : undefined"
								/>
							</span>
						</button>
					</li>
				</ul>
			</section>
		</template>
	</div>
</template>

<style scoped>
.jv-ico {
	fill: none;
	stroke: currentColor;
	stroke-width: 1.8;
	stroke-linecap: round;
	stroke-linejoin: round;
}
.jv-ico.is-fill {
	fill: currentColor;
	stroke: none;
}
.jv-title {
	margin: 0;
}

.jv-searchbar {
	display: flex;
	align-items: center;
	gap: 8px;
	margin: 8px 16px 0;
	padding: 0 16px;
	height: 44px;
	border: 1px solid var(--border2);
	border-radius: 22px;
	background: var(--card);
	color: var(--ink5);
	transition: border-color 150ms ease-out;
}
.jv-searchbar:focus-within {
	border-color: var(--accent);
}
.jv-searchbar input {
	flex: 1;
	min-width: 0;
	border: 0;
	outline: none;
	background: transparent;
	color: var(--ink9);
	font: inherit;
	font-size: 16px;
}
.jv-searchbar input::placeholder {
	color: var(--ink5);
}
/* The UA's clear button: keep it, but on the app's ink. */
.jv-searchbar input::-webkit-search-cancel-button {
	opacity: 0.5;
}

/* Inset grouped list: a label, then one rounded card of rows split by hairlines. */
.jv-section {
	margin: 0 16px;
}
.jv-section:last-child {
	padding-bottom: 16px;
}
.jv-section-label {
	margin: 24px 4px 8px;
	font-size: 13px;
	font-weight: 600;
	color: var(--ink5);
}
.jv-group {
	list-style: none;
	margin: 0;
	padding: 0;
	border: 1px solid var(--border);
	border-radius: 16px;
	background: var(--card);
	overflow: hidden;
}
/* The skeleton group sits where the first section would. */
.jv-scroll > .jv-group {
	margin: 24px 16px 0;
}
.jv-group > li + li .jv-row,
.jv-group > .jv-row + .jv-row {
	box-shadow: inset 0 1px 0 var(--border);
}

.jv-row {
	display: flex;
	align-items: center;
	gap: 12px;
	width: 100%;
	min-height: 64px;
	padding: 12px 16px;
	border: 0;
	background: transparent;
	font: inherit;
	text-align: left;
	cursor: pointer;
	transition: background-color 150ms ease-out;
}
.jv-row:active {
	background: var(--card3);
}

.jv-avatar {
	flex: none;
	display: grid;
	place-items: center;
	width: 40px;
	height: 40px;
	border-radius: 50%;
	background: var(--accent-bg);
	color: var(--accent);
}
.jv-avatar.is-starred {
	background: var(--amber-bg);
	color: var(--amber-dot);
}

.jv-row-main {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
	gap: 2px;
}
.jv-row-title {
	font-size: 16px;
	line-height: 22px;
	font-weight: 500;
	color: var(--ink9);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-row-title.is-unread {
	font-weight: 600;
}
.jv-row-sub {
	font-size: 14px;
	line-height: 20px;
	color: var(--ink5);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}

/* Time on the title's line, unread dot under it. */
.jv-row-end {
	flex: none;
	align-self: stretch;
	display: flex;
	flex-direction: column;
	align-items: flex-end;
	justify-content: space-between;
	padding: 2px 0;
}
.jv-row-time {
	font-size: 13px;
	line-height: 18px;
	color: var(--ink5);
	font-variant-numeric: tabular-nums;
}
.jv-row-time.is-unread {
	color: var(--accent);
	font-weight: 600;
}
/* Solid accent, no pulse: a pulse reads as "working", and this reply already finished. */
.jv-row-dot {
	width: 10px;
	height: 10px;
	border-radius: 50%;
	background: transparent;
}
.jv-row-dot.is-unread {
	background: var(--accent-solid);
}

.jv-empty-title {
	font-size: 16px;
	font-weight: 600;
	color: var(--ink9);
}
.jv-empty-body {
	max-width: 280px;
	font-size: 14px;
	line-height: 20px;
}
.jv-empty-cta {
	margin-top: 8px;
	height: 44px;
	padding: 0 24px;
	border: 0;
	border-radius: 22px;
	background: var(--accent-solid);
	color: var(--on-accent);
	font: inherit;
	font-size: 16px;
	font-weight: 600;
	cursor: pointer;
}
.jv-empty-cta:active {
	background: var(--accent);
}

.jv-row.is-skeleton {
	cursor: default;
}
.jv-row.is-skeleton .jv-avatar {
	background: var(--card3);
}
.jv-bone {
	display: block;
	height: 12px;
	border-radius: 6px;
	background: var(--card3);
}
.jv-bone.is-short {
	width: 30%;
	margin-top: 8px;
}
</style>
