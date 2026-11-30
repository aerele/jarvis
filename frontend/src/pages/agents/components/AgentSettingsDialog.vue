<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'Agent settings', size: '2xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div class="flex max-h-[70vh] flex-col gap-6 overflow-y-auto pr-1">
				<section class="flex flex-col gap-2">
					<h3 class="text-base font-medium text-ink-gray-9">Name</h3>
					<FormControl
						type="text"
						:disabled="!editable"
						:modelValue="draft.agent_name"
						@update:modelValue="(v) => (draft.agent_name = v)"
					/>
				</section>

				<section class="flex flex-col gap-2">
					<h3 class="text-base font-medium text-ink-gray-9">Look</h3>
					<AgentLookFields
						:disabled="!editable"
						:shape="draft.avatar_shape"
						:color="draft.avatar_color"
						@update:shape="(v) => (draft.avatar_shape = v)"
						@update:color="(v) => (draft.avatar_color = v)"
					/>
				</section>

				<section class="flex flex-col gap-2">
					<h3 class="text-base font-medium text-ink-gray-9">What it does</h3>
					<FormControl
						v-if="editable"
						type="textarea"
						:rows="6"
						:modelValue="draft.instructions"
						@update:modelValue="(v) => (draft.instructions = v)"
					/>
					<p v-else data-brief class="whitespace-pre-wrap text-p-base text-ink-gray-8">
						{{ agent.instructions }}
					</p>
				</section>

				<section class="flex flex-col gap-2" data-section="abilities">
					<h3 class="text-base font-medium text-ink-gray-9">What it may do</h3>
					<ul
						v-if="(agent.abilities || []).length"
						data-ability-lines
						class="list-inside list-disc text-p-sm text-ink-gray-6"
					>
						<li v-for="(line, i) in agent.abilities" :key="i">{{ line }}</li>
					</ul>
				</section>

				<section data-section="extras" class="flex flex-col gap-2">
					<h3 class="text-base font-medium text-ink-gray-9">Extras</h3>
					<div
						v-for="x in extras"
						:key="x.key"
						class="flex flex-col gap-1"
						:data-extra="x.key"
					>
						<div class="flex items-center gap-3">
							<Switch
								:modelValue="!!draft[x.key]"
								:disabled="!editable"
								@update:modelValue="(v) => (draft[x.key] = v ? 1 : 0)"
							/>
							<span class="text-p-base text-ink-gray-8">{{ x.label }}</span>
						</div>
						<p class="text-p-sm text-ink-gray-5">{{ x.help }}</p>
					</div>
				</section>

				<section v-if="models.length > 1" class="flex flex-col gap-2">
					<h3 class="text-base font-medium text-ink-gray-9">Model</h3>
					<Select
						:options="modelOptions"
						:disabled="!editable"
						:modelValue="draft.model_ref"
						@update:modelValue="(v) => (draft.model_ref = v)"
					/>
				</section>

				<section class="flex flex-col gap-2">
					<h3 class="text-base font-medium text-ink-gray-9">
						What it remembers about you
					</h3>
					<AgentMemorySection :key="agent.name" :agent="agent" />
				</section>

				<section
					v-if="agent.computer_available && (agent.is_owner || agent.logins_available)"
					ref="computerEl"
					data-section="computer"
					class="flex flex-col gap-2"
				>
					<h3 class="text-base font-medium text-ink-gray-9">Computer</h3>
					<template v-if="agent.is_owner">
						<div class="flex items-center gap-3">
							<Switch
								:modelValue="!!draft.computer"
								:disabled="!editable || computerBusy"
								@update:modelValue="toggleComputer"
							/>
							<span class="text-p-base text-ink-gray-8"
								>Give this agent a computer</span
							>
						</div>
						<p class="text-p-sm text-ink-gray-5">
							A private browser and command line for the person chatting. It starts
							empty each time.
						</p>
						<ErrorMessage :message="computerError" />
						<template v-if="draft.computer">
							<div class="flex items-center gap-3" data-computer-ask>
								<Switch
									:modelValue="!!draft.computer_ask_first"
									:disabled="!editable"
									@update:modelValue="
										(v) => (draft.computer_ask_first = v ? 1 : 0)
									"
								/>
								<span class="text-p-base text-ink-gray-8"
									>Ask before opening the computer</span
								>
							</div>
							<p class="text-p-sm text-ink-gray-5">
								Off: it opens when you ask it to use it. Anyone you share the agent
								with is always asked.
							</p>
							<div class="flex flex-col gap-2">
								<span class="text-sm text-ink-gray-7">Sites it may open</span>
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
							</div>
							<p
								v-if="draft.computer_sites_mode === 'any'"
								class="text-p-sm text-ink-gray-5"
							>
								The agent can open any public site.
							</p>
							<template v-else>
								<FormControl
									type="textarea"
									placeholder="example.com"
									:rows="4"
									:disabled="!editable"
									:modelValue="draft.computer_sites"
									@update:modelValue="(v) => (draft.computer_sites = v)"
								/>
								<p class="text-p-sm text-ink-gray-5">
									Only these sites open. Use *.example.com for subdomains.
								</p>
							</template>
						</template>
					</template>
					<SavedLoginsList v-if="agent.logins_available" class="mt-2" />
				</section>

				<!-- Only the owner sets the bot up. People link their own Telegram from the panel. -->
				<section v-if="agent.is_owner" data-section="telegram" class="flex flex-col gap-2">
					<h3 class="text-base font-medium text-ink-gray-9">Telegram</h3>
					<div class="flex items-center gap-3">
						<Switch
							:modelValue="!!draft.telegram_enabled"
							:disabled="!editable"
							@update:modelValue="(v) => (draft.telegram_enabled = v ? 1 : 0)"
						/>
						<span class="text-p-base text-ink-gray-8"
							>Let people reach this agent on Telegram</span
						>
					</div>
					<template v-if="draft.telegram_enabled">
						<div
							v-if="tokenSet && !replacingToken"
							class="flex items-center gap-3"
							data-token-saved
						>
							<span class="text-p-base text-ink-gray-8">A token is saved</span>
							<Button
								label="Replace"
								:disabled="!editable"
								@click="replacingToken = true"
							/>
						</div>
						<template v-else>
							<FormControl
								type="password"
								label="Bot token"
								autocomplete="off"
								:disabled="!editable"
								:modelValue="draft.telegram_bot_token"
								@update:modelValue="(v) => (draft.telegram_bot_token = v)"
							/>
							<p class="text-p-sm text-ink-gray-5">
								Create a bot with BotFather in Telegram and paste its token here.
								It is stored encrypted and never shown again.
							</p>
						</template>
						<p class="text-p-sm text-ink-gray-5">
							On Telegram this agent can only read. People link their own Telegram
							from the agent panel.
						</p>
					</template>
					<ErrorMessage :message="telegramProblem" />
				</section>

				<!-- Only the owner switches an agent off: a shared person has no Enabled switch. -->
				<section v-if="agent.is_owner" data-section="enabled" class="flex flex-col gap-2">
					<h3 class="text-base font-medium text-ink-gray-9">Enabled</h3>
					<Switch
						:modelValue="!!draft.enabled"
						:disabled="!editable"
						@update:modelValue="(v) => (draft.enabled = v ? 1 : 0)"
					/>
				</section>

				<ErrorMessage :message="error" />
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
// The settings of one agent behind the gear of the panel: name, look, what it does (the
// brief), what it may do, the model, what it remembers about you, the owner's Telegram bot, Enabled, and at the bottom
// Start over and Delete agent. The owner edits; a shared person reads the same things
// (the brief stays readable, a recorded safety guard) and manages only their own memory.
// Save sends the changed fields in ONE update_agent call. The draft is a copy: a fresh agent
// from the server updates only the fields the person has not touched, so a toggle never
// discards typed text.
import { computed, nextTick, reactive, ref, watch } from "vue";
import { Button, Dialog, ErrorMessage, FormControl, Select, Switch, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { waitForAgentSync } from "@/lib/agentSync";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import { EXTRAS } from "@/lib/agentAbility";
import { errMessage } from "@/lib/errors";
import AgentLookFields from "./AgentLookFields.vue";
import AgentMemorySection from "./AgentMemorySection.vue";
import SavedLoginsList from "./SavedLoginsList.vue";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// the part to scroll to on open ("computer"), when the dialog opens from a card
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
	...EXTRAS.map((x) => x.key),
];
// What the runtime says when it cannot run an agent's Telegram bot (the sentence comes from the server).
const TELEGRAM_SYNC_CODES = [
	"telegram_guard_missing",
	"telegram_policy_unreadable",
	"user_agent_telegram_unsupported",
];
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
		// a stored agent without the key (an older server) shows the defaults
		...Object.fromEntries(EXTRAS.map((x) => [x.key, Number(a[x.key] ?? x.on)])),
	};
}
const draft = reactive(fromAgent(props.agent));
const saving = ref(false);
const error = ref("");
const computerEl = ref(null);
const computerBusy = ref(false);
const replacingToken = ref(false);
const computerError = ref("");
const models = ref([]);

const modelOptions = computed(() => [
	DEFAULT_MODEL,
	...models.value.map((m) => ({ label: m.label || m.ref, value: m.ref })),
]);

// Another agent, or the dialog opening again: start from the stored agent.
watch(
	// one string, not an array: an array is a new value on every run and would reset the draft
	() => `${props.agent.name}|${props.modelValue}`,
	() => {
		if (props.modelValue) {
			Object.assign(draft, fromAgent(props.agent));
			error.value = "";
			computerError.value = "";
			replacingToken.value = false;
			loadModels();
			if (props.section === "computer") {
				nextTick(() => computerEl.value?.scrollIntoView?.({ block: "center" }));
			}
		}
	}
);
// A fresher agent from the server (after a save elsewhere) replaces only the clean fields.
watch(
	() => fromAgent(props.agent),
	(fresh, old) => {
		for (const k of FIELDS) if (draft[k] === old[k]) draft[k] = fresh[k];
	}
);

// One or zero models: nothing to choose, the row is hidden. A list that fails to load hides it too.
async function loadModels() {
	try {
		models.value = (await api.listModels()) || [];
	} catch {
		models.value = [];
	}
}
if (props.modelValue) loadModels();

// A legacy custom agent has the routines switch only: its other abilities are its own picks.
const extras = computed(() =>
	props.agent.ability === "custom" ? EXTRAS.filter((x) => x.key === "routines_enabled") : EXTRAS
);

const tokenSet = computed(() => !!(props.agent.telegram && props.agent.telegram.token_set));
// The runtime could not run the bot (this server cannot check Telegram senders): its own sentence.
const telegramProblem = computed(() => {
	const sync = props.agent.sync || {};
	return sync.status === "Failed" && TELEGRAM_SYNC_CODES.includes(sync.error)
		? sync.message || ""
		: "";
});

// The fields that differ from the stored agent.
const changed = computed(() => {
	const base = fromAgent(props.agent);
	return FIELDS.filter((k) => {
		if (k === "computer_ask_first" && !draft.computer) return false;
		// the switch saves on its own; the sites ride Save and only while it is on
		if (k === "computer") return false;
		if ((k === "computer_sites" || k === "computer_sites_mode") && !draft.computer)
			return false;
		// the list rides along only while "Only these sites" is chosen
		if (k === "computer_sites" && draft.computer_sites_mode !== "list") return false;
		if (k === "telegram_bot_token")
			return !!draft.telegram_enabled && !!draft.telegram_bot_token.trim();
		if (k === "agent_name") return draft.agent_name.trim() !== base.agent_name;
		return draft[k] !== base[k];
	});
});

const siteList = (text) =>
	String(text || "")
		.split("\n")
		.map((l) => l.trim())
		.filter(Boolean);

// The switch saves at once, so the backend's plain refusal (the computer does not fit this
// ability level) shows right under it and the switch goes back.
async function toggleComputer(on) {
	computerError.value = "";
	computerBusy.value = true;
	draft.computer = on ? 1 : 0;
	try {
		const res = await api.updateAgent(props.agent.name, { computer: on ? 1 : 0 });
		emit("updated", { ...props.agent, ...res });
	} catch (e) {
		draft.computer = on ? 0 : 1;
		computerError.value = errMessage(e);
	} finally {
		computerBusy.value = false;
	}
}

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

async function save() {
	if (!draft.agent_name.trim()) {
		error.value = "Give your agent a name.";
		return;
	}
	error.value = "";
	const fields = {};
	for (const k of changed.value) {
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
		error.value = errMessage(e);
	} finally {
		saving.value = false;
	}
}
</script>
