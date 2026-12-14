<template>
	<div class="flex flex-col gap-4" data-step="read-you">
		<div v-if="busy && !looked" class="flex items-center gap-2 text-p-base text-ink-gray-7" data-loading>
			<LoadingIndicator class="size-4" />
			Looking at your role and your last 90 days.
		</div>
		<template v-else>
			<p class="text-p-base text-ink-gray-7">
				Jarvis read your role and your last 90 days in ERPNext. Nothing was changed. Only you see
				this.
			</p>
			<p
				v-if="looked && !employee"
				class="rounded-xl bg-surface-gray-2 p-4 text-p-base text-ink-gray-8"
				data-no-employee
			>
				Jarvis found no employee record for you. You can go on. It will ask you more later.
			</p>
			<div v-else-if="employee" class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
				<div class="flex items-center gap-3 px-4 py-3">
					<span
						class="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-surface-gray-3 text-p-sm font-medium text-ink-gray-8"
						>{{ initials }}</span
					>
					<div class="min-w-0">
						<div class="text-base text-ink-gray-9">{{ employee.employee_name || employee.name }}</div>
						<div class="text-p-sm text-ink-gray-7">{{ employeeSub }}</div>
					</div>
				</div>
				<div v-if="manager" class="flex items-center justify-between gap-3 px-4 py-3" data-row="manager">
					<span class="text-base text-ink-gray-7">Reports to</span>
					<span class="text-base text-ink-gray-9">{{ manager }}</span>
				</div>
				<div
					v-for="a in approverRows"
					:key="a.doctype"
					class="flex items-center justify-between gap-3 px-4 py-3"
					data-row="approver"
				>
					<span class="text-base text-ink-gray-7">Approves your {{ a.doctype }}</span>
					<span class="text-base text-ink-gray-9">{{ a.who }}</span>
				</div>
			</div>
			<div
				v-if="roles.length"
				class="flex items-start justify-between gap-3 rounded-xl bg-surface-gray-2 px-4 py-3"
				data-row="roles"
			>
				<span class="text-base text-ink-gray-7">Your roles</span>
				<span class="text-right text-base text-ink-gray-9">{{ roles.join(", ") }}</span>
			</div>

			<div v-if="activity.length" class="flex flex-col gap-2">
				<div class="text-base font-medium text-ink-gray-9">Your last 90 days</div>
				<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
					<div
						v-for="a in activity"
						:key="a.doctype"
						class="flex items-center gap-2 px-4 py-3"
						data-row="activity"
					>
						<span class="text-base text-ink-gray-9">{{ a.doctype }}</span>
						<Badge v-if="a.is_custom" theme="gray" label="Custom" />
						<span class="flex-1" />
						<span class="text-base" :class="a.made ? 'text-ink-gray-9' : 'text-ink-gray-7'">{{
							a.made ? `${a.made} made` : "No records"
						}}</span>
					</div>
				</div>
			</div>
			<div class="flex items-center gap-2">
				<Button variant="ghost" label="Look again" :loading="busy" @click="emit('read')">
					<template #prefix><FeatherIcon name="rotate-cw" class="size-4" /></template>
				</Button>
				<span v-if="profile.looked_up_at" class="text-p-sm text-ink-gray-7" data-looked-at>
					Read {{ timeAgo(profile.looked_up_at) }}
				</span>
			</div>
		</template>
	</div>
</template>

<script setup>
// Step 1, About you: what Jarvis read (role, manager, approvers, roles, the last 90 days). Reads
// defensively: org.roles and the approvers may be missing, and there may be no employee record.
import { computed } from "vue";
import { Badge, Button, FeatherIcon, LoadingIndicator } from "frappe-ui";
import { timeAgo } from "@/utils/datetime";
import { approverWords } from "./steps";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["read"]);

const profile = computed(() => props.setup.profile || {});
const org = computed(() => profile.value.org || {});
const looked = computed(() => !!profile.value.looked_up_at || "employee" in org.value);
const employee = computed(() => {
	const e = "employee" in org.value ? org.value.employee : profile.value.employee;
	return e && (e.employee_name || e.name) ? e : null;
});
const managers = computed(() => org.value.managers || profile.value.managers || []);
const manager = computed(() => {
	const m = managers.value[0];
	if (!m) return "";
	if (typeof m === "string") return m;
	return [m.name || m.role_words, m.designation].filter(Boolean).join(", ");
});
const employeeSub = computed(() =>
	[employee.value.designation, employee.value.department, employee.value.branch]
		.filter(Boolean)
		.join(" · ")
);
const initials = computed(() =>
	String(employee.value.employee_name || employee.value.name || "")
		.split(/\s+/)
		.filter(Boolean)
		.slice(0, 2)
		.map((w) => w[0].toUpperCase())
		.join("")
);
const roles = computed(() => org.value.roles || []);
const approverRows = computed(() =>
	Object.entries(org.value.approvers || {})
		.map(([doctype, v]) => ({ doctype, who: approverWords(v) }))
		.filter((r) => r.who)
);
const activity = computed(() => {
	const dts = (profile.value.activity && profile.value.activity.doctypes) || {};
	const custom = Object.fromEntries((props.setup.parts || []).map((p) => [p.doctype, p.is_custom]));
	return Object.entries(dts).map(([doctype, a]) => ({
		doctype,
		made: Number((a && a.made) || 0),
		is_custom: !!custom[doctype],
	}));
});
</script>
