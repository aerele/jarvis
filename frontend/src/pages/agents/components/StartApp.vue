<template>
	<div class="flex flex-col gap-4" data-start-app-form>
		<div>
			<label class="mb-1.5 block text-xs text-ink-gray-5">App</label>
			<Select
				data-start-app
				:modelValue="model.app || undefined"
				:options="appOptions"
				placeholder="Pick an app"
				@update:modelValue="(v) => patch({ app: String(v), action: '', args: {} })"
			/>
		</div>
		<template v-if="model.app">
			<p v-if="gone" data-action-gone class="text-p-base text-ink-gray-7">
				No longer available. Pick another.
			</p>
			<div>
				<label class="mb-1.5 block text-xs text-ink-gray-5">What to watch</label>
				<Select
					data-start-action
					:modelValue="model.action || undefined"
					:options="actionOptions"
					placeholder="Pick one"
					@update:modelValue="(v) => pickAction(String(v))"
				/>
				<p v-if="action && action.description" class="mt-1 text-p-sm text-ink-gray-5">
					{{ action.description }}
				</p>
			</div>
			<div v-for="a in action ? action.args : []" :key="a.name" data-start-arg>
				<label class="mb-1.5 block text-xs text-ink-gray-5">
					{{ a.label }}{{ a.required ? " *" : "" }}
				</label>
				<Select
					v-if="a.kind === 'check'"
					:modelValue="model.args[a.name] || undefined"
					:options="YES_NO"
					placeholder="Pick one"
					@update:modelValue="(v) => setArg(a.name, String(v))"
				/>
				<Select
					v-else-if="a.kind === 'choice'"
					:modelValue="model.args[a.name] || undefined"
					:options="choices(a)"
					placeholder="Pick one"
					@update:modelValue="(v) => setArg(a.name, String(v))"
				/>
				<TextInput
					v-else
					:type="a.kind === 'number' ? 'number' : a.kind === 'date' ? 'date' : 'text'"
					:modelValue="model.args[a.name] || ''"
					@update:modelValue="(v) => setArg(a.name, v)"
				/>
				<p v-if="a.help" class="mt-1 text-p-sm text-ink-gray-5">{{ a.help }}</p>
			</div>
			<p v-if="action" class="text-p-sm text-ink-gray-5" data-start-every>
				Jarvis checks every {{ everyMinutes }} minutes.
			</p>
		</template>
	</div>
</template>

<script setup>
// An app event: the app, what to watch, and that action's own arguments. Every list comes from
// the server (`get_start_apps`); an action that left the list is shown as gone, not kept.
import { computed } from "vue";
import { Select, TextInput } from "frappe-ui";
import { YES_NO, argsFromServer } from "@/lib/startControls";

const props = defineProps({
	model: { type: Object, required: true },
	apps: { type: Array, default: () => [] },
	everyMinutes: { type: Number, default: 5 },
});
const emit = defineEmits(["update:model"]);

const patch = (p) => emit("update:model", { ...props.model, ...p });
const app = computed(() => props.apps.find((a) => a.key === props.model.app) || null);
const action = computed(
	() => (app.value && app.value.actions.find((a) => a.id === props.model.action)) || null
);
// A stored action the list no longer has.
const gone = computed(() => !!props.model.action && !action.value);
const appOptions = computed(() => {
	const rows = props.apps.map((a) => ({ value: a.key, label: a.label }));
	const k = props.model.app;
	return k && !rows.some((r) => r.value === k) ? [{ value: k, label: k }, ...rows] : rows;
});
const actionOptions = computed(() =>
	((app.value && app.value.actions) || []).map((a) => ({ value: a.id, label: a.label }))
);
const choices = (a) => (a.options || []).map((o) => ({ value: String(o.value), label: o.label }));
const setArg = (name, v) => patch({ args: { ...props.model.args, [name]: v } });
function pickAction(id) {
	const next = app.value.actions.find((a) => a.id === id);
	patch({ action: id, args: argsFromServer(next, {}) });
}
</script>
