<template>
	<div class="flex flex-col gap-4" data-step="questions">
		<AgentLookFields v-model:shape="shape" v-model:color="color" card>
			<FormControl
				type="text"
				label="Name"
				placeholder="e.g. Accounts helper"
				:modelValue="name"
				@update:modelValue="(v) => (name = v)"
			/>
		</AgentLookFields>

		<div class="flex flex-col gap-2">
			<div class="text-base font-medium text-ink-gray-9">It will never</div>
			<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2" data-never>
				<div v-for="(r, i) in never" :key="r" class="flex items-center gap-3 px-4 py-3">
					<FeatherIcon name="x" class="size-4 shrink-0 text-ink-red-3" />
					<span class="min-w-0 flex-1 text-base text-ink-gray-9">{{ r }}</span>
					<Button variant="ghost" icon="trash-2" :aria-label="`Remove ${r}`" @click="never.splice(i, 1)" />
				</div>
				<div class="flex items-center gap-3 px-4 py-3" data-always-never>
					<FeatherIcon name="x" class="size-4 shrink-0 text-ink-red-3" />
					<span class="min-w-0 flex-1 text-base text-ink-gray-9">
						Submit, pay, post or file anything without your approval
					</span>
					<span class="text-p-sm text-ink-gray-6">Always on</span>
				</div>
				<div v-if="adding" class="flex items-center gap-2 px-4 py-3">
					<FormControl
						class="flex-1"
						type="text"
						placeholder="e.g. Email anyone outside the company without asking you"
						:modelValue="draft"
						@update:modelValue="(v) => (draft = v)"
						@keydown.enter="addRule"
					/>
					<Button label="Add" data-add-rule @click="addRule" />
				</div>
				<div v-else class="px-2 py-1">
					<Button variant="ghost" label="Add a rule" @click="adding = true">
						<template #prefix><FeatherIcon name="plus" class="size-4" /></template>
					</Button>
				</div>
			</div>
		</div>

		<FormControl
			type="checkbox"
			label="I confirm my agent must never do these."
			:modelValue="confirmed"
			@update:modelValue="(v) => (confirmed = !!v)"
		/>
	</div>
</template>

<script setup>
// Step 5, Name and rules: name, face and colour, the "It will never" list and its confirm.
// The template's questions are on step 4 now. Next saves through `save()`.
import { ref, watch } from "vue";
import { Button, FeatherIcon, FormControl } from "frappe-ui";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import AgentLookFields from "../AgentLookFields.vue";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["save", "invalid", "look"]);

const TEAL = AVATAR_COLORS.find((c) => c.label === "Teal").value; // the default face colour
const DEFAULT_NEVER = [
	"Approve, submit or cancel a document",
	"Make a payment final",
	"Email anyone outside the company without asking you",
];
const id = props.setup.identity || {};
const ans = props.setup.answers || {};
const name = ref(id.agent_name || "");
// Change rules: the agent's own face is shown as stored; a blank colour stays blank unless she picks one.
const editing = !!props.setup.edit;
const shape = ref(id.avatar_shape || (editing ? "" : AVATAR_SHAPES[0].value));
const color = ref(id.avatar_color || (editing ? "" : TEAL));
const never = ref([...(ans.never || DEFAULT_NEVER)]);
const confirmed = ref(!!ans.never_confirmed);
// The dialog header follows what is typed and picked here, before anything is saved.
watch(
	[name, shape, color],
	() => emit("look", { name: name.value.trim(), shape: shape.value, color: color.value }),
	{ immediate: true }
);
const adding = ref(false);
const draft = ref("");

function addRule() {
	const r = draft.value.trim();
	if (r && !never.value.includes(r)) never.value.push(r);
	draft.value = "";
	adding.value = false;
}

function save() {
	if (!name.value.trim()) return emit("invalid", "Give your agent a name.");
	emit("save", {
		agent_name: name.value.trim(),
		avatar_shape: shape.value,
		avatar_color: color.value,
		never: never.value,
		never_confirmed: confirmed.value,
	});
}
defineExpose({ save });
</script>
