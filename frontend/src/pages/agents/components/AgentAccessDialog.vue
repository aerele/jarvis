<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'Share agent', size: 'md' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div class="flex flex-col gap-4">
				<p class="text-p-base text-ink-gray-6">
					People and roles you add can use this agent with their own permissions.
				</p>

				<div class="flex flex-wrap gap-1.5">
					<div
						v-for="e in entries"
						:key="e.type + ':' + e.principal"
						:data-chip="e.type + ':' + e.principal"
						class="flex h-6 items-center gap-1 rounded bg-surface-gray-2 px-2 text-sm text-ink-gray-8"
					>
						<span data-chip-name class="truncate">{{ e.label || e.principal }}</span>
						<span
							v-if="e.type === 'User' && e.label && e.label !== e.principal"
							data-chip-email
							class="truncate text-ink-gray-5"
							>{{ e.principal }}</span
						>
						<Button
							variant="ghost"
							icon="x"
							class="!h-4 !w-4"
							:label="'Remove ' + e.principal"
							:data-remove="e.type + ':' + e.principal"
							@click="remove(e)"
						/>
					</div>
					<span v-if="!entries.length" class="text-sm text-ink-gray-4">Nobody yet</span>
				</div>

				<div @focusin="search.prime()" @click="search.prime()">
					<Autocomplete
						:options="options"
						:modelValue="null"
						placeholder="Add a person or a role…"
						@update:query="search.onQuery"
						@update:modelValue="(o) => o && add(o)"
					/>
				</div>
				<ErrorMessage :message="error" />
			</div>
		</template>
		<template #actions>
			<div class="flex justify-end gap-2">
				<Button label="Cancel" @click="emit('update:modelValue', false)" />
				<Button variant="solid" label="Save" :loading="saving" @click="save" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Share dialog: who may use the agent. The list is saved with visibility Shared, or
// Private when it is empty. One picker for people and roles, copied from AgentAccessEditor (Autocomplete + useLinkSearch).
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Autocomplete, Button, Dialog, ErrorMessage } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { errMessage } from "@/lib/errors";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	agent: { type: Object, required: true },
});
const emit = defineEmits(["update:modelValue", "saved"]);

const entries = ref([]);
const saving = ref(false);
const error = ref("");

const search = useLinkSearch((q) => api.searchShareTargets(q), { debounceMs: 200 });
onBeforeUnmount(() => search.cleanup());

watch(
	() => props.modelValue,
	(open) => {
		if (!open) return;
		entries.value = (props.agent.access || []).map((a) => ({ type: a.type, principal: a.principal }));
		error.value = "";
		search.reprime();
		nameEntries();
	},
	{ immediate: true }
);

const taken = (type) => new Set(entries.value.filter((e) => e.type === type).map((e) => e.principal));
const TYPE_LABEL = { User: "Person", Role: "Role" };
const options = computed(() =>
	search.options.value
		.filter((t) => !taken(t.type).has(t.principal))
		.map((t) => ({
			value: t.type + ":" + t.principal,
			label: `${t.label || t.principal} (${TYPE_LABEL[t.type] || t.type})`,
			type: t.type,
			principal: t.principal,
			name: t.label || t.principal,
		}))
);

function add({ type, principal, name }) {
	if (!taken(type).has(principal)) entries.value = [...entries.value, { type, principal, label: name }];
}

// People already shared with come back as bare emails: look each one up for its name.
async function nameEntries() {
	const people = entries.value.filter((e) => e.type === "User");
	await Promise.all(
		people.map(async (e) => {
			try {
				const hits = (await api.searchShareTargets(e.principal)) || [];
				const hit = hits.find((t) => t.type === "User" && t.principal === e.principal);
				if (hit) entries.value = entries.value.map((x) => (x === e ? { ...x, label: hit.label } : x));
			} catch {
				// the chip keeps the email
			}
		})
	);
}
function remove(e) {
	entries.value = entries.value.filter((x) => !(x.type === e.type && x.principal === e.principal));
}

async function save() {
	saving.value = true;
	error.value = "";
	try {
		const access = entries.value.map(({ type, principal }) => ({ type, principal }));
		const res = await api.setAccess(props.agent.name, access.length ? "Shared" : "Private", access);
		emit("saved", res);
		emit("update:modelValue", false);
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		saving.value = false;
	}
}
</script>
