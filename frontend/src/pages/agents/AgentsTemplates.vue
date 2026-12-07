<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs
					:items="[
						{ label: 'Agents', route: { name: 'AgentsList' } },
						{ label: 'Templates', route: { name: 'AgentsTemplates' } },
					]"
				/>
			</template>
		</LayoutHeader>
		<div class="min-h-0 flex-1 overflow-y-auto px-5 py-4">
			<div class="mx-auto flex max-w-3xl flex-col gap-2">
				<p class="px-1 text-p-sm text-ink-gray-7">
					A template makes a new agent with the same job. Pick Use, then answer its
					questions in the chat.
				</p>
				<AgentTemplatesSection />
			</div>
		</div>
	</div>
</template>

<script setup>
// /agents/templates: the person's agent templates (theirs, then shared with them).
import { Breadcrumbs } from "frappe-ui";
import LayoutHeader from "@/components/LayoutHeader.vue";
import AgentTemplatesSection from "./components/AgentTemplatesSection.vue";
</script>
