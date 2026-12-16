<script setup>
// The full-screen sheet of a server draft card: the SAME Review panel the desktop draws (shared
// DraftReviewPanel: the read view, Edit to the form in place, Create / Done / Cancel draft). Everything it
// shows or does comes from `host` (lib/draftSheetHost.js makeDraftSheet); this file is the markup and the
// phone's look. The sheet is the phone's own Sheet (focus trap, Escape, scroll lock) at full height. The
// wrapper carries `jv-draft-tokens` so the shared components read the phone's colours (index.css); the
// teleported link menu takes the same values as its `palette`.
import { computed, nextTick, ref, watch } from "vue";
import { Button } from "frappe-ui";
import DraftEditForm from "@shared/components/chat/DraftEditForm.vue";
import DraftReviewPanel from "@shared/components/chat/DraftReviewPanel.vue";
import { toolPrimaryLabel } from "@shared/lib/toolDraftPanel.js";
import { toolDeadText } from "@shared/lib/toolDraftHost.js";
import { draftPalette } from "../lib/draftTokens.js";
import { bannerVisible, errorLineOf, footerStatus } from "../lib/draftSheetView.js";
import { scrollFocusedIntoView } from "../lib/viewportFit.js";
import Sheet from "./Sheet.vue";

const props = defineProps({ host: { type: Object, required: true } });
// The host's state, unwrapped by the template.
const {
	open,
	panel,
	preview,
	previewNote,
	previewOff,
	confirming,
	confirmingDiscard,
	dead,
	notices,
	footer,
	link,
	bodyEl,
	setBody,
} = props.host;
const { draftLink, draftLinkError, onDraftLink, pickDraftLink, closeDraftLink } = link;
const palette = draftPalette();

const keepButton = ref(null);
const keepDraftButton = ref(null);
// One model for the panel: the form's once it is built, else the Preview's.
const reviewModel = computed(() => panel.value || (preview.value && preview.value.model) || null);
// Edit shows the form; Done goes back to the read view of the same model, edits kept.
const mode = computed(() => (panel.value && !panel.value.reviewRead ? "edit" : "read"));
const createFoot = computed(() =>
	panel.value
		? {
				label: footer.value.primaryLabel,
				disabled: footer.value.primaryDisabled,
				title: footer.value.primaryTitle,
				cancelDisabled: footer.value.discardDisabled,
			}
		: {
				label: preview.value ? toolPrimaryLabel(preview.value.model) : "Create",
				disabled: !!previewOff.value,
				title: "",
				cancelDisabled: false,
			}
);
const errorLine = computed(() => errorLineOf(panel.value && panel.value.error));
const label = computed(() =>
	preview.value ? "Review of the draft" : panel.value ? "Edit draft" : "Draft"
);
// The question shows in the footer: its safe answer takes focus.
watch(confirming, async (asking) => {
	if (!asking) return;
	await nextTick();
	if (keepButton.value) (keepButton.value.$el || keepButton.value).focus();
});
// the footer's one line: a failed Save or a dead card, said where the thumb is
const status = computed(() =>
	footerStatus({
		errorLine: errorLine.value,
		dead: dead.value,
		deadText: toolDeadText(panel.value),
		marked: !!(panel.value && panel.value.error && (panel.value.error.fields || []).length),
	})
);
// The banner at the top of the body and the footer's line say the same thing: the footer says it only
// while the banner is out of sight (scrolled away). Measured after the message changes and whenever
// the body scrolls.
const bannerSeen = ref(false);
function measureBanner() {
	const area = bodyEl.value;
	const banner = area && area.querySelector ? area.querySelector(".jv-dsheet-notes") : null;
	bannerSeen.value =
		!!banner && bannerVisible(banner.getBoundingClientRect(), area.getBoundingClientRect());
}
watch(
	() => [notices.value.map((n) => n.text).join("|"), errorLine.value && errorLine.value.message],
	async () => {
		await nextTick();
		measureBanner();
	},
	{ flush: "post" }
);
watch(confirmingDiscard, async (asking) => {
	if (!asking) return;
	await nextTick();
	if (keepDraftButton.value) (keepDraftButton.value.$el || keepDraftButton.value).focus();
});
// The panel's scrolling body is where the first mark is found and the banner measured.
const panelRef = ref(null);
watch(
	panelRef,
	async (inst) => {
		await nextTick();
		setBody(inst && inst.bodyEl ? inst.bodyEl : null);
	},
	{ flush: "post" }
);
function onCreate() {
	return panel.value ? props.host.save() : props.host.createFromPreview();
}
function onEdit() {
	if (panel.value) panel.value.reviewRead = false;
	else props.host.editFromPreview();
}
function onCancelDraft() {
	return panel.value ? props.host.askDiscardDraft() : props.host.cancelFromPreview();
}
// A field focused behind the virtual keyboard is scrolled into view.
const onFocusIn = (event) => scrollFocusedIntoView(event.target);
</script>

<template>
	<Sheet :open="open" full :label="label" @close="host.requestClose()">
		<div class="jv-dsheet jv-draft-tokens" @focusin="onFocusIn">
			<p v-if="previewNote && !panel" class="jv-dsheet-note is-error" role="alert">
				{{ previewNote }}
			</p>
			<DraftReviewPanel
				v-if="reviewModel"
				ref="panelRef"
				surface="phone"
				:model="reviewModel"
				:mode="mode"
				:create-label="createFoot.label"
				:create-disabled="createFoot.disabled"
				:create-title="createFoot.title"
				:cancel-disabled="createFoot.cancelDisabled"
				:asking="confirming || confirmingDiscard"
				@scroll.capture="measureBanner"
				:status="panel && footer.primaryTitle ? { text: footer.primaryTitle } : status && !bannerSeen ? status : null"
				@close="host.requestClose()"
				@create="onCreate"
				@edit="onEdit"
				@done="panel && (panel.reviewRead = true)"
				@cancel="onCancelDraft"
			>
				<template #notices>
					<div v-if="mode === 'read' && (notices.length || errorLine)" class="jv-dsheet-notes">
						<p
							v-for="n in notices"
							:key="n.text"
							class="jv-dsheet-note"
							:class="n.type === 'error' ? 'is-error' : 'is-warn'"
							:role="n.type === 'error' ? 'alert' : 'status'"
						>
							{{ n.text }}
						</p>
						<p v-if="errorLine" class="jv-dsheet-note is-error" role="alert">
							{{ errorLine.message }}
							<span v-if="errorLine.hint" class="jv-dsheet-hint">{{ errorLine.hint }}</span>
						</p>
					</div>
				</template>
				<template #edit>
					<DraftEditForm
						v-if="panel"
						surface="phone"
						:model="panel"
						:draft-link="draftLink"
						:palette="palette"
						:link-error="draftLinkError"
						@link-search="onDraftLink"
						@link-blur="closeDraftLink"
						@link-pick="pickDraftLink"
						@link-close="host.closeLinkMenu()"
					>
						<template #top>
							<div v-if="notices.length || errorLine" class="jv-dsheet-notes">
								<p
									v-for="n in notices"
									:key="n.text"
									class="jv-dsheet-note"
									:class="n.type === 'error' ? 'is-error' : 'is-warn'"
									:role="n.type === 'error' ? 'alert' : 'status'"
								>
									{{ n.text }}
								</p>
								<p v-if="errorLine" class="jv-dsheet-note is-error" role="alert">
									{{ errorLine.message }}
									<span v-if="errorLine.hint" class="jv-dsheet-hint">{{ errorLine.hint }}</span>
								</p>
							</div>
						</template>
					</DraftEditForm>
				</template>
				<template #ask>
					<div
						v-if="confirming"
						class="jv-dsheet-ask"
						role="group"
						aria-label="Discard your changes?"
					>
						<p class="jv-dsheet-ask-text">Discard your changes?</p>
						<div class="jv-dsheet-actions">
							<Button
								ref="keepButton"
								variant="solid"
								size="lg"
								label="Keep editing"
								@click="host.keepEditing()"
							/>
							<Button
								variant="ghost"
								size="lg"
								label="Discard changes"
								@click="host.discardChanges()"
							/>
						</div>
					</div>
					<div
						v-else
						class="jv-dsheet-ask"
						role="group"
						aria-label="Cancel this draft?"
					>
						<p class="jv-dsheet-ask-text">Cancel this draft?</p>
						<div class="jv-dsheet-actions">
							<Button
								ref="keepDraftButton"
								variant="solid"
								size="lg"
								label="Keep draft"
								@click="host.keepDraft()"
							/>
							<Button
								variant="ghost"
								size="lg"
								label="Cancel draft"
								@click="host.discardDraft()"
							/>
						</div>
					</div>
				</template>
			</DraftReviewPanel>
		</div>
	</Sheet>
</template>

<style scoped>
.jv-dsheet {
	flex: 1;
	min-height: 0;
	display: flex;
	flex-direction: column;
	background: var(--card);
	color: var(--ink9);
}
.jv-dsheet-head {
	flex: none;
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 6px 6px 6px 16px;
	border-bottom: 1px solid var(--border);
}
.jv-dsheet-titles {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 4px 10px;
}
.jv-dsheet-title {
	margin: 0;
	font-size: 16px;
	font-weight: 600;
	color: var(--ink9);
	overflow-wrap: anywhere;
}
.jv-dsheet-badge {
	flex: none;
	padding: 2px 8px;
	border: 1px solid var(--amber-bd);
	border-radius: 999px;
	background: var(--amber-bg);
	color: var(--amber);
	font-size: 11px;
	font-weight: 650;
	letter-spacing: 0.04em;
}
.jv-dsheet-close {
	flex: none;
	display: grid;
	place-items: center;
	width: 44px;
	height: 44px;
	border: 0;
	border-radius: 12px;
	background: none;
	color: var(--ink7);
	cursor: pointer;
}
/* The form's body scrolls inside the sheet; the header and the footer stay. */
.jv-dsheet-body {
	flex: 1;
	min-height: 0;
	display: flex;
	flex-direction: column;
}
.jv-dsheet-notes {
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.jv-dsheet-note {
	margin: 0;
	padding: 10px 12px;
	border-radius: 10px;
	font-size: 14px;
	line-height: 1.4;
	overflow-wrap: anywhere;
}
.jv-dsheet-note.is-error {
	background: var(--red-bg);
	color: var(--red);
}
.jv-dsheet-note.is-warn {
	background: var(--amber-bg);
	color: var(--amber);
}
.jv-dsheet-hint {
	display: block;
	margin-top: 4px;
	font-size: 13px;
}
.jv-dsheet-foot {
	flex: none;
	padding: 10px 12px;
	border-top: 1px solid var(--border);
	background: var(--card);
}
.jv-dsheet-wait {
	margin: 0 0 8px;
	font-size: 13px;
	color: var(--ink7);
}
.jv-dsheet-wait.is-error {
	color: var(--red);
}
.jv-dsheet-ask-text {
	margin: 0 0 8px;
	font-size: 15px;
	font-weight: 600;
	color: var(--ink9);
}
.jv-dsheet-actions {
	display: flex;
	gap: 8px;
}
.jv-btn {
	flex: 1 1 0;
	display: grid;
	place-items: center;
	min-height: 44px;
	padding: 0 12px;
	border: 0;
	border-radius: 10px;
	font: inherit;
	font-size: 15px;
	font-weight: 600;
	cursor: pointer;
}
/* the same fill as the Preview's primary (the draft token map's --cta pair), not white on the accent */
.jv-btn.is-primary {
	background: var(--cta);
	color: var(--cta-fg);
}
.jv-btn.is-ghost {
	border: 1px solid var(--border2);
	background: var(--card);
	color: var(--ink8);
}
.jv-btn:disabled {
	opacity: 0.6;
}
</style>
