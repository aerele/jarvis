<template>
	<SettingsPane
		title="User usage"
		description="Per-user token usage and limits across this workspace."
		:error="syncReason"
	>
		<template #actions>
			<Button
				variant="subtle"
				iconLeft="refresh-cw"
				:label="section?.syncing ? 'Syncing…' : 'Sync from agent'"
				:loading="!!section?.syncing"
				@click="section?.onSync()"
			/>
		</template>

		<UsageUsersSection ref="section" @sync-error="syncReason = $event" />
	</SettingsPane>
</template>

<script setup>
import { ref } from "vue";
import { Button } from "frappe-ui";
import SettingsPane from "@/components/settings/SettingsPane.vue";
import UsageUsersSection from "@/components/settings/UsageUsersSection.vue";

const section = ref(null);
const syncReason = ref("");
</script>
