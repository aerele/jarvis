<script setup>
// The header's install button: opens a sheet that installs the app, or says how
// on browsers that give no install prompt. Gone once the app runs installed.
import { computed, onMounted, onUnmounted, ref } from "vue";
import { installPrompt, isIosSafari, isStandalone } from "../install";
import { agentName } from "@/branding";
import BrandMark from "./BrandMark.vue";
import Sheet from "./Sheet.vue";

const open = ref(false);
const installed = ref(isStandalone());
const ios = isIosSafari();
const insecure = !window.isSecureContext;

// Which help the sheet shows. "prompt" is the only one with a real Install button.
const mode = computed(() => {
	if (insecure) return "insecure";
	if (installPrompt.value) return "prompt";
	if (ios) return "ios";
	return "menu";
});

// install.js drops the stashed prompt on appinstalled; this hides the button too.
function onInstalled() {
	installed.value = true;
	open.value = false;
}
onMounted(() => window.addEventListener("appinstalled", onInstalled));
onUnmounted(() => window.removeEventListener("appinstalled", onInstalled));

// The prompt is single-use, so drop it whatever the answer. If it was declined,
// the sheet falls back to the browser-menu steps.
async function install() {
	const e = installPrompt.value;
	if (!e) return;
	try {
		await e.prompt();
		await e.userChoice;
	} catch {
		// Already used, or the browser refused: the menu steps still work.
	} finally {
		installPrompt.value = null;
	}
}
</script>

<template>
	<template v-if="!installed">
		<button class="jv-icon-btn" :aria-label="`Install ${agentName}`" @click="open = true">
			<svg
				viewBox="0 0 24 24"
				width="20"
				height="20"
				fill="none"
				stroke="currentColor"
				stroke-width="1.8"
				stroke-linecap="round"
				stroke-linejoin="round"
				aria-hidden="true"
			>
				<path d="M12 3v12M7 10l5 5 5-5M5 21h14" />
			</svg>
		</button>

		<Sheet :open="open" :label="`Install ${agentName}`" @close="open = false">
			<div class="jv-inst">
				<div class="jv-inst-head">
					<BrandMark :size="48" />
					<h2>Install {{ agentName }}</h2>
					<p>Open it from your home screen, full screen, like any other app.</p>
				</div>

				<p v-if="mode === 'insecure'" class="jv-inst-note">
					Open this site over https to install it. Browsers won't install an insecure
					page.
				</p>

				<ol v-else-if="mode === 'ios'" class="jv-inst-steps">
					<li>
						<span class="jv-inst-num">1</span>
						<span
							>Tap
							<svg
								class="jv-inst-glyph"
								viewBox="0 0 24 24"
								width="18"
								height="18"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
								role="img"
								aria-label="Share"
							>
								<path d="M12 3v12M8.5 6.5 12 3l3.5 3.5" />
								<path d="M6 13v6a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-6" />
							</svg>
							in Safari's toolbar.</span
						>
					</li>
					<li>
						<span class="jv-inst-num">2</span>
						<span>Scroll down and tap <strong>Add to Home Screen</strong>.</span>
					</li>
					<li>
						<span class="jv-inst-num">3</span>
						<span>Tap <strong>Add</strong>.</span>
					</li>
				</ol>

				<ol v-else-if="mode === 'menu'" class="jv-inst-steps">
					<li>
						<span class="jv-inst-num">1</span>
						<span>Tap <strong>⋮</strong> to open your browser menu.</span>
					</li>
					<li>
						<span class="jv-inst-num">2</span>
						<span
							>Tap <strong>Install app</strong> or
							<strong>Add to Home screen</strong>.</span
						>
					</li>
				</ol>

				<button v-if="mode === 'prompt'" class="jv-inst-cta" @click="install">
					Install
				</button>
				<button v-else class="jv-inst-cta is-ghost" @click="open = false">Done</button>
			</div>
		</Sheet>
	</template>
</template>

<style scoped>
.jv-inst {
	display: flex;
	flex-direction: column;
	gap: 16px;
	padding: 8px 24px 24px;
}
.jv-inst-head {
	display: flex;
	flex-direction: column;
	align-items: center;
	gap: 8px;
	text-align: center;
}
.jv-inst-head h2 {
	margin: 4px 0 0;
	font-size: 20px;
	line-height: 28px;
	font-weight: 600;
	color: var(--ink9);
}
.jv-inst-head p,
.jv-inst-note {
	margin: 0;
	font-size: 14px;
	line-height: 20px;
	color: var(--ink6);
}
.jv-inst-steps {
	display: flex;
	flex-direction: column;
	gap: 12px;
	margin: 0;
	padding: 16px;
	list-style: none;
	border-radius: 12px;
	background: var(--card);
}
.jv-inst-steps li {
	display: flex;
	align-items: center;
	gap: 12px;
	font-size: 16px;
	line-height: 24px;
	color: var(--ink9);
}
.jv-inst-num {
	flex: none;
	display: grid;
	place-items: center;
	width: 24px;
	height: 24px;
	border-radius: 999px;
	background: var(--card3);
	font-size: 12px;
	font-weight: 600;
	color: var(--ink7);
}
/* The glyph is part of the sentence, so it rides the text baseline. */
.jv-inst-glyph {
	display: inline-block;
	vertical-align: -4px;
	margin: 0 2px;
	color: var(--accent);
}
.jv-inst-cta {
	min-height: 48px;
	border: 0;
	border-radius: 12px;
	background: var(--accent-solid);
	color: var(--on-accent);
	font: inherit;
	font-size: 16px;
	font-weight: 600;
	cursor: pointer;
	transition: opacity 150ms ease-out;
}
.jv-inst-cta:active {
	opacity: 0.85;
}
.jv-inst-cta:focus-visible {
	outline: 2px solid var(--accent);
	outline-offset: 2px;
}
.jv-inst-cta.is-ghost {
	background: var(--card2);
	color: var(--ink9);
}
</style>
