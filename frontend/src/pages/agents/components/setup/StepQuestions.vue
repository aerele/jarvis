<template>
	<div class="flex flex-col gap-4" data-step="questions">
		<AgentLookFields v-model:shape="shape" v-model:color="color" card>
			<FormControl
				type="text"
				label="Name"
				placeholder="e.g. Supplier bills"
				:modelValue="name"
				@update:modelValue="(v) => (name = v)"
			/>
		</AgentLookFields>
		<FormControl
			type="textarea"
			label="Things it must never do (one on each line)"
			:rows="4"
			:modelValue="never"
			@update:modelValue="(v) => (never = v)"
		/>
		<FormControl
			type="checkbox"
			label="I confirm the agent must never do these"
			:modelValue="confirmed"
			@update:modelValue="(v) => (confirmed = !!v)"
		/>
		<FormControl
			v-for="q in questions"
			:key="q.key"
			:type="q.type === 'choice' ? 'select' : q.type === 'yesno' ? 'checkbox' : q.type === 'number' ? 'number' : 'text'"
			:label="q.text"
			:options="(q.choices || []).map((c) => ({ label: String(c), value: c }))"
			:modelValue="tmpl[q.key]"
			@update:modelValue="(v) => (tmpl[q.key] = v)"
		/>
		<div><Button variant="solid" label="Next" :loading="busy" @click="save" /></div>
	</div>
</template>

<script setup>
import { reactive, ref } from "vue";
import { Button, FormControl } from "frappe-ui";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import AgentLookFields from "../AgentLookFields.vue";

const props = defineProps({
	setup: { type: Object, required: true },
	questions: { type: Array, default: () => [] },
	busy: Boolean,
});
const emit = defineEmits(["save", "invalid"]);

const id = props.setup.identity || {};
const ans = props.setup.answers || {};
const name = ref(id.agent_name || "");
const shape = ref(id.avatar_shape || AVATAR_SHAPES[0].value);
const color = ref(id.avatar_color || AVATAR_COLORS[0].value);
const never = ref((ans.never || []).join("\n"));
const confirmed = ref(!!ans.never_confirmed);
const tmpl = reactive({ ...(ans.template || {}) });
props.questions.forEach((q) => {
	if (tmpl[q.key] === undefined && q.default !== undefined) tmpl[q.key] = q.default;
});

function save() {
	if (!name.value.trim()) return emit("invalid", "Give your agent a name.");
	emit("save", {
		agent_name: name.value.trim(),
		avatar_shape: shape.value,
		avatar_color: color.value,
		never: never.value.split("\n").map((s) => s.trim()).filter(Boolean),
		never_confirmed: confirmed.value,
		...tmpl,
	});
}
</script>
