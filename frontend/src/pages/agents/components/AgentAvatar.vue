<template>
	<span
		class="agent-avatar relative inline-flex shrink-0 items-center justify-center"
		:class="[
			avatarShapeClass(avatar && avatar.shape),
			SIZE[size],
			{
				'agent-avatar-animated': animated && !thinking && !done && !sleeping,
				'agent-avatar-sleeping': sleeping && !thinking && !done,
				'agent-avatar-thinking': thinking,
				'agent-avatar-done': done && !thinking,
			},
		]"
		:style="avatarStyle(avatar)"
		aria-hidden="true"
	>
		<span class="agent-avatar-face">
			<span class="agent-avatar-eyes">
				<i class="agent-avatar-eye" />
				<i class="agent-avatar-eye" />
			</span>
			<span class="agent-avatar-mouth" />
		</span>
	</span>
</template>

<script setup>
// The badge of an agent: a glossy bubble with a face (two white eyes). The owner picks only the
// bubble's shape and colour. In the chat it stands where the Jarvis mark stands (size "chat",
// 28px) and lives the way the mark does: `thinking` while the agent writes or works, `done`
// for a moment when the answer lands. At rest it is still; `animated` adds a calm blink, for
// the one avatar that is the focus of a page (many blinking avatars would be noise).
import { avatarShapeClass, avatarStyle } from "@/lib/agentAvatar";

defineProps({
	avatar: { type: Object, default: () => ({}) },
	size: { type: String, default: "md" },
	thinking: { type: Boolean, default: false },
	done: { type: Boolean, default: false },
	animated: { type: Boolean, default: false },
	// a turned-off agent: the eyes close to short lines, no motion
	sleeping: { type: Boolean, default: false },
});

// The font-size equals the pixel size, so the em lengths of the look scale with it.
// xs: the page header; chat: beside an answer (the Jarvis mark's 28px); xl: the panel head and
// the create dialog preview (72px).
const SIZE = {
	xs: "size-5 text-[20px]",
	strip: "size-[22px] text-[22px]",
	sm: "size-6 text-[24px]",
	chat: "size-7 text-[28px]",
	md: "size-9 text-[36px]",
	lg: "size-12 text-[48px]",
	xl: "size-[72px] text-[72px]",
	hero: "size-[120px] text-[120px]", // the warm-up loader (AgentChatLoader)
};
</script>

<style scoped>
.agent-avatar {
	line-height: 1;
}
.agent-avatar-face {
	position: absolute;
	inset: 0;
	display: flex;
	flex-direction: column;
	align-items: center;
	justify-content: center;
	/* the eyes sit a little above the centre */
	padding-bottom: 0.04em;
}
.agent-avatar-eyes {
	display: flex;
	align-items: center;
	justify-content: center;
	gap: 0.19em;
}
.agent-avatar-eye {
	display: block;
	width: 0.135em;
	height: 0.2em;
	background: #fff;
	border-radius: 999px;
	transform-origin: center;
}
.agent-avatar-mouth {
	display: none;
	width: 0.42em;
	height: 0.3em;
	margin-top: -0.12em;
	border: solid transparent;
	border-width: 0 0 0.07em;
	border-bottom-color: #fff;
	border-radius: 50%;
}

/* rest: a calm blink every ~4.6 s, only when asked for */
.agent-avatar-animated .agent-avatar-eye {
	animation: agent-avatar-rest-blink 4.6s infinite;
}
/* thinking: the brand mark's cycle (JarvisMark.vue), look around and blink */
.agent-avatar-thinking .agent-avatar-eyes {
	animation: agent-avatar-lookaround 3.4s ease-in-out infinite;
}
.agent-avatar-thinking .agent-avatar-eye {
	animation: agent-avatar-blink 3.4s infinite;
}
/* done: a short smile, once */
.agent-avatar-done .agent-avatar-face {
	animation: agent-avatar-cheer 1.5s ease-in-out 1 both;
}
.agent-avatar-done .agent-avatar-eye {
	transform: scale(0.75);
}
.agent-avatar-done .agent-avatar-mouth {
	display: block;
}

.agent-avatar-sleeping .agent-avatar-eye {
	transform: scaleY(0.28);
}
@keyframes agent-avatar-rest-blink {
	0%,
	92%,
	100% {
		transform: scaleY(1);
	}
	95%,
	97% {
		transform: scaleY(0.14);
	}
}
@keyframes agent-avatar-lookaround {
	0%,
	28%,
	100% {
		transform: translate(-16%, -8%);
	}
	52% {
		transform: translate(18%, -4%);
	}
	70% {
		transform: translate(0, -12%) scale(0.96, 1.04);
	}
}
@keyframes agent-avatar-blink {
	0%,
	46%,
	100% {
		transform: scaleY(1);
	}
	49%,
	52% {
		transform: scaleY(0.14);
	}
}
@keyframes agent-avatar-cheer {
	0%,
	100% {
		transform: translateY(3%) scale(1);
	}
	50% {
		transform: translateY(-12%) scale(1.05);
	}
}
@media (prefers-reduced-motion: reduce) {
	.agent-avatar-animated .agent-avatar-eye,
	.agent-avatar-thinking .agent-avatar-eyes,
	.agent-avatar-thinking .agent-avatar-eye,
	.agent-avatar-done .agent-avatar-face {
		animation: none;
	}
}
</style>
