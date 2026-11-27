<template>
	<div class="flex flex-col gap-5 p-5">
		<div>
			<h2 class="text-lg font-medium text-ink-gray-9">Integrations</h2>
			<p class="text-p-base text-ink-gray-6">
				The tools, apps and model this agent can use.
			</p>
		</div>

		<template v-if="agent.can_edit">
			<Select
				label="Model"
				:options="modelOptions"
				:modelValue="draft.model_ref"
				@update:modelValue="(v) => (draft.model_ref = v)"
			/>

			<UserAgentToolPicker
				v-model="draft.tools"
				:groups="groups"
				:max-tools="maxTools"
				:loading="toolsLoading"
			/>

			<div v-if="actionGroups.length" class="flex flex-col gap-1">
				<span class="block text-xs text-ink-gray-5">App actions</span>
				<div class="max-h-56 overflow-y-auto rounded border">
					<template v-for="g in actionGroups" :key="g.connector">
						<div
							class="bg-surface-gray-1 px-3 py-1 text-xs font-medium text-ink-gray-6"
						>
							{{ g.label }}
						</div>
						<Checkbox
							v-for="a in g.actions"
							:key="a.action"
							class="px-1"
							padding
							:label="a.action_label || a.action"
							:modelValue="hasAction(a)"
							@update:modelValue="(on) => setAction(a, on)"
						/>
					</template>
				</div>
			</div>

			<div v-if="skills.length" class="flex flex-col gap-1">
				<span class="block text-xs text-ink-gray-5">Skills</span>
				<div class="max-h-56 overflow-y-auto rounded border">
					<Checkbox
						v-for="s in skills"
						:key="s.name"
						class="px-1"
						padding
						:label="s.title || s.name"
						:modelValue="draft.skills.includes(s.name)"
						@update:modelValue="(on) => setSkill(s.name, on)"
					/>
				</div>
			</div>

			<div class="flex flex-col gap-2">
				<span class="block text-xs text-ink-gray-5">Telegram</span>
				<div class="flex items-center gap-3">
					<Badge
						variant="subtle"
						:theme="linked ? 'green' : 'gray'"
						:label="linked ? 'Linked' : 'Not linked'"
					/>
					<Button
						v-if="linked"
						label="Unlink Telegram"
						:loading="busy === 'unlink'"
						@click="unlink"
					/>
					<Button
						v-else
						label="Link Telegram"
						:loading="busy === 'link'"
						@click="link"
					/>
				</div>
				<p v-if="linkInfo" class="text-p-base text-ink-gray-8">
					Send <b>/link {{ linkInfo.code }}</b> to @{{ linkInfo.bot_username }} on
					Telegram.
				</p>
			</div>

			<div class="flex justify-end">
				<Button variant="solid" label="Save" :loading="saving" @click="save" />
			</div>
		</template>

		<div v-else class="flex flex-col gap-2 text-p-base text-ink-gray-8">
			<div>Model: {{ modelLabel }}</div>
			<div class="flex flex-col gap-1">
				<span class="text-xs text-ink-gray-5">Tools</span>
				<div v-if="(agent.tools || []).length" class="flex flex-wrap gap-1.5">
					<Badge
						v-for="t in agent.tools"
						:key="t"
						variant="subtle"
						theme="gray"
						:label="t"
					/>
				</div>
				<span v-else class="text-ink-gray-5">None</span>
			</div>
			<div>Skills: {{ (agent.skills || []).length }}</div>
		</div>
	</div>
</template>

<script setup>
// Integrations tab: model, ERP tools, app actions, skills and the Telegram link.
// Editable by the owner only; everyone else sees a summary.
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { Badge, Button, Checkbox, Select, toast } from "frappe-ui";
import UserAgentToolPicker from "../UserAgentToolPicker.vue";
import * as api from "@/api/agentsFramework";
import { listPickableTools } from "@/api/userAgents";
import { errHtml } from "@/lib/errors";

const props = defineProps({ agent: { type: Object, required: true } });
const emit = defineEmits(["updated"]);

const DEFAULT_MODEL = { label: "Workspace default", value: "" };

const models = ref([]);
const actions = ref([]);
const skills = ref([]);
const groups = ref([]);
const maxTools = ref(64);
const toolsLoading = ref(false);
const busy = ref("");
const saving = ref(false);
const linkInfo = ref(null);
const linked = ref(!!(props.agent.telegram && props.agent.telegram.linked));

const draft = reactive({
	model_ref: props.agent.model_ref || "",
	tools: [...(props.agent.tools || [])],
	connector_actions: (props.agent.connector_actions || []).map((a) => ({ ...a })),
	skills: [...(props.agent.skills || [])],
});

const modelOptions = computed(() => [
	DEFAULT_MODEL,
	...models.value.map((m) => ({ label: m.label || m.ref, value: m.ref })),
]);
const modelLabel = computed(() => {
	const m = models.value.find((x) => x.ref === props.agent.model_ref);
	return m ? m.label : DEFAULT_MODEL.label;
});

const actionGroups = computed(() => {
	const by = new Map();
	for (const a of actions.value) {
		if (!by.has(a.connector))
			by.set(a.connector, { connector: a.connector, label: a.connector_label, actions: [] });
		by.get(a.connector).actions.push(a);
	}
	return [...by.values()];
});
const hasAction = (a) =>
	draft.connector_actions.some((x) => x.connector === a.connector && x.action === a.action);
function setAction(a, on) {
	const rest = draft.connector_actions.filter(
		(x) => !(x.connector === a.connector && x.action === a.action)
	);
	draft.connector_actions = on ? [...rest, { connector: a.connector, action: a.action }] : rest;
}
function setSkill(name, on) {
	const rest = draft.skills.filter((s) => s !== name);
	draft.skills = on ? [...rest, name] : rest;
}

async function loadLists() {
	if (!props.agent.can_edit) {
		models.value = await safe(api.listModels());
		return;
	}
	toolsLoading.value = true;
	const [m, a, s, t] = await Promise.all([
		safe(api.listModels()),
		safe(api.listConnectorActionsForPick()),
		safe(api.listSkillsForPick()),
		safe(listPickableTools(), null),
	]);
	models.value = m;
	actions.value = a;
	skills.value = s;
	if (t) {
		groups.value = t.groups || [];
		if (t.max_tools) maxTools.value = t.max_tools;
	}
	toolsLoading.value = false;
}
// A list that fails to load is shown empty; saving still works for the rest.
const safe = (p, fallback = []) => p.catch(() => fallback);

async function save() {
	saving.value = true;
	try {
		const res = await api.updateAgent(props.agent.name, {
			model_ref: draft.model_ref,
			tools: draft.tools,
			connector_actions: draft.connector_actions,
			skills: draft.skills,
		});
		emit("updated", { ...props.agent, ...res });
		toast.success("Saved.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		saving.value = false;
	}
}

async function link() {
	busy.value = "link";
	try {
		linkInfo.value = await api.startChannelLink(props.agent.name);
		startPolling();
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

// After a code is shown, ask the server every 5 seconds for up to 10 minutes whether
// the person has sent it to the bot.
const POLL_MS = 5000;
const POLL_MAX = 120;
let pollTimer = null;
function stopPolling() {
	clearInterval(pollTimer);
	pollTimer = null;
}
function startPolling() {
	stopPolling();
	let ticks = 0;
	pollTimer = setInterval(async () => {
		if (++ticks >= POLL_MAX) stopPolling();
		try {
			const res = await api.getAgent(props.agent.name);
			if (pollTimer === null && ticks < POLL_MAX) return;
			if (res && res.telegram && res.telegram.linked) {
				stopPolling();
				linked.value = true;
				linkInfo.value = null;
				emit("updated", { ...props.agent, ...res });
			}
		} catch (e) {
			// keep polling; the next tick tries again
		}
	}, POLL_MS);
}
onBeforeUnmount(stopPolling);

async function unlink() {
	stopPolling();
	busy.value = "unlink";
	try {
		await api.unlinkChannel(props.agent.name);
		linked.value = false;
		linkInfo.value = null;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		busy.value = "";
	}
}

onMounted(loadLists);
</script>
