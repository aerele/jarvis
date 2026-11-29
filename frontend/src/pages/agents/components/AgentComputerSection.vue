<template>
	<section class="flex flex-col gap-2" data-section="computer">
		<h3 class="px-1 text-sm text-ink-gray-5">Computer</h3>
		<!-- A placeholder, on purpose: no switch, no button, not clickable. -->
		<div class="flex items-center gap-3 rounded-xl bg-surface-gray-1 px-4 py-3">
			<FeatherIcon name="monitor" class="size-4 shrink-0 text-ink-gray-5" />
			<div class="min-w-0 flex-1">
				<div class="truncate text-base text-ink-gray-9">
					{{ agent.agent_name }}'s computer
				</div>
				<div class="truncate text-p-sm text-ink-gray-5">Not set up yet</div>
			</div>
			<Badge variant="subtle" theme="gray" label="Coming soon" />
		</div>
		<p class="px-1 text-p-sm text-ink-gray-5">A browser this agent can use for you.</p>
	</section>
</template>

<script setup>
// The Computer section of the Activity column: the agent's own browser, not built yet. It is the
// single placeholder the owner asked for, so it shows a name and a badge and does nothing.
import { Badge, FeatherIcon } from "frappe-ui";

defineProps({ agent: { type: Object, required: true } });
</script>
