<template>
	<!-- frappe-ui has no Drawer, so the run opens in a Dialog (ActivityDetailDialog precedent). -->
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'Run details', size: 'xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body-content>
			<template v-if="run">
				<div class="flex flex-wrap items-center gap-2">
					<Badge
						variant="subtle"
						:theme="runStatusTheme(run.status)"
						:label="runStatusLabel(run.status)"
					/>
					<span class="text-sm text-ink-gray-6">{{ run.trigger }}</span>
					<span v-if="duration" class="text-sm text-ink-gray-5">{{ duration }}</span>
				</div>

				<p
					v-if="run.error"
					class="mt-3 whitespace-pre-wrap rounded bg-surface-red-1 p-3 text-sm text-ink-red-4"
				>
					{{ run.error }}
				</p>

				<div v-if="run.steps && run.steps.length" class="mt-4 divide-y rounded-lg border">
					<div
						v-for="s in run.steps"
						:key="s.step_no"
						class="flex flex-col gap-1 px-3 py-2.5"
						:data-step="s.step_no"
					>
						<div class="flex items-center gap-2">
							<span class="text-base font-medium text-ink-gray-8">
								{{ s.step_no }}. {{ s.label || s.step }}
							</span>
							<Badge
								variant="subtle"
								:theme="stepStatusTheme(s.status)"
								:label="s.status"
							/>
							<span class="flex-1" />
							<span class="text-sm text-ink-gray-5">{{ stepDuration(s) }}</span>
						</div>
						<div class="text-sm text-ink-gray-6">
							Run as {{ s.run_as || "-" }}
							<template v-if="s.model_used">, model {{ s.model_used }}</template>
						</div>
						<div v-if="s.input_summary" class="text-sm text-ink-gray-6">
							{{ s.input_summary }}
						</div>
						<div v-if="s.error" class="text-sm text-ink-red-4">{{ s.error }}</div>
						<div v-if="s.output_summary" class="text-sm text-ink-gray-8">
							{{ s.output_summary }}
						</div>
					</div>
				</div>
			</template>
		</template>
		<template #body-actions>
			<div v-if="run && run.status === 'failed'" class="flex justify-end">
				<Button variant="solid" label="Retry" :loading="retrying" @click="retry" />
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// One routine run: its status, error text and every step with run_as, model used and
// output. A failed run shows Retry, which starts a new run.
import { computed, ref } from "vue";
import { Badge, Button, Dialog, toast } from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";
import {
	runDuration,
	runStatusLabel,
	runStatusTheme,
	stepDuration,
	stepStatusTheme,
} from "@/lib/agentRuns";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	run: { type: Object, default: null },
});
const emit = defineEmits(["update:modelValue", "retried"]);

const retrying = ref(false);
const duration = computed(() => runDuration(props.run));

async function retry() {
	retrying.value = true;
	try {
		const fresh = await api.retryRun(props.run.name);
		emit("retried", fresh);
		emit("update:modelValue", false);
		toast.success("Run started again.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		retrying.value = false;
	}
}
</script>
