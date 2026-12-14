<template>
	<div class="flex flex-col gap-4" data-step="dry-run">
		<p class="text-p-base text-ink-gray-7">
			Jarvis tries your steps on your last records. Nothing is saved or sent.
		</p>
		<div><Button variant="solid" :label="hasRun ? 'Rehearse again' : 'Rehearse'" :loading="busy" @click="emit('rehearse')" /></div>

		<div v-if="purpose" class="rounded-xl bg-surface-gray-2 p-4 text-p-base text-ink-gray-8" data-purpose>
			<div v-for="row in PURPOSE" :key="row.key" class="mb-2 last:mb-0">
				<div class="font-medium text-ink-gray-9">{{ row.label }}</div>
				<div v-for="line in lines(row.key)" :key="line">{{ line }}</div>
			</div>
		</div>

		<div v-for="(p, work_part) in parts" :key="work_part" class="rounded-xl bg-surface-gray-2 p-4">
			<div class="mb-2 flex items-center gap-2">
				<span class="flex-1 text-base font-medium text-ink-gray-9">{{ p.title }}</span>
				<Badge v-if="p.verdict" :theme="p.verdict === 'right' ? 'green' : 'red'" :label="p.verdict" />
			</div>
			<p v-if="!p.rehearsable" class="text-p-base text-ink-gray-7">{{ p.words }}</p>
			<template v-else>
				<div v-for="(c, i) in p.cases" :key="i" class="border-t border-outline-gray-1 py-3 first:border-t-0">
					<div class="text-p-sm text-ink-gray-7">{{ c.record }}</div>
					<div v-for="n in c.nodes" :key="n.node" class="flex items-start gap-2 text-p-base text-ink-gray-9">
						<FeatherIcon
							:name="n.ok ? 'check' : 'alert-triangle'"
							class="mt-0.5 size-4 shrink-0"
							:class="n.ok ? 'text-ink-green-3' : 'text-ink-amber-3'"
						/>
						<span>{{ n.words }}</span>
					</div>
					<div class="mt-2 grid grid-cols-2 gap-3 text-p-base">
						<div>
							<div class="text-p-sm text-ink-gray-7">I would prepare</div>
							{{ show(c.draft) }}
						</div>
						<div>
							<div class="text-p-sm text-ink-gray-7">Yours: {{ c.yours && c.yours.record }}</div>
							{{ show(c.yours) }}
						</div>
					</div>
				</div>
				<div class="mt-3 flex gap-2">
					<Button label="Right" :variant="p.verdict === 'right' ? 'solid' : 'outline'" @click="emit('mark', work_part, 'right')" />
					<Button label="Wrong" :variant="p.verdict === 'wrong' ? 'solid' : 'outline'" @click="emit('mark', work_part, 'wrong')" />
				</div>
			</template>
		</div>
		<div v-if="hasRun"><Button variant="solid" label="Next" @click="emit('next')" /></div>
	</div>
</template>

<script setup>
import { computed } from "vue";
import { Badge, Button, FeatherIcon } from "frappe-ui";

const props = defineProps({ setup: { type: Object, required: true }, busy: Boolean });
const emit = defineEmits(["rehearse", "mark", "next"]);

const PURPOSE = [
	{ key: "will", label: "It will" },
	{ key: "never", label: "It will never" },
	{ key: "asks_before", label: "It asks before" },
	{ key: "approvers", label: "Who approves" },
];
const run = computed(() => props.setup.dry_run || {});
const parts = computed(() => run.value.parts || {});
const purpose = computed(() => run.value.purpose || null);
const hasRun = computed(() => Object.keys(parts.value).length > 0);
const lines = (k) => [].concat((purpose.value && purpose.value[k]) || []);
// one record as "party, amount, date" (the keys the server fills)
const show = (r) =>
	r ? [r.party, r.amount, r.date].filter((v) => v !== undefined && v !== "").join(", ") : "";
</script>
