<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'Share template', size: 'md' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<div class="flex flex-col gap-4">
				<p class="text-p-base text-ink-gray-6">
					People and roles you add can see this template and make agents from it.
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

				<!-- Search box and an inline list inside the dialog body, as the agent share dialog:
				     not the frappe-ui Autocomplete, whose popover loses the typed text inside a Dialog. -->
				<div class="flex flex-col gap-1" @keydown.enter.prevent="addFirst">
					<FormControl
						type="text"
						placeholder="Add a person or a role…"
						autocomplete="off"
						:modelValue="search.query.value"
						@update:modelValue="search.onQuery"
					/>
					<div
						v-if="showList"
						class="max-h-48 overflow-y-auto rounded border"
						role="group"
						aria-label="People and roles"
					>
						<Button
							v-for="o in options"
							:key="o.value"
							variant="ghost"
							class="!h-auto !w-full !justify-start !rounded-none !px-3 !py-1.5"
							:data-pick="o.value"
							@click="add(o)"
						>
							<span class="flex items-center gap-2">
								<span class="text-sm text-ink-gray-8">{{ o.name }}</span>
								<span
									v-if="o.type === 'User' && o.name !== o.principal"
									class="text-xs text-ink-gray-5"
									>{{ o.principal }}</span
								>
								<Badge
									variant="subtle"
									theme="gray"
									:label="TYPE_LABEL[o.type] || o.type"
								/>
							</span>
						</Button>
						<p
							v-if="search.loading.value && !options.length"
							class="px-3 py-2 text-p-sm text-ink-gray-5"
						>
							Searching…
						</p>
						<p
							v-else-if="!options.length && typed"
							class="px-3 py-2 text-p-sm text-ink-gray-5"
						>
							No one matches.
						</p>
					</div>
				</div>
				<!-- A calm note, not a second confirm: shown while the list holds someone new. -->
				<p v-if="residual && added" data-residual class="text-p-sm text-ink-gray-7">
					{{ residual }}
				</p>
				<ErrorMessage :message="error" />
			</div>
		</template>
		<template #actions>
			<div class="flex justify-end gap-2">
				<Button label="Cancel" @click="emit('update:modelValue', false)" />
				<Button
					variant="solid"
					label="Save"
					:loading="saving"
					:disabled="loading"
					@click="save"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Share dialog for a template (owner only): a copy of AgentAccessDialog. The list is saved with
// visibility Shared, or Private when it is empty. The saved list comes from get_template (the
// card has none), which also brings the fixed `residual` line. The server decides who may be
// added, how many, and who reaches the whole site: its sentence is shown as it comes.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Badge, Button, Dialog, ErrorMessage, FormControl } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { useLinkSearch } from "@/composables/useLinkSearch";
import { errMessage } from "@/lib/errors";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// the card of the template to share
	template: { type: Object, default: null },
});
const emit = defineEmits(["update:modelValue", "saved"]);

const entries = ref([]);
const saved = ref([]);
const residual = ref("");
const loading = ref(false);
const saving = ref(false);
const error = ref("");

const search = useLinkSearch((q) => api.searchShareTargets(q), { debounceMs: 200 });
onBeforeUnmount(() => search.cleanup());

const key = (e) => e.type + ":" + e.principal;
// Someone is on the list who was not there when it opened: the share gets wider.
const added = computed(() => entries.value.some((e) => !saved.value.includes(key(e))));

async function open() {
	entries.value = [];
	saved.value = [];
	residual.value = "";
	error.value = "";
	search.reprime();
	search.prime();
	loading.value = true;
	try {
		const view = await api.getTemplate(props.template.name);
		entries.value = (view.access || []).map((a) => ({
			type: a.principal_type,
			principal: a.principal,
		}));
		saved.value = entries.value.map(key);
		residual.value = view.residual || "";
		nameEntries();
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		loading.value = false;
	}
}

watch(
	() => props.modelValue,
	(on) => {
		if (on && props.template) open();
	},
	{ immediate: true }
);

const taken = (type) =>
	new Set(entries.value.filter((e) => e.type === type).map((e) => e.principal));
const TYPE_LABEL = { User: "Person", Role: "Role" };
// "No one matches" is said only after the person has typed: an empty box, or one cleared by a
// pick, has nothing to match, so the list shows what there is or nothing.
const typed = computed(() => search.query.value.trim() !== "");
const options = computed(() =>
	search.options.value
		.filter((t) => !taken(t.type).has(t.principal))
		.map((t) => ({
			value: t.type + ":" + t.principal,
			type: t.type,
			principal: t.principal,
			name: t.label || t.principal,
		}))
);

const showList = computed(() => options.value.length > 0 || typed.value);

function add({ type, principal, name }) {
	if (taken(type).has(principal)) return;
	entries.value = [...entries.value, { type, principal, label: name }];
	search.onQuery("");
}
const addFirst = () => options.value.length && add(options.value[0]);

// People already shared with come back as bare emails: look each one up for its name.
async function nameEntries() {
	const people = entries.value.filter((e) => e.type === "User");
	await Promise.all(
		people.map(async (e) => {
			try {
				const hits = (await api.searchShareTargets(e.principal)) || [];
				const hit = hits.find((t) => t.type === "User" && t.principal === e.principal);
				if (hit)
					entries.value = entries.value.map((x) =>
						x === e ? { ...x, label: hit.label } : x
					);
			} catch {
				// the chip keeps the email
			}
		})
	);
}
function remove(e) {
	entries.value = entries.value.filter(
		(x) => !(x.type === e.type && x.principal === e.principal)
	);
}

async function save() {
	saving.value = true;
	error.value = "";
	try {
		const access = entries.value.map(({ type, principal }) => ({ type, principal }));
		const res = await api.setTemplateAccess(
			props.template.name,
			access.length ? "Shared" : "Private",
			access
		);
		emit("saved", res);
		emit("update:modelValue", false);
	} catch (e) {
		error.value = errMessage(e);
	} finally {
		saving.value = false;
	}
}
</script>
