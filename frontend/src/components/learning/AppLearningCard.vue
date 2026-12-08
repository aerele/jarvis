<template>
	<section>
		<div class="text-base font-semibold text-ink-gray-9">Learn from custom apps</div>
		<div class="mt-0.5 text-sm text-ink-gray-6">
			Reads the custom apps you choose and writes what it learns to the Org wiki.
		</div>
		<div class="mt-2 flex items-center gap-1.5 text-sm text-ink-amber-3">
			<FeatherIcon name="alert-triangle" class="size-3.5 shrink-0" />
			<span>Sends the chosen apps' code to your AI provider.</span>
		</div>
		<div class="mt-4 flex flex-wrap items-center gap-3">
			<Button
				v-if="installation"
				variant="solid"
				icon-left="play"
				label="Choose apps and run"
				:loading="running"
				@click="pickerOpen = true"
			/>
			<Button
				:variant="installation ? 'subtle' : 'solid'"
				icon-left="book-open"
				label="Open the Custom App Learning agent"
				@click="openAgent"
			/>
		</div>
		<div v-if="!loading && !installation" class="mt-2 text-sm text-ink-gray-5">
			Install the agent from its page to run it from here.
		</div>

		<AppSourceConsentDialog
			v-model="pickerOpen"
			:busy="running"
			confirm-label="Start learning"
			@confirm="run"
		/>
	</section>
</template>

<script setup>
// AppLearningCard - the "Learn from custom apps" surface inside AnalysisTab.
//
// The custom-app learning feature moved from the chat-batch pipeline to the
// Custom App Learning *scribe* delegate agent (marketplace slug
// `custom-app-learning`): a delegate that reads custom-app source via the
// self-gated source-read tools and writes the wiki via the audited-not-gated
// record_app_wiki, on demand, in our container, restricted to System Manager /
// Jarvis Admin.
//
// CX5-2: a run is authorised app-by-app. This card no longer just links to the
// agent page - it opens the shared consent dialog, and the admin's selection is
// what run_agent_now stamps on the run as its source-read authorization. Without
// a selection the server refuses to launch.
//
// The legacy BACKEND (`jarvis.learning.app_analysis`, its SPA API
// `app_learning_api` / `@/api/appLearning`, and the `Jarvis App Learning Run`
// doctype) is left physically present but DORMANT for rollback safety +
// historical run rows: the scheduler hook is disabled and schedule_app_learning
// now refuses, so no new chat-pipeline run can start. Its `list_custom_apps`
// endpoint is still the learnable-app roster the consent dialog reads.
import { onMounted, ref } from "vue";
import { Button, FeatherIcon, toast } from "frappe-ui";
import { useRouter } from "vue-router";
import * as api from "@/api";
import { errHtml } from "@/lib/errors";
import AppSourceConsentDialog from "@/components/learning/AppSourceConsentDialog.vue";

const router = useRouter();
const AGENT_SLUG = "custom-app-learning";

const installation = ref(null);
const loading = ref(true);
const running = ref(false);
const pickerOpen = ref(false);

function openAgent() {
	router.push({ name: "AgentDetail", params: { slug: AGENT_SLUG } });
}

async function load() {
	loading.value = true;
	try {
		const rows = (await api.getAgentInstallations()) || [];
		installation.value = rows.find((r) => r.agent === AGENT_SLUG && r.enabled) || null;
	} catch (e) {
		installation.value = null;
	} finally {
		loading.value = false;
	}
}

async function run(apps) {
	if (!installation.value || running.value) return;
	running.value = true;
	try {
		await api.runAgentNow(installation.value.name, { source_apps: apps });
		pickerOpen.value = false;
		toast.success(`Learning ${apps.length} app(s). Follow progress on the agent's Runs tab.`);
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		running.value = false;
	}
}

onMounted(load);

// AnalysisTab's header Refresh reaches in through this.
defineExpose({ reload: load });
</script>
