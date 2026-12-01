<template>
	<span
		class="agent-avatar inline-flex shrink-0 items-center justify-center"
		:class="[
			avatarShapeClass(avatar && avatar.shape),
			SIZE[size],
			{ 'agent-avatar-thinking': thinking, 'agent-avatar-done': done && !thinking },
		]"
		:style="avatarStyle(avatar)"
		aria-hidden="true"
	>
		<svg class="agent-avatar-spark size-[56%]" viewBox="0 0 24 24" fill="#fff">
			<path :d="BRAND_STAR_PATH" />
		</svg>
	</span>
</template>

<script setup>
// The badge of an agent: the white Jarvis spark on a tile. The owner picks only the
// tile's shape and colour. In the chat it stands where the Jarvis mark stands (size "chat",
// 28px) and lives the way the mark does: `thinking` while the agent writes or works, `done`
// for a moment when the answer lands.
import { BRAND_STAR_PATH } from "@/lib/brand";
import { avatarShapeClass, avatarStyle } from "@/lib/agentAvatar";

defineProps({
	avatar: { type: Object, default: () => ({}) },
	size: { type: String, default: "md" },
	thinking: { type: Boolean, default: false },
	done: { type: Boolean, default: false },
});

// xs: the page header; chat: beside an answer (the Jarvis mark's 28px); xl: the panel head and
// the create dialog preview (72px).
const SIZE = {
	xs: "size-5",
	sm: "size-6",
	chat: "size-7",
	md: "size-9",
	lg: "size-12",
	xl: "size-[72px]",
};
</script>

<style scoped>
/* Only the spark moves, so the tile keeps its shape and the clip of a hexagon or a burst never
   cuts the motion. The 3.4 s breath is the brand mark's "thinking" cycle (JarvisMark.vue). */
.agent-avatar-thinking .agent-avatar-spark {
	animation: agent-avatar-breathe 3.4s ease-in-out infinite;
}
.agent-avatar-done .agent-avatar-spark {
	animation: agent-avatar-glow 1.5s ease-in-out 1 both;
}
@keyframes agent-avatar-breathe {
	0%,
	100% {
		opacity: 1;
		transform: scale(1);
	}
	50% {
		opacity: 0.55;
		transform: scale(0.88);
	}
}
@keyframes agent-avatar-glow {
	0%,
	100% {
		transform: scale(1);
	}
	40% {
		transform: scale(1.12);
	}
}
@media (prefers-reduced-motion: reduce) {
	.agent-avatar-thinking .agent-avatar-spark,
	.agent-avatar-done .agent-avatar-spark {
		animation: none;
	}
}
</style>
