<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'Agent settings', size: '2xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div class="min-h-[24rem]">
				<Tabs :tabs="tabs" :modelValue="tabIndex" @update:modelValue="selectTab">
					<template #tab-item="{ tab }">
						<button
							type="button"
							:data-tab="tab.key"
							class="flex items-center gap-1.5 py-2.5 text-base text-ink-gray-5 duration-300 ease-in-out hover:text-ink-gray-9 data-[state=active]:text-ink-gray-9"
						>
							{{ tab.label }}
							<span
								v-if="tab.problem"
								data-tab-problem
								class="size-1.5 rounded-full bg-surface-red-5"
							/>
						</button>
					</template>
					<template #tab-panel="{ tab }">
						<div
							class="flex max-h-[60vh] flex-col gap-4 overflow-y-auto px-1 pb-1 pt-4"
						>
							<!-- About: who it is and what it is for -->
							<div
								v-if="tab.key === 'about'"
								data-tab-panel="about"
								class="flex flex-col gap-5 sm:flex-row"
							>
								<AgentLookFields
									class="shrink-0 sm:w-56"
									:disabled="!editable"
									:shape="draft.avatar_shape"
									:color="draft.avatar_color"
									@update:shape="(v) => (draft.avatar_shape = v)"
									@update:color="(v) => (draft.avatar_color = v)"
								/>
								<div class="flex min-w-0 flex-1 flex-col gap-4">
									<FormControl
										type="text"
										label="Name"
										:disabled="!editable"
										:modelValue="draft.agent_name"
										@update:modelValue="(v) => (draft.agent_name = v)"
									/>
									<FormControl
										v-if="editable"
										type="textarea"
										label="What it is for"
										:rows="4"
										:modelValue="draft.instructions"
										@update:modelValue="(v) => (draft.instructions = v)"
									/>
									<div v-else class="flex flex-col gap-1.5">
										<span class="text-xs text-ink-gray-5">What it is for</span>
										<p
											data-brief
											class="whitespace-pre-wrap text-p-base text-ink-gray-8"
										>
											{{ agent.instructions }}
										</p>
									</div>
									<FormControl
										v-if="models.length > 1"
										type="select"
										label="Model"
										:options="modelOptions"
										:disabled="!editable"
										:modelValue="draft.model_ref"
										@update:modelValue="(v) => (draft.model_ref = v)"
									/>
									<!-- Only the owner switches an agent off. -->
									<div v-if="agent.is_owner" data-section="enabled">
										<Switch
											label="Switched on"
											:modelValue="!!draft.enabled"
											:disabled="!editable"
											@update:modelValue="(v) => (draft.enabled = v ? 1 : 0)"
										/>
									</div>
									<ErrorMessage :message="errors.about" />
								</div>
							</div>

							<!-- Abilities: one sentence, then the extras -->
							<div
								v-else-if="tab.key === 'abilities'"
								data-tab-panel="abilities"
								class="flex flex-col gap-4"
								data-section="abilities"
							>
								<ul
									v-if="isCustom && (agent.abilities || []).length"
									data-ability-lines
									class="list-inside list-disc text-p-base text-ink-gray-7"
								>
									<li v-for="(line, i) in agent.abilities" :key="i">
										{{ line }}
									</li>
								</ul>
								<p v-else data-ability-line class="text-p-base text-ink-gray-7">
									{{ ABILITY_SENTENCE }}
								</p>
								<div data-section="extras" class="flex flex-col gap-4">
									<div v-for="x in extras" :key="x.key" :data-extra="x.key">
										<Switch
											:label="x.label"
											:description="x.help"
											:modelValue="!!draft[x.key]"
											:disabled="!editable"
											@update:modelValue="(v) => (draft[x.key] = v ? 1 : 0)"
										/>
									</div>
								</div>
								<!-- Apps: one tick per app; a legacy custom agent keeps its own picks -->
								<div
									v-if="!isCustom"
									data-section="apps"
									class="flex flex-col gap-2"
								>
									<span class="text-sm text-ink-gray-7">Apps</span>
									<template v-if="appRows.length">
										<div
											v-for="a in appRows"
											:key="a.key"
											:data-app="a.key"
											class="flex items-center gap-3"
										>
											<Checkbox
												:label="a.label"
												:modelValue="draft.apps.includes(a.key)"
												:disabled="!editable"
												@update:modelValue="(v) => tickApp(a.key, v)"
											/>
											<Badge
												v-if="!a.connected"
												variant="subtle"
												theme="gray"
												label="Not connected"
											/>
										</div>
										<p class="text-p-sm text-ink-gray-5">
											It uses only the apps you tick.
										</p>
									</template>
									<div v-else data-apps-empty class="flex items-center gap-2">
										<span class="text-p-sm text-ink-gray-5">{{
											agent.is_owner
												? "You have no connected apps."
												: "No apps."
										}}</span>
										<Button
											v-if="agent.is_owner"
											variant="ghost"
											label="Connect apps"
											@click="openConnectors"
										/>
									</div>
								</div>
								<ErrorMessage :message="errors.abilities" />
							</div>

							<!-- Computer (the owner's): the switch, the sites, and the rare thing folded away -->
							<div
								v-else-if="tab.key === 'computer'"
								data-tab-panel="computer"
								data-section="computer"
								class="flex flex-col gap-4"
							>
								<template v-if="agent.is_owner">
									<div>
										<Switch
											label="Give this agent a computer"
											description="A private browser for the person chatting. It starts empty each time."
											:modelValue="!!draft.computer"
											:disabled="!editable"
											@update:modelValue="
												(v) => (draft.computer = v ? 1 : 0)
											"
										/>
									</div>
									<ErrorMessage :message="errors.computer" />
									<div v-if="draft.computer" class="flex flex-col gap-2">
										<span class="text-sm text-ink-gray-7"
											>Sites it may open</span
										>
										<div class="flex flex-wrap gap-2">
											<Button
												v-for="o in SITE_MODES"
												:key="o.value"
												:label="o.label"
												:variant="
													draft.computer_sites_mode === o.value
														? 'solid'
														: 'subtle'
												"
												:disabled="!editable"
												:aria-pressed="
													draft.computer_sites_mode === o.value
														? 'true'
														: 'false'
												"
												:data-sites-mode="o.value"
												@click="draft.computer_sites_mode = o.value"
											/>
										</div>
										<template v-if="draft.computer_sites_mode === 'list'">
											<FormControl
												type="textarea"
												placeholder="example.com"
												:rows="3"
												:disabled="!editable"
												:modelValue="draft.computer_sites"
												@update:modelValue="
													(v) => (draft.computer_sites = v)
												"
											/>
											<p class="text-p-sm text-ink-gray-5">
												One per line. Use *.example.com for subdomains.
											</p>
										</template>
									</div>
								</template>
								<div v-if="agent.is_owner && showMore" class="flex flex-col gap-4">
									<div>
										<Button
											variant="ghost"
											data-more-options
											:label="moreOpen ? 'Fewer options' : 'More options'"
											:iconLeft="moreOpen ? 'chevron-down' : 'chevron-right'"
											:aria-expanded="moreOpen ? 'true' : 'false'"
											@click="moreOpen = !moreOpen"
										/>
									</div>
									<div v-if="moreOpen" class="flex flex-col gap-4">
										<div
											v-if="agent.is_owner && draft.computer"
											data-computer-ask
										>
											<Switch
												label="Ask before opening the computer"
												description="Off: it opens when you ask. People you share it with are always asked."
												:modelValue="!!draft.computer_ask_first"
												:disabled="!editable"
												@update:modelValue="
													(v) => (draft.computer_ask_first = v ? 1 : 0)
												"
											/>
										</div>
									</div>
								</div>
							</div>

							<!-- Logins: the viewer's own saved site logins, saved in their own popup -->
							<div
								v-else-if="tab.key === 'logins'"
								data-tab-panel="logins"
								data-section="logins"
								class="flex flex-col gap-4"
							>
								<SavedLoginsList
									:agent="agent.name"
									:available="!!agent.logins_available"
								/>
							</div>

							<!-- Telegram: only the owner sets the bot up -->
							<div
								v-else-if="tab.key === 'telegram'"
								data-tab-panel="telegram"
								data-section="telegram"
								class="flex flex-col gap-4"
							>
								<Switch
									label="Let people reach this agent on Telegram"
									:modelValue="!!draft.telegram_enabled"
									:disabled="!editable"
									@update:modelValue="
										(v) => (draft.telegram_enabled = v ? 1 : 0)
									"
								/>
								<template v-if="draft.telegram_enabled">
									<div
										v-if="tokenSet && !replacingToken"
										class="flex items-center gap-3"
										data-token-saved
									>
										<span class="text-p-base text-ink-gray-8"
											>A token is saved</span
										>
										<Button
											label="Replace"
											:disabled="!editable"
											@click="replacingToken = true"
										/>
									</div>
									<div
										v-else
										class="flex flex-col gap-1.5"
										@keydown.enter.prevent
									>
										<FormControl
											type="password"
											label="Bot token"
											autocomplete="off"
											:disabled="!editable"
											:modelValue="draft.telegram_bot_token"
											@update:modelValue="
												(v) => (draft.telegram_bot_token = v)
											"
										/>
										<p class="text-p-sm text-ink-gray-5">
											Paste the token from BotFather. It is stored encrypted.
										</p>
										<p class="text-p-sm text-ink-gray-5" data-bot-name-help>
											Give the bot the same name as this agent in BotFather,
											so people know who they are talking to. Jarvis also
											sets the bot's name to this agent's name.
										</p>
									</div>
									<p
										v-if="botNameLine"
										class="text-p-sm text-ink-gray-8"
										data-bot-name
									>
										{{ botNameLine }}
									</p>
									<p class="text-p-sm text-ink-gray-5">
										On Telegram this agent can only read. People link their own
										Telegram from the panel.
									</p>
									<template v-if="groupsOffered">
										<Switch
											label="Use this agent in Telegram groups"
											description="It answers when mentioned. Other people's ERP questions ask you first."
											:modelValue="!!draft.telegram_groups"
											:disabled="!editable"
											data-groups-switch
											@update:modelValue="
												(v) => (draft.telegram_groups = v ? 1 : 0)
											"
										/>
										<div
											v-if="draft.telegram_groups && groupRows.length"
											class="flex flex-col gap-1"
											data-group-list
										>
											<div
												v-for="g in groupRows"
												:key="g.name"
												class="flex items-center gap-3 rounded-lg bg-surface-gray-1 px-3 py-2"
											>
												<span
													class="flex-1 truncate text-p-base text-ink-gray-8"
													>{{ g.title || "Untitled group" }}</span
												>
												<Button
													label="Remove"
													:disabled="!editable"
													:loading="removing === g.name"
													@click="removeGroup(g)"
												/>
											</div>
										</div>
										<p
											v-if="draft.telegram_groups"
											class="text-p-sm text-ink-gray-5"
											data-group-hint
										>
											<template v-if="!groupRows.length"
												>No groups yet. </template
											>Add the bot to a group, then in the group send:
											<b>{{ groupCommand }}</b>
										</p>
									</template>
								</template>
								<ErrorMessage :message="errors.telegram || telegramProblem" />
							</div>

							<!-- Memory: the viewer's own, saved on its own -->
							<div
								v-else-if="tab.key === 'memory'"
								data-tab-panel="memory"
								class="flex flex-col gap-3"
							>
								<p class="text-p-sm text-ink-gray-5">
									What it remembers about you.
								</p>
								<AgentMemorySection :key="agent.name" :agent="agent" />
							</div>
						</div>
					</template>
				</Tabs>
			</div>
		</template>
		<template #actions>
			<div class="flex flex-wrap items-center justify-between gap-2">
				<div class="flex gap-2">
					<Button v-if="thread" label="Start over" @click="emit('restart')" />
					<Button
						v-if="agent.is_owner"
						theme="red"
						label="Delete agent"
						@click="emit('delete')"
					/>
				</div>
				<Button
					v-if="editable"
					variant="solid"
					label="Save"
					:loading="saving"
					:disabled="!changed.length"
					@click="save"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// The settings of one agent behind the gear of the panel, in tabs: About (name, look, what it is
// for, model, Switched on), Abilities (the extras and the agent's apps, one tick each), Computer (the owner's), Logins (the viewer's
// own saved site logins), Telegram (the owner's bot) and Memory (the viewer's own). Start over
// and Delete agent sit at the bottom. The owner edits; a shared person reads the same things and
// manages only their own memory and logins.
// ONE Save sends every changed field of every tab in ONE update_agent call; a refusal shows
// on the tab it belongs to and selects it. The draft is a copy: a fresh agent from the server
// updates only the fields the person has not touched, so a toggle never discards typed text.
import { computed, reactive, ref, watch } from "vue";
import {
	Badge,
	Button,
	Checkbox,
	Dialog,
	ErrorMessage,
	FormControl,
	Switch,
	Tabs,
	toast,
} from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { waitForAgentSync } from "@/lib/agentSync";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import { EXTRAS } from "@/lib/agentAbility";
import { errMessage } from "@/lib/errors";
import { useShellStore } from "@/stores/shell";
import AgentLookFields from "./AgentLookFields.vue";
import AgentMemorySection from "./AgentMemorySection.vue";
import SavedLoginsList from "./SavedLoginsList.vue";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// the tab to open on ("computer"), when the dialog opens from a card
	section: { type: String, default: "" },
	agent: { type: Object, required: true },
	// false where no chat is open (nothing to start over)
	thread: { type: Boolean, default: true },
});
const emit = defineEmits(["update:modelValue", "updated", "restart", "delete"]);

const DEFAULT_MODEL = { label: "Workspace default", value: "" };
const FIELDS = [
	"agent_name",
	"instructions",
	"avatar_shape",
	"avatar_color",
	"model_ref",
	"enabled",
	"computer",
	"computer_ask_first",
	"computer_sites_mode",
	"computer_sites",
	"telegram_enabled",
	"telegram_bot_token",
	"telegram_groups",
	"apps",
	...EXTRAS.map((x) => x.key),
];
// What the runtime says when it cannot run an agent's Telegram bot (the sentence comes from the server).
const TELEGRAM_SYNC_CODES = [
	"telegram_guard_missing",
	"telegram_policy_unreadable",
	"user_agent_telegram_unsupported",
];
const ABILITY_SENTENCE = "Reads and changes your ERP records. Every change asks you first.";
// Which tab a field lives on, and which tab a refusal belongs to first (the server checks the
// computer and the Telegram bot; the rest only fails on a name or a plain error).
const TAB_OF = {
	computer: "computer",
	computer_ask_first: "computer",
	computer_sites_mode: "computer",
	computer_sites: "computer",
	telegram_enabled: "telegram",
	telegram_bot_token: "telegram",
	telegram_groups: "telegram",
	apps: "abilities",
	...Object.fromEntries(EXTRAS.map((x) => [x.key, "abilities"])),
};
const REFUSAL_ORDER = ["computer", "telegram", "abilities", "about"];
const SITE_MODES = [
	{ value: "any", label: "Any public website" },
	{ value: "list", label: "Only these sites" },
];

const editable = computed(() => !!props.agent.can_edit);

function fromAgent(a) {
	return {
		agent_name: a.agent_name || "",
		instructions: a.instructions || "",
		avatar_shape: (a.avatar && a.avatar.shape) || AVATAR_SHAPES[0].value,
		avatar_color: (a.avatar && a.avatar.color) || AVATAR_COLORS[0].value,
		model_ref: a.model_ref || "",
		enabled: a.enabled ? 1 : 0,
		computer: a.computer ? 1 : 0,
		computer_ask_first: a.computer_ask_first ? 1 : 0,
		// the agent's real mode; anything but "any" is the list (the server fails closed)
		computer_sites_mode: a.computer_sites_mode === "any" ? "any" : "list",
		computer_sites: (a.computer_sites || []).join("\n"),
		telegram_enabled: a.telegram && a.telegram.enabled ? 1 : 0,
		// typed by the owner and sent once; the saved token is never read back
		telegram_bot_token: "",
		telegram_groups: a.telegram && a.telegram.groups_enabled ? 1 : 0,
		// the keys of the apps on the agent's list, in its order
		apps: (a.apps || []).map((x) => x.key),
		// a stored agent without the key (an older server) shows the defaults
		...Object.fromEntries(EXTRAS.map((x) => [x.key, Number(a[x.key] ?? x.on)])),
	};
}
const draft = reactive(fromAgent(props.agent));
const saving = ref(false);
const replacingToken = ref(false);
const moreOpen = ref(false);
const activeKey = ref("about");
// one message per tab, shown under the control it belongs to
const errors = reactive({});
const clearErrors = () => Object.keys(errors).forEach((k) => delete errors[k]);
const models = ref([]);

const modelOptions = computed(() => [
	DEFAULT_MODEL,
	...models.value.map((m) => ({ label: m.label || m.ref, value: m.ref })),
]);

// Another agent, or the dialog opening again: start from the stored agent, on the first tab
// (or the Computer tab when a card asked for it). The last tab is not remembered.
function openFresh() {
	Object.assign(draft, fromAgent(props.agent));
	clearErrors();
	replacingToken.value = false;
	moreOpen.value = false;
	loadModels();
	loadMyApps();
	activeKey.value =
		["computer", "abilities"].includes(props.section) &&
		tabs.value.some((t) => t.key === props.section)
			? props.section
			: "about";
}
watch(
	// one string, not an array: an array is a new value on every run and would reset the draft
	() => `${props.agent.name}|${props.modelValue}`,
	() => props.modelValue && openFresh()
);
// A fresher agent from the server (after a save elsewhere) replaces only the clean fields.
watch(
	() => fromAgent(props.agent),
	(fresh, old) => {
		for (const k of FIELDS) if (same(draft[k], old[k])) draft[k] = fresh[k];
	}
);

// The apps list is an array: compared by value and in any order, never by identity.
function same(a, b) {
	if (!Array.isArray(a) || !Array.isArray(b)) return a === b;
	return JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());
}

// The owner's connected apps, to tick for this agent (a shared person sees the agent's list only).
const shell = useShellStore();
const myApps = ref([]);
async function loadMyApps() {
	if (!props.agent.is_owner) return (myApps.value = []);
	try {
		myApps.value = ((await api.listMyApps()) || {}).apps || [];
	} catch {
		myApps.value = [];
	}
}
// Every connected app, then any app on the list the owner no longer has connected.
const appRows = computed(() => {
	const rows = myApps.value.map((a) => ({ key: a.key, label: a.label, connected: true }));
	const known = new Set(rows.map((r) => r.key));
	for (const a of props.agent.apps || [])
		if (!known.has(a.key)) rows.push({ key: a.key, label: a.label, connected: false });
	return rows;
});
function tickApp(key, on) {
	const rest = draft.apps.filter((k) => k !== key);
	draft.apps = on ? [...rest, key] : rest;
}
function openConnectors() {
	emit("update:modelValue", false);
	shell.openSettings("connectors", { browse: true });
}

// One or zero models: nothing to choose, the row is hidden. A list that fails to load hides it too.
async function loadModels() {
	try {
		models.value = (await api.listModels()) || [];
	} catch {
		models.value = [];
	}
}
if (props.modelValue) {
	loadModels();
	loadMyApps();
}

// A legacy custom agent has the routines switch only: its other abilities are its own picks.
// The web is its own switch for every agent, shown only while the workspace offers it.
const CUSTOM_EXTRAS = ["routines_enabled", "web_enabled"];
const extras = computed(() =>
	EXTRAS.filter((x) => !x.needs || props.agent[x.needs]).filter(
		(x) => props.agent.ability !== "custom" || CUSTOM_EXTRAS.includes(x.key)
	)
);

const tokenSet = computed(() => !!(props.agent.telegram && props.agent.telegram.token_set));
// The bot's display name as Telegram shows it, and its fixed @username (read only).
const botNameLine = computed(() => {
	const t = props.agent.telegram || {};
	const user = /^[A-Za-z0-9_]{5,64}$/.test(t.bot_username || "") ? ` (@${t.bot_username})` : "";
	return t.bot_name ? `Bot name on Telegram: ${t.bot_name}${user}` : "";
});
// Telegram groups (Amendments 29): offered only while the site switch is on; the owner sees the
// registered groups by title and can remove one at once (as /group off there).
const groupsOffered = computed(
	() => !!(props.agent.telegram && props.agent.telegram.groups_offered)
);
const removed = ref([]);
const groupRows = computed(() =>
	((props.agent.telegram && props.agent.telegram.groups) || []).filter(
		(g) => !removed.value.includes(g.name)
	)
);
const removing = ref("");
// The form the runtime lets through in a group: the command WITH the bot's mention (live,
// 2026-12-02: a bare "/group on" never reaches the bot).
const groupCommand = computed(() => {
	const name = (props.agent.telegram && props.agent.telegram.bot_username) || "";
	return /^[A-Za-z0-9_]{5,64}$/.test(name) ? `@${name} /group on` : "@your_bot /group on";
});
async function removeGroup(g) {
	removing.value = g.name;
	try {
		await api.removeChannelGroup(props.agent.name, g.name);
		removed.value = [...removed.value, g.name];
		toast.success("Removed. The bot stays quiet in that group.");
	} catch (e) {
		errors.telegram = errMessage(e);
	} finally {
		removing.value = "";
	}
}
// The runtime could not run the bot (this server cannot check Telegram senders): its own sentence.
const telegramProblem = computed(() => {
	const sync = props.agent.sync || {};
	return sync.status === "Failed" && TELEGRAM_SYNC_CODES.includes(sync.error)
		? sync.message || ""
		: "";
});

const isCustom = computed(() => props.agent.ability === "custom");
const showComputerTab = computed(() => !!props.agent.computer_available && !!props.agent.is_owner);
// More options holds the rare thing: ask first, while the computer is on.
const showMore = computed(() => !!draft.computer);

// A tab only when it has something for this viewer.
const tabs = computed(() => {
	const list = [
		{ key: "about", label: "About" },
		{ key: "abilities", label: "Abilities" },
	];
	if (showComputerTab.value) list.push({ key: "computer", label: "Computer" });
	// Logins: always, for every viewer (each sees their own); while saved logins are off it says so.
	list.push({ key: "logins", label: "Logins" });
	if (props.agent.is_owner) list.push({ key: "telegram", label: "Telegram" });
	list.push({ key: "memory", label: "Memory" });
	return list.map((t) => ({ ...t, problem: !!errors[t.key] }));
});
const tabIndex = computed(() =>
	Math.max(
		0,
		tabs.value.findIndex((t) => t.key === activeKey.value)
	)
);
const selectTab = (i) => (activeKey.value = tabs.value[i]?.key || "about");

// The fields that differ from the stored agent.
const changed = computed(() => {
	const base = fromAgent(props.agent);
	return FIELDS.filter((k) => {
		// the computer's own settings ride along only while it is on
		if (
			["computer_ask_first", "computer_sites", "computer_sites_mode"].includes(k) &&
			!draft.computer
		)
			return false;
		// the list rides along only while "Only these sites" is chosen
		if (k === "computer_sites" && draft.computer_sites_mode !== "list") return false;
		if (k === "telegram_bot_token")
			return !!draft.telegram_enabled && !!draft.telegram_bot_token.trim();
		if (k === "agent_name") return draft.agent_name.trim() !== base.agent_name;
		return !same(draft[k], base[k]);
	});
});

const siteList = (text) =>
	String(text || "")
		.split("\n")
		.map((l) => l.trim())
		.filter(Boolean);

// The bot reaches the runtime a moment after the save. If this server cannot run it, say so
// in the server's own words even though the dialog has closed.
async function watchTelegramSync() {
	const name = props.agent.name;
	let last = null;
	const state = await waitForAgentSync(() => api.getAgent(name), {
		onAgent: (dto) => (last = dto),
	});
	if (last) emit("updated", { ...props.agent, ...last });
	const sync = (last && last.sync) || {};
	if (state === "failed" && TELEGRAM_SYNC_CODES.includes(sync.error) && sync.message) {
		toast.error(sync.message);
	}
}

// The tab a refusal belongs to: the first of the tabs with a change, computer and Telegram
// first (the server checks those); a lone name or brief change belongs to About.
function refusalTab(keys) {
	const tabsWithChange = new Set(keys.map((k) => TAB_OF[k] || "about"));
	return REFUSAL_ORDER.find((t) => tabsWithChange.has(t)) || "about";
}

async function save() {
	clearErrors();
	if (!draft.agent_name.trim()) {
		errors.about = "Give your agent a name.";
		activeKey.value = "about";
		return;
	}
	const keys = [...changed.value];
	const fields = {};
	for (const k of keys) {
		if (k === "agent_name") fields[k] = draft.agent_name.trim();
		else if (k === "computer_sites") fields[k] = siteList(draft.computer_sites);
		else if (k === "telegram_bot_token") fields[k] = draft.telegram_bot_token.trim();
		else fields[k] = draft[k];
	}
	saving.value = true;
	try {
		const res = await api.updateAgent(props.agent.name, fields);
		emit("updated", { ...props.agent, ...res });
		toast.success("Saved.");
		emit("update:modelValue", false);
		if (fields.telegram_enabled === 1 || fields.telegram_bot_token) watchTelegramSync();
	} catch (e) {
		const tab = refusalTab(keys);
		// a refused computer goes back to off, as the stored agent has it
		if (tab === "computer" && keys.includes("computer"))
			draft.computer = props.agent.computer ? 1 : 0;
		errors[tab] = errMessage(e);
		activeKey.value = tab;
	} finally {
		saving.value = false;
	}
}
</script>
