<template>
	<span
		class="agent-avatar inline-flex shrink-0 items-center justify-center"
		:class="[avatarShapeClass(avatar && avatar.shape), SIZE[size]]"
		:style="avatarStyle(avatar)"
		aria-hidden="true"
	>
		<svg class="size-[56%]" viewBox="0 0 24 24" fill="#fff">
			<path :d="BRAND_STAR_PATH" />
		</svg>
	</span>
</template>

<script setup>
// The badge of an agent: the white Jarvis spark on a tile. The owner picks only the
// tile's shape and colour.
import { BRAND_STAR_PATH } from "@/lib/brand";
import { avatarShapeClass, avatarStyle } from "@/lib/agentAvatar";

defineProps({
	avatar: { type: Object, default: () => ({}) },
	size: { type: String, default: "md" },
});

// xs: the page header; xl: the panel head and the create dialog preview (72px).
const SIZE = { xs: "size-5", sm: "size-6", md: "size-9", lg: "size-12", xl: "size-[72px]" };
</script>
