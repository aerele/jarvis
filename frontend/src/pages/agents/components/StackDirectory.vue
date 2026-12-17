<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: detail ? detail.stack_name : 'Browse stacks', size: '3xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<!-- Detail: one stack, with Add / Remove. -->
			<div v-if="detail" data-stack-detail class="flex flex-col gap-4">
				<div>
					<Button
						variant="ghost"
						size="sm"
						iconLeft="arrow-left"
						label="Back to stacks"
						@click="closeDetail"
					/>
				</div>
				<div class="flex flex-wrap items-center gap-2">
					<Badge
						v-if="detail.aerele"
						variant="subtle"
						theme="blue"
						label="By Aerele"
					/>
					<span v-if="detail.version" class="text-p-sm text-ink-gray-6">
						{{ detail.version }}
					</span>
					<Badge v-if="isAdded(detail)" variant="subtle" theme="green" label="Added" />
				</div>
				<p v-if="detail.description" class="m-0 text-p-base text-ink-gray-8">
					{{ detail.description }}
				</p>

				<div v-if="detailLoading" class="py-6 text-center text-p-sm text-ink-gray-5">
					Loading...
				</div>
				<template v-else-if="full">
					<section v-if="full.skills.length" data-detail-skills class="flex flex-col gap-1">
						<h4 class="text-sm font-medium text-ink-gray-9">Skills</h4>
						<ul class="m-0 flex list-none flex-col gap-1.5 p-0">
							<li v-for="s in full.skills" :key="s.name" class="text-p-sm">
								<span class="text-ink-gray-9">{{ s.name }}</span
								><span v-if="oneLine(s.description)" class="text-ink-gray-6"
									>: {{ oneLine(s.description) }}</span
								>
							</li>
						</ul>
					</section>
					<section v-if="full.routines.length" data-detail-routines class="flex flex-col gap-1">
						<h4 class="text-sm font-medium text-ink-gray-9">Routines it brings</h4>
						<ul class="m-0 flex list-none flex-col gap-1.5 p-0">
							<li v-for="(r, i) in full.routines" :key="i" class="text-p-sm">
								<span class="text-ink-gray-9">{{ r.title }}</span
								><span v-if="r.summary" class="text-ink-gray-6">: {{ r.summary }}</span>
							</li>
						</ul>
					</section>
					<section v-if="full.principles" data-detail-rules class="flex flex-col gap-1">
						<h4 class="text-sm font-medium text-ink-gray-9">Rules it follows</h4>
						<p class="m-0 text-p-sm text-ink-gray-7">{{ full.principles }}</p>
					</section>
					<section v-if="full.apps.length" data-detail-apps class="flex flex-col gap-1">
						<h4 class="text-sm font-medium text-ink-gray-9">Needs</h4>
						<p class="m-0 text-p-sm text-ink-gray-7">{{ full.apps.join(", ") }}</p>
					</section>
				</template>

				<p v-if="addBlock" data-add-reason class="m-0 text-p-sm text-ink-gray-7">
					{{ addBlock }}
				</p>
				<ErrorMessage :message="error" />
				<div class="flex justify-end gap-2">
					<Button
						v-if="isAdded(detail)"
						data-remove-stack
						label="Remove"
						:loading="busy"
						@click="removeStack"
					/>
					<Button
						v-else
						data-add-stack
						variant="solid"
						:label="'Add to ' + agentLabel"
						:disabled="Boolean(addBlock)"
						:loading="busy"
						@click="addStack"
					/>
				</div>
			</div>

			<!-- Browse: the same shape as the connector directory. -->
			<div v-else class="flex flex-col gap-4">
				<div class="flex flex-wrap items-center justify-between gap-3">
					<FormControl
						type="text"
						class="w-72 max-w-full"
						placeholder="Search stacks"
						:modelValue="query"
						@update:modelValue="(v) => (query = v)"
					>
						<template #prefix>
							<FeatherIcon name="search" class="size-4 text-ink-gray-5" />
						</template>
						<template v-if="query" #suffix>
							<button
								type="button"
								aria-label="Clear search"
								class="flex items-center text-ink-gray-4 hover:text-ink-gray-7"
								@click="query = ''"
							>
								<FeatherIcon name="x" class="size-3.5" />
							</button>
						</template>
					</FormControl>
					<TabButtons
						:buttons="tabButtons"
						:modelValue="tab"
						@update:modelValue="onTab"
					/>
				</div>

				<div v-if="categories.length" class="flex flex-wrap gap-2">
					<Button
						v-for="c in categories"
						:key="c.value"
						:label="c.label"
						size="sm"
						:variant="category === c.value ? 'subtle' : 'ghost'"
						@click="category = c.value"
					/>
				</div>

				<p v-if="loadError" class="py-8 text-center text-p-sm text-ink-gray-5">
					Could not load stacks.
				</p>
				<p
					v-else-if="!filtered.length"
					data-empty
					class="py-8 text-center text-p-sm text-ink-gray-5"
				>
					{{ emptyText }}
				</p>
				<div v-else class="grid grid-cols-1 gap-3 sm:grid-cols-2">
					<StackCard
						v-for="s in filtered"
						:key="s.name"
						:stack="s"
						:added="isAdded(s)"
						@open="openDetail"
					/>
				</div>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Browse stacks: the stacks marketplace, built like the connector directory (ConnectorDirectory,
// ConnectorCard): search, category chips, a card grid, "Added" on what the agent already has.
// Two tabs: By Aerele, and Your company (stacks shared with the person, or their own published
// ones). A card opens a detail view with Add or Remove. The owner only sees this dialog; the
// Browse button that opens it is hidden for everyone else.
import { computed, ref, watch } from "vue";
import { Badge, Button, Dialog, ErrorMessage, FeatherIcon, FormControl, TabButtons } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errMessage } from "@/lib/errors";
import StackCard from "@/pages/agents/components/StackCard.vue";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	agent: { type: Object, required: true },
	// The agent's pins (agent.stacks), for the "Added" badge and the cap.
	pins: { type: Array, default: () => [] },
	maxPins: { type: Number, default: 6 },
});
const emit = defineEmits(["update:modelValue", "pins"]);

const all = ref([]);
const loadError = ref(false);
const tab = ref("aerele");
const query = ref("");
const category = ref("all");
const detail = ref(null);
const full = ref(null);
const detailLoading = ref(false);
const busy = ref(false);
const error = ref("");

const tabButtons = [
	{ label: "By Aerele", value: "aerele" },
	{ label: "Your company", value: "company" },
];

watch(
	() => props.modelValue,
	async (open) => {
		if (!open) return;
		detail.value = null;
		full.value = null;
		error.value = "";
		query.value = "";
		category.value = "all";
		loadError.value = false;
		try {
			all.value = (await api.listStacks()) || [];
		} catch (e) {
			all.value = [];
			loadError.value = true;
		}
	},
	{ immediate: true },
);

const inTab = computed(() =>
	all.value.filter((s) => (tab.value === "aerele" ? s.aerele : !s.aerele)),
);

const categories = computed(() => {
	const keys = [...new Set(inTab.value.map((s) => s.category).filter(Boolean))];
	return keys.length
		? [{ value: "all", label: "All" }, ...keys.map((k) => ({ value: k, label: label(k) }))]
		: [];
});

const filtered = computed(() => {
	const q = query.value.trim().toLowerCase();
	return inTab.value
		.filter((s) => {
			if (category.value !== "all" && s.category !== category.value) return false;
			if (!q) return true;
			return (
				(s.stack_name || "").toLowerCase().includes(q) ||
				(s.description || "").toLowerCase().includes(q)
			);
		})
		.sort((a, b) => Boolean(a.unavailable) - Boolean(b.unavailable));
});

const emptyText = computed(() =>
	!inTab.value.length && tab.value === "company"
		? "No stacks from your company yet."
		: "No stacks match.",
);

const label = (key) => key.charAt(0).toUpperCase() + key.slice(1).replace(/_/g, " ");
const oneLine = (text) => (text || "").split("\n")[0].trim();
const agentLabel = computed(() => props.agent.agent_name || "this agent");

const isAdded = (s) => props.pins.some((p) => p.stack === s.name);

// Why Add is off, in plain words; "" when it is on.
const addBlock = computed(() => {
	if (!detail.value || isAdded(detail.value)) return "";
	if (!props.agent.is_owner) return "Only the owner can add stacks.";
	if (props.pins.length >= props.maxPins)
		return `This agent already uses ${props.maxPins} stacks. Remove one to add another.`;
	return "";
});

function onTab(value) {
	tab.value = value;
	category.value = "all";
}

async function openDetail(stack) {
	detail.value = stack;
	full.value = null;
	error.value = "";
	detailLoading.value = true;
	try {
		const d = (await api.getStack(stack.name)) || {};
		full.value = {
			skills: d.skills || [],
			routines: d.playbooks || [],
			principles: d.principles || "",
			apps: (d.needs && d.needs.apps) || stack.apps || [],
		};
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		detailLoading.value = false;
	}
}

function closeDetail() {
	detail.value = null;
	full.value = null;
	error.value = "";
}

async function run(call) {
	busy.value = true;
	error.value = "";
	try {
		emit("pins", (await call()) || []);
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		busy.value = false;
	}
}

const addStack = () => run(() => api.addAgentStack(props.agent.name, detail.value.name));
const removeStack = () => run(() => api.removeAgentStack(props.agent.name, detail.value.name));
</script>
