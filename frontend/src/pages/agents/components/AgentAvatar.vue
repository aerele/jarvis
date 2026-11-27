<template>
	<span
		class="agent-avatar inline-flex shrink-0 items-center justify-center font-medium text-white"
		:class="[avatarShapeClass(avatar && avatar.shape), SIZE[size]]"
		:style="avatarStyle(avatar)"
		aria-hidden="true"
	>
		{{ avatarInitial(name) }}
	</span>
</template>

<script setup>
// The round (or square, hexagon, star) badge of an agent: its shape and colour.
import { avatarInitial, avatarShapeClass, avatarStyle } from "@/lib/agentAvatar";

defineProps({
	avatar: { type: Object, default: () => ({}) },
	name: { type: String, default: "" },
	size: { type: String, default: "md" },
});

const SIZE = { sm: "size-6 text-xs", md: "size-9 text-base", lg: "size-12 text-xl" };
</script>
