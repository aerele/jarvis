<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs
					:items="[
						{ label: 'Skills', route: { name: 'SkillsList' } },
						{ label: 'Personalise' },
						{ label: 'My Preferences' },
					]"
				/>
			</template>
			<template #right-header>
				<Button
					icon="refresh-cw"
					variant="ghost"
					:tooltip="'Refresh'"
					:loading="refreshing"
					@click="refreshAll"
				/>
				<!-- gear is admin-only: caps.analysis is the org-admin gate -->
				<Button
					v-if="caps.analysis"
					icon="settings"
					variant="ghost"
					:tooltip="'Personalisation settings'"
					@click="settingsOpen = true"
				/>
			</template>
		</LayoutHeader>

		<OrgQuestions ref="questionsView" />
		<MyPreferences ref="preferencesView" class="min-h-0 flex-1" />

		<!-- admin-only settings dialog -->
		<PersonalisationSettings v-if="caps.analysis" v-model:open="settingsOpen" />
	</div>
</template>

<script setup>
// PersonaliseTab - the "Personalise" tab inside the Skills page. It shows My
// Preferences: how Jarvis presents answers to this user (format, length,
// tone...), learned from in-chat suggestion cards, each removable. Open
// questions an admin rule or a reviewer asked this user appear above it
// (OrgQuestions); with none, the page is only My Preferences.
//
// The earlier Questions inbox and the Notes view were removed from this page:
// chat habits are now in-chat cards, and Behavioural Learning findings are
// handled in the Review tab.
import { ref, reactive, watch, onMounted } from "vue";
import { Breadcrumbs, Button } from "frappe-ui";
import LayoutHeader from "@/components/LayoutHeader.vue";
import MyPreferences from "@/components/personalise/MyPreferences.vue";
import OrgQuestions from "@/components/personalise/OrgQuestions.vue";
import PersonalisationSettings from "@/components/personalise/PersonalisationSettings.vue";
import { getSkillsAreaCaps } from "@/api/personalise";

const props = defineProps({
	// optional seed from SkillsPage; the tab refetches caps on mount too.
	caps: { type: Object, default: () => ({}) },
});

const caps = reactive({ analysis: false });
watch(
	() => props.caps,
	(v) => Object.assign(caps, v || {}),
	{ immediate: true }
);

async function loadCaps() {
	try {
		Object.assign(caps, (await getSkillsAreaCaps()) || {});
	} catch {
		// non-fatal: the parent only mounts this after a desk-user probe passed
	}
}

const settingsOpen = ref(false);
const preferencesView = ref(null);
const questionsView = ref(null);
const refreshing = ref(false);
async function refreshAll() {
	refreshing.value = true;
	try {
		await Promise.all([
			loadCaps(),
			preferencesView.value?.reload?.(),
			questionsView.value?.reload?.(),
		]);
	} finally {
		refreshing.value = false;
	}
}

onMounted(loadCaps);
</script>
