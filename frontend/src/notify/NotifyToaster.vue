<template>
	<div
		class="pointer-events-none fixed right-5 z-[100] flex max-w-[calc(100vw-40px)] flex-col gap-2"
		:class="store.mobile ? 'bottom-5 w-[340px]' : 'jn-top top-[60px] w-[380px]'"
		aria-live="polite"
	>
		<TransitionGroup name="jn-toast">
			<div
				v-for="t in toasts"
				:key="t.id"
				class="pointer-events-auto relative flex items-center gap-3 overflow-hidden rounded-xl border border-outline-gray-2 bg-surface-white p-3 shadow-xl"
				:class="stands(t) && 'pl-4'"
				@mouseenter="stands(t) && holdToast(t.id)"
				@mouseleave="stands(t) && startToastTimer(t.id)"
				@focusin="stands(t) && holdToast(t.id)"
				@focusout="stands(t) && startToastTimer(t.id)"
			>
				<div
					v-if="stands(t)"
					data-testid="toast-waiting"
					class="absolute inset-y-0 left-0 w-1 [background:var(--brand-grad)]"
				/>
				<!-- Its ::after covers the pop-up, so a click anywhere opens it. -->
				<button
					type="button"
					class="jv-focus-ring flex min-w-0 flex-1 items-center gap-3 rounded text-left after:absolute after:inset-0"
					data-testid="toast-open"
					@click="open(t)"
				>
					<JarvisMark :size="32" :radius="8" />
					<span class="min-w-0 flex-1">
						<span class="block truncate text-sm font-semibold text-ink-gray-8">{{
							t.title
						}}</span>
						<span
							v-if="t.body"
							class="text-p-xs text-ink-gray-5"
							:class="stands(t) ? 'line-clamp-2' : 'block truncate'"
						>
							{{ t.body }}
						</span>
					</span>
				</button>
				<Button
					v-if="stands(t)"
					class="relative z-10"
					variant="solid"
					:label="__('Review')"
					@click="open(t)"
				/>
				<button
					type="button"
					class="jv-focus-ring relative z-10 flex size-6 flex-none items-center justify-center rounded-md text-ink-gray-4 hover:bg-surface-gray-2 hover:text-ink-gray-8"
					:title="__('Dismiss')"
					:aria-label="__('Dismiss')"
					@click="dismissToast(t.id)"
				>
					<svg
						width="13"
						height="13"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M18 6 6 18M6 6l12 12" />
					</svg>
				</button>
			</div>
		</TransitionGroup>
	</div>
</template>

<script setup>
// App-shell toaster for the global notifier (NOTIFY-APPROVALS Part 1): a small
// stack (max 3, auto-dismiss — enforced in globalNotifier.js), top-right under the
// header so it never covers the chat box; phone width keeps it at the bottom. A
// toast that waits on the user stands out there and stays while pointed at.
// Title + body + click-through to the event's page. Semantic tokens only, so
// it tracks light/dark like the rest of the shell. Distinct from ChatView's
// jv-notes (status feedback) and jv-toast (proactive card inside the chat pane).
import JarvisMark from "@/components/JarvisMark.vue";
import { Button } from "frappe-ui";
import { __ } from "@/lib/i18n";
import { useShellStore } from "@/stores/shell";
import { useToasts, dismissToast, holdToast, startToastTimer } from "./globalNotifier";

const store = useShellStore();
const toasts = useToasts();
const stands = (t) => t.waiting && !store.mobile;

function open(t) {
	if (t.onClick) t.onClick();
	dismissToast(t.id);
}
</script>

<style scoped>
.jn-toast-enter-active,
.jn-toast-leave-active {
	transition: opacity 0.18s ease, transform 0.18s ease;
}
.jn-toast-enter-from,
.jn-toast-leave-to {
	opacity: 0;
	transform: translateY(8px);
}
.jn-top .jn-toast-enter-from,
.jn-top .jn-toast-leave-to {
	transform: translateY(-8px);
}
</style>
