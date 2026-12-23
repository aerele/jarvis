<template>
	<!-- Jarvis mini chat. Visual language follows the "Jarvis Side Chat" design
	     board (gradient brand mark, tinted starter cards, pill composer) rather
	     than design.md's gray chrome — a deliberate, recorded divergence for this
	     surface. Kept mounted and toggled with v-show so the conversation,
	     scroll position and draft survive a close/reopen. -->
	<div
		v-show="open"
		class="jvp-root"
		:class="{ 'jvp-root--expanding': leaving }"
		:style="rootStyle"
		role="dialog"
		:aria-label="`${brandName} chat`"
		@keydown.esc.stop="$emit('close')"
	>
		<div
			class="jvp-panel"
			:class="{ 'jvp-panel--dark': isDark, 'jvp-panel--resizing': resizing }"
			ref="panelEl"
			tabindex="-1"
		>
			<!-- Resize handles on the three open edges (top / left / right) plus the
			     two top corners. The panel is anchored at its FAB-side bottom corner,
			     so a drag grows it toward the open page; each edge shows a grabber so
			     it reads as resizable. Widget.vue persists the size. -->
			<template v-if="layout">
				<div
					class="jvp-rz jvp-rz--top"
					aria-hidden="true"
					title="Drag to resize"
					@pointerdown="onResizeDown($event, 'y')"
				>
					<span class="jvp-rz-grip"></span>
				</div>
				<div
					class="jvp-rz jvp-rz--left"
					aria-hidden="true"
					title="Drag to resize"
					@pointerdown="onResizeDown($event, 'x')"
				>
					<span class="jvp-rz-grip"></span>
				</div>
				<div
					class="jvp-rz jvp-rz--right"
					aria-hidden="true"
					title="Drag to resize"
					@pointerdown="onResizeDown($event, 'x')"
				>
					<span class="jvp-rz-grip"></span>
				</div>
				<div
					class="jvp-rz jvp-rz--tl"
					role="button"
					tabindex="0"
					aria-label="Resize chat window. Drag, or use arrow keys."
					title="Drag to resize"
					@pointerdown="onResizeDown($event, 'both')"
					@keydown="onResizeKey"
				></div>
				<div
					class="jvp-rz jvp-rz--tr"
					role="button"
					tabindex="0"
					aria-label="Resize chat window. Drag, or use arrow keys."
					title="Drag to resize"
					@pointerdown="onResizeDown($event, 'both')"
					@keydown="onResizeKey"
				></div>
			</template>
			<div class="jvp-head">
				<div class="jvp-avatar" :class="{ 'jvp-sleeping': maintenanceActive }">
					<img v-if="brandLogoUrl" :src="brandLogoUrl" class="jvp-avatar-img" alt="" />
					<!-- Upgrading: sleepy drooping lids (the desk twin of JarvisMark's
					     "upgrading" mood). The online dot goes amber via .jvp-sleeping. -->
					<span v-else-if="maintenanceActive" class="jvp-face" aria-hidden="true">
						<i class="jvp-eye"></i><i class="jvp-eye"></i>
					</span>
					<span v-if="maintenanceActive" class="jvp-zzz" aria-hidden="true"
						><i>z</i><i>z</i><i>z</i></span
					>
					<svg v-else viewBox="0 0 24 24" fill="#fff" aria-hidden="true">
						<path
							d="M12 2.5 L14 10 L21.5 12 L14 14 L12 21.5 L10 14 L2.5 12 L10 10 Z"
						/>
					</svg>
					<i class="jvp-online" aria-hidden="true"></i>
				</div>
				<div class="jvp-title">{{ brandName }}</div>
				<div class="jvp-actions">
					<button
						class="jvp-ib"
						type="button"
						aria-label="New chat"
						@click="startNewChat"
					>
						<svg
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.6"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M12 5v14M5 12h14" />
						</svg>
					</button>
					<button
						class="jvp-fullchat"
						type="button"
						aria-label="Open in full chat"
						@click="$emit('open-full')"
					>
						<span>Full chat</span>
						<svg
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M7 17 17 7M8 7h9v9" />
						</svg>
					</button>
					<button
						class="jvp-ib"
						type="button"
						aria-label="Close"
						@click="$emit('close')"
					>
						<svg
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.6"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M18 6 6 18M6 6l12 12" />
						</svg>
					</button>
				</div>
			</div>

			<div v-if="contextText" class="jvp-ctx">
				<svg
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="1.6"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
					<path d="M14 2v6h6" />
				</svg>
				<div class="jvp-ctx-txt">
					Viewing <b>{{ contextText }}</b>
				</div>
				<button
					class="jvp-ib jvp-ib--sm"
					type="button"
					aria-label="Stop using this page as context"
					@click="$emit('dismiss-context')"
				>
					<svg
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="1.6"
						stroke-linecap="round"
						stroke-linejoin="round"
					>
						<path d="M18 6 6 18M6 6l12 12" />
					</svg>
				</button>
			</div>

			<!-- Worker-degraded heads-up: a SEPARATE, additive signal from the
			     readiness gate above (see workerWarning's declaration). Renders ONLY
			     when readiness === "ready" - chat is fully usable, just maybe
			     slower. "gate" has no thread to warn about, and "degraded"
			     already shows .jvp-notice below saying replies may FAIL outright;
			     stacking this "replies may be slow" banner under that would
			     contradict and undersell the real state, so degraded keeps its own
			     banner instead of also getting this one. Non-blocking by
			     construction either way - never disables the composer, never
			     replaces the conversation below it. Sits above the scrollable thread
			     so it reads as a thin banner at the top, not inline with any one
			     message. -->
			<!-- Upgrade maintenance hold (Stream E): a proactive "back shortly" strip,
			     shown regardless of readiness. The composer stays enabled below; a held
			     send gets the friendly refusal and this self-clears when one gets
			     through. Amber, like the worker notice; aria-live announces it. -->
			<div
				v-if="maintenanceActive"
				class="jvp-maint-notice"
				role="status"
				aria-live="polite"
			>
				{{ maintenanceText }}
			</div>

			<div
				v-if="workerWarning && readiness === 'ready'"
				class="jvp-worker-notice"
				role="status"
			>
				Replies may be slow because many chats are running at once. Wait a little longer.
				If still slow after an hour, report it to support.
			</div>

			<div class="jvp-body" ref="bodyEl" @scroll.passive="onBodyScroll">
				<!-- Never onboarded (readiness === "gate"): the panel cannot possibly
				     chat, so the whole body - welcome, history, composer below - is
				     replaced by a compact setup nudge instead of a chat box that can
				     only fail. Mirrors OnboardingGate.vue's full-screen poster, sized
				     for 400px. -->
				<div v-if="readiness === 'gate'" class="jvp-nudge">
					<div class="jvp-hero">
						<svg viewBox="0 0 24 24" fill="#fff" aria-hidden="true">
							<path
								d="M12 2.5 L14 10 L21.5 12 L14 14 L12 21.5 L10 14 L2.5 12 L10 10 Z"
							/>
						</svg>
					</div>
					<div class="jvp-nudge-h">{{ brandName }} is not set up yet</div>
					<p class="jvp-nudge-s">
						<template v-if="canOnboard">
							This workspace has not finished setup, so chat has nothing to answer
							with. Select Complete setup, follow the steps, then send a test
							message.
						</template>
						<template v-else>
							This workspace has not finished setup, so chat has nothing to answer
							with. Ask your workspace admin to finish the {{ brandName }} setup.
						</template>
					</p>
					<button
						v-if="canOnboard"
						type="button"
						class="jvp-nudge-btn"
						@click="goOnboard"
					>
						Complete setup
						<span aria-hidden="true">→</span>
					</button>
				</div>

				<template v-else>
					<div v-if="loading" class="jvp-center">Restoring your last conversation…</div>

					<div v-else-if="loadError && !shownMessages.length" class="jvp-center">
						<div class="jvp-err">{{ loadError }}</div>
						<button class="jvp-btn-subtle" type="button" @click="load">Retry</button>
					</div>

					<!-- Welcome: brand mark, greeting, and starting points. -->
					<div
						v-else-if="!shownMessages.length && !stream.live && !thinking"
						class="jvp-welcome"
					>
						<!-- Holiday particles drift here for a few seconds on a played day or birthday
						     (panel_welcome_fx.mjs). Empty the rest of the time. -->
						<svg
							ref="fxEl"
							class="jvp-fx"
							viewBox="0 0 350 260"
							preserveAspectRatio="xMidYMin slice"
							focusable="false"
							aria-hidden="true"
						></svg>
						<WelcomeHero
							:sleeping="maintenanceActive"
							:smiling="heroSmiling"
							:clickable="heroClickable"
							:design="holidayView.design"
							:item-markup="heroItemMarkup"
							:layer-box="heroLayerBox"
							:style="heroStyle"
							@replay="welcomeFx?.replay()"
						>
							<!-- Upgrading: the hero mark sleeps too, so it matches the header
							     avatar instead of showing a wide-awake face during a hold. -->
							<template #sleeping>
								<span class="jvp-face" aria-hidden="true">
									<i class="jvp-eye"></i><i class="jvp-eye"></i>
								</span>
								<span class="jvp-zzz" aria-hidden="true"
									><i>z</i><i>z</i><i>z</i></span
								>
							</template>
						</WelcomeHero>
						<div class="jvp-greet">{{ welcomeText.greeting }}</div>
						<p v-if="welcomeText.leadupLine" class="jvp-greet-sub jvp-greet-leadup">
							{{ welcomeText.leadupLine }}
						</p>
						<p class="jvp-greet-sub">
							<template v-if="contextText">
								Jarvis can see <b>{{ contextText }}</b> while you are on this page.
							</template>
							<template v-else>
								Ask about your ERP data, run a workflow, or draft something.
							</template>
						</p>
						<div class="jvp-cards">
							<button
								v-for="(s, i) in suggestions"
								:key="s.title"
								class="jvp-card"
								type="button"
								@click="useSuggestion(s.prompt)"
							>
								<span
									class="jvp-card-ic"
									:class="`jvp-card-ic--${i % 4}`"
									aria-hidden="true"
								>
									<svg
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="1.7"
										stroke-linecap="round"
										stroke-linejoin="round"
									>
										<path :d="CARD_ICONS[i % CARD_ICONS.length]" />
									</svg>
								</span>
								<span class="jvp-card-txt">
									<span class="jvp-card-t">{{ s.title }}</span>
									<span class="jvp-card-p">{{ s.prompt }}</span>
								</span>
							</button>
						</div>
					</div>

					<div v-else class="jvp-msgs" @click="onTranscriptClick">
						<template v-for="m in shownMessages" :key="m.name">
							<div v-if="m.role === 'user'" class="jvp-row jvp-row--user">
								<div class="jvp-m-user">{{ m.content }}</div>
							</div>
							<div v-else class="jvp-row">
								<div class="jvp-m-avatar" aria-hidden="true">
									<svg viewBox="0 0 24 24" fill="#fff">
										<path
											d="M12 2.5 L14 10 L21.5 12 L14 14 L12 21.5 L10 14 L2.5 12 L10 10 Z"
										/>
									</svg>
								</div>
								<div class="jvp-m-bot jv-md" v-html="renderReply(m.content)"></div>
							</div>
							<div v-if="fbFor === m.name" class="jvp-fb">
								<div v-if="fbState === 'idle'" class="jvp-fb-pills">
									<span class="jvp-fb-q">Was this helpful?</span>
									<button
										type="button"
										class="jvp-fb-pill"
										@click="fbUp(m.name)"
									>
										<svg
											viewBox="0 0 24 24"
											fill="currentColor"
											aria-hidden="true"
										>
											<path
												d="M9 21h8.2a2 2 0 0 0 1.96-1.6l1.4-7A2 2 0 0 0 18.6 10H14V5a2.5 2.5 0 0 0-2.5-2.5L8 11v10zM2 11h4v10H2z"
											/></svg
										>Yes
									</button>
									<button
										type="button"
										class="jvp-fb-pill"
										@click="fbNo(m.name)"
									>
										<svg
											viewBox="0 0 24 24"
											fill="currentColor"
											aria-hidden="true"
										>
											<path
												d="M15 3H6.8a2 2 0 0 0-1.96 1.6l-1.4 7A2 2 0 0 0 5.4 14H10v5a2.5 2.5 0 0 0 2.5 2.5L16 13V3zM22 3h-4v10h4z"
											/></svg
										>No
									</button>
								</div>
								<div v-else-if="fbState === 'comment'" class="jvp-fb-cmt">
									<textarea
										v-model="fbNote"
										class="jvp-fb-ta"
										rows="2"
										maxlength="1000"
										placeholder="What went wrong? (optional)"
									></textarea>
									<div class="jvp-fb-actions">
										<button
											type="button"
											class="jvp-fb-send"
											@click="fbSend(m.name)"
										>
											Send
										</button>
										<button type="button" class="jvp-fb-skip" @click="fbSkip">
											Skip
										</button>
									</div>
								</div>
								<div v-else class="jvp-fb-done">Thanks for the feedback</div>
							</div>
						</template>

						<div v-if="stream.live && stream.live.text" class="jvp-row">
							<div class="jvp-m-avatar" aria-hidden="true">
								<svg viewBox="0 0 24 24" fill="#fff">
									<path
										d="M12 2.5 L14 10 L21.5 12 L14 14 L12 21.5 L10 14 L2.5 12 L10 10 Z"
									/>
								</svg>
							</div>
							<div
								class="jvp-m-bot jv-md"
								v-html="renderReply(stream.live.text)"
							></div>
						</div>

						<!-- Waiting for the first token: a labelled state, not a bare
					     spinner, so the user knows the turn was accepted. -->
						<div v-else-if="thinking" class="jvp-row">
							<div class="jvp-m-avatar" aria-hidden="true">
								<svg viewBox="0 0 24 24" fill="#fff">
									<path
										d="M12 2.5 L14 10 L21.5 12 L14 14 L12 21.5 L10 14 L2.5 12 L10 10 Z"
									/>
								</svg>
							</div>
							<div class="jvp-think" role="status" aria-live="polite">
								<span class="jvp-think-dots" aria-hidden="true"
									><i></i><i></i><i></i
								></span>
								<span class="jvp-think-tx">{{ thinkingLabel }}</span>
							</div>
						</div>

						<div v-if="loadError && shownMessages.length" class="jvp-inline-err">
							<span class="jvp-err">{{ loadError }}</span>
							<button class="jvp-btn-subtle" type="button" @click="retryLast">
								Retry
							</button>
						</div>

						<!-- A turn that failed server-side. Shows the same headline the
						     full chat uses; the raw provider text (an OAuth 401 arrives
						     as a JSON blob) stays folded away behind "Details" so it
						     cannot swamp a 400px panel. -->
						<!-- A cancelled / aged-out queued turn: muted note, no retry. -->
						<div
							v-if="turnError && turnErrorDetails.code === 'cancelled'"
							class="jvp-turn-err-muted"
							role="status"
						>
							{{ turnErrorHeadline }}
						</div>
						<div v-else-if="turnError" class="jvp-turn-err" role="alert">
							<div
								v-if="turnErrorDetails.card.side?.label"
								class="jvp-turn-err-side"
							>
								{{ turnErrorDetails.card.side.label }}
							</div>
							<div class="jvp-turn-err-h">{{ turnErrorHeadline }}</div>
							<div v-if="turnErrorDetails.card.reason" class="jvp-turn-err-hint">
								{{ turnErrorDetails.card.reason }}
							</div>
							<div
								v-if="turnErrorHint || turnErrorDetails.statusUrl"
								class="jvp-turn-err-hint"
							>
								{{ turnErrorHint }}
								<a
									v-if="turnErrorDetails.statusUrl"
									class="jvp-turn-err-link"
									:href="turnErrorDetails.statusUrl"
									target="_blank"
									rel="noopener noreferrer"
									>{{ turnErrorDetails.statusLabel }}
									<span aria-hidden="true">&#8599;</span></a
								>
							</div>
							<div
								v-if="turnErrorDetails.retryable || reportOpen"
								class="jvp-turn-err-acts"
							>
								<button
									v-if="turnErrorDetails.retryable"
									class="jvp-btn-subtle"
									type="button"
									@click="retryLast"
								>
									Retry
								</button>
								<button
									v-if="reportOpen"
									class="jvp-btn-subtle"
									type="button"
									:disabled="reporting"
									@click="reportError"
								>
									Report error
								</button>
							</div>
							<div v-if="reportNote" class="jvp-turn-err-hint">{{ reportNote }}</div>
						</div>
					</div>
				</template>
			</div>

			<!-- Degraded: onboarded once, but is_ready_for_chat currently says no
			     (e.g. expired LLM creds, a stalled container). The chat stays fully
			     usable - unlike the gate above, this is not a hard block - it just
			     warns that a send may fail right now. -->
			<div v-if="readiness === 'degraded'" class="jvp-notice">
				<svg
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="1.8"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="M12 9v4M12 17h.01" />
					<path
						d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"
					/>
				</svg>
				<div class="jvp-notice-body">
					<span>{{ readinessNotice }}</span>
					<!-- Only an admin gets a CTA (readinessCta stays null for a member -
					     see degradedActionable in panel_readiness.mjs). -->
					<button
						v-if="readinessCta"
						type="button"
						class="jvp-btn-solid jvp-notice-cta"
						:disabled="retryingApply"
						@click="goReadinessCta"
					>
						{{ retryingApply ? "Retrying…" : readinessCta.label }}
					</button>
				</div>
			</div>

			<div
				v-if="settledNotice || orderedPending.length"
				class="jvp-pending"
				role="status"
				aria-live="polite"
			>
				<!-- A safety update has already cancelled this token. Keep its terminal
				     explanation in the confirmation area until the person acknowledges it;
				     do not make a generic retry banner look like a usable recovery path. -->
				<div v-if="settledNotice" class="jvp-pending-row">
					<div class="jvp-pending-txt">{{ settledNotice.message }}</div>
					<div class="jvp-pending-acts">
						<button class="jvp-btn-solid" type="button" @click="dismissSettledNotice">
							Done
						</button>
					</div>
				</div>
				<div v-for="(p, pi) in orderedPending" :key="p.token" class="jvp-pending-row">
					<div class="jvp-pending-txt" :class="{ 'jvp-pending-draft': p.draft_title }">
						<b v-if="orderedPending.length > 1"
							>{{ pi + 1 }} of {{ orderedPending.length }}: </b
						>{{
							p.draft_title
								? draftLine(p.draft_title)
								: p.summary || "Jarvis wants to make a change."
						}}
						<!-- Parked before the user's latest message: only its number binds it. -->
						<span v-if="!isRecentCard(p)" class="jvp-pending-earlier">Earlier</span>
					</div>
					<div class="jvp-pending-acts">
						<!-- P1, skill approve-and-run (§3.5): this panel has NO rich-card
						     or plan renderer, so a runnable card (approve_run) must NOT
						     offer its own Confirm here - that would silently spend the
						     card as a plain single-step confirm and the user would never
						     see the plan or the Approve & run choice. Deflect to the full
						     chat instead, and make that deflect the PRIMARY action so it
						     reads as the thing to do, not a secondary escape hatch. -->
						<!-- A server draft card (draft_title) gets the same treatment, for the same
						     reason: this panel cannot show what the draft holds, so it never
						     offers Confirm for it. -->
						<button
							:class="
								p.approve_run || p.draft_title ? 'jvp-btn-solid' : 'jvp-btn-subtle'
							"
							type="button"
							@click="$emit('open-full')"
						>
							Review in full chat
						</button>
						<button
							v-if="!p.approve_run && !p.draft_title"
							class="jvp-btn-solid"
							type="button"
							:disabled="resolving === p.token"
							@click="resolvePending(p.token)"
						>
							{{ resolving === p.token ? "Confirming…" : "Confirm" }}
						</button>
					</div>
				</div>
				<!-- Both ways to approve, shown once under the stack. -->
				<div v-if="typedApprovalHint" class="jvp-typehint">
					{{ typedApprovalHint }}
				</div>
			</div>

			<!-- Jump to latest. stickToBottom already refuses to drag a reader who
			     has scrolled up back down mid-reply, so without this arrow a long
			     streamed answer left them stranded with no way back to the newest
			     text but a manual scroll. Sits above the composer, over the body. -->
			<!-- Jump + on-demand re-check, floated bottom-right above the composer. Both
			     appear only when scrolled up (never resting chrome). The widget has no
			     menu, so the re-check rides this float as its on-demand control. -->
			<div
				v-if="showScrollDown && readinessResolved && readiness !== 'gate'"
				class="jvp-float-row"
			>
				<button
					class="jvp-jump"
					type="button"
					title="Show confirmation"
					aria-label="Show a pending confirmation"
					@click="resyncPending('pill')"
				>
					<svg viewBox="0 0 24 24" aria-hidden="true">
						<path
							d="M21 12a9 9 0 1 1-2.64-6.36"
							fill="none"
							stroke="currentColor"
							stroke-width="2.2"
							stroke-linecap="round"
							stroke-linejoin="round"
						/>
						<path
							d="M21 3v6h-6"
							fill="none"
							stroke="currentColor"
							stroke-width="2.2"
							stroke-linecap="round"
							stroke-linejoin="round"
						/>
					</svg>
				</button>
				<button
					class="jvp-jump"
					type="button"
					title="Jump to latest"
					aria-label="Jump to latest"
					@click="jumpToBottom"
				>
					<svg viewBox="0 0 24 24" aria-hidden="true">
						<path
							d="M6 9.5 L12 15.5 L18 9.5"
							fill="none"
							stroke="currentColor"
							stroke-width="2.2"
							stroke-linecap="round"
							stroke-linejoin="round"
						/>
					</svg>
				</button>
			</div>

			<!-- Hidden entirely in the gate state, not merely disabled: there is
			     nothing to send to yet, and a live-but-disabled composer would
			     imply chat almost works. The "degraded" state keeps this, on
			     purpose - see the jvp-notice banner above.
			     Also hidden while the verdict is still unresolved. Rendering a
			     live composer before the check returns let a user send into a
			     workspace that turned out to be gated: the send succeeded, then
			     the gate replaced the body and swallowed the message and any
			     reply, with no error shown. Waiting costs nothing in practice -
			     the panel mounts at Desk page load and is toggled with v-show, so
			     the check has almost always resolved before it is first opened. -->
			<div v-if="readinessResolved && readiness !== 'gate'" class="jvp-foot">
				<!-- attached files, above the input -->
				<div v-if="attachments.length" class="jvp-atts">
					<span v-for="a in attachments" :key="a.file_url" class="jvp-att">
						<svg
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
							<path d="M14 2v6h6" />
						</svg>
						<span class="jvp-att-n">{{ a.file_name }}</span>
						<button
							class="jvp-att-x"
							type="button"
							:aria-label="`Remove ${a.file_name}`"
							@click="removeAttachment(a.file_url)"
						>
							<svg
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path d="M18 6 6 18M6 6l12 12" />
							</svg>
						</button>
					</span>
				</div>

				<input ref="fileEl" type="file" multiple hidden @change="onFilePicked" />

				<div
					class="jvp-comp"
					:class="{ 'jvp-comp--focus': composerFocused, 'jvp-comp--rec': recording }"
				>
					<button
						class="jvp-cib"
						type="button"
						aria-label="Attach a file"
						:disabled="uploading || maintenanceActive"
						@click="pickFile"
					>
						<svg
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path
								d="m21.4 11.1-9.2 9.2a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.9-2.9l8.5-8.5"
							/>
						</svg>
					</button>
					<textarea
						class="jvp-comp-text"
						ref="textareaEl"
						rows="1"
						:placeholder="
							contextText ? `Ask about ${contextText}…` : 'Ask Jarvis anything…'
						"
						v-model="draft"
						:disabled="maintenanceActive"
						:style="maintenanceActive ? 'opacity:0.55;cursor:not-allowed' : null"
						@focus="composerFocused = true"
						@blur="composerFocused = false"
						@input="onComposerInput"
						@keydown="onComposerKey"
						@keydown.enter.exact.prevent="send"
					></textarea>
					<button
						v-if="sttEnabled"
						class="jvp-cib"
						:class="{ 'jvp-cib--rec': recording }"
						type="button"
						:aria-label="recording ? 'Stop recording' : 'Dictate a message'"
						:disabled="transcribing || maintenanceActive"
						@click="toggleVoice"
					>
						<svg
							v-if="!recording"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<rect x="9" y="2" width="6" height="11" rx="3" />
							<path d="M19 10a7 7 0 0 1-14 0M12 17v5" />
						</svg>
						<span v-else class="jvp-wave" aria-hidden="true"
							><i></i><i></i><i></i><i></i
						></span>
					</button>
					<button
						v-if="stream.live"
						class="jvp-send jvp-send--stop"
						type="button"
						aria-label="Stop generating"
						@click="stop"
					>
						<svg
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.7"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<rect x="7" y="7" width="10" height="10" rx="2" />
						</svg>
					</button>
					<button
						v-else
						class="jvp-send"
						type="button"
						aria-label="Send message"
						:disabled="!canSend || maintenanceActive"
						@click="send"
					>
						<svg
							viewBox="0 0 24 24"
							fill="none"
							stroke="#fff"
							stroke-width="1.8"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M12 19V5M5 12l7-7 7 7" />
						</svg>
					</button>
				</div>
				<div v-if="hint" class="jvp-foot-note">{{ hint }}</div>
			</div>
		</div>
	</div>
</template>

<script setup>
import { computed, ref, watch, nextTick, onMounted, onBeforeUnmount } from "vue";
import { turnErrorInfo } from "../../turn_errors.mjs";
import { contextLabel } from "./desk_context.mjs";
import { isDarkNow, watchTheme } from "./desk_theme.mjs";
import { renderReply } from "./panel_markdown.mjs";
import { isShowCardRequest } from "./showCardRequest.mjs";
import { resizeFrom } from "./panel_size.mjs";
import {
	HERO_PX,
	HERO_RADIUS_PX,
	greetingLine,
	heroTopRoom,
	isWelcomeOpen,
	suggestionsFor,
	welcomeLines,
} from "./panel_welcome.mjs";
import { createWelcomeFx } from "./panel_welcome_fx.mjs";
import WelcomeHero from "./WelcomeHero.vue";
import { wornLayerBox } from "./fab_worn.mjs";
import { tileUnits } from "../../shared/holiday/worn-room.mjs";
import { prefersReduced, watchReducedMotion } from "./reduced_motion.mjs";
import { classifyReadiness, degradedActionable, shouldWarnWorkers } from "./panel_readiness.mjs";
import { isKnownRefusal, sendRefusalMessage } from "./panel_send_copy.mjs";
import {
	failureCopy,
	failureKind,
	serverReason,
	uploadFailureCopy,
} from "../../shared/chat_failure_copy.mjs";
import { openErrorReport, showReportError } from "../../shared/support_error_report.mjs";
import { advanceViewGeneration, isViewCurrent } from "./view_generation.mjs";
import { maintenance, foldSend, startPollIfHeld } from "./maintenance_state.mjs";
import { emptyStream, applyEvent, applyEventEx, visibleMessages } from "./chat_stream.mjs";
import {
	discardedTokens,
	dropDiscarded,
	isRecentCard,
	keepEarlier,
	keptCardMessage,
	markCardsEarlier,
	settledReasonMessage,
	safetyUpdateTransition,
	sortPendingCards,
	visibleTypedHint as hintFor,
	withExcluded,
	withoutTokens,
} from "./pending_order.mjs";
import { listPendingItem, mergePendingByToken, rowPendingItem } from "./pending_items.mjs";
import { draftLine } from "../../shared/draft_pending.mjs";
import { ONBOARDING_URL } from "./config.mjs";
import {
	listConversations,
	getConversation,
	sendMessage,
	stopRun,
	confirmTool,
	listPendingConfirmations,
	uploadFile,
	transcribeAudio,
	getErrorReportDetails,
	getChatUiSettings,
	isReadyForChat,
	resyncLlm,
	submitFeedback,
} from "./panel_api.mjs";
import { shouldOfferFeedback, markRated, markIgnored } from "./feedback_gate.mjs";

const props = defineProps({
	open: { type: Boolean, default: false },
	context: { type: Object, default: null },
	// Computed by panel_anchor.panelLayout from wherever the user dragged the
	// FAB. The panel is a floating mini window, so it has no fixed home.
	layout: { type: Object, default: null },
	// True while handing off to the full web chat: the root animates open to
	// fullscreen (see .jvp-root--expanding) so the transition reads as the panel
	// growing INTO the big chat rather than a hard cut.
	leaving: { type: Boolean, default: false },
	// The Desk holiday touch (holiday_state.mjs), or null when the widget has none.
	holiday: { type: Object, default: null },
});
const emit = defineEmits(["close", "open-full", "dismiss-context", "resize", "resize-commit"]);

// ---- Resize: drag any of the three open edges (top / left / right) or a top
// corner to grow the window. The panel is anchored at its FAB-side bottom corner,
// so a drag enlarges it toward the open page. Each handle passes a mode ('y' =
// height only, 'x' = width only, 'both' = a corner); resizeFrom (panel_size.mjs)
// floors the result at the default and Widget's panelLayout re-clamps it to the
// viewport, and Widget owns the localStorage. ----
const resizing = ref(false);
let resizeStart = null;

function onResizeMove(e) {
	if (!resizeStart) return;
	const m = resizeStart.mode;
	const dx = m === "y" ? 0 : e.clientX - resizeStart.x;
	const dy = m === "x" ? 0 : e.clientY - resizeStart.y;
	emit("resize", resizeFrom(resizeStart, resizeStart.side, dx, dy));
}

function endResize() {
	if (!resizeStart) return;
	resizeStart = null;
	resizing.value = false;
	window.removeEventListener("pointermove", onResizeMove);
	window.removeEventListener("pointerup", endResize);
	window.removeEventListener("pointercancel", endResize);
	emit("resize-commit");
}

function onResizeDown(e, mode = "both") {
	const l = props.layout;
	if (!l || (e.button != null && e.button !== 0)) return;
	resizeStart = {
		x: e.clientX,
		y: e.clientY,
		width: l.width,
		height: l.height,
		side: l.side,
		mode,
	};
	resizing.value = true;
	window.addEventListener("pointermove", onResizeMove);
	window.addEventListener("pointerup", endResize);
	window.addEventListener("pointercancel", endResize);
	e.preventDefault();
}

// Keyboard resize: arrows nudge the size by a step, using the SAME grow/shrink
// semantics as the drag (up = taller, "outward" = wider), floored at the default
// by resizeFrom. Each press is its own commit so the choice survives immediately.
function onResizeKey(e) {
	const l = props.layout;
	if (!l) return;
	const STEP = 24;
	const map = {
		ArrowUp: [0, -STEP],
		ArrowDown: [0, STEP],
		ArrowLeft: [-STEP, 0],
		ArrowRight: [STEP, 0],
	};
	const d = map[e.key];
	if (!d) return;
	e.preventDefault();
	emit("resize", resizeFrom({ width: l.width, height: l.height }, l.side, d[0], d[1]));
	emit("resize-commit");
}

// Delegated click for the in-message "open in full chat" chips that
// panel_markdown swaps in for content this panel can't draw (diagrams, charts,
// record cards) and for a Dashboards hand-off ("Continue in full chat"). The chip lives inside a v-html bubble, so it cannot bind a Vue
// handler directly.
function onTranscriptClick(e) {
	if (e.target?.closest?.(".jvp-view-chip")) emit("open-full");
}

const panelEl = ref(null);
const bodyEl = ref(null);
const textareaEl = ref(null);

const convId = ref("");
// `startNewChat()` clears the current view while network work from the old view
// can still be in flight. A conversation id alone is not enough to identify the
// view: a later load can legitimately select the same id again. Keep a monotonic
// view generation so old reads, sends, confirmations, and polls cannot repaint a
// fresh chat.
let viewGeneration = 0;
function isCurrentView(generation, conversation) {
	return isViewCurrent(generation, conversation, viewGeneration, convId.value);
}
const messages = ref([]);
const stream = ref(emptyStream());
const loading = ref(false);
const loadError = ref("");
// A turn that FAILED server-side (run:error), kept separate from loadError on
// purpose. run:error also sets `reload`, and load() clears loadError on entry —
// so routing a failed turn through loadError meant the message was wiped by the
// reload it triggers, and the panel showed nothing at all. A dead LLM credential
// (auth_permanent) looked exactly like a reply that never came.
const turnError = ref("");
// The live run:error event's own code, when this session saw it - always
// wins over reclassifying `turnError` from text alone (mirrors the full
// chat's errorMeta). Not persisted, so a reload has only the string.
const turnErrorCode = ref("");
// The failed assistant row's id: after the reload that run:error triggers,
// its persisted `provider` (which model actually served the turn) is what
// decides the status link, exactly as the full chat passes m.provider.
const turnErrorMsgId = ref("");
const turnErrorDetails = computed(() => {
	const id = turnErrorMsgId.value;
	const row = id ? messages.value.find((m) => m.name === id) : undefined;
	return turnErrorInfo(turnError.value, turnErrorCode.value, {
		provider: row?.provider,
		// An admin is told the fix; a member, who can do it for them.
		admin: canOnboard,
		brand: brandName,
	});
});
const turnErrorHeadline = computed(() => turnErrorDetails.value.headline);
const turnErrorHint = computed(() => turnErrorDetails.value.hint);
// The raw text shows only when it is the sole reason available.
// Report error: only where Aerele support is the one who can fix the failure, and only for a
// user who can raise a ticket (boot flag jarvis_can_report_error, see jarvis/boot.py).
const supportOn = !!window.frappe?.boot?.jarvis_can_report_error;
const reportOpen = computed(() => showReportError(turnErrorDetails.value, supportOn));
const reporting = ref(false);
const reportNote = ref("");
async function reportError() {
	if (reporting.value || !reportOpen.value) return;
	reporting.value = true;
	reportNote.value = "";
	try {
		const row = messages.value.find((m) => m.name === turnErrorMsgId.value);
		const opened = await openErrorReport({
			info: turnErrorDetails.value,
			conversation: convId.value,
			message: turnErrorMsgId.value,
			at: row?.modified || row?.creation,
			fetchDetails: getErrorReportDetails,
			openTab: (url, target) => window.open(url, target),
			navigate: (url) => window.location.assign(url),
		});
		if (!opened)
			reportNote.value =
				"This reply has no error details to send. Open Support and describe the problem yourself.";
	} catch {
		reportNote.value =
			"Support page did not open and the browser gave no reason. Reload the page, then try again.";
	} finally {
		reporting.value = false;
	}
}
function clearTurnError() {
	turnError.value = "";
	turnErrorCode.value = "";
	turnErrorMsgId.value = "";
	reportNote.value = "";
}
const draft = ref("");
const sending = ref(false);
const composerFocused = ref(false);
const resolving = ref("");
// A server safety update consumes a card. Keep the terminal explanation in the
// confirmation area until the person sees and dismisses it; this has no retry.
const settledNotice = ref(null);
const settledNoticeQueue = ref([]);
// D1: tokens a typed "no" discarded (dropDiscarded, below). messages.value keeps
// tool_status "pending" for that row until the next load(), so resyncPending's
// rowItems must not rebuild the card from it while stale. Persists past a
// single resync - reset only on a conversation switch (startNewChat).
let settledTokens = new Set();
// This is deliberately separate from settledTokens. A typed discard suppresses
// a stale card, but it must not suppress a future terminal safety explanation.
let safetyNoticeTokens = new Set();
// A typed "confirm 2" binds to the token shown as number 2 here (approval_tokens),
// so the numbering must be stable: the shared, unit-tested comparator orders by
// (created_at, token by code unit), whatever order the store listed them in.
const orderedPending = computed(() => {
	const cards = sortPendingCards(stream.value.pending || []);
	return cards.filter((card) => !settledTokens.has(card.token));
});
const SAFETY_UPDATE_COPY =
	"This confirmation was cancelled during an agent safety update. Submit the action again if it is still needed.";
function passiveSafetyUpdate(row) {
	if (row?.role !== "tool" || row.action_outcome !== "cancelled" || !row.tool_call_id)
		return null;
	let result = row.tool_result;
	if (typeof result === "string") {
		try {
			result = JSON.parse(result);
		} catch {
			return null;
		}
	}
	if (result?.reason_code !== "safety_update") return null;
	return {
		token: row.tool_call_id,
		message: result?.error?.message || SAFETY_UPDATE_COPY,
	};
}
function enqueueSettledNotice(notice) {
	if (!settledNotice.value) {
		settledNotice.value = notice;
		return;
	}
	settledNoticeQueue.value = [...settledNoticeQueue.value, notice];
}
function settleSafetyUpdate(notice) {
	if (!notice?.token) return false;
	const next = safetyUpdateTransition(
		{
			settledTokens,
			safetyNoticeTokens,
			pending: stream.value.pending || [],
		},
		notice.token
	);
	settledTokens = next.settledTokens;
	safetyNoticeTokens = next.safetyNoticeTokens;
	// Always drop the terminal token, even when a passive receipt already
	// queued its notice before this direct response arrived.
	stream.value = { ...stream.value, pending: next.pending };
	if (next.shouldEnqueue) enqueueSettledNotice(notice);
	return next.shouldEnqueue;
}
function observePassiveSafetyUpdates(rows) {
	for (const row of rows || []) {
		const notice = passiveSafetyUpdate(row);
		if (!notice) continue;
		// A stale list can land before its terminal transcript receipt. Remove
		// every settled token immediately, including a receipt waiting in FIFO.
		settleSafetyUpdate(notice);
	}
}
// Typed approval works in the widget too. An "Earlier" card never gets the
// bare-phrase hint: only its number binds it, and a stack holding a draft card gets only the
// numbered hints of its ordinary cards (pending_order.mjs visibleTypedHint).
const typedApprovalHint = computed(() => hintFor(orderedPending.value));
const lastSent = ref("");
// Prompt recall, matching the full chat: Up walks back through prompts sent from
// this panel, Down walks forward and finally restores whatever was being typed.
// Guarded on caret position so it never fights normal multi-line editing.
const promptHistory = ref([]);
const histIdx = ref(null);
const histDraft = ref("");
function onComposerInput() {
	// Typing leaves history navigation. Without this, recalling a prompt, editing
	// it, then pressing Down would throw the edit away for the next entry.
	histIdx.value = null;
	autoGrow();
}
function onComposerKey(e) {
	const el = e.target;
	if (
		e.key === "ArrowUp" &&
		(draft.value === "" || el.selectionStart === 0) &&
		promptHistory.value.length
	) {
		e.preventDefault();
		if (histIdx.value === null) {
			histDraft.value = draft.value;
			histIdx.value = promptHistory.value.length;
		}
		if (histIdx.value > 0) {
			histIdx.value -= 1;
			draft.value = promptHistory.value[histIdx.value];
			nextTick(() => {
				const p = draft.value.length;
				el.setSelectionRange(p, p);
				autoGrow();
			});
		}
		return;
	}
	if (
		e.key === "ArrowDown" &&
		histIdx.value !== null &&
		el.selectionStart === draft.value.length
	) {
		e.preventDefault();
		if (histIdx.value < promptHistory.value.length - 1) {
			histIdx.value += 1;
			draft.value = promptHistory.value[histIdx.value];
		} else {
			histIdx.value = null;
			draft.value = histDraft.value;
		}
		nextTick(() => {
			const p = draft.value.length;
			el.setSelectionRange(p, p);
			autoGrow();
		});
	}
}
const isDark = ref(false);
let unwatchTheme = null;
const fileEl = ref(null);
const attachments = ref([]);
const uploading = ref(false);
const sttEnabled = ref(false);
const recording = ref(false);
const transcribing = ref(false);
let recorder = null;
let recChunks = [];
let recStartedAt = 0;

// Chat-readiness gate: null until resolved, then "ready" | "gate" | "degraded"
// (panel_readiness.mjs). Resolved ONCE in onMounted below and cached for the
// panel's lifetime - this component is kept mounted and toggled with v-show
// (see the template comment up top), so "once per mount" already means "once
// per Desk page load", not once per open. There is deliberately no poll here: a
// workspace's onboarding state does not change while a chat panel sits open.
//
// It starts null, NOT "ready". Defaulting to "ready" rendered a live composer
// during the round-trip, so on a gated workspace a fast user could send a
// message that the arriving verdict then hid along with its reply, silently.
// Mirrors AppShell.vue's `gatedOnboarding = ref(null)` and its `shellReady`
// hold for the same reason.
const readiness = ref(null);
const readinessResolved = computed(() => readiness.value !== null);
const readinessNotice = ref("");
// Set alongside readinessNotice when the degraded verdict is one an admin can
// actually fix (see degradedActionable in panel_readiness.mjs) - {label, href}
// or null. A member never gets one: canOnboard below gates it off before the
// widget even asks for actionable copy.
const readinessCta = ref(null);
// True while a Retry (resyncLlm, for a stuck apply - jarvis#825) is in flight, so
// the CTA shows progress and cannot be double-clicked into the server's throttle.
const retryingApply = ref(false);
// SEPARATE, additive signal from `readiness` above: is_ready_for_chat also
// returns worker_warning (bool) when background workers are under-provisioned
// but chat still works. Read from the same resolveReadiness() response, but
// never folds into the ready/gate/degraded verdict - a worker-degraded-but-
// usable workspace is still "ready" (see panel_readiness.mjs's shouldWarnWorkers),
// so this needs its own ref and its own template v-if. Fails CLOSED (false) on
// a missing/thrown response, same as shouldWarnWorkers itself.
const workerWarning = ref(false);
// Only an admin who can actually reach the wizard gets the CTA button in the
// gate state, mirroring OnboardingGate.vue's isSystemManager split. Read off
// frappe.boot.user.roles - core Frappe bootinfo (User.load_user), already
// present on every Desk page, not a Jarvis boot field - so this needs no
// backend change. Matches jarvis/permissions.py's JARVIS_ADMIN_ROLES.
const deskUserRoles = window.frappe?.boot?.user?.roles || [];
const canOnboard =
	deskUserRoles.includes("System Manager") || deskUserRoles.includes("Jarvis Admin");

const contextText = computed(() => contextLabel(props.context));

// The panel is positioned, not docked: left/top/width/height all come from the
// FAB's current spot so dragging the launcher moves its window with it.
const rootStyle = computed(() => {
	const l = props.layout;
	if (!l) return { display: "none" };
	return {
		left: `${l.left}px`,
		top: `${l.top}px`,
		width: `${l.width}px`,
		height: `${l.height}px`,
	};
});
// Tool rows and empty shells are filtered out: this panel is text-only, and
// the raw list is mostly machine chatter (see chat_stream.visibleMessages).
const shownMessages = computed(() => visibleMessages(messages.value));

// ---- post-reply feedback pills (feedback_gate decides IF/when they appear) ----
const fbFor = ref(null); // message name currently showing the pills
const fbState = ref("idle"); // idle | comment | done
const fbNote = ref("");
const fbRated = ref(false);
const fbSeen = new Set(); // message names already run through the gate
let fbAwaiting = false; // a user-initiated turn is in flight
function offerFeedbackFor(m) {
	if (!m || m.role !== "assistant" || m.streaming || m.error) return;
	if (fbSeen.has(m.name)) return;
	fbSeen.add(m.name);
	if (shouldOfferFeedback(Number(m.reply_duration_ms || 0))) {
		fbFor.value = m.name;
		fbState.value = "idle";
		fbNote.value = "";
		fbRated.value = false;
	}
}
watch(shownMessages, (list) => {
	// Only after a turn the user just sent settles as an assistant reply - never
	// on history load (fbAwaiting is false then).
	if (!fbAwaiting) return;
	const last = list[list.length - 1];
	if (last && last.role === "assistant" && !last.streaming) {
		fbAwaiting = false;
		offerFeedbackFor(last);
	}
});
function fbCommit(name, rating, note) {
	fbRated.value = true;
	markRated();
	submitFeedback(name, rating, note || "").catch(() => {});
}
function fbDone() {
	fbState.value = "done";
	setTimeout(() => {
		fbFor.value = null;
		fbState.value = "idle";
		fbNote.value = "";
	}, 1600);
}
function fbUp(name) {
	fbCommit(name, "up", "");
	fbDone();
}
function fbNo(name) {
	fbCommit(name, "down", ""); // commit the down; note folds in on Send
	fbState.value = "comment";
}
function fbSend(name) {
	const t = (fbNote.value || "").trim();
	if (t) fbCommit(name, "down", t);
	fbDone();
}
function fbSkip() {
	fbDone();
}
function dismissFeedback() {
	if (!fbFor.value) return;
	if (!fbRated.value) markIgnored();
	fbFor.value = null;
	fbState.value = "idle";
	fbNote.value = "";
}
// Whitelabel: the desk widget reads branding from bootinfo (set_jarvis_boot),
// synchronously so there's no flash. Blank => Jarvis defaults.
const brandName = (window.frappe?.boot?.jarvis_agent_name || "").trim() || "Jarvis";
const brandLogoUrl = (window.frappe?.boot?.jarvis_brand_logo_url || "").trim();
// Upgrade maintenance hold (Stream E): the panel + the FAB share ONE reactive source
// (maintenance_state.mjs, seeded from boot) so they can never disagree, and a 60s poll
// (armed on mount / on a raised send) lifts the banner when the roll finishes even on an
// idle open bubble. The composer never blocks - a held send shows the friendly refusal,
// not a dead box. The custom operator message (brand-scrubbed server-side) wins over the
// branded default; the server refusal carries only the reason.
const maintenanceActive = computed(() => maintenance.active);
const maintenanceMessage = computed(() => maintenance.message);
const maintenanceText = computed(
	// Reuse the single-sourced copy (sendRefusalMessage) instead of a 3rd hardcoded copy of the
	// sentence, so a wording change can't leave this banner out of sync with the inline refusal.
	() => maintenanceMessage.value || sendRefusalMessage("maintenance", brandName)
);
// A turn is in flight from the moment the POST is away until the first token
// lands. Without this the panel looks inert for the whole worker round-trip.
const greeting = computed(() => {
	const who =
		window.frappe?.boot?.user?.full_name || window.frappe?.session?.user_fullname || "";
	return greetingLine(new Date().getHours(), who);
});
const suggestions = computed(() => suggestionsFor(props.context));

// ---- Holiday touch in the welcome: the words, the hero's room, smile and particles. All
// of it is inert without props.holiday, and nothing here runs under the upgrade hold. ----
const holidayView = computed(() => props.holiday?.view.value || { kind: "none", hasItem: false });
const welcomeText = computed(() =>
	welcomeLines(greeting.value, props.holiday ? holidayView.value : null, {
		hold: maintenanceActive.value,
	})
);
const heroSmiling = ref(false);
const fxEl = ref(null);
// Reactive, so the hero stops being a button the moment the user asks for less motion.
const reducedMotion = ref(prefersReduced());
const stopWatchingMotion = watchReducedMotion((reduced) => {
	reducedMotion.value = reduced;
});
const hasHolidayItem = computed(
	() =>
		!!props.holiday &&
		!maintenanceActive.value &&
		holidayView.value.hasItem === true &&
		["leadup", "day", "birthday"].includes(holidayView.value.kind)
);
// Room above the hero for the item, taken from the answer (not from the art) so the hero never
// jumps: the room is there before the art arrives, and stays if the art is blocked. A blocked
// art leaves an empty gap above the hero on Christmas, which is the lesser evil next to a
// hero that moves a few px just as the greeting begins.
const heroStyle = computed(() => {
	const room = hasHolidayItem.value ? heroTopRoom(holidayView.value.design) : 0;
	return room ? { marginTop: `${room}px` } : undefined;
});
// A replay is motion, so under reduced motion the hero is inert: no role, no tab stop.
const heroClickable = computed(
	() => hasHolidayItem.value && holidayView.value.itemReady === true && !reducedMotion.value
);
const heroLayerBox = wornLayerBox(HERO_PX);
const heroItemMarkup = computed(() => {
	const art = props.holiday?.art.value;
	if (!heroSmiling.value || !hasHolidayItem.value || !holidayView.value.itemReady || !art)
		return "";
	return art.wornMarkup(holidayView.value.design, {
		idPrefix: "jvwp",
		radius: tileUnits(HERO_RADIUS_PX, HERO_PX),
		motion: !prefersReduced(),
	});
});
const welcomeFx = props.holiday
	? createWelcomeFx({
			holiday: props.holiday,
			getFxEl: () => fxEl.value,
			setSmiling: (on) => {
				heroSmiling.value = on;
			},
			reduced: prefersReduced,
	  })
	: null;

// Lucide-shaped paths for the starter-card chips, indexed alongside suggestions.
const CARD_ICONS = [
	"M3 3v18h18M7 15l4-4 3 3 5-6", // trending analysis
	"M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z", // draft / act
	"m21 21-4.3-4.3M11 19a8 8 0 1 1 0-16 8 8 0 0 1 0 16z", // search
	"M12 2v20M2 12h20", // fallback
];

// A suggestion is a starting point, not a command: it fills the composer so
// the user can edit before sending.
function useSuggestion(prompt) {
	draft.value = prompt;
	nextTick(() => {
		autoGrow();
		textareaEl.value?.focus();
	});
}

// Typing dots while a turn is in flight but has no visible text yet. The last
// clause is what makes the panel show a "typing" state for a turn it did NOT
// start (the same conversation open in the full web chat or another tab):
// jarvis:event frames are published to the user, so run:start reaches every
// session and sets `live` with empty text before the first token arrives.
const thinking = computed(() => {
	const s = stream.value;
	return sending.value || (s.busy && !s.live) || (!!s.live && !s.live.text);
});
// Caption beside the typing dots. The full web chat labels this wait ("Waking up
// your assistant…" / "Working on it…"); the mini panel showed bare dots, which
// read as hung on a slow turn. Same wording as the SPA's liveStatus so the two
// surfaces say the same thing. (The SPA also names the running tool; the panel
// is deliberately text-only and does not track tool frames, so it stays generic
// rather than inventing a phrase it cannot back up.)
const thinkingLabel = computed(() =>
	stream.value.status === "waking" ? "Waking up your assistant…" : "Working on it…"
);
const canSend = computed(
	() =>
		(draft.value.trim().length > 0 || attachments.value.length > 0) &&
		!sending.value &&
		!uploading.value &&
		!stream.value.live
);
const hint = computed(() => {
	if (recording.value) return "Listening… click the mic to stop";
	if (transcribing.value) return "Transcribing…";
	if (uploading.value) return "Uploading…";
	if (stream.value.live) return "Jarvis is replying…";
	if (sending.value) return "Sending…";
	return ""; // idle needs no caption
});

async function scrollToBottom(stillCurrent = () => true) {
	await nextTick();
	if (stillCurrent() && bodyEl.value) bodyEl.value.scrollTop = bodyEl.value.scrollHeight;
}

// Sticky-bottom guard: auto-scroll ONLY while the reader is already at the newest
// end. Without it, scrollToBottom on every streamed token yanked a long reply back
// to its tail, so only the last screenful was ever visible in the small panel and
// the rest could not be read until the turn ended (the full SPA guards the same
// way via pinnedToBottom). A user scroll updates the flag; a send / load / new
// chat re-pins so a fresh turn always snaps to the bottom.
const pinnedToBottom = ref(true);
// Reveals the jump-to-latest arrow. Deliberately a wider gap than the pin
// threshold: between the two the panel has stopped following the reply but the
// reader is still close enough that an arrow would be noise.
const showScrollDown = ref(false);
function distanceFromBottom() {
	const el = bodyEl.value;
	if (!el) return 0;
	return el.scrollHeight - el.scrollTop - el.clientHeight;
}
function onBodyScroll() {
	const d = distanceFromBottom();
	pinnedToBottom.value = d <= 80;
	showScrollDown.value = d > 140;
}
function stickToBottom() {
	const generation = viewGeneration;
	const conversation = convId.value;
	const current = () => isCurrentView(generation, conversation);
	// Growing content must never RE-PIN a reader who scrolled up: only their own
	// scroll does that (onBodyScroll, on the @scroll listener). Just keep the
	// jump-to-latest arrow's visibility honest as the panel grows.
	if (pinnedToBottom.value) {
		scrollToBottom(current);
		// Following means we are at the newest text: clear any arrow a mid-growth
		// scroll event flipped on, or it lingers pointing nowhere.
		showScrollDown.value = false;
	} else showScrollDown.value = distanceFromBottom() > 140;
}
// Arrow click: re-pin so the panel follows the rest of the reply again.
function jumpToBottom() {
	const generation = viewGeneration;
	const conversation = convId.value;
	pinnedToBottom.value = true;
	showScrollDown.value = false;
	scrollToBottom(() => isCurrentView(generation, conversation));
}
// The arrow has to track the CONTENT, not the delivery path. stickToBottom()
// runs only on live realtime frames (see onRealtime), so when a reply lands via
// the polling safety net instead, nothing recomputed it: a reader parked at the
// top of a long answer was stranded with the reply running thousands of pixels
// past the fold and no arrow to follow it. Watching the thread itself covers
// every path. MutationObserver, not ResizeObserver: the latter reports the
// scroll BOX, whose size never changes as the thread inside it grows.
let bodyMO = null;
let arrowTick = null;
function watchBodyGrowth() {
	if (bodyMO || !bodyEl.value) return;
	bodyMO = new MutationObserver(() => {
		// Streaming mutates on nearly every token; one coalesced check per burst
		// is enough and keeps this off the hot path.
		if (arrowTick) return;
		arrowTick = window.setTimeout(() => {
			arrowTick = null;
			stickToBottom();
		}, 120);
	});
	bodyMO.observe(bodyEl.value, { subtree: true, childList: true, characterData: true });
}
function unwatchBodyGrowth() {
	bodyMO?.disconnect();
	bodyMO = null;
	if (arrowTick) {
		window.clearTimeout(arrowTick);
		arrowTick = null;
	}
}

function autoGrow() {
	const el = textareaEl.value;
	if (!el) return;
	el.style.height = "auto";
	el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
}

// The panel's contract is to continue where the user left off, so the first
// open resolves the newest conversation and restores it. A user with no history
// gets the empty state, and an id is minted on first send.
// Light pending-only resync (rows-first + Redis backstop, dedup by token). The auto-heal
// poll + focus/visibility wake + the on-demand re-check all call THIS - never full load()
// - so a resync never re-fetches the whole conversation. `source` tags the call for the
// server's per-layer rescue signal. Best-effort: chat works without it.
async function resyncPending(source) {
	const generation = viewGeneration;
	const cid = convId.value;
	if (!cid) return;
	try {
		const toEpoch = (s) => {
			const t = Date.parse(String(s || "").replace(" ", "T"));
			return Number.isFinite(t) ? Math.round(t / 1000) : null;
		};
		const rowItems = (messages.value || [])
			.filter(
				(m) =>
					m.role === "tool" &&
					m.tool_status === "pending" &&
					m.pending_card &&
					m.pending_card_safe === true &&
					m.tool_call_id
			)
			.map((m) => rowPendingItem(m, toEpoch));
		const pc = await listPendingConfirmations(cid, source);
		// A resync in flight across a startNewChat / conversation switch must not write the
		// previous conversation's cards onto the new one. The generation matters when a
		// fresh view later resolves back to the same conversation id.
		if (!isCurrentView(generation, cid)) return;
		// Only a CLEAN ok:true read is authoritative. ok:false (a transient store blip) or a
		// missing/malformed body keeps the current cards as the base so a live-only card is
		// not wiped; the durable rowItems ALWAYS apply (this is also the open-seed path, so a
		// blip on open must still show a parked card's durable row). Mirrors the PWA.
		const clean = !!(pc && pc.ok !== false && Array.isArray(pc.data?.pending));
		const backstop = clean
			? pc.data.pending.filter((r) => r?.pending_card_safe === true).map(listPendingItem)
			: [];
		const base = clean ? [] : stream.value.pending || [];
		const merged = keepEarlier(
			mergePendingByToken(base, rowItems, backstop),
			stream.value.pending,
			rowItems,
			backstop
		);
		const removedByCleanResync =
			clean &&
			(stream.value.pending || []).some(
				(card) =>
					card?.token &&
					!settledTokens.has(card.token) &&
					!merged.some((candidate) => candidate.token === card.token)
			);
		// A token settled locally (a typed "no") must not be resurrected by
		// rowItems' still-stale transcript row (D1).
		stream.value = { ...stream.value, pending: withoutTokens(merged, settledTokens) };
		// A clean list can be the first sign that a cached card was cancelled by
		// a close migration. Read its durable terminal receipt for the Done-only
		// notice. The replacement queue makes the follow-up load inert.
		if (removedByCleanResync) void load();
	} catch (e) {
		/* leave whatever the live stream captured */
	}
}

// Auto-heal (layered design, phase 1): recover a card the live push dropped with NO user
// action, card-agnostic. A run-scoped self-stopping poll + window focus / tab-visibility
// on return. Mirrors the desktop SPA + PWA.
const PENDING_POLL_MS = 2500;
const PENDING_POLL_TRAILING = 2;
let pendingPoll = null;
let pendingPollIdle = 0;
function startPendingPoll() {
	if (pendingPoll) {
		pendingPollIdle = 0;
		return;
	}
	pendingPollIdle = 0;
	pendingPoll = window.setInterval(() => {
		if (!convId.value) {
			stopPendingPoll();
			return;
		}
		resyncPending("auto");
		if (stream.value.live) pendingPollIdle = 0;
		else if (++pendingPollIdle > PENDING_POLL_TRAILING) stopPendingPoll();
	}, PENDING_POLL_MS);
}
function stopPendingPoll() {
	if (pendingPoll) window.clearInterval(pendingPoll);
	pendingPoll = null;
	pendingPollIdle = 0;
}
let lastWake = 0;
function wakePending() {
	if (!convId.value) return;
	const now = Date.now();
	if (now - lastWake < 2000) return; // focus + visibility often co-fire
	lastWake = now;
	resyncPending("auto");
}
function onVisiblePending() {
	if (document.visibilityState === "visible") wakePending();
}

async function load() {
	const generation = viewGeneration;
	// Only blank the panel when there is nothing on screen yet; a refresh over
	// an existing thread should be invisible.
	loading.value = messages.value.length === 0;
	loadError.value = "";
	// ...and "invisible" has to include the scroll position. load() re-runs in
	// place when a turn settles, and forcing the panel back to the newest message
	// there is what yanked a reader away from the answer they were reading.
	const _convAtEntry = convId.value;
	const _hadThread = messages.value.length > 0;
	const _keepScrollTop =
		_hadThread && !pinnedToBottom.value && bodyEl.value ? bodyEl.value.scrollTop : null;
	let requestedConversation = _convAtEntry;
	try {
		if (!convId.value) {
			const list = await listConversations();
			if (viewGeneration !== generation || convId.value) return;
			convId.value = Array.isArray(list) && list.length ? list[0].name : "";
		}
		requestedConversation = convId.value;
		if (!requestedConversation) {
			if (viewGeneration !== generation) return;
			if (!messages.value.length) messages.value = [];
			return;
		}
		const conv = await getConversation(requestedConversation);
		if (!isCurrentView(generation, requestedConversation)) return;
		messages.value = Array.isArray(conv?.messages) ? conv.messages : [];
		observePassiveSafetyUpdates(messages.value);
		// Seed recall from what was actually asked in this conversation. The panel
		// is usually opened fresh on a Desk page, so without this Up would do
		// nothing until you had already sent something in this page load.
		promptHistory.value = messages.value
			.filter((m) => m.role === "user" && typeof m.content === "string" && m.content.trim())
			.map((m) => m.content);
		histIdx.value = null;
		histDraft.value = "";
		// Resync open write confirmations (rows-first + Redis backstop). A routine
		// open / turn-settle refresh, so untagged. Best-effort: chat works without it.
		await resyncPending();
		if (!isCurrentView(generation, requestedConversation)) return;
		if (_keepScrollTop !== null && bodyEl.value && requestedConversation === _convAtEntry) {
			// In-place refresh of the thread already on screen, with the reader
			// parked somewhere in it. Put them back exactly where they were and
			// leave the blank run alone so it keeps trimming as the answer grows.
			await nextTick();
			if (!isCurrentView(generation, requestedConversation)) return;
			// Re-apply for a moment: the message list was just replaced, so on this
			// tick the panel is still short and a single assignment clamps against a
			// small scrollHeight, which would strand the reader near the top.
			bodyEl.value.scrollTop = _keepScrollTop;
			const deadline = Date.now() + 900;
			const hold = () => {
				if (
					!isCurrentView(generation, requestedConversation) ||
					!bodyEl.value ||
					pinnedToBottom.value ||
					Date.now() > deadline
				)
					return;
				if (Math.abs(bodyEl.value.scrollTop - _keepScrollTop) > 2) {
					bodyEl.value.scrollTop = _keepScrollTop;
				}
				requestAnimationFrame(hold);
			};
			requestAnimationFrame(hold);
			pinnedToBottom.value = false;
			showScrollDown.value = true;
		} else {
			// A genuinely fresh open: land on the newest message.
			pinnedToBottom.value = true;
			showScrollDown.value = false;
			await scrollToBottom(() => isCurrentView(generation, requestedConversation));
			if (!isCurrentView(generation, requestedConversation)) return;
		}
	} catch (e) {
		if (
			viewGeneration === generation &&
			(!requestedConversation || convId.value === requestedConversation)
		)
			loadError.value = failureCopy(
				e,
				"Could not load your conversation. Close the chat and open it again."
			);
	} finally {
		if (
			viewGeneration === generation &&
			(!requestedConversation || convId.value === requestedConversation)
		)
			loading.value = false;
	}
}

function startNewChat() {
	viewGeneration = advanceViewGeneration(viewGeneration);
	abortRecording();
	stopPendingPoll(); // a poll from the conversation being left must not carry over
	stopPolling();
	convId.value = "";
	messages.value = [];
	settledTokens = new Set(); // a settled token belonged to the conversation being left
	safetyNoticeTokens = new Set();
	settledNotice.value = null;
	settledNoticeQueue.value = [];
	// Keep the fence watermarks: the panel can rebind to the SAME conversation
	// (list[0]) on reopen, and a wiped fence would readmit a superseded pump's
	// straggler — the dead-banner resurrection the fence exists to prevent.
	// New runs get fresh entries; old entries are three ints per run_id.
	stream.value = { ...emptyStream(), fence: stream.value.fence };
	loading.value = false;
	sending.value = false;
	uploading.value = false;
	transcribing.value = false;
	resolving.value = "";
	loadError.value = "";
	// The failure belonged to the conversation being left behind.
	clearTurnError();
	draft.value = "";
	attachments.value = [];
	// Recall belongs to the conversation you are in, not to the panel.
	promptHistory.value = [];
	histIdx.value = null;
	histDraft.value = "";
	pinnedToBottom.value = true;
	showScrollDown.value = false;
	nextTick(() => textareaEl.value?.focus());
}

function pickFile() {
	fileEl.value?.click();
}

async function onFilePicked(e) {
	const files = Array.from(e.target.files || []);
	e.target.value = ""; // let the same file be picked again
	if (!files.length) return;
	const generation = viewGeneration;
	const conversation = convId.value;
	uploading.value = true;
	loadError.value = "";
	let fileName = "";
	try {
		for (const f of files) {
			fileName = f.name;
			const uploaded = await uploadFile(f);
			if (!isCurrentView(generation, conversation)) return;
			attachments.value.push(uploaded);
		}
	} catch (err) {
		if (isCurrentView(generation, conversation))
			loadError.value = uploadFailureCopy(err, fileName);
	} finally {
		if (isCurrentView(generation, conversation)) uploading.value = false;
	}
}

function removeAttachment(url) {
	attachments.value = attachments.value.filter((a) => a.file_url !== url);
}

// Same SPA onboarding route OnboardingGate.vue's own "Complete setup" button
// pushes to (frontend/src/router/index.js "/onboarding"), reached here by a
// full navigation since the wizard lives in the SPA, not this widget.
function goOnboard() {
	window.location.assign(ONBOARDING_URL);
}

// The degraded banner's CTA (readinessCta), when present. Two shapes:
//   { href }   navigate to a settings pane in the SPA (e.g. "Connect a model").
//   { action } an in-place action handled here (e.g. "resync" for a stuck apply,
//              jarvis#825) - no navigation, so the customer stays in the panel.
function goReadinessCta() {
	const cta = readinessCta.value;
	if (!cta) return;
	if (cta.href) {
		window.location.assign(cta.href);
		return;
	}
	if (cta.action === "resync") retryApply();
}

// Re-fetch the readiness verdict and re-render the degraded banner from it. Pulled
// out of onMounted so a Retry can reuse it. Fails OPEN, same as classifyReadiness(null):
// a flaky/unreachable check must never strand a real user behind the gate.
function refreshReadiness() {
	return isReadyForChat()
		.then((r) => {
			readiness.value = classifyReadiness(r);
			if (readiness.value === "degraded") {
				// canOnboard already matches JARVIS_ADMIN_ROLES (System Manager or
				// Jarvis Admin - jarvis/permissions.py), so it doubles as the
				// "can this person actually reconnect a model" check here.
				const actionable = degradedActionable(r, brandName, canOnboard);
				readinessNotice.value = actionable.text;
				readinessCta.value = actionable.cta;
			} else {
				readinessNotice.value = "";
				readinessCta.value = null;
			}
			workerWarning.value = shouldWarnWorkers(r);
		})
		.catch(() => {
			readiness.value = classifyReadiness(null);
			readinessNotice.value = "";
			readinessCta.value = null;
			workerWarning.value = false;
		});
}

// jarvis#825: re-drive the saved AI config for a stuck apply, then re-read
// readiness so the banner reflects the new state in place. resyncLlm probes admin
// first (converged -> nothing to do) and only re-pushes otherwise, restamping the
// apply, which flips the reason back to llm_applying: so a successful retry swaps
// this "didn't finish" banner for the quiet "Updating your AI configuration" one.
// All outcomes (converged/queued/throttled) resolve the same way - just re-check.
//
// The SPA (frontend/src/views/ChatView.vue) carries a near-identical retryApply for
// the same state. The two cannot share a helper - this widget is plain .mjs served
// into Desk and cannot import from frontend/src (see panel_readiness.mjs's header) -
// so keep the retry semantics in sync by hand.
async function retryApply() {
	if (retryingApply.value) return;
	retryingApply.value = true;
	try {
		await resyncLlm();
	} catch (e) {
		/* a throttle or transient error still resolves by re-checking below */
	}
	try {
		await refreshReadiness();
	} finally {
		retryingApply.value = false;
	}
}

// The mic button lives in the footer, and the footer unmounts the moment the
// readiness verdict comes back "gate". Without this, a recording started during
// the round-trip loses its only stop control: MediaRecorder and the getUserMedia
// stream keep running with the mic light on, and onstop never fires, so the
// audio is lost too. Stop it from outside the template instead.
function abortRecording() {
	if (!recording.value) return;
	try {
		recorder?.stop();
	} catch {
		// Already stopped or torn down; the track cleanup below still matters.
	}
	recorder?.stream?.getTracks?.().forEach((t) => t.stop());
	recording.value = false;
}

watch(readiness, (v) => {
	if (v === "gate") abortRecording();
});

// Hold-free toggle: click to start, click to stop. The transcript lands in the
// composer rather than sending, so a misheard word can be fixed first.
async function toggleVoice() {
	if (transcribing.value) return;
	if (recording.value) {
		recorder?.stop();
		return;
	}
	if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
		loadError.value = "Recording is not supported in this browser. Type your message instead.";
		return;
	}
	const generation = viewGeneration;
	const conversation = convId.value;
	try {
		const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
		if (!isCurrentView(generation, conversation)) {
			stream.getTracks().forEach((t) => t.stop());
			return;
		}
		recChunks = [];
		recStartedAt = Date.now();
		recorder = new MediaRecorder(stream);
		recorder.ondataavailable = (ev) => {
			if (ev.data && ev.data.size) recChunks.push(ev.data);
		};
		recorder.onstop = async () => {
			stream.getTracks().forEach((t) => t.stop());
			if (!isCurrentView(generation, conversation)) {
				recChunks = [];
				return;
			}
			recording.value = false;
			const blob = new Blob(recChunks, { type: recorder.mimeType || "audio/webm" });
			recChunks = [];
			if (!blob.size) return;
			transcribing.value = true;
			try {
				const res = await transcribeAudio(blob, (Date.now() - recStartedAt) / 1000);
				if (!isCurrentView(generation, conversation)) return;
				const text = (res && res.text) || "";
				if (text) {
					draft.value = draft.value ? `${draft.value} ${text}` : text;
					await nextTick();
					autoGrow();
					textareaEl.value?.focus();
				}
			} catch (err) {
				if (isCurrentView(generation, conversation))
					loadError.value = failureCopy(
						err,
						"Could not transcribe that recording. Try again, or type your message instead."
					);
			} finally {
				if (isCurrentView(generation, conversation)) transcribing.value = false;
			}
		};
		recorder.start();
		recording.value = true;
	} catch (err) {
		if (isCurrentView(generation, conversation))
			loadError.value =
				err?.name === "NotAllowedError"
					? "Microphone access is blocked. Allow the microphone for this page in your browser settings, then try again."
					: "Recording did not start. Another app may be using the microphone. Close it, then try again.";
	}
}

async function send() {
	const generation = viewGeneration;
	const sentConversation = convId.value;
	// Belt and braces: the composer is hidden whenever readiness is "gate" or
	// still unresolved (see the template), but a stray call (e.g. Enter fired
	// before that re-render) must not reach the backend for a workspace that was
	// never onboarded. Unresolved counts too: sending into a verdict that has not
	// landed is exactly how a message got swallowed by the arriving gate.
	if (readiness.value === null || readiness.value === "gate") return;
	// Maintenance HARD block: guard the direct send() callers (retryLast etc.); the composer is
	// disabled too. First mid-session send has maintenanceActive false, so detection is preserved.
	if (maintenanceActive.value) return;
	const text = draft.value.trim();
	const atts = attachments.value.slice();
	// Layered re-check phase 2: a typed "show it" / "I can't see the card" re-surfaces a
	// parked card instantly (source="typed"), no model round-trip. Runs BEFORE the
	// live/sending guard so it works mid-turn too - the exact moment a card push is most
	// likely dropped (parity with the SPA). Only when a card ACTUALLY surfaces do we swallow;
	// otherwise fall through to the normal guard, so a false positive never eats a message
	// and the persona backstop stays reachable.
	if (convId.value && !atts.length && isShowCardRequest(text)) {
		const forConv = convId.value;
		const before = (stream.value.pending || []).length;
		await resyncPending("typed");
		if (!isCurrentView(generation, forConv)) return;
		if ((stream.value.pending || []).length > before) {
			draft.value = "";
			await nextTick();
			if (!isCurrentView(generation, forConv)) return;
			autoGrow();
			return;
		}
	}
	if ((!text && !atts.length) || sending.value || stream.value.live) return;
	sending.value = true;
	// Auto-heal: poll for a parked card while this turn is in flight (self-stops after
	// it settles + a couple trailing reconciles).
	startPendingPoll();
	dismissFeedback(); // a new turn clears any pending feedback pills
	fbAwaiting = true; // watch shownMessages for this turn's reply
	loadError.value = "";
	// A new attempt supersedes the previous failure's notice.
	clearTurnError();
	lastSent.value = text;

	// Optimistic echo so the panel feels immediate. run:end reloads from the
	// durable record, which replaces this.
	messages.value.push({ name: `local-${Date.now()}`, role: "user", content: text });
	// Recall history: skip an immediate repeat so holding Up isn't a wall of the
	// same line, and reset the cursor so the next Up starts from the newest.
	if (promptHistory.value[promptHistory.value.length - 1] !== text)
		promptHistory.value.push(text);
	histIdx.value = null;
	histDraft.value = "";
	draft.value = "";
	attachments.value = [];
	await nextTick();
	if (!isCurrentView(generation, sentConversation)) return;
	autoGrow();
	// Land on the new turn first, so you see your question and the answer start
	// without reaching for the arrow — then STOP following, so the answer grows
	// downward instead of sliding its own opening up out of the panel as it is
	// written. Staying pinned is what made a long reply unreadable here too.
	await scrollToBottom(() => isCurrentView(generation, sentConversation));
	if (!isCurrentView(generation, sentConversation)) return;
	pinnedToBottom.value = false;
	showScrollDown.value = false;

	try {
		// Context is read at SEND time, not at open time: a conversation outlives
		// the page it started on, and pinning it would leave the agent silently
		// answering about the wrong record after a navigation.
		// Tokens of the parked cards in the order shown, so a typed "confirm 2"
		// binds to the card at that number rather than a server-side re-fetch.
		const approvalTokens = orderedPending.value.map((p) => p.token);
		const res = await sendMessage(sentConversation, text, props.context, atts, approvalTokens);
		if (!isCurrentView(generation, sentConversation)) return;
		if (res?.conversation_id) convId.value = res.conversation_id;
		// A typed "no" discarded these cards server-side, even on a send that was then
		// refused; they must not stay on screen as live offers.
		stream.value = { ...stream.value, pending: dropDiscarded(stream.value.pending, res) };
		// messages.value still shows these rows as "pending" until the next load() -
		// keep them excluded from every resync until then (D1).
		const _discarded = discardedTokens(res);
		if (_discarded.size) settledTokens = withExcluded(settledTokens, _discarded);
		// Fold this response into the shared maintenance state: raise on a "maintenance"
		// refusal (and arm the lift-poll), clear once any send/confirm gets past the gate.
		foldSend(res);
		// A send the server refused outright (e.g. a required app update, via the
		// same validate_can_send gate as the full chat) starts no turn and returns
		// no conversation. Surface the reason and STOP — otherwise the fall-through
		// below flips the panel busy and polls for a run that never comes. The full
		// nudge (pill/banner) stays off the bubble by design; this is just the
		// legible reason for the refusal.
		if (res && res.ok === false && !res.confirmed) {
			sending.value = false;
			messages.value = messages.value.filter((m) => !String(m.name).startsWith("local-"));
			if (res.reason === "maintenance") {
				// The proactive amber banner (raised above) carries the message; restore
				// the typed text and do NOT set the red loadError - on an empty conversation
				// that would replace the whole welcome screen.
				draft.value = lastSent.value;
				return;
			}
			loadError.value =
				isKnownRefusal(res.reason) || !res.error?.message
					? sendRefusalMessage(res.reason, brandName, res)
					: res.error.message;
			return;
		}
		// A go-ahead on the parked card ran the confirmation instead of starting a
		// turn. No run is coming, so marking the panel busy would spin forever, and
		// nothing was persisted for the typed words. Reload: the durable receipt
		// chip is the record of what happened.
		if (res?.confirmed) {
			sending.value = false;
			messages.value = messages.value.filter((m) => !String(m.name).startsWith("local-"));
			if (res.ok === false)
				// Prefer the server's own message: a partial batch ("2 of 3 went
				// through") is a success for most cards, so the generic "no longer
				// valid, ask again" both misreports it and invites a duplicate retry
				// of writes that already ran. Fall back only when none was sent.
				loadError.value =
					res.error?.message ||
					"That confirmation is no longer valid. Ask again to retry it.";
			await load();
			return;
		}
		// The user just spoke: the cards they were shown are now Earlier, so a bare
		// "go ahead" is no longer offered for them (decision 6).
		stream.value = {
			...stream.value,
			pending: markCardsEarlier(stream.value.pending, approvalTokens),
			busy: true,
		};
		ensureRealtime();
		startPolling();
	} catch (e) {
		if (!isCurrentView(generation, sentConversation)) return;
		sending.value = false;
		loadError.value = failureCopy(e, sendThrownCopy(e));
	}
}

// What failureCopy does not name: a busy or restarting server, or a sentence it sent.
function sendThrownCopy(e) {
	const status = Number(e?.status) || 0;
	if (status === 429) return "Too many requests right now. Wait one minute, then send it again.";
	if ([502, 503, 504].includes(status))
		return "Your message was not sent because the server is restarting. Wait 5 minutes, then send it again.";
	const said = e?.responseJSON?._server_messages ? serverReason(e.responseJSON) : "";
	return said
		? `Your message was not sent. ${said}`
		: "Your message was not sent and the server gave no reason. Try again once. If it fails again, report the problem.";
}

function retryLast() {
	if (!lastSent.value) return;
	draft.value = lastSent.value;
	loadError.value = "";
	clearTurnError();
	// Drop the optimistic echo that never made it to the server.
	const i = messages.value.findIndex((m) => String(m.name).startsWith("local-"));
	if (i !== -1) messages.value.splice(i, 1);
	send();
}

async function stop() {
	if (!stream.value.live) return;
	try {
		await stopRun(convId.value, stream.value.live.runId);
	} catch (e) {
		/* the run ends on its own; nothing useful to say here */
	}
}

async function resolvePending(token) {
	if (resolving.value) return;
	const generation = viewGeneration;
	const cid = convId.value;
	const actionIsCurrent = () =>
		isCurrentView(generation, cid) &&
		(resolving.value === token ||
			(stream.value.pending || []).some((card) => card.token === token));
	resolving.value = token;
	try {
		const result = await confirmTool(token, cid);
		// A passive terminal receipt can remove this card while its direct RPC is
		// in flight. The matching in-flight token still owns that terminal result;
		// another card or a new chat never does.
		if (!actionIsCurrent()) return;
		const kept = keptCardMessage(result);
		if (kept) {
			loadError.value = kept;
			return;
		}
		// A cancelled safety-update card is terminal. Show its no-action message
		// in the confirmation area before removing it, rather than offering a retry
		// or silently resolving it away.
		const settled = settledReasonMessage(result);
		if (settled) {
			settleSafetyUpdate({ token, message: settled });
			return;
		}
		stream.value = applyEvent(stream.value, { kind: "action:resolved", token });
	} catch (e) {
		if (!actionIsCurrent()) return;
		loadError.value = failureCopy(
			e,
			"Could not confirm that action. Reload the chat to see whether it ran, then try again if it did not."
		);
	} finally {
		if (actionIsCurrent() && resolving.value === token) resolving.value = "";
	}
}

function dismissSettledNotice() {
	const token = settledNotice.value?.token;
	if (!token) return;
	stream.value = applyEvent(stream.value, { kind: "action:resolved", token });
	settledNotice.value = settledNoticeQueue.value[0] || null;
	settledNoticeQueue.value = settledNoticeQueue.value.slice(1);
}

// The Desk already holds an authenticated socket, so the panel joins it rather
// than dialling a second one the way the PWA has to.
function onRealtime(payload) {
	const conv = payload?.conversation_id || payload?.conversation;
	if (!conv || conv !== convId.value) return;

	// A failed turn on the Desk chat widget - report it (a socket event, so the
	// global handler never sees it). window.jarvisReportError is installed by
	// jarvis_error_reporter.bundle.js.
	if (payload?.kind === "run:error") {
		window.jarvisReportError?.({
			surface: "desk_chat",
			error_code: payload.code || "run_error",
			error_class: "RunError",
			message: payload.error || "The turn failed.",
			conversation: conv,
			run_id: payload.run_id || "",
		});
	}

	const { state: next } = applyEventEx(stream.value, payload);

	// Auto-heal: arm the run-scoped pending poll on a turn start / a card push (mirrors the
	// SPA/PWA). Arming here - not only in send() - covers a cold-start turn whose run:start
	// lands after the send-armed poll would have idled out, and a turn not locally initiated.
	if (
		payload.kind === "run:start" ||
		(payload.kind === "action:pending" && payload.pending_card_safe === true)
	)
		startPendingPoll();

	// NB: we deliberately do NOT stop polling when a realtime frame arrives.
	// Realtime gives the smooth live stream, but the relay can drop the TAIL
	// (the final deltas / run:end) after delivering the first part — which left
	// the panel frozen on a partial reply ("only the text up to some word shows")
	// until a manual reload. Polling stays on as the safety net and settles only
	// once the DURABLE message is complete (streaming=0, see startPolling), so a
	// dropped tail self-heals within one poll cycle.
	if (next.reload) {
		// Clear the flag before reloading so a second frame cannot double-fetch.
		stream.value = { ...next, reload: false, error: "" };
		sending.value = false;
		// A failed turn has to outlive the reload it just triggered, so it goes to
		// turnError, which load() leaves alone. Sending it to loadError meant
		// load()'s own reset erased it before it ever rendered.
		if (next.error) {
			turnError.value = next.error;
			turnErrorCode.value = payload?.code || "";
			turnErrorMsgId.value = payload?.message_id || "";
		}
		load();
		return;
	}

	stream.value = next;
	if (next.live) {
		sending.value = false;
		stickToBottom();
	}
	if (next.error) {
		turnError.value = next.error;
		turnErrorCode.value = payload?.code || "";
		turnErrorMsgId.value = payload?.message_id || "";
	}
}

// A "welcome open": the welcome block becomes visible while the panel is open (a first open
// with no conversation, or a new chat). A restored conversation never shows it, so the
// welcome counts only once this open's load has finished (the empty frame before it is not one).
const openSettled = ref(false);
const welcomeShown = computed(() =>
	isWelcomeOpen({
		open: props.open,
		settled: openSettled.value,
		enabled: !!welcomeFx,
		maintenance: maintenanceActive.value,
		readiness: readiness.value,
		loading: loading.value,
		hasMessages: shownMessages.value.length > 0,
		loadError: !!loadError.value,
		streaming: !!stream.value.live,
		thinking: !!thinking.value,
	})
);
watch(
	welcomeShown,
	(on) => {
		if (on) welcomeFx.open();
		else welcomeFx?.close();
	},
	{ flush: "post" }
);

// Load lazily on first open, not at mount: the FAB is on every Desk page and
// most page views never open the panel.
// Refresh on EVERY open, not just the first. A reply can land while the panel
// is closed, and the old first-open-only rule left the user staring at a stale
// or empty thread until they reloaded the page. `load()` keeps the messages it
// already has on screen while refetching, so this does not flash.
watch(
	() => props.open,
	async (isOpen) => {
		if (!isOpen) {
			openSettled.value = false;
			unwatchBodyGrowth();
			return;
		}
		props.holiday?.onPanelOpen(); // capped by the store's gap: the answer survives a reopen
		await nextTick();
		watchBodyGrowth();
		// Focus the box, not the panel shell: opening the widget is always a
		// prelude to typing, and focusing the shell cost a click every time.
		// Escape still closes, since the keydown bubbles to the root handler.
		(textareaEl.value || panelEl.value)?.focus();
		ensureRealtime();
		await load();
		openSettled.value = props.open;
		// The composer only renders once readiness resolves, so on a cold open the
		// textarea did not exist for the focus above. Claim it now that it does,
		// unless the reader has already put focus somewhere else in the panel.
		await nextTick();
		const ae = document.activeElement;
		// Claim focus only when nothing else has meaningfully taken it: a bare
		// <body> (the usual cold-open state) or somewhere inside the panel.
		const focusIsLoose = !ae || ae === document.body || !!panelEl.value?.contains(ae);
		if (props.open && textareaEl.value && focusIsLoose) textareaEl.value.focus();
	}
);

// ---- delivery: realtime first, polling as the safety net ----
//
// frappe.realtime is not guaranteed to exist when this widget mounts (the FAB
// boots on every Desk page, sometimes before the socket layer). A plain
// optional-chained subscribe fails SILENTLY there and never retries, which
// leaves the panel on "Working..." forever while the reply sits in the
// database. So: retry the subscribe, and poll while a turn is in flight so the
// answer arrives even if the socket never does.
let rtBound = false;
let rtTries = 0;
let rtTimer = null;

function bindRealtime() {
	if (rtBound) return true;
	const rt = window.frappe && window.frappe.realtime;
	if (!rt || typeof rt.on !== "function") return false;
	rt.on("jarvis:event", onRealtime);
	rtBound = true;
	return true;
}

function ensureRealtime() {
	if (bindRealtime() || rtTimer) return;
	rtTimer = window.setInterval(() => {
		rtTries += 1;
		if (bindRealtime() || rtTries > 20) {
			window.clearInterval(rtTimer);
			rtTimer = null;
		}
	}, 500);
}

let pollTimer = null;
let pollTicks = 0;

function stopPolling() {
	if (pollTimer) {
		window.clearInterval(pollTimer);
		pollTimer = null;
	}
	pollTicks = 0;
}

// Ends the in-flight state once an answer is on screen, whichever path
// delivered it.
function settle() {
	sending.value = false;
	stream.value = { ...stream.value, live: null, busy: false, reload: false };
	stopPolling();
}

function startPolling() {
	stopPolling();
	const generation = viewGeneration;
	const before = shownMessages.value.length;
	// The last poll's failure: if the wait ends with nothing, say why instead of a bare "no reply".
	let lastPollError = null;
	pollTimer = window.setInterval(async () => {
		if (viewGeneration !== generation) return;
		pollTicks += 1;
		// ~2 minutes, then give up rather than hammer the site forever.
		if (pollTicks > 48) {
			const gaveUp = !stream.value.live;
			// settle(), not a bare `sending = false`: giving up has to clear
			// stream.busy too, or `thinking` stays true and the panel shows the
			// typing dots and "Jarvis did not reply" at the same time — it claims to
			// be working on a turn it has just abandoned.
			settle();
			if (gaveUp)
				loadError.value = failureCopy(
					lastPollError,
					"Jarvis did not reply in time. Try again in a minute."
				);
			return;
		}
		const cid = convId.value;
		if (!cid) return;
		try {
			const conv = await getConversation(cid);
			if (!isCurrentView(generation, cid)) return;
			const msgs = Array.isArray(conv && conv.messages) ? conv.messages : [];
			const next = visibleMessages(msgs);
			// A COMPLETE assistant turn landed (streaming=0): adopt it and stop.
			// The streaming guard is what lets polling run alongside realtime as a
			// safety net without ever settling on a half-written reply, and it is
			// what recovers a reply whose streamed tail the relay dropped.
			const last = next[next.length - 1];
			if (next.length > before && last && last.role === "assistant" && !last.streaming) {
				messages.value = msgs;
				settle();
				stickToBottom();
			}
		} catch (e) {
			// Transient: keep polling, but remember it for the give-up message.
			lastPollError = failureKind(e) === "other" ? null : e;
		}
	}, 2500);
}

onMounted(() => {
	// Arm the maintenance lift-poll if the panel opens already held (the FAB self-arms it at
	// module load too, so an unopened held bubble also self-heals).
	startPollIfHeld();
	isDark.value = isDarkNow();
	unwatchTheme = watchTheme((d) => {
		isDark.value = d;
	});
	ensureRealtime();
	// Auto-heal: recover a card minted while the Desk tab / window was in the background.
	window.addEventListener("focus", wakePending);
	document.addEventListener("visibilitychange", onVisiblePending);
	// The mic only exists when the site has STT configured.
	getChatUiSettings()
		.then((cfg) => {
			sttEnabled.value = Boolean(cfg && cfg.stt_enabled);
		})
		.catch(() => {
			sttEnabled.value = false;
		});
	// Resolved once per mount, not on every open/keystroke - see the `readiness`
	// declaration above for why that is still "once per Desk page load". A Retry
	// (goReadinessCta -> resync) re-runs this same fetch so the banner reflects the
	// new verdict without a page reload.
	refreshReadiness();
});

onBeforeUnmount(() => {
	stopWatchingMotion();
	welcomeFx?.close(); // no smile timer or particle animation outlives the panel
	// A live recording outlives this component otherwise: the mic stays hot and
	// the getUserMedia tracks are never released.
	abortRecording();
	unwatchBodyGrowth();
	unwatchTheme?.();
	if (rtTimer) {
		window.clearInterval(rtTimer);
		rtTimer = null;
	}
	stopPolling();
	stopPendingPoll();
	window.removeEventListener("focus", wakePending);
	document.removeEventListener("visibilitychange", onVisiblePending);
	if (rtBound) window.frappe?.realtime?.off?.("jarvis:event", onRealtime);
	// Drop any drag listeners if we unmount mid-resize (no commit — nothing to save).
	window.removeEventListener("pointermove", onResizeMove);
	window.removeEventListener("pointerup", endResize);
	window.removeEventListener("pointercancel", endResize);
});

defineExpose({ load, startNewChat, convId });
</script>

<style scoped>
/* Palette lifted from the "Jarvis Side Chat" design board. Scoped to the panel
   so it cannot leak into Desk chrome; dark values follow the Desk theme flag. */
.jvp-panel {
	--jv-grad: linear-gradient(140deg, #8b7cf7, #6a56e8);
	--jv-accent: #6a56e8;
	--jv-surface: #ffffff;
	--jv-rule: #eeeeee;
	--jv-rule-2: #e9e9ea;
	--jv-ink: #1f272e;
	--jv-ink-2: #8a9096;
	--jv-ink-3: #b0b6bb;
	--jv-bot-bg: #f5f4f8;
	--jv-bot-bd: #eeedf4;
	--jv-comp-bg: #fafafa;
	--jv-comp-bd: #e2e2e2;
	--jv-chip-0: #f1f1f2;
	--jv-chip-1: #e4f0e7;
	--jv-chip-2: #fbeeddff;
	--jv-chip-3: #eae7fb;
	--jv-danger: #c0392b;
	--jv-warn: #b7791f;
	--jv-warn-bg: #fdf3e2;
	--jv-warn-bd: #f3e0bb;
}
.jvp-panel--dark {
	--jv-surface: #16161a;
	--jv-rule: #2a2833;
	--jv-rule-2: #2e2c36;
	--jv-ink: #eceaf2;
	--jv-ink-2: #9a97a6;
	--jv-ink-3: #6e6b7a;
	--jv-bot-bg: #26242e;
	--jv-bot-bd: #302e3a;
	--jv-comp-bg: #24222b;
	--jv-comp-bd: #34313f;
	--jv-chip-0: #2b2933;
	--jv-chip-1: #1d2f25;
	--jv-chip-2: #33291b;
	--jv-chip-3: #2a2540;
	--jv-danger: #ff8a80;
	--jv-warn: #f0c265;
	--jv-warn-bg: #332a18;
	--jv-warn-bd: #4a3c22;
}

/* A mini chat window, not a full-height dock: left/top/width/height are set
   inline from panel_anchor.panelLayout() so the window follows the FAB
   wherever the user dragged it. */
.jvp-root {
	position: fixed;
	z-index: 1029; /* under Frappe modals (1050), over page content */
	display: flex;
	pointer-events: none;
}
/* Handoff to the full web chat: the window grows to fill the screen, its
   corners flatten and its shadow deepens, so it reads as the panel opening INTO
   the big chat. Widget.vue drives the fullscreen size + a dimming backdrop; this
   just animates the box. Only during the handoff, so live resizing stays snappy. */
.jvp-root--expanding {
	transition: left 0.32s cubic-bezier(0.4, 0, 0.2, 1), top 0.32s cubic-bezier(0.4, 0, 0.2, 1),
		width 0.32s cubic-bezier(0.4, 0, 0.2, 1), height 0.32s cubic-bezier(0.4, 0, 0.2, 1);
}
.jvp-root--expanding .jvp-panel {
	transition: border-radius 0.32s ease, box-shadow 0.32s ease;
	border-radius: 6px;
	box-shadow: 0 40px 120px -20px rgba(24, 20, 50, 0.5), 0 12px 40px -8px rgba(24, 20, 50, 0.3);
}
@media (prefers-reduced-motion: reduce) {
	.jvp-root--expanding,
	.jvp-root--expanding .jvp-panel {
		transition: none;
	}
}
.jvp-panel {
	pointer-events: auto;
	position: relative;
	max-width: 100%;
	display: flex;
	flex-direction: column;
	flex: 1;
	min-height: 0;
	background: var(--jv-surface);
	border: 1px solid var(--jv-rule-2);
	border-radius: 22px;
	box-shadow: 0 24px 60px -12px rgba(24, 20, 50, 0.28), 0 8px 20px -8px rgba(24, 20, 50, 0.16);
	overflow: hidden;
	font-size: 14px;
	color: var(--jv-ink);
	outline: none;
}
@media (prefers-reduced-motion: no-preference) {
	.jvp-panel {
		animation: jvp-in 120ms ease-out;
	}
}
@keyframes jvp-in {
	from {
		opacity: 0;
		transform: scale(0.98);
	}
	to {
		opacity: 1;
		transform: scale(1);
	}
}

/* ---- resize handles ----
   Thin strips along the three open edges (top / left / right) plus two top
   corners. Each edge carries an always-present grabber so the panel plainly
   reads as resizable; the strips sit in the panel's border zone, inset from the
   corners, clear of the header buttons and the composer. */
.jvp-rz {
	position: absolute;
	z-index: 6;
	touch-action: none;
	user-select: none;
	-webkit-user-select: none;
}
.jvp-rz--top {
	top: 0;
	left: 14px;
	right: 14px;
	height: 8px;
	cursor: ns-resize;
	display: grid;
	place-items: center;
}
.jvp-rz--left {
	top: 14px;
	bottom: 14px;
	left: 0;
	width: 8px;
	cursor: ew-resize;
	display: grid;
	place-items: center;
}
.jvp-rz--right {
	top: 14px;
	bottom: 14px;
	right: 0;
	width: 8px;
	cursor: ew-resize;
	display: grid;
	place-items: center;
}
/* The visible cue: a small grabber bar, always faintly shown, brightening to the
   accent on hover or while dragging. */
.jvp-rz-grip {
	display: block;
	border-radius: 999px;
	background: var(--jv-ink-3);
	opacity: 0.4;
	transition: opacity 0.12s ease, background-color 0.12s ease;
}
.jvp-rz--top .jvp-rz-grip {
	width: 28px;
	height: 3px;
}
.jvp-rz--left .jvp-rz-grip,
.jvp-rz--right .jvp-rz-grip {
	width: 3px;
	height: 28px;
}
.jvp-panel:hover .jvp-rz-grip {
	opacity: 0.55;
}
.jvp-rz:hover .jvp-rz-grip,
.jvp-panel--resizing .jvp-rz-grip {
	opacity: 1;
	background: var(--jv-accent);
}
/* Corners sit above the edge strips and resize both axes at once. */
.jvp-rz--tl,
.jvp-rz--tr {
	top: 0;
	width: 15px;
	height: 15px;
	z-index: 7;
}
.jvp-rz--tl {
	left: 0;
	cursor: nwse-resize;
}
.jvp-rz--tr {
	right: 0;
	cursor: nesw-resize;
}
.jvp-rz--tl:focus-visible,
.jvp-rz--tr:focus-visible {
	outline: 2px solid var(--jv-accent);
	outline-offset: -3px;
	border-radius: 8px;
}
@media (prefers-reduced-motion: reduce) {
	.jvp-rz-grip {
		transition: none;
	}
}

/* ---- header ---- */
.jvp-head {
	flex: none;
	display: flex;
	align-items: center;
	gap: 11px;
	padding: 13px 15px;
	border-bottom: 1px solid var(--jv-rule);
}
.jvp-avatar {
	position: relative;
	--sz: 30px;
	width: 30px;
	height: 30px;
	flex: 0 0 auto;
	border-radius: 9px;
	background: var(--jv-grad);
	display: grid;
	place-items: center;
}
.jvp-avatar svg {
	width: 17px;
	height: 17px;
}
.jvp-avatar-img {
	width: 100%;
	height: 100%;
	object-fit: cover;
	border-radius: inherit;
}
.jvp-online {
	position: absolute;
	right: -2px;
	bottom: -2px;
	width: 10px;
	height: 10px;
	border-radius: 50%;
	background: #3ad07e;
	border: 2px solid var(--jv-surface);
}
.jvp-title {
	flex: 1;
	font-size: 14.5px;
	font-weight: 600;
	color: var(--jv-ink);
}
.jvp-actions {
	display: flex;
	align-items: center;
	gap: 2px;
}
.jvp-ib {
	width: 29px;
	height: 29px;
	flex: none;
	border: none;
	background: transparent;
	border-radius: 7px;
	color: var(--jv-ink-2);
	cursor: pointer;
	display: grid;
	place-items: center;
	transition: background-color 0.12s ease, color 0.12s ease;
}
.jvp-ib:hover {
	background: var(--jv-chip-0);
	color: var(--jv-ink);
}
.jvp-ib:focus-visible {
	outline: 2px solid var(--jv-accent);
	outline-offset: 1px;
}
.jvp-ib svg {
	width: 16px;
	height: 16px;
}
/* Highlighted "go to the full web chat" affordance. Replaces the old bare
   maximize icon, which people did not notice: a labelled accent pill that fills
   on hover, so the way out to the big chat reads at a glance. */
.jvp-fullchat {
	display: inline-flex;
	align-items: center;
	gap: 5px;
	height: 29px;
	padding: 0 10px;
	border: 1px solid var(--jv-accent);
	border-radius: 8px;
	background: transparent;
	color: var(--jv-accent);
	font: inherit;
	font-size: 12.5px;
	font-weight: 600;
	white-space: nowrap;
	cursor: pointer;
	transition: background-color 0.12s ease, color 0.12s ease;
}
.jvp-fullchat svg {
	width: 14px;
	height: 14px;
}
.jvp-fullchat:hover {
	background: var(--jv-accent);
	color: #fff;
}
.jvp-fullchat:focus-visible {
	outline: 2px solid var(--jv-accent);
	outline-offset: 2px;
}
.jvp-ib--sm {
	width: 24px;
	height: 24px;
}
.jvp-ib--sm svg {
	width: 14px;
	height: 14px;
}

/* ---- context chip ---- */
.jvp-ctx {
	flex: none;
	margin: 11px 15px 0;
	display: flex;
	align-items: center;
	gap: 8px;
	border: 1px solid var(--jv-rule-2);
	border-radius: 11px;
	padding: 7px 8px 7px 10px;
}
.jvp-ctx svg {
	width: 15px;
	height: 15px;
	flex: none;
	color: var(--jv-ink-2);
}
.jvp-ctx-txt {
	flex: 1;
	min-width: 0;
	font-size: 12px;
	color: var(--jv-ink-2);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jvp-ctx-txt b {
	font-weight: 600;
	color: var(--jv-ink);
}

/* ---- body ---- */
.jvp-body {
	flex: 1;
	min-width: 0;
	min-height: 0;
	overflow-y: auto;
	overflow-x: hidden; /* long tokens wrap; the panel never scrolls sideways */
	padding: 16px 15px;
}
/* Jump-to-latest arrow. The panel is a flex column, so align-self parks it at
   the right edge and the negative top margin floats it over the last lines of
   the body. The margins cancel out (-44 + 36 + 8 = 0), so showing or hiding it
   never shifts the composer below. */
/* jump + on-demand re-check float bottom-right above the composer; the row carries the
   float offset so the two circular buttons sit side by side. */
.jvp-float-row {
	align-self: flex-end;
	display: flex;
	align-items: center;
	gap: 8px;
	margin: -44px 14px 8px 0;
	z-index: 3;
}
.jvp-jump {
	position: relative;
	z-index: 3;
	margin: 0;
	width: 36px;
	height: 36px;
	display: flex;
	align-items: center;
	justify-content: center;
	padding: 0;
	border: 1px solid var(--jv-rule-2);
	border-radius: 50%;
	background: var(--jv-surface);
	color: var(--jv-ink-2);
	cursor: pointer;
	box-shadow: 0 2px 10px rgba(0, 0, 0, 0.16);
}
.jvp-jump:hover {
	color: var(--jv-ink);
	border-color: var(--jv-ink-3);
}
.jvp-jump:focus-visible {
	outline: 2px solid var(--jv-accent);
	outline-offset: 2px;
}
.jvp-jump svg {
	width: 18px;
	height: 18px;
	display: block;
}
.jvp-center {
	height: 100%;
	display: flex;
	flex-direction: column;
	align-items: center;
	justify-content: center;
	gap: 10px;
	text-align: center;
	color: var(--jv-ink-2);
	font-size: 13.5px;
}
.jvp-err {
	font-size: 13px;
	color: var(--jv-danger);
}
.jvp-inline-err {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
}

/* ---- failed turn ---- */
.jvp-turn-err {
	margin: 4px 0 2px;
	padding: 10px 12px;
	border: 1px solid var(--jv-danger);
	border-radius: 10px;
	background: var(--jv-surface-2, transparent);
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.jvp-turn-err-h {
	font-size: 13px;
	font-weight: 600;
	color: var(--jv-danger);
}
.jvp-turn-err-hint {
	font-size: 11.5px;
	line-height: 1.4;
	color: var(--jv-text-2, inherit);
	opacity: 0.85;
}
.jvp-turn-err-side {
	font-size: 12px;
	color: var(--jv-text-3, inherit);
	opacity: 0.8;
}
.jvp-turn-err-muted {
	margin: 6px 0;
	font-size: 11.5px;
	line-height: 1.4;
	color: var(--jv-text-3, inherit);
	opacity: 0.8;
}
.jvp-turn-err-link {
	font: inherit;
	color: inherit;
	background: none;
	border: 0;
	padding: 0;
	cursor: pointer;
	text-decoration: underline;
	text-underline-offset: 2px;
}
.jvp-turn-err-acts {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}

/* ---- welcome ---- */
.jvp-welcome {
	position: relative; /* the particle layer is absolutely placed against it */
	min-width: 0;
	display: flex;
	flex-direction: column;
	align-items: center;
	padding: 24px 9px 8px;
}
/* Holiday particles: behind the welcome's own content, never in the way of a click. */
.jvp-fx {
	position: absolute;
	inset: 0;
	width: 100%;
	height: 100%;
	pointer-events: none;
	--snow: #a5b4fc;
}
.jvp-panel--dark .jvp-fx {
	--snow: #e0e7ff;
}
.jvp-fx :deep(.mfx) {
	transform-box: fill-box;
	transform-origin: 50% 50%;
}
.jvp-fx :deep(.mfx-snow) {
	stroke: var(--snow);
}
.jvp-welcome > :not(.jvp-fx) {
	position: relative;
}
/* :deep too: WelcomeHero's root does not carry this component's scope attribute in the Desk
   build, so the bare selector alone never reaches it. */
.jvp-hero,
:deep(.jvp-hero) {
	/* position: relative so the sleepy .jvp-face (position:absolute) centres inside
	   this 52px tile, not against the whole panel - matching .jvp-avatar. */
	position: relative;
	--sz: 52px;
	width: 52px;
	height: 52px;
	border-radius: 14px;
	background: var(--jv-grad);
	display: grid;
	place-items: center;
	box-shadow: 0 14px 30px -10px rgba(106, 86, 232, 0.6);
}
.jvp-hero svg {
	width: 29px;
	height: 29px;
}
.jvp-greet {
	font-size: 22px;
	font-weight: 700;
	color: var(--jv-ink);
	margin-top: 18px;
	text-align: center;
	letter-spacing: -0.01em;
}
.jvp-greet-sub {
	margin: 7px 0 0;
	font-size: 13.5px;
	line-height: 1.55;
	color: var(--jv-ink-2);
	text-align: center;
}
/* The lead-up wish sits closer to the greeting than the sub-line does. Needs both classes to
   outrank .jvp-greet-sub above. */
.jvp-greet-sub.jvp-greet-leadup {
	margin-top: 4px;
}
.jvp-greet-sub b {
	font-weight: 600;
	color: var(--jv-ink);
}
.jvp-cards {
	display: flex;
	flex-direction: column;
	gap: 10px;
	width: 100%;
	margin-top: 28px;
}
.jvp-card {
	display: flex;
	align-items: flex-start;
	gap: 12px;
	text-align: left;
	border: 1px solid var(--jv-rule-2);
	border-radius: 12px;
	padding: 13px 14px;
	background: transparent;
	font: inherit;
	cursor: pointer;
	transition: border-color 0.12s ease, background-color 0.12s ease;
}
.jvp-card:hover {
	border-color: var(--jv-accent);
}
.jvp-card:focus-visible {
	outline: 2px solid var(--jv-accent);
	outline-offset: 1px;
}
.jvp-card-ic {
	width: 30px;
	height: 30px;
	flex: 0 0 auto;
	border-radius: 9px;
	display: grid;
	place-items: center;
	color: var(--jv-ink);
}
.jvp-card-ic svg {
	width: 16px;
	height: 16px;
}
.jvp-card-ic--0 {
	background: var(--jv-chip-0);
}
.jvp-card-ic--1 {
	background: var(--jv-chip-1);
}
.jvp-card-ic--2 {
	background: var(--jv-chip-2);
}
.jvp-card-ic--3 {
	background: var(--jv-chip-3);
}
.jvp-card-txt {
	min-width: 0;
	overflow-wrap: anywhere;
}
.jvp-card-t {
	display: block;
	font-size: 13.5px;
	font-weight: 600;
	color: var(--jv-ink);
}
.jvp-card-p {
	display: block;
	font-size: 12.5px;
	color: var(--jv-ink-2);
	margin-top: 2px;
	line-height: 1.4;
}

/* ---- onboarding nudge (readiness === "gate") ----
   Same shell as .jvp-welcome (reuses .jvp-hero) since it replaces it - a
   compact stand-in for OnboardingGate.vue's full-screen poster. */
.jvp-nudge {
	min-width: 0;
	height: 100%;
	display: flex;
	flex-direction: column;
	align-items: center;
	justify-content: center;
	text-align: center;
	padding: 20px 14px;
}
.jvp-nudge-h {
	font-size: 17px;
	font-weight: 700;
	color: var(--jv-ink);
	margin-top: 16px;
	letter-spacing: -0.01em;
}
.jvp-nudge-s {
	margin: 8px 0 0;
	font-size: 13px;
	line-height: 1.55;
	color: var(--jv-ink-2);
}
.jvp-nudge-btn {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	margin-top: 18px;
	padding: 9px 16px;
	border: none;
	border-radius: 10px;
	background: var(--jv-grad);
	color: #fff;
	font: inherit;
	font-size: 13.5px;
	font-weight: 600;
	cursor: pointer;
}
.jvp-nudge-btn:hover {
	opacity: 0.92;
}
.jvp-nudge-btn:focus-visible {
	outline: 2px solid var(--jv-accent);
	outline-offset: 2px;
}

/* ---- messages ---- */
.jvp-msgs {
	display: flex;
	flex-direction: column;
	gap: 14px;
	min-width: 0;
}
.jvp-row {
	display: flex;
	gap: 9px;
	align-items: flex-start;
	min-width: 0;
}
.jvp-row--user {
	justify-content: flex-end;
}
.jvp-m-avatar {
	width: 27px;
	height: 27px;
	flex: 0 0 auto;
	border-radius: 9px;
	background: var(--jv-grad);
	display: grid;
	place-items: center;
	margin-top: 2px;
}
.jvp-m-avatar svg {
	width: 15px;
	height: 15px;
}
.jvp-m-user {
	max-width: 270px;
	background: var(--jv-grad);
	color: #fff;
	padding: 9px 13px;
	border-radius: 16px 16px 5px 16px;
	font-size: 14px;
	line-height: 1.5;
	white-space: pre-wrap;
	overflow-wrap: anywhere;
	box-shadow: 0 8px 18px -10px rgba(106, 86, 232, 0.7);
}
.jvp-m-bot {
	min-width: 0;
	max-width: calc(100% - 36px);
	background: var(--jv-bot-bg);
	border: 1px solid var(--jv-bot-bd);
	border-radius: 5px 15px 15px 15px;
	padding: 11px 13px;
	font-size: 14px;
	line-height: 1.5;
	color: var(--jv-ink);
	overflow-wrap: anywhere;
}

/* post-reply feedback pills (mini widget) */
.jvp-fb {
	margin: 8px 0 2px 36px;
}
.jvp-fb-pills {
	display: flex;
	align-items: center;
	flex-wrap: wrap;
	gap: 7px;
}
.jvp-fb-q {
	font-size: 12px;
	color: var(--jv-ink-2);
}
.jvp-fb-pill {
	display: inline-flex;
	align-items: center;
	gap: 5px;
	font-size: 12px;
	font-weight: 600;
	cursor: pointer;
	padding: 4px 10px;
	border-radius: 20px;
	border: 1px solid var(--jv-rule-2);
	color: var(--jv-accent);
	background: var(--jv-chip-3);
	transition: background 0.15s, color 0.15s, border-color 0.15s;
}
.jvp-fb-pill svg {
	width: 13px;
	height: 13px;
}
.jvp-fb-pill:hover {
	background: var(--jv-accent);
	color: #fff;
	border-color: var(--jv-accent);
}
.jvp-fb-cmt {
	display: flex;
	flex-direction: column;
	gap: 7px;
	max-width: calc(100% - 36px);
}
.jvp-fb-ta {
	width: 100%;
	resize: vertical;
	min-height: 46px;
	font-family: inherit;
	font-size: 13px;
	line-height: 1.45;
	color: var(--jv-ink);
	background: var(--jv-comp-bg);
	border: 1px solid var(--jv-comp-bd);
	border-radius: 10px;
	padding: 7px 9px;
	outline: none;
}
.jvp-fb-ta:focus {
	border-color: var(--jv-accent);
}
.jvp-fb-actions {
	display: flex;
	align-items: center;
	gap: 9px;
}
.jvp-fb-send {
	font-size: 12px;
	font-weight: 600;
	color: #fff;
	background: var(--jv-grad);
	border: 0;
	border-radius: 8px;
	padding: 5px 13px;
	cursor: pointer;
}
.jvp-fb-skip {
	font-size: 12px;
	color: var(--jv-ink-3);
	background: transparent;
	border: 0;
	cursor: pointer;
}
.jvp-fb-done {
	font-size: 12px;
	font-weight: 500;
	color: var(--jv-accent);
}

/* "Open in full chat" chip: stands in for content this panel can't draw
   (diagram / chart / record cards). Injected inside a v-html bubble, so it is
   reached with :deep(). */
.jvp-m-bot :deep(.jvp-view-chip) {
	display: flex;
	align-items: center;
	gap: 10px;
	width: 100%;
	margin: 4px 0;
	padding: 9px 11px;
	border: 1px solid var(--jv-rule-2);
	border-radius: 11px;
	background: var(--jv-surface);
	color: var(--jv-ink);
	font: inherit;
	text-align: left;
	cursor: pointer;
	transition: border-color 0.12s ease, background-color 0.12s ease;
}
.jvp-m-bot :deep(.jvp-view-chip:hover) {
	border-color: var(--jv-accent);
	background: var(--jv-chip-3);
}
.jvp-m-bot :deep(.jvp-view-chip:focus-visible) {
	outline: 2px solid var(--jv-accent);
	outline-offset: 1px;
}
.jvp-m-bot :deep(.jvp-view-chip-ic) {
	width: 26px;
	height: 26px;
	flex: 0 0 auto;
	padding: 5px;
	border-radius: 8px;
	background: var(--jv-chip-3);
	color: var(--jv-accent);
	box-sizing: border-box;
}
.jvp-m-bot :deep(.jvp-view-chip-tx) {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
	line-height: 1.3;
}
.jvp-m-bot :deep(.jvp-view-chip-t) {
	font-size: 13.5px;
	font-weight: 600;
}
.jvp-m-bot :deep(.jvp-view-chip-s) {
	font-size: 12px;
	color: var(--jv-ink-2);
}
.jvp-m-bot :deep(.jvp-view-chip-go) {
	width: 15px;
	height: 15px;
	flex: 0 0 auto;
	color: var(--jv-ink-3);
}
.jvp-m-bot :deep(.jvp-view-chip:hover .jvp-view-chip-go) {
	color: var(--jv-accent);
}

/* ---- rendered markdown inside an assistant bubble ----
   :deep because the HTML comes from v-html and carries no scope id. */
.jv-md :deep(.jv-md-p) {
	margin: 0 0 8px;
}
.jv-md :deep(.jv-md-p:last-child) {
	margin-bottom: 0;
}
.jv-md :deep(.jv-md-h) {
	margin: 12px 0 6px;
	font-size: 14px;
	font-weight: 600;
	color: var(--jv-ink);
}
.jv-md :deep(.jv-md-h:first-child) {
	margin-top: 0;
}
.jv-md :deep(.jv-md-list) {
	margin: 0 0 8px;
	padding-left: 18px;
}
.jv-md :deep(.jv-md-list:last-child) {
	margin-bottom: 0;
}
.jv-md :deep(.jv-md-list li) {
	margin: 3px 0;
}
.jv-md :deep(.jv-md-list li::marker) {
	color: var(--jv-ink-3);
}
.jv-md :deep(strong) {
	font-weight: 600;
	color: var(--jv-ink);
}
.jv-md :deep(.jv-md-link) {
	color: var(--jv-accent);
	text-decoration: none;
}
.jv-md :deep(.jv-md-link:hover) {
	text-decoration: underline;
}
.jv-md :deep(.jv-md-code) {
	font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
	font-size: 12px;
	background: var(--jv-chip-0);
	border-radius: 4px;
	padding: 1px 4px;
	overflow-wrap: anywhere;
}
.jv-md :deep(.jv-md-pre) {
	margin: 8px 0;
	padding: 9px 10px;
	border-radius: 9px;
	background: var(--jv-chip-0);
	font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
	font-size: 12px;
	line-height: 1.45;
	overflow-x: auto; /* code scrolls inside its own box, never the panel */
}
.jv-md :deep(.jv-md-quote) {
	margin: 8px 0;
	padding-left: 10px;
	border-left: 2px solid var(--jv-rule-2);
	color: var(--jv-ink-2);
}

/* Tables are the reason 400px needs care: let the wrapper scroll rather than
   the panel, and keep numeric columns aligned. */
.jv-md :deep(.jv-md-tablewrap) {
	margin: 9px 0;
	overflow-x: auto;
	border: 1px solid var(--jv-rule-2);
	border-radius: 9px;
}
.jv-md :deep(.jv-md-table) {
	border-collapse: collapse;
	width: 100%;
	font-size: 12.5px;
	white-space: nowrap;
}
.jv-md :deep(.jv-md-table th),
.jv-md :deep(.jv-md-table td) {
	padding: 7px 10px;
	border-bottom: 1px solid var(--jv-rule-2);
	text-align: left;
}
.jv-md :deep(.jv-md-table th) {
	font-weight: 600;
	color: var(--jv-ink-2);
	background: var(--jv-chip-0);
	font-size: 11.5px;
}
.jv-md :deep(.jv-md-table tr:last-child td) {
	border-bottom: none;
}
.jv-md :deep(.jv-md-table td[align="right"]),
.jv-md :deep(.jv-md-table th[align="right"]) {
	text-align: right;
	font-variant-numeric: tabular-nums;
}

/* ---- waiting for a reply ---- */
.jvp-think {
	display: flex;
	align-items: center;
	gap: 9px;
	background: var(--jv-bot-bg);
	border: 1px solid var(--jv-bot-bd);
	border-radius: 5px 15px 15px 15px;
	padding: 11px 13px;
	color: var(--jv-ink-2);
}
/* The caption beside the dots ("Working on it…"), matching the web chat. */
.jvp-think-tx {
	font-size: 13px;
	line-height: 1.2;
	color: var(--jv-ink-2);
	white-space: nowrap;
}
.jvp-think-dots {
	display: inline-flex;
	align-items: flex-end;
	gap: 3px;
	height: 10px;
}
.jvp-think-dots i {
	width: 5px;
	height: 5px;
	border-radius: 999px;
	background: var(--jv-accent);
	opacity: 0.35;
}
@media (prefers-reduced-motion: no-preference) {
	.jvp-think-dots i {
		animation: jvp-dot 1.2s infinite ease-in-out;
	}
	.jvp-think-dots i:nth-child(2) {
		animation-delay: 0.15s;
	}
	.jvp-think-dots i:nth-child(3) {
		animation-delay: 0.3s;
	}
}
@keyframes jvp-dot {
	0%,
	80%,
	100% {
		transform: translateY(0);
		opacity: 0.35;
	}
	40% {
		transform: translateY(-5px);
		opacity: 1;
	}
}

/* ---- degraded notice (readiness === "degraded") ----
   Amber, not the red .jv-danger tokens: this is a warning that a send MIGHT
   fail, not a report that something already did. */
.jvp-notice {
	flex: none;
	display: flex;
	align-items: flex-start;
	gap: 8px;
	margin: 10px 15px 0;
	padding: 9px 11px;
	border: 1px solid var(--jv-warn-bd);
	border-radius: 11px;
	background: var(--jv-warn-bg);
	color: var(--jv-warn);
	font-size: 12.5px;
	line-height: 1.5;
}
.jvp-notice svg {
	width: 15px;
	height: 15px;
	flex: none;
	margin-top: 1px;
}
.jvp-notice-body {
	display: flex;
	flex-direction: column;
	align-items: flex-start;
	gap: 7px;
	flex: 1;
}
.jvp-notice-cta {
	height: 26px;
	padding: 0 11px;
	font-size: 12px;
}

/* ---- worker-degraded heads-up (workerWarning) ----
   A lighter, one-line sibling of .jvp-notice above: same amber "heads-up, not an
   error" tokens, but no icon/CTA/wrapping body - just a thin strip so it reads as
   compact and clearly non-blocking. Renders only on a fully "ready" workspace
   whose workers are merely stretched (see the template v-if) - readiness ===
   "degraded" already gets .jvp-notice's own "replies may fail" banner, and this
   lighter "replies may be slow" one would undersell that, so the two never
   stack. */
.jvp-worker-notice {
	flex: none;
	margin: 10px 15px 0;
	padding: 6px 11px;
	border: 1px solid var(--jv-warn-bd);
	border-radius: 9px;
	background: var(--jv-warn-bg);
	color: var(--jv-warn);
	font-size: 12px;
	line-height: 1.4;
	text-align: center;
}

/* ---- upgrade maintenance hold (Stream E) ---- */
.jvp-maint-notice {
	flex: none;
	margin: 10px 15px 0;
	padding: 6px 11px;
	border: 1px solid var(--jv-warn-bd);
	border-radius: 9px;
	background: var(--jv-warn-bg);
	color: var(--jv-warn);
	font-size: 12px;
	line-height: 1.4;
	text-align: center;
	/* The message is operator-authored (maintenance_message); a long unbroken token
	   (e.g. a status-page URL) must wrap, not overflow the fixed-width panel. */
	overflow-wrap: anywhere;
}
/* Sleepy header avatar: heavy drooping white pill lids over the brand tile - the
   desk twin of JarvisMark's "upgrading" mood. #fff explicit (the tile fills the
   spark). The online dot goes amber to match the paused state. */
.jvp-face {
	position: absolute;
	inset: 0;
	display: flex;
	align-items: center;
	justify-content: center;
	gap: calc(var(--sz) * 0.19);
	animation: jvp-breathe 4.6s ease-in-out infinite;
}
.jvp-eye {
	width: calc(var(--sz) * 0.135);
	height: calc(var(--sz) * 0.055);
	background: #fff;
	border-radius: 999px;
	animation: jvp-lid 4.6s ease-in-out infinite;
}
.jvp-eye:first-child {
	transform: rotate(-13deg);
}
.jvp-eye:last-child {
	transform: rotate(13deg);
}
.jvp-sleeping .jvp-online {
	background: var(--jv-warn, #e8a845);
}
/* Sleep "z z z", white over the gradient tile - the z's fade out as they rise
   past the tile edge, so only the on-tile part shows (overflow is visible). */
.jvp-zzz {
	position: absolute;
	top: 9%;
	right: 8%;
	display: flex;
	align-items: flex-end;
	gap: 1px;
	line-height: 1;
	pointer-events: none;
}
.jvp-zzz i {
	font-style: normal;
	font-weight: 800;
	color: #fff;
	opacity: 0;
}
.jvp-zzz i:nth-child(1) {
	font-size: calc(var(--sz) * 0.14);
	animation: jvp-zfloat 3.2s ease-out infinite;
}
.jvp-zzz i:nth-child(2) {
	font-size: calc(var(--sz) * 0.18);
	animation: jvp-zfloat 3.2s ease-out 0.6s infinite;
}
.jvp-zzz i:nth-child(3) {
	font-size: calc(var(--sz) * 0.24);
	animation: jvp-zfloat 3.2s ease-out 1.2s infinite;
}
@keyframes jvp-zfloat {
	0% {
		opacity: 0;
		transform: translateY(20%) scale(0.7);
	}
	30% {
		opacity: 0.9;
	}
	100% {
		opacity: 0;
		transform: translateY(-30%) scale(1.05);
	}
}
@keyframes jvp-breathe {
	0%,
	100% {
		transform: scale(0.99);
	}
	50% {
		transform: scale(1.02);
	}
}
@keyframes jvp-lid {
	0%,
	100% {
		height: calc(var(--sz) * 0.055);
	}
	50% {
		height: calc(var(--sz) * 0.022);
	}
}
@media (prefers-reduced-motion: reduce) {
	.jvp-face,
	.jvp-eye,
	.jvp-zzz i {
		animation: none;
	}
	.jvp-zzz i {
		opacity: 0.85;
	}
}

/* ---- pending write confirmation ---- */
.jvp-pending {
	flex: none;
	border-top: 1px solid var(--jv-rule);
	padding: 11px 15px;
}
.jvp-pending-row {
	display: flex;
	flex-direction: column;
	gap: 9px;
}
.jvp-pending-txt {
	font-size: 13px;
	line-height: 1.45;
	color: var(--jv-ink);
}
/* a draft's title is the user's or a model's own words: a long unbroken one must wrap, not widen the
   panel (draft items only: an ordinary item's text is unchanged) */
.jvp-pending-draft {
	overflow-wrap: anywhere;
}
.jvp-pending-earlier {
	margin-left: 6px;
	font-size: 11px;
	opacity: 0.6;
}
.jvp-pending-acts {
	display: flex;
	gap: 8px;
	justify-content: flex-end;
}
.jvp-typehint {
	margin: 6px 2px 0;
	font-size: 12px;
	line-height: 1.4;
	opacity: 0.6;
}

/* ---- composer ---- */
.jvp-foot {
	flex: none;
	padding: 12px 15px 14px;
	border-top: 1px solid var(--jv-rule);
}
.jvp-comp {
	display: flex;
	align-items: flex-end;
	gap: 8px;
	border: 1px solid var(--jv-comp-bd);
	border-radius: 14px;
	padding: 7px 8px 7px 12px;
	background: var(--jv-comp-bg);
	transition: border-color 0.12s ease, box-shadow 0.12s ease;
}
.jvp-comp--focus,
.jvp-comp:focus-within {
	border-color: var(--jv-accent);
	box-shadow: 0 0 0 3px rgba(106, 86, 232, 0.12);
}
.jvp-comp-text {
	flex: 1;
	min-width: 0;
	border: none;
	background: transparent;
	resize: none;
	font: inherit;
	font-size: 14px;
	color: var(--jv-ink);
	line-height: 1.5;
	padding: 5px 0;
	max-height: 120px;
	outline: none;
}
.jvp-comp-text::placeholder {
	color: var(--jv-ink-3);
}
.jvp-send {
	width: 33px;
	height: 33px;
	flex: 0 0 auto;
	border: none;
	border-radius: 10px;
	background: var(--jv-grad);
	display: grid;
	place-items: center;
	cursor: pointer;
	transition: opacity 0.12s ease;
}
.jvp-send svg {
	width: 17px;
	height: 17px;
}
.jvp-send:hover {
	opacity: 0.9;
}
.jvp-send:focus-visible {
	outline: 2px solid var(--jv-accent);
	outline-offset: 2px;
}
.jvp-send[disabled] {
	background: var(--jv-chip-0);
	cursor: not-allowed;
}
.jvp-send[disabled] svg {
	stroke: var(--jv-ink-3);
}
.jvp-send--stop {
	background: var(--jv-chip-0);
	color: var(--jv-ink);
}
.jvp-send--stop svg {
	stroke: currentColor;
}
/* attachments + inline composer buttons */
.jvp-atts {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
	margin-bottom: 8px;
}
.jvp-att {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	max-width: 100%;
	border: 1px solid var(--jv-rule-2);
	border-radius: 9px;
	padding: 4px 6px 4px 8px;
	font-size: 12px;
	color: var(--jv-ink-2);
	background: var(--jv-chip-0);
}
.jvp-att svg {
	width: 13px;
	height: 13px;
	flex: none;
}
.jvp-att-n {
	max-width: 150px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jvp-att-x {
	width: 18px;
	height: 18px;
	flex: none;
	border: none;
	background: transparent;
	color: var(--jv-ink-2);
	cursor: pointer;
	display: grid;
	place-items: center;
	border-radius: 5px;
}
.jvp-att-x:hover {
	color: var(--jv-ink);
}
.jvp-att-x svg {
	width: 12px;
	height: 12px;
}

.jvp-cib {
	width: 29px;
	height: 29px;
	flex: 0 0 auto;
	align-self: flex-end;
	border: none;
	background: transparent;
	border-radius: 8px;
	color: var(--jv-ink-2);
	cursor: pointer;
	display: grid;
	place-items: center;
	transition: background-color 0.12s ease, color 0.12s ease;
}
.jvp-cib:hover:not([disabled]) {
	background: var(--jv-chip-0);
	color: var(--jv-ink);
}
.jvp-cib:focus-visible {
	outline: 2px solid var(--jv-accent);
	outline-offset: 1px;
}
.jvp-cib[disabled] {
	opacity: 0.5;
	cursor: not-allowed;
}
.jvp-cib svg {
	width: 17px;
	height: 17px;
}
.jvp-cib--rec {
	color: var(--jv-accent);
}
.jvp-comp--rec {
	border-color: var(--jv-accent);
}

/* live level bars while recording */
.jvp-wave {
	display: inline-flex;
	align-items: center;
	gap: 2px;
	height: 15px;
}
.jvp-wave i {
	width: 2.5px;
	height: 100%;
	border-radius: 2px;
	background: var(--jv-accent);
	transform: scaleY(0.3);
}
@media (prefers-reduced-motion: no-preference) {
	.jvp-wave i {
		animation: jvp-wave 0.9s infinite ease-in-out;
	}
	.jvp-wave i:nth-child(2) {
		animation-delay: 0.15s;
	}
	.jvp-wave i:nth-child(3) {
		animation-delay: 0.3s;
	}
	.jvp-wave i:nth-child(4) {
		animation-delay: 0.45s;
	}
}
@keyframes jvp-wave {
	0%,
	100% {
		transform: scaleY(0.3);
	}
	50% {
		transform: scaleY(1);
	}
}

.jvp-foot-note {
	text-align: center;
	font-size: 11px;
	color: var(--jv-ink-3);
	margin-top: 8px;
}

/* ---- buttons ---- */
.jvp-btn-subtle {
	height: 29px;
	padding: 0 11px;
	border: 1px solid var(--jv-rule-2);
	border-radius: 9px;
	background: transparent;
	color: var(--jv-ink);
	font: inherit;
	font-size: 13px;
	cursor: pointer;
}
.jvp-btn-subtle:hover {
	background: var(--jv-chip-0);
}
.jvp-btn-solid {
	height: 29px;
	padding: 0 13px;
	border: none;
	border-radius: 9px;
	background: var(--jv-grad);
	color: #fff;
	font: inherit;
	font-size: 13px;
	font-weight: 600;
	cursor: pointer;
}
.jvp-btn-solid[disabled] {
	opacity: 0.6;
	cursor: not-allowed;
}
</style>
