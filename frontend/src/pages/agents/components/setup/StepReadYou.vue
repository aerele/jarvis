<template>
	<div class="flex flex-col gap-3" data-step="read-you">
		<StepSkeleton v-if="busy && !looked" />
		<template v-else>
			<div v-if="looked && personName" class="flex items-center gap-3" data-person>
				<span
					class="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-surface-gray-3 text-p-sm font-medium text-ink-gray-8"
					>{{ initials }}</span
				>
				<div class="min-w-0">
					<div class="text-base text-ink-gray-9">{{ personName }}</div>
					<div v-if="employeeSub" class="text-p-sm text-ink-gray-7">
						{{ employeeSub }}
					</div>
				</div>
			</div>

			<div
				v-if="facts.length"
				class="divide-y divide-outline-gray-1 rounded-lg bg-surface-gray-2"
				data-facts
			>
				<div
					v-for="f in facts"
					:key="f.key"
					class="flex items-start justify-between gap-3 px-3 py-2 text-p-sm"
					:data-row="f.key"
				>
					<span class="shrink-0 text-ink-gray-7">{{ f.label }}</span>
					<span class="text-right">
						<span class="block text-ink-gray-9">{{ f.value }}</span>
						<span v-if="f.sub" class="block text-p-xs text-ink-gray-6">{{
							f.sub
						}}</span>
					</span>
				</div>
			</div>

			<p v-if="timeInErp" class="-mt-1 text-p-xs text-ink-gray-6" data-time-how>
				Active time counts reports, lists and pages you opened, records you saved, exports,
				prints and logins in ERPNext. Each 15 minutes with any of these counts as 15
				minutes. Opening a form without saving it is not logged by ERPNext.
			</p>

			<div v-if="activity.length" class="flex flex-col gap-1.5">
				<div class="text-p-sm font-medium text-ink-gray-8">
					Made in the last {{ days }} days
				</div>
				<div class="flex flex-wrap gap-1.5">
					<span
						v-for="a in activity"
						:key="a.doctype"
						class="inline-flex items-center gap-1.5 rounded-full bg-surface-gray-2 px-2.5 py-1 text-p-sm text-ink-gray-8"
						data-row="activity"
					>
						{{ a.doctype }}
						<span class="font-medium text-ink-gray-9">{{ a.made }}</span>
						<Badge v-if="a.is_custom" theme="gray" size="sm" label="Custom" />
					</span>
				</div>
			</div>

			<div class="flex items-center gap-2">
				<Button
					variant="ghost"
					size="sm"
					label="Look again"
					:loading="busy"
					@click="emit('read')"
				>
					<template #prefix><FeatherIcon name="rotate-cw" class="size-3.5" /></template>
				</Button>
				<span v-if="profile.looked_up_at" class="text-p-xs text-ink-gray-6" data-looked-at>
					Read {{ timeAgo(profile.looked_up_at) }}
				</span>
			</div>
		</template>
	</div>
</template>

<script setup>
// Step 1, About you: what Jarvis read (role, manager, approvers, roles, time in the ERP, the last 90 days). Reads
// defensively: org.roles and the approvers may be missing, and there may be no employee record.
import { computed } from "vue";
import { Badge, Button, FeatherIcon } from "frappe-ui";
import StepSkeleton from "./StepSkeleton.vue";
import { timeAgo } from "@/utils/datetime";
import { approverWords, durationWords } from "./steps";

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
const personName = computed(() =>
	employee.value
		? employee.value.employee_name || employee.value.name
		: profile.value.full_name || "",
);
const employeeSub = computed(() =>
	[employee.value?.designation, employee.value?.department, employee.value?.branch]
		.filter(Boolean)
		.join(" · "),
);
const initials = computed(() =>
	String(personName.value)
		.split(/\s+/)
		.filter(Boolean)
		.slice(0, 2)
		.map((w) => w[0].toUpperCase())
		.join(""),
);
const roles = computed(() => org.value.roles || []);
const approverRows = computed(() =>
	Object.entries(org.value.approvers || {})
		.map(([doctype, v]) => ({ doctype, who: approverWords(v) }))
		.filter((r) => r.who),
);
const days = computed(() => (profile.value.activity && profile.value.activity.days) || 90);
const activity = computed(() => {
	const dts = (profile.value.activity && profile.value.activity.doctypes) || {};
	const custom = Object.fromEntries(
		(props.setup.parts || []).map((p) => [p.doctype, p.is_custom]),
	);
	return Object.entries(dts)
		.map(([doctype, a]) => ({
			doctype,
			made: Number((a && a.made) || 0),
			is_custom: !!custom[doctype],
		}))
		.filter((a) => a.made)
		.sort((x, y) => y.made - x.made);
});
const timeInErp = computed(() => {
	const t = (profile.value.activity && profile.value.activity.time) || {};
	if (!t.active_days) return null;
	return {
		value: `About ${durationWords(t.minutes_per_day)} a day`,
		sub: `on ${t.active_days} of the last ${t.days || days.value} days`,
	};
});
// The small rows under her name, empty ones left out.
const facts = computed(() =>
	[
		{ key: "manager", label: "Reports to", value: manager.value },
		...approverRows.value.map((a) => ({
			key: `approver-${a.doctype}`,
			label: `Approves your ${a.doctype}`,
			value: a.who,
		})),
		{ key: "roles", label: "Roles", value: roles.value.join(", ") },
		{ key: "time", label: "Active in ERPNext", ...(timeInErp.value || {}) },
	].filter((f) => f.value),
);
</script>
