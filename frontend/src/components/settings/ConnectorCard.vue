<template>
	<article
		class="jv-card"
		:class="{ 'is-disabled': entry.coming_soon }"
		:role="entry.coming_soon ? 'img' : undefined"
		:aria-label="entry.coming_soon ? `${entry.name}, coming soon` : undefined"
	>
		<div class="jv-card__top">
			<div class="jv-card__identity">
				<div class="jv-card__icon" aria-hidden="true">
					<ConnectorLogo :preset="entry.name" :size="18" class="text-ink-gray-7" />
				</div>
				<div class="jv-card__titles">
					<h3 class="jv-card__title">{{ entry.name }}</h3>
					<Badge
						v-if="tag"
						class="jv-card__tag"
						variant="subtle"
						size="sm"
						:theme="tag.theme"
						:label="tag.label"
					/>
				</div>
			</div>

			<Badge
				v-if="!entry.coming_soon && connected"
				class="shrink-0"
				variant="subtle"
				theme="green"
				size="md"
				label="Connected"
			>
				<template #prefix><FeatherIcon name="check" class="size-3.5" /></template>
			</Badge>
			<!-- Set up in its own Settings section, not through the connector dialog. -->
			<Button
				v-else-if="entry.settings_section"
				class="shrink-0"
				variant="subtle"
				size="sm"
				label="Open settings"
				@click="emit('open-settings', entry.settings_section)"
			/>
			<Button
				v-else-if="!entry.coming_soon"
				class="shrink-0"
				variant="subtle"
				size="sm"
				label="Connect"
				@click="emit('connect', entry.name)"
			/>
		</div>

		<p v-if="entry.description" class="jv-card__text">{{ entry.description }}</p>
	</article>
</template>

<script setup>
import { computed } from "vue";
import { Badge, Button, FeatherIcon } from "frappe-ui";
import ConnectorLogo from "@/components/settings/ConnectorLogo.vue";

const props = defineProps({
	entry: { type: Object, required: true },
	categoryLabel: { type: String, default: "" },
	connected: { type: Boolean, default: false },
	// A row this viewer can see already has its OAuth app registered, so a
	// bring-your-own-app preset only needs a sign-in now.
	appRegistered: { type: Boolean, default: false },
});

const emit = defineEmits(["connect", "open-settings"]);

// One tag under the name: "Coming soon", or "Setup required" (orange) for a
// preset that needs a pasted API key, or the customer's own OAuth app that is
// not registered yet.
const SETUP_REQUIRED = { label: "Setup required", theme: "orange" };
const tag = computed(() => {
	if (props.entry.coming_soon) return { label: "Coming soon", theme: "gray" };
	if (props.entry.fleet_oauth) return { label: "One click", theme: "blue" };
	if (props.entry.auth === "token") return SETUP_REQUIRED;
	if (props.entry.auth === "static" && !props.appRegistered) return SETUP_REQUIRED;
	return null;
});
</script>

<style scoped>
.jv-card {
	--p: 16px;
	--r: 14px;
	--ir: 9px;
	--ease: cubic-bezier(0.2, 0, 0, 1);

	display: flex;
	flex-direction: column;
	gap: 10px;
	min-width: 0;
	padding: var(--p);
	background: var(--surface-white);
	border: 1px solid var(--outline-gray-1);
	border-radius: var(--r);
	overflow: hidden;
	transition: border-color 180ms var(--ease);
}

.jv-card:not(.is-disabled):hover {
	border-color: var(--outline-gray-2);
}

.jv-card.is-disabled {
	opacity: 0.52;
	cursor: default;
	user-select: none;
}

.jv-card__top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	min-width: 0;
}

.jv-card__identity {
	display: flex;
	align-items: center;
	gap: 12px;
	min-width: 0;
	flex: 1;
}

.jv-card__icon {
	display: flex;
	align-items: center;
	justify-content: center;
	width: 36px;
	height: 36px;
	flex-shrink: 0;
	background: var(--surface-gray-1);
	border: 1px solid var(--outline-gray-1);
	border-radius: var(--ir);
}

.jv-card__titles {
	min-width: 0;
	flex: 1;
}

.jv-card__title {
	margin: 0;
	font-size: 14px;
	line-height: 20px;
	font-weight: 500;
	letter-spacing: -0.01em;
	color: var(--ink-gray-9);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}

.jv-card__tag {
	margin-top: 3px;
}

.jv-card__text {
	margin: 0;
	font-size: 12.5px;
	line-height: 18px;
	font-weight: 400;
	color: var(--ink-gray-6);
	display: -webkit-box;
	-webkit-line-clamp: 2;
	-webkit-box-orient: vertical;
	overflow: hidden;
}

@media (prefers-reduced-motion: reduce) {
	.jv-card {
		transition: none;
	}
}
</style>
