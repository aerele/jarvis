<template>
	<!-- A quiet stand-in for the messages of a conversation that is still loading: soft bars,
	     the assistant's on the left and the person's on the right. Neutral grey; inside an
	     agent thread the person's bars take the agent's soft tint. Decorative only. -->
	<div
		data-thread-skeleton
		class="jv-skel"
		aria-hidden="true"
		:class="{ 'jv-skel--offset': offset }"
	>
		<div class="jv-skel-col">
			<div class="jv-skel-row">
				<span class="jv-skel-bar" style="width: 58%" />
				<span class="jv-skel-bar" style="width: 74%" />
				<span class="jv-skel-bar" style="width: 36%" />
			</div>
			<div class="jv-skel-row jv-skel-row--me">
				<span class="jv-skel-bar" style="width: 46%" />
			</div>
			<div class="jv-skel-row">
				<span class="jv-skel-bar" style="width: 70%" />
				<span class="jv-skel-bar" style="width: 52%" />
			</div>
			<div class="jv-skel-row jv-skel-row--me">
				<span class="jv-skel-bar" style="width: 32%" />
			</div>
		</div>
	</div>
</template>

<script setup>
// `offset` leaves room for the chat header, for the full-frame overlay that covers it.
defineProps({ offset: { type: Boolean, default: false } });
</script>

<style scoped>
.jv-skel {
	align-self: stretch;
	flex: 1;
	min-height: 0;
	overflow: hidden;
	background: var(--surface);
}
.jv-skel--offset {
	padding-top: 52px;
}
.jv-skel-col {
	max-width: 1280px;
	margin: 0 auto;
	padding: 26px 40px;
	display: flex;
	flex-direction: column;
	gap: 26px;
}
.jv-skel-row {
	display: flex;
	flex-direction: column;
	gap: 9px;
	align-items: flex-start;
}
.jv-skel-row--me {
	align-items: flex-end;
}
.jv-skel-bar {
	display: block;
	height: 13px;
	max-width: 760px;
	border-radius: 7px;
	background: var(--surface-2);
	animation: jv-skel-pulse 1.8s ease-in-out infinite;
}
.jv-skel-row--me .jv-skel-bar {
	height: 34px;
	border-radius: 14px;
	background: var(--agent-accent-soft, var(--surface-3));
}
@keyframes jv-skel-pulse {
	0%,
	100% {
		opacity: 1;
	}
	50% {
		opacity: 0.55;
	}
}
@media (max-width: 640px) {
	.jv-skel-col {
		padding: 20px 16px;
	}
}
@media (prefers-reduced-motion: reduce) {
	.jv-skel-bar {
		animation: none;
	}
}
</style>
