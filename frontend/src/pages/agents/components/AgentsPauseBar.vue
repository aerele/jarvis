<template>
	<div v-if="state.paused || state.can_change" data-pause-bar class="shrink-0 border-b">
		<div class="flex items-center gap-3 px-5 py-2 text-p-base text-ink-gray-7">
			<span v-if="state.paused" data-paused-banner class="min-w-0 flex-1">
				All agents are paused{{
					state.paused_by_name ? ` by ${state.paused_by_name}` : ""
				}}.
			</span>
			<span v-else class="flex-1" />
			<Button
				v-if="state.can_change"
				data-pause-toggle
				:label="state.paused ? 'Turn agents back on' : 'Pause all agents'"
				:loading="saving"
				@click="toggle"
			/>
		</div>
		<Dialog v-model="open" :options="{ title: 'Pause all agents', size: 'sm' }">
			<template #body-content>
				<FormControl
					v-model="reason"
					type="text"
					label="Reason (optional)"
					:maxlength="140"
				/>
			</template>
			<template #actions>
				<div class="flex justify-end gap-2">
					<Button label="Cancel" @click="open = false" />
					<Button
						variant="solid"
						label="Pause all agents"
						:loading="saving"
						data-pause-confirm
						@click="apply(1)"
					/>
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script setup>
// BASE-7: the site-wide "Pause all agents" switch. A banner while paused, for everyone; the
// button only for people who may change it. The switch stays fresh from the realtime event.
import { inject, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { Button, Dialog, FormControl, toast } from "frappe-ui";
import { getAgentsPause, setAgentsPause } from "@/api/agentsFramework";
import { errHtml } from "@/lib/errors";

const EVENT = "jarvis_agents_paused";
const state = reactive({ paused: false, paused_by_name: "", can_change: false });
const open = ref(false);
const reason = ref("");
const saving = ref(false);
const socket = inject("$socket", null);

function take(data) {
	if (data) Object.assign(state, data);
}
async function refresh() {
	try {
		take(await getAgentsPause());
	} catch {
		// the banner stays as it was; the next event or visit asks again
	}
}

function toggle() {
	if (state.paused) apply(0);
	else {
		reason.value = "";
		open.value = true;
	}
}
async function apply(paused) {
	saving.value = true;
	try {
		const res = await setAgentsPause(paused, paused ? reason.value.trim() : "");
		take(res);
		open.value = false;
		if (res.runs_stopped > 0) toast.success(`Stopped ${res.runs_stopped} runs.`);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		saving.value = false;
	}
}

onMounted(() => {
	refresh();
	socket?.on(EVENT, refresh);
});
onBeforeUnmount(() => socket?.off(EVENT, refresh));
</script>
