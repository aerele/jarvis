<template>
	<div
		ref="rootEl"
		class="jv-root"
		:class="{ 'jv-dark': effectiveDark }"
		:style="[paletteVars, jarvisBubbleVars]"
		style="
			--rad: 8px;
			font-family: 'Inter', system-ui, sans-serif;
			height: 100%;
			width: 100%;
			display: flex;
			color: var(--text);
			background: var(--surface);
			overflow: hidden;
			position: relative;
		"
	>
		<!-- ============ MAIN ============ -->
		<main
			style="
				flex: 1;
				display: flex;
				flex-direction: column;
				height: 100%;
				min-width: 0;
				position: relative;
				background: var(--surface);
			"
		>
			<header
				class="jv-chat-header"
				style="
					position: relative;
					height: 52px;
					flex: none;
					border-bottom: 1px solid var(--border);
					display: flex;
					align-items: center;
					padding: 0 18px;
					gap: 12px;
				"
			>
				<!-- (no expand button here — the collapsed rail's top button already expands;
				     two visible "Expand sidebar" controls was confusing) -->
				<!-- Phone: the sidebar is an off-canvas drawer, so chat carries its own
				     hamburger to open it (AppShell hosts the one for other routes). -->
				<button
					v-if="store.mobile"
					class="jv-iconbtn jv-hamburger"
					@click="store.mobileDrawerOpen = true"
					aria-label="Open navigation"
					title="Menu"
					style="
						flex: none;
						width: 32px;
						height: 32px;
						display: flex;
						align-items: center;
						justify-content: center;
						background: transparent;
						border: 1px solid var(--border);
						border-radius: 7px;
						cursor: pointer;
					"
				>
					<svg
						width="18"
						height="18"
						viewBox="0 0 24 24"
						fill="none"
						stroke="var(--text-2)"
						stroke-width="1.8"
						stroke-linecap="round"
					>
						<path d="M3 6h18M3 12h18M3 18h18" />
					</svg>
				</button>
				<!-- Agents frame: an agent thread has no title here. The agents' faces sit in the
				     middle of the header instead; the ringed face says which one is open. -->
				<div
					v-if="$slots['agent-center']"
					data-agent-center
					style="
						position: absolute;
						left: 50%;
						top: 50%;
						transform: translate(-50%, -50%);
						max-width: 50%;
						display: flex;
					"
				>
					<slot name="agent-center" />
				</div>
				<div
					v-else
					style="display: flex; flex-direction: column; line-height: 1.15; min-width: 0"
				>
					<span
						style="
							font-size: 14px;
							font-weight: 600;
							letter-spacing: -0.01em;
							white-space: nowrap;
							overflow: hidden;
							text-overflow: ellipsis;
						"
						>{{ headerTitle }}</span
					>
					<span style="font-size: 11.5px; color: var(--text-3)">{{ headerSub }}</span>
				</div>
				<div style="margin-left: auto; display: flex; align-items: center; gap: 8px">
					<!-- Agents frame: the agent panel's show/hide button (agent thread only). -->
					<slot name="agent-actions" />
					<!-- Release-nudge version pill (Slice 3b): always-on "how current is
					     my Jarvis" status; click opens What's-new. Hidden when the target
					     version is unknown (VersionPill's own v-if). -->
					<VersionPill ref="versionPillRef" />
					<!-- One More menu holds the rest: save as macro, trigger, share, download, phone, support,
					     theme, ERPNext Desk (chat revamp, option C). Plain frappe-ui, so the portal needs no
					     palette rebind. -->
					<Dropdown :options="moreMenuOptions" placement="right">
						<Button
							data-more-menu
							variant="ghost"
							icon="more-horizontal"
							label="More"
						/>
					</Dropdown>
				</div>
			</header>
			<!-- Agents frame (pages/agents/AgentThreadFrame.vue): the panel sheet on a phone, only for an agent thread. -->
			<slot name="agent-strip" />
			<!-- ?agent_setup=1 on an empty chat: there is no message and no thread yet, so the card stays here. -->
			<div v-if="agentSetupAuto && showWelcome" style="padding: 0 40px">
				<AgentSetupCard :key="'welcome' + agentSetupAuto" auto-open />
			</div>
			<!-- recurring every-third-new-chat business-note banner. Lives at the top of
			     the chat area (booting/welcome/thread all render below it) so it never
			     crowds the composer or the send button. "Maybe later" just hides the card
			     client-side for this chat - the cadence itself is the snooze, so it comes
			     back on the next multiple-of-three chat with no follow-up question. "Don't
			     ask again" is the durable, permanent, server-side dismiss. -->
			<div v-if="bizGreeting.show && !agentMode" class="jv-greeting-banner">
				<div class="jv-nudge" style="margin: 0">
					<div class="jv-nudge-head">
						<div class="jv-nudge-q">
							<b>Tell me how your business runs</b> and I will use it in every
							answer.
						</div>
						<button
							class="jv-nudge-x"
							title="Maybe later"
							aria-label="Maybe later"
							@click="greetingLater"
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
					<div class="jv-nudge-actions">
						<button
							class="jv-btn jv-btn--primary"
							style="height: 30px; padding: 0 12px"
							@click="greetingShowMeWhere"
						>
							Add business notes<svg
								width="13"
								height="13"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="2"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path d="M5 12h14" />
								<path d="m13 6 6 6-6 6" />
							</svg>
						</button>
						<button class="jv-nudge-type" @click="greetingLater">Maybe later</button>
						<button class="jv-nudge-type" @click="greetingNeverAsk">
							Don't ask again
						</button>
					</div>
				</div>
			</div>

			<!-- Customer announcement banner (Slice B): the fleet-wide operator
			     notice, coloured by severity (Info/Warning). Same top-of-chat slot
			     and suppressors as the update banner, but wins the slot when both
			     want it (the update banner yields via !announcementVisible). Never
			     stacks, never hides chat. -->
			<AnnouncementBanner v-if="announcementVisible" />

			<!-- Release-nudge banner (Slice 3b): severity-coloured (amber for soft,
			     red for severe), top-of-chat. Shows over the welcome screen; yields
			     to the greeting/booting states and to any urgent billing/readiness
			     alert, including a stuck apply (updateBannerVisible). Dismiss
			     minimises it into the version pill. Never stacks, never hides chat. -->
			<UpdateBanner v-if="updateBannerVisible" :pill="versionPillRef" />

			<!-- initial load: a quiet spinner so the welcome screen doesn't flash
			     before the open conversation finishes loading on refresh -->
			<div
				v-if="booting"
				style="flex: 1; display: flex; align-items: center; justify-content: center"
			>
				<ThreadSkeleton v-if="expectsThread && bootSkeleton.visible.value" />
				<svg
					v-else-if="!expectsThread"
					class="jv-spin"
					width="22"
					height="22"
					viewBox="0 0 24 24"
					fill="none"
					stroke="var(--text-3)"
					stroke-width="2.4"
					stroke-linecap="round"
				>
					<path d="M12 3a9 9 0 1 0 9 9" />
				</svg>
			</div>
			<!-- ===== WELCOME ===== -->
			<!-- Scene-day layout (lib/holidayStage.js says when): a big centred mark and the
			     greeting over the same starter cards, link and catalog, with the holiday scene's
			     art on a layer above. Every other day takes the normal layout below. -->
			<!-- Agent thread with no messages: the agent's own greeting, never the generic welcome
			     (Agents UX). Static; its suggestions fill the composer. -->
			<!-- New-chat warm-up: the server is warming this chat's agent session. -->
			<div
				v-else-if="showWelcome && (warmupLoader || warmupPending)"
				class="jv-welcome-scroll"
			>
				<AgentChatLoader
					v-if="warmupLoader && agentMode"
					:agent="agentThread"
					:slow="warmupSlow"
					:done="warmupFinishing"
					:stages="warmupStages"
				/>
				<NewChatLoader
					v-else-if="warmupLoader"
					:slow="warmupSlow"
					:done="warmupFinishing"
				/>
			</div>
			<div v-else-if="showWelcome && agentMode" class="jv-welcome-scroll">
				<div class="jv-welcome-col">
					<AgentGreeting
						:avatar="agentThread.avatar"
						:name="agentThread.agentName"
						:job="agentThread.job"
						:locked="agentLocked"
						@pick="fillInput"
					/>
				</div>
			</div>
			<HolidayStage
				v-else-if="showWelcome && stageOn"
				:greeting="greeting"
				:first-name="firstName"
				:mood="holdActive ? 'upgrading' : 'star'"
				:hold-active="holdActive"
				:composer-empty="!input"
			>
				<template #sub>
					<p class="jv-welcome-sub">
						Ask about your ERP data, run a workflow or draft something.
						{{ brand.agentName }}
						is connected to your
						<strong style="color: var(--text); font-weight: 600">ERPNext</strong>
						instance.
					</p>
				</template>
				<template #bottom>
					<WelcomeStarters
						:cards="welcomeCards"
						:tint="starterTint"
						@select="onWelcomeSuggestion"
					/>
				</template>
			</HolidayStage>
			<!-- Scroll viewport + inner column are CLASSES, not inline styles: inline
			     styles cannot be overridden, and the overflow-safe centring below
			     (jv-welcome-scroll/jv-welcome-col) has to win on short/zoomed
			     viewports. See the style block for the centre-when-it-fits rationale. -->
			<div v-else-if="showWelcome" class="jv-welcome-scroll">
				<div class="jv-welcome-col">
					<!-- The brand mark inline with the greeting (a holiday heading and
					     advance wish on those days), then one line of orienting copy.
					     The copy earns its place on an empty screen: it is the only
					     thing that says what this box is for and that the agent is
					     wired to real ERP data. -->
					<WelcomeHero
						:greeting="greeting"
						:first-name="firstName"
						:mood="holdActive ? 'upgrading' : 'star'"
					/>
					<p class="jv-welcome-sub">
						Ask about your ERP data, run a workflow or draft something.
						{{ brand.agentName }}
						is connected to your
						<strong style="color: var(--text); font-weight: 600">ERPNext</strong>
						instance.
					</p>
					<!-- Starter cards, same shape as the original static ones (tinted icon
					     tile + label over the prompt). The CONTENT is synthesised from this
					     user's own recent chat titles when there are any, and falls back to
					     the original four defaults for a workspace with no history yet.
					     They FILL the composer, never send: the do-not-regress rule the old
					     cards had. -->
					<WelcomeStarters
						:cards="welcomeCards"
						:tint="starterTint"
						@select="onWelcomeSuggestion"
					/>
				</div>
			</div>

			<!-- ===== CONVERSATION ===== -->
			<div
				v-else
				ref="threadEl"
				@scroll.passive="onThreadScroll"
				@wheel.passive="onThreadWheel"
				@touchstart.passive="onThreadTouchStart"
				@touchmove.passive="onThreadTouchMove"
				role="log"
				:aria-label="`Conversation with ${brand.agentName}`"
				style="flex: 1; overflow-y: auto"
			>
				<div
					ref="threadInnerEl"
					class="jv-thread-inner"
					:class="{ 'jv-thread-agent': agentMode }"
					style="
						max-width: 920px;
						margin: 0 auto;
						padding: 26px 40px 36px;
						display: flex;
						flex-direction: column;
						gap: 16px;
					"
				>
					<!-- History paging (#715 F13): older pages load as the reader nears
					     the top; this is the same action for keyboard and screen readers. -->
					<div
						v-if="historyPaging.hasMore && historyPaging.conv === currentId"
						style="display: flex; justify-content: center"
					>
						<Button
							variant="subtle"
							label="Load earlier messages"
							:loading="loadingOlder"
							@click="loadOlder()"
						/>
					</div>
					<!-- An existing titled conversation (e.g. opened via an agent run's
					     "Open chat") whose first message hasn't landed yet - render a
					     quiet placeholder instead of an empty scroll area, since
					     showWelcome no longer treats this case as a fresh chat. -->
					<!-- An agent thread is titled with the agent's name, so its empty state renders
					     HERE, not in the welcome branch: the warm-up loader goes here too. While
					     start is pending, show nothing so the greeting does not flash first. -->
					<AgentChatLoader
						v-if="agentMode && warmupLoader && !visibleMessages.length"
						:agent="agentThread"
						:slow="warmupSlow"
						:done="warmupFinishing"
						:stages="warmupStages"
					/>
					<AgentGreeting
						v-else-if="
							agentMode &&
							hasCurrentMessageSnapshot &&
							!visibleMessages.length &&
							!warmupPending
						"
						:avatar="agentThread.avatar"
						:name="agentThread.agentName"
						:job="agentThread.job"
						:locked="agentLocked"
						@pick="fillInput"
					/>
					<p
						v-else-if="!visibleMessages.length && !(agentMode && warmupPending)"
						style="
							margin: 0;
							padding: 8px 0;
							font-size: 13px;
							color: var(--text-3);
							text-align: center;
						"
					>
						No messages yet.
					</p>
					<!-- macro run progress banner -->
					<div
						v-if="
							hasCurrentMessageSnapshot &&
							macroRun &&
							macroRun.conversation === currentId
						"
						class="jv-macrobar"
						:class="{
							ok: macroRun.status === 'completed',
							err: macroRun.status === 'failed',
							stopped: macroRun.status === 'stopped',
						}"
					>
						<template v-if="macroRun.status === 'running'">
							<span class="jv-macrobar-dot spin"></span>
							<span class="jv-macrobar-txt"
								>Running macro, step {{ macroRun.step }}/{{ macroRun.total
								}}<template v-if="macroRun.label"
									>: {{ macroRun.label }}</template
								></span
							>
							<button class="jv-macrobar-stop" @click="stopMacro">Stop</button>
						</template>
						<template v-else-if="macroRun.status === 'waiting_report'">
							<span class="jv-macrobar-dot"></span>
							<span class="jv-macrobar-txt"
								>Step {{ macroRun.step }}/{{ macroRun.total }}:
								{{ macroRun.label || "Waiting for report" }}</span
							>
							<button
								class="jv-macrobar-stop"
								:title="STOP_WHILE_WAITING"
								@click="stopMacro"
							>
								Stop
							</button>
						</template>
						<template v-else-if="macroRun.status === 'completed'"
							><span class="jv-macrobar-chip">✓ Macro completed</span></template
						>
						<template v-else-if="macroRun.status === 'failed'"
							><span class="jv-macrobar-chip">✗ Macro failed</span></template
						>
						<template v-else-if="macroRun.status === 'stopped'"
							><span class="jv-macrobar-chip">⏹ Macro stopped</span></template
						>
					</div>
					<template v-for="(m, mi) in threadRows" :key="threadKey(m)">
						<div v-if="dayDividers[mi]" class="jv-daydivider">
							<span>{{ dayDividers[mi] }}</span>
						</div>
						<!-- an orphaned tool FAILURE (no assistant turn to hang it off) —
						     e.g. a delegate refused on its very first call. Rendered here
						     because the Activity accordion cannot hold it. -->
						<div
							v-if="m.role === 'tool' && orphanToolFailures[m.name]"
							class="jv-toolfail"
							role="alert"
						>
							<svg
								class="jv-toolfail-ico"
								width="15"
								height="15"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="2"
								stroke-linecap="round"
								stroke-linejoin="round"
								aria-hidden="true"
							>
								<circle cx="12" cy="12" r="9" />
								<path d="M12 7.5v5.5M12 16.2v.2" />
							</svg>
							<div class="jv-toolfail-main">
								<div class="jv-toolfail-title">
									{{ toolFailTitle(m) }}
								</div>
								<div class="jv-toolfail-msg">
									{{ orphanToolFailures[m.name].message }}
								</div>
								<div
									v-if="orphanToolFailures[m.name].hint"
									class="jv-toolfail-hint"
								>
									{{ orphanToolFailures[m.name].hint }}
								</div>
							</div>
						</div>
						<!-- receipt chip: a confirmed / discarded / failed gated write, shown
						     inline in place of the confirmation card that used to vanish -->
						<!-- a confirmed record write that had its own card: the card's done state in
						     the card's place (time order), not a second receipt line -->
						<ApprovalDone
							v-else-if="
								m.role === 'tool' && hasCurrentMessageSnapshot && doneCardFor(m)
							"
							v-bind="doneCardFor(m, pendingNowMs)"
						/>
						<ReceiptChip
							v-else-if="m.role === 'tool' && hasCurrentMessageSnapshot"
							:message="m"
							:draft-receipt="draftReceiptFor(m)"
							:auto-mode="!!convAutoMode"
							:next-done="nextStepDone(m)"
							:next-busy="nextBusyKey === m.name"
							@next-action="proposeNext(m, $event)"
						/>
						<template v-else-if="m.role === 'tool'" />
						<!-- user -->
						<Message
							v-else-if="m.role === 'user'"
							variant="bubble"
							:text="m.content"
							quotes
							:attachments="m.canvas"
							:timestamp="msgTime(m)"
							:timestampFull="msgTimeFull(m)"
							:editable="
								hasCurrentMessageSnapshot &&
								!['uncertain', 'checking'].includes(m.deliveryState)
							"
							:copied="copiedId === m.name"
							:failed="hasCurrentMessageSnapshot && m.failed"
							:delivery-state="hasCurrentMessageSnapshot ? m.deliveryState : ''"
							:delivery-note="hasCurrentMessageSnapshot ? m.deliveryNote : ''"
							@edit="editCommand(m)"
							@copy="copyMsg(m.name, m.content)"
							@retry="resendFailed(m)"
							@dismiss="dismissUncertain(m)"
							@retry-same="recoverSend(m, true)"
							@open-attachment="openArtifact(m, $event)"
						/>
						<!-- the assistant row repeating the receipt chip right above it -->
						<template v-else-if="isReceiptEcho(m, visibleMessages[mi - 1])" />
						<!-- assistant -->
						<!-- copied/@copy here drive Message's BUILT-IN trailer, which #below-body
						     suppresses — chat's real Copy button is in the slotted metabar below.
						     Kept so both call sites stay interface-identical. -->
						<Message
							v-else
							variant="row"
							boxed
							:box-head="boxHasHead(m)"
							:working="isWorkingRow(m)"
							:word="loaderWordFor(m)"
							:html="
								(m.error && !keepsPartial(m)) ||
								exportSummary(m) ||
								isWorkingRow(m)
									? ''
									: render(m.content, m.streaming)
							"
							:notice-after-body="!!m.error && keepsPartial(m)"
							:attachments="m.canvas"
							:timestamp="msgTime(m)"
							:timestampFull="msgTimeFull(m)"
							:copied="copiedId === m.name"
							@copy="copyReplyMsg(m.name, m.content)"
							@code-copy="announceCodeCopy"
							@open-attachment="openArtifact(m, $event)"
						>
							<template #avatar>
								<!-- The loader row only (C-20): a finished reply has no avatar. An agent's
								     chat shows the agent's own avatar, Jarvis's the mark, both 24px. -->
								<AgentAvatar
									v-if="agentMode"
									size="sm"
									:avatar="agentThread.avatar || {}"
									:thinking="true"
								/>
								<HolidayMark v-else :size="24" :radius="6" mood="thinking" />
							</template>
							<template #loader-extra>
								<!-- A queued turn keeps its way out: Cancel sits after the word. -->
								<Button
									v-if="m.name === INFLIGHT_ROW && queuedTurn"
									class="ml-2"
									size="sm"
									variant="ghost"
									@click="cancelQueued"
									>Cancel</Button
								>
							</template>
							<template #box-head>
								<!-- Only a queued turn mounts StepsBox here now (C-20): the live steps, the dots
								     and the Worked row are gone from the chat (the shared read-only chat keeps them). -->
								<StepsBox
									v-if="boxViewByMsg[m.name]?.mode === 'queued'"
									:view="boxViewByMsg[m.name]"
									:open="false"
									@cancel="cancelQueued"
								/>
								<!-- A finished reply: one quiet line, opens into its steps (K9). -->
								<ReplySteps
									v-else-if="replyStepsByMsg[m.name]"
									:line="replyStepsByMsg[m.name].line"
									:open="isActivityOpen(m.name)"
									:items="isActivityOpen(m.name) ? replyItemsFor(m) : []"
									@toggle="toggleActivity(m.name)"
									@toggle-item="toggleTool($event.key)"
								>
									<template #detail="{ item }">
										<StepDetail
											:row="toolShown(item.row)"
											:loading="toolLoading(item.row)"
											:failure="replyFailureFor(item.row)"
										/>
									</template>
								</ReplySteps>
							</template>
							<template #above-body>
								<!-- "Reports consulted" provenance card: a LEAD decision (T5c)
								     overrides the plan line that moved this into StepsBox's
								     #details — it stays always visible, independent of the box
								     being open or even expandable (showActivityDetail off),
								     because it is provenance for the ANSWER, not activity
								     detail. See chat-report-scope.spec.js (upstream/develop
								     version, restored). -->
								<ReportScope :tools="reportToolsByTurn[m.name] || []" />
								<ExportCard v-if="exportSummary(m)" :summary="exportSummary(m)" />
								<GitHubResultCard
									v-for="(gh, gi) in githubCardsByTurn[m.name] || []"
									:key="gi"
									:result="gh"
								/>
							</template>
							<!-- The cancelled note or the error card. A reply a restart cut off shows it
							     after what it wrote (noticeAfterBody); every other reply shows it above. -->
							<template #notice>
								<!-- Phase-0 admission (SUXI-4): a cancelled/aged-out queued turn
								     leaves a durable marker. Render it as a MUTED note, not the
								     red error alert - the user (or the system) cancelled it; it
								     is not a failure. -->
								<div
									v-if="m.error && errorInfo(m).code === 'cancelled'"
									role="status"
									class="jv-quiet-note"
									data-cancelled-note
								>
									<FeatherIcon
										name="clock"
										class="size-3.5"
										aria-hidden="true"
									/>
									<span>Your waiting message was cancelled.</span>
									<Button
										v-if="canSendAgain(m)"
										class="-ml-1"
										size="sm"
										variant="ghost"
										:disabled="busy || retrying"
										data-act="send-again"
										@click="sendAgain(mi)"
										>Send again</Button
									>
								</div>
								<!-- Chat errors redesign E1: no card; the raw reason folds under Show details. -->
								<ReplyError
									v-else-if="m.error"
									:info="errorInfo(m)"
									:raw="m.error"
									:model="m.model || ''"
									:can-retry="
										hasCurrentMessageSnapshot &&
										errorInfo(m).retryable &&
										mi === retryIdx
									"
									:retry-label="retryButtonLabel"
									:busy="retrying || busy"
									:show-actions="hasCurrentMessageSnapshot"
									:admin="canConnectModel"
									:fail-streak="failStreakOf(m)"
									:can-report="canReportError(m)"
									:report-busy="openSupportInFlight"
									@retry="retry(m.name)"
									@check-models="goConnectModel"
									@reconnect="goReconnectSubscription"
									@report="openErrorSupport(m)"
								/>
							</template>
							<template #below-body>
								<!-- a draft block we cannot show: the error card INSTEAD of any draft card -->
								<div
									v-if="draftBlockErrorText && actionAnchor === m.name"
									class="jv-action jv-summary"
								>
									<div role="alert" class="jv-summary-body jv-summary-err">
										<svg
											width="16"
											height="16"
											viewBox="0 0 24 24"
											fill="none"
											stroke="var(--red)"
											stroke-width="1.9"
											stroke-linecap="round"
											stroke-linejoin="round"
										>
											<path
												d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"
											/>
											<path d="M12 9v4M12 17h.01" />
										</svg>
										<span>{{ draftBlockErrorText }}</span>
									</div>
								</div>
								<!-- rich action card the agent emits (doc confirm / email draft) -->
								<template v-else-if="actionAnchor === m.name && activeAction">
									<!-- email draft -->
									<div v-if="activeAction.kind === 'email'" class="jv-email">
										<div class="jv-email-head">
											<div class="jv-email-line">
												<span class="jv-email-k">To</span
												><span class="jv-email-v">{{
													activeAction.to
												}}</span>
											</div>
											<div class="jv-email-line">
												<span class="jv-email-k">Subject</span
												><span class="jv-email-v jv-email-subj">{{
													activeAction.subject
												}}</span>
											</div>
										</div>
										<div class="jv-email-body">{{ activeAction.body }}</div>
										<div class="jv-action-foot">
											<!-- send_email is a gated write (issue #186): the actual Send confirmation
											     arrives as an action:pending card, not a model-visible approval message.
											     This draft card stays a read-only preview (copy / regenerate). -->
											<button
												class="jv-action-2nd"
												@click="copyText(activeAction.body)"
											>
												<svg
													width="14"
													height="14"
													viewBox="0 0 24 24"
													fill="none"
													stroke="currentColor"
													stroke-width="1.8"
													stroke-linecap="round"
													stroke-linejoin="round"
												>
													<rect
														x="9"
														y="9"
														width="13"
														height="13"
														rx="2"
													/>
													<path
														d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"
													/></svg
												>Copy
											</button>
											<button
												class="jv-action-2nd"
												@click="
													actionSend(
														'Regenerate that email, please.',
														m.name
													)
												"
											>
												<svg
													width="14"
													height="14"
													viewBox="0 0 24 24"
													fill="none"
													stroke="currentColor"
													stroke-width="1.8"
													stroke-linecap="round"
													stroke-linejoin="round"
												>
													<path
														d="M3 2v6h6M21 12a9 9 0 1 1-3-6.7L21 8"
													/></svg
												>Regenerate
											</button>
										</div>
										<!-- Rollout window (#13): a legacy container may still emit this email
										     card whose Send button was removed. The real Send confirmation
										     arrives as an action:pending card; note that here so the draft is
										     not a dead end while every container upgrades. -->
										<div class="jv-legacy-note">{{ LEGACY_GATE_NOTE }}</div>
									</div>
									<!-- create/update → read-only summary/diff card (Task 1.3); Edit opens the full panel -->
									<div
										v-else-if="isEditVerb(activeAction)"
										class="jv-action jv-summary"
									>
										<div class="jv-action-head">
											<span class="jv-action-title">
												{{
													activeAction.verb === "update"
														? "Update"
														: "New"
												}}
												{{ activeAction.doctype
												}}<template
													v-if="
														summaryState.model &&
														summaryState.model.docName
													"
												>
													· {{ summaryState.model.docName }}</template
												>
											</span>
											<Badge theme="gray" variant="subtle" label="Draft" />
										</div>

										<div v-if="summaryState.view" class="jv-summary-body">
											<div
												v-if="summaryState.view.headline"
												class="jv-summary-headline"
											>
												{{ summaryState.view.headline }}
											</div>
											<dl
												v-if="summaryState.view.kind === 'create'"
												class="jv-summary-fields"
											>
												<template
													v-for="(r, i) in summaryState.view.rows"
													:key="i"
												>
													<dt>
														{{ r.label
														}}<span v-if="r.missing" class="jv-req">
															*</span
														>
													</dt>
													<dd>{{ r.missing ? "-" : r.value }}</dd>
												</template>
											</dl>
											<div v-else class="jv-summary-diff">
												<div
													v-for="d in summaryState.view.diff"
													:key="d.label"
													class="jv-summary-diffrow"
												>
													<span class="jv-summary-difflbl">{{
														d.label
													}}</span>
													<span class="jv-summary-from">{{
														d.from || "(empty)"
													}}</span>
													<span class="jv-summary-arrow">-&gt;</span>
													<span class="jv-summary-to">{{
														d.to || "(empty)"
													}}</span>
												</div>
												<div
													v-if="!summaryState.view.diff.length"
													class="jv-summary-nochange"
												>
													No field changes.
												</div>
											</div>

											<div
												v-for="t in summaryState.view.tables"
												:key="t.fieldname"
												class="jv-summary-table"
											>
												<div class="jv-summary-table-h">
													{{ t.label }} ({{ t.count }})
												</div>
												<div
													v-if="t.removed.length"
													class="jv-rows-removed"
													role="note"
												>
													Removes {{ t.removed.length }} saved
													{{ t.removed.length === 1 ? "row" : "rows" }}:
													{{ t.removed.join(", ") }}
												</div>
												<div class="jv-summary-gridwrap">
													<table class="jv-summary-grid">
														<thead
															v-if="t.columns && t.columns.length"
														>
															<tr>
																<th
																	v-for="(col, ci) in t.columns"
																	:key="ci"
																>
																	{{ col }}
																</th>
															</tr>
														</thead>
														<tbody>
															<tr
																v-for="(row, i) in t.rows"
																:key="i"
															>
																<td
																	v-for="(c, ci) in row.cells"
																	:key="ci"
																	:class="{
																		'jv-summary-computed':
																			row.computed &&
																			row.computed[ci],
																	}"
																	:title="
																		row.computed &&
																		row.computed[ci]
																			? 'Calculated by ERPNext. Saved when you confirm.'
																			: undefined
																	"
																>
																	{{ c }}
																</td>
															</tr>
														</tbody>
													</table>
												</div>
												<div
													v-if="
														t.computedLabels && t.computedLabels.length
													"
													class="jv-summary-computed-note"
												>
													{{ t.computedLabels.join(", ") }}: calculated
													by ERPNext, saved when you confirm.
												</div>
											</div>
										</div>
										<!-- A draft we could not build is a FAILURE, not a pending state: style
										     it as one (it shared jv-summary-loading with "Preparing summary..."
										     and read as a placeholder), and drop the footer entirely - three
										     disabled buttons on a dead card are worse than no buttons, because
										     they look like something you should be able to press. -->
										<div
											v-else-if="summaryState.error"
											role="alert"
											class="jv-summary-body jv-summary-err"
										>
											<svg
												width="16"
												height="16"
												viewBox="0 0 24 24"
												fill="none"
												stroke="var(--red)"
												stroke-width="1.9"
												stroke-linecap="round"
												stroke-linejoin="round"
											>
												<path
													d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"
												/>
												<path d="M12 9v4M12 17h.01" />
											</svg>
											<span>{{ summaryState.error }}</span>
										</div>
										<div v-else class="jv-summary-body jv-summary-loading">
											Preparing summary...
										</div>
										<!-- Behavioural Learning fills for this create draft: shown before
										     Create; apply_action fills the same values on Create. -->
										<div
											v-if="activeAction.verb === 'create' && actionFills"
											style="margin: 0 14px 10px"
										>
											<PatternFillsNote
												:card="actionFills"
												:skipped="actionFills.skipped"
												:used="actionFills.used"
												@skip="toggleActionFill"
												@use="toggleActionUse"
											/>
										</div>

										<div
											v-if="summaryState.model && summaryState.model.error"
											style="margin: 0 14px 10px"
										>
											<ActionError
												:error="summaryState.model.error"
												:can-report="!!supportOn"
												@report="openActionErrorSupport"
											/>
										</div>

										<div
											v-if="activeParkedNote"
											class="jv-summary-body jv-draft-parked"
											role="status"
										>
											{{ activeParkedNote }}
										</div>
										<div v-else-if="summaryState.error" class="jv-action-foot">
											<Button
												variant="ghost"
												label="Cancel"
												:disabled="
													(cardModel && cardModel.applying) ||
													cancellingDraft
												"
												@click="cancelDraft"
											/>
										</div>
										<template v-else>
											<div class="jv-action-foot">
												<Button
													variant="solid"
													:label="
														cardModel && cardModel.applying
															? 'Saving...'
															: activeAction.verb === 'update'
															? 'Update'
															: 'Create'
													"
													:disabled="
														!cardModel ||
														cardModel.applying ||
														cancellingDraft ||
														convStreaming
													"
													:title="
														convStreaming
															? 'Waiting for the current reply to finish'
															: ''
													"
													@click="confirmSummary"
												/>
												<Button
													variant="subtle"
													label="Review"
													:disabled="!summaryState.model"
													@click="
														openDraftPanel({
															verb: activeAction.verb || 'create',
															...activeAction,
														})
													"
												/>
												<Button
													variant="ghost"
													label="Cancel"
													:disabled="
														(cardModel && cardModel.applying) ||
														cancellingDraft
													"
													@click="cancelDraft"
												/>
											</div>
											<div class="jv-summary-hint">
												Want a change? just tell me, e.g. "make Widget A
												qty 12".
											</div>
										</template>
									</div>
									<!-- submit/cancel/delete/amend are gated writes (issue #186): the real
									     confirmation is the action:pending card rendered below the thread,
									     which carries the server-minted token. A model-authored confirm card
									     for these verbs applies nothing. During the persona rollout window
									     (#12) a legacy container may still emit one; render a note in place of
									     the removed button instead of a dead card, and never wire it to the
									     removed applyAction path. -->
									<div v-else class="jv-legacy-note">{{ LEGACY_GATE_NOTE }}</div>
								</template>
								<!-- confirm / cancel (fallback, simple label) -->
								<div
									v-else-if="hasCurrentMessageSnapshot && confirmFor === m.name"
									class="jv-confirm"
								>
									<svg
										width="16"
										height="16"
										viewBox="0 0 24 24"
										fill="none"
										stroke="var(--amber)"
										stroke-width="1.8"
										stroke-linecap="round"
										stroke-linejoin="round"
									>
										<path
											d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"
										/>
										<path d="M12 9v4M12 17h.01" />
									</svg>
									<span class="jv-confirm-label">{{
										confirmLabel(m) || "Apply this change?"
									}}</span>
									<button
										class="jv-confirm-no"
										@click="answerConfirm(false, confirmLabel(m), m.name)"
									>
										Cancel
									</button>
									<button
										class="jv-confirm-yes"
										@click="answerConfirm(true, confirmLabel(m), m.name)"
									>
										Confirm
									</button>
								</div>
								<!-- interactive clarifying questions (Claude-style cards; one
								     Submit). Keyed by message: AskCard holds the draft picks and
								     must remount, not merely re-render, when a new ask arrives. -->
								<AskCard
									v-else-if="
										hasCurrentMessageSnapshot && askFor === m.name && activeAsk
									"
									:key="m.name"
									:spec="activeAsk"
									:busy="sending"
									@submit="answerAsk($event, m.name)"
									@type-instead="composerRef?.focusInput?.()"
								/>
								<!-- record cards: scrollable card strip instead of a wide table -->
								<div v-if="cardsOf(m)" class="jv-cards">
									<div v-if="cardsOf(m).title" class="jv-cards-title">
										{{ cardsOf(m).title }}
									</div>
									<div class="jv-cards-strip">
										<div
											v-for="(c, ci) in pagedCards(m)"
											:key="cardPageOf(m) + '-' + ci"
											class="jv-card"
										>
											<a
												v-if="c.doctype && c.name"
												:href="`/app/${_deskSlug(
													c.doctype
												)}/${encodeURIComponent(c.name)}`"
												target="_blank"
												rel="noopener"
												class="jv-card-title jv-card-link"
												:title="'Open ' + c.doctype"
												>{{ c.title }}</a
											>
											<div v-else class="jv-card-title">{{ c.title }}</div>
											<div v-if="c.subtitle" class="jv-card-sub">
												{{ c.subtitle }}
											</div>
											<div
												v-for="(f, fi) in c.fields"
												:key="fi"
												class="jv-card-field"
											>
												<span class="jv-card-k">{{ f.label }}</span
												><span class="jv-card-v">{{ f.value }}</span>
											</div>
										</div>
									</div>
									<!-- long lists paginate — an endless horizontal scroll loses your place -->
									<div
										v-if="
											hasCurrentMessageSnapshot &&
											cardsOf(m).cards.length > CARD_PAGE_SIZE
										"
										class="jv-cards-pager"
									>
										<button
											class="jv-cards-pgbtn"
											:disabled="cardPageOf(m) === 0"
											@click="stepCardPage(m, -1)"
											aria-label="Previous cards"
										>
											‹
										</button>
										<span class="jv-cards-pginfo"
											>{{ cardPageOf(m) * CARD_PAGE_SIZE + 1 }}-{{
												Math.min(
													(cardPageOf(m) + 1) * CARD_PAGE_SIZE,
													cardsOf(m).cards.length
												)
											}}
											of {{ cardsOf(m).cards.length }}</span
										>
										<button
											class="jv-cards-pgbtn"
											:disabled="
												(cardPageOf(m) + 1) * CARD_PAGE_SIZE >=
												cardsOf(m).cards.length
											"
											@click="stepCardPage(m, 1)"
											aria-label="Next cards"
										>
											›
										</button>
									</div>
								</div>
								<!-- save-as-macro card: the agent proposed a reusable macro -->
								<div
									v-if="hasCurrentMessageSnapshot && macroCardOf(m)"
									class="jv-macrocard"
								>
									<div class="jv-macrocard-ic">
										<svg
											width="16"
											height="16"
											viewBox="0 0 24 24"
											fill="none"
											stroke="currentColor"
											stroke-width="1.7"
											stroke-linecap="round"
											stroke-linejoin="round"
										>
											<polygon points="12 2 2 7 12 12 22 7 12 2"></polygon>
											<polyline points="2 17 12 22 22 17"></polyline>
											<polyline points="2 12 12 17 22 12"></polyline>
										</svg>
									</div>
									<div class="jv-macrocard-txt">
										<span class="jv-macrocard-title">{{
											macroCardOf(m).name || "Macro"
										}}</span>
										<span class="jv-macrocard-sub"
											>{{ macroCardOf(m).steps.length }} step{{
												macroCardOf(m).steps.length === 1 ? "" : "s"
											}}<template v-if="macroCardOf(m).description">
												· {{ macroCardOf(m).description }}</template
											></span
										>
									</div>
									<button
										class="jv-macrocard-btn"
										@click="openMacroFromCard(macroCardOf(m), m.name)"
									>
										Save as macro
									</button>
								</div>
								<!-- redirect card: dashboard builds no longer run inline in main
								     chat (jarvis#884) - the agent restates the request and points
								     here with ```jarvis-goto (to Dashboards, or to the Payment
								     Calendar; the copy comes from the page map in lib/chatGoto.js).
								     The Dashboards subtitle is the agent's restated request; the
								     Payment Calendar's is fixed copy (gotoCardCopy), because the
								     calendar does not apply the restatement.
								     A live auto-open is a visible, cancellable countdown ON this card
								     (gotoCd; see startGotoCountdown / the run:end handler).
								     Stays clickable in history so an old transcript still has a way
								     through, even though the countdown only runs once, live, for a
								     message (see openGotoAction). jarvis#912:
								     every click on an old Dashboards card hands off through the
								     same fired-stamp lookup as the live redirect, so a second/third
								     click resumes the builder conversation the first hand-off
								     created instead of starting a new one. -->
								<template v-if="hasCurrentMessageSnapshot">
									<GotoCard
										v-if="gotoCardOf(m)"
										:ref="(el) => setGotoCardRef(m.name, el)"
										:copy="gotoCardOf(m)"
										:countdown="gotoCountdownOf(m)"
										:opening="gotoOpeningOf(m)"
										@open="openGotoCard(m)"
										@stay="onGotoStay"
										@open-now="gotoCd.openNow()"
										@pause="onGotoCardPause(m, $event)"
										@resume="onGotoCardResume(m, $event)"
									/>
								</template>
								<!-- Connect card: the agent asked the person to connect an app (```jarvis-connect) -->
								<ConnectCard
									v-if="connectOf(m)"
									:app="connectOf(m).app"
									:agent="
										agentMode && agentThread.agentRow
											? agentThread.agentRow.name
											: ''
									"
								/>
								<!-- inline charts: ECharts rendered from the agent's jarvis-chart spec -->
								<div
									v-for="(spec, ci) in chartsOf(m)"
									:key="'chart' + ci"
									class="jv-chartwrap"
								>
									<JvChart :spec="spec" :dark="effectiveDark" />
								</div>
								<!-- rich outputs: agent artifacts rendered by type (sandboxed) -->
								<template v-for="cv in m.canvas || []" :key="cv.name">
									<!-- generated image → clickable thumbnail (click to enlarge) -->
									<button
										v-if="cv.type === 'image' && cv.file_url"
										class="jv-img-artifact"
										@click="openArtifact(m, cv)"
										:title="'Open ' + cv.title"
									>
										<img :src="cv.file_url" :alt="cv.title" loading="lazy" />
										<span class="jv-img-artifact-cap"
											><svg
												width="12"
												height="12"
												viewBox="0 0 24 24"
												fill="none"
												stroke="currentColor"
												stroke-width="1.8"
												stroke-linecap="round"
												stroke-linejoin="round"
											>
												<path
													d="M15 3h6v6M14 10l7-7M21 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5"
												/></svg
											>{{ cv.title }}</span
										>
									</button>
									<!-- a Dashboards build: a compact scaled preview of the
									     canvas itself, its name, and the way through to the
									     builder where it runs with data — the whole card
									     clicks through (issue #858). Gated on canPromoteDashCanvas,
									     not just builder origin: persist_canvases runs for every
									     conversation, and the dashboards skill can build from
									     ordinary main chat too — see the note above canOpenDash.
									     The preview reuses the SAME static srcdoc main chat
									     already fetches for the artifact panel (cvOf/ensureCanvas
									     below); never the builder's own live-query render mode,
									     which would fire queries on every scrolled-past message. -->
									<button
										v-else-if="
											hasCurrentMessageSnapshot && canPromoteDashCanvas(cv)
										"
										class="jv-dash-thumb"
										@click="openInDashboards(m, cv)"
										:title="
											'Open ' + cv.title + ' in Dashboards, with its data'
										"
									>
										<span
											class="jv-dash-thumb-preview"
											:style="{
												height:
													dashboardThumbGeom.containerHeightPx + 'px',
											}"
										>
											<iframe
												v-if="cvOf(m, cv)"
												:srcdoc="cvOf(m, cv)"
												sandbox="allow-scripts"
												tabindex="-1"
												aria-hidden="true"
												class="jv-dash-thumb-frame"
												:style="{
													width: dashboardThumbGeom.sourceWidthPx + 'px',
													height:
														dashboardThumbGeom.sourceHeightPx + 'px',
													transform:
														'scale(' + dashboardThumbGeom.scale + ')',
												}"
											/>
											<span
												v-else
												class="jv-dash-thumb-loading"
												aria-hidden="true"
											></span>
										</span>
										<span class="jv-dash-thumb-meta">
											<span class="jv-dash-thumb-title">{{ cv.title }}</span>
											<span class="jv-dash-thumb-open">
												<svg
													width="13"
													height="13"
													viewBox="0 0 24 24"
													fill="none"
													stroke="currentColor"
													stroke-width="1.9"
													stroke-linecap="round"
													stroke-linejoin="round"
												>
													<path d="M18 20V10M12 20V4M6 20v-6" />
												</svg>
												Open in Dashboards
											</span>
										</span>
									</button>
									<!-- everything else → the file card -->
									<div v-else class="jv-artifact-group">
										<button
											class="jv-artifact"
											@click="openArtifact(m, cv)"
											:title="'Open ' + cv.title"
										>
											<span class="jv-artifact-ic" :class="'t-' + cv.type">
												<svg
													width="17"
													height="17"
													viewBox="0 0 24 24"
													fill="none"
													stroke="currentColor"
													stroke-width="1.7"
													stroke-linecap="round"
													stroke-linejoin="round"
												>
													<path
														d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"
													/>
													<path d="M14 2v6h6" />
												</svg>
											</span>
											<span class="jv-artifact-txt">
												<span class="jv-artifact-title">{{
													cv.title
												}}</span>
												<span class="jv-artifact-sub"
													>{{ (cv.type || "file").toUpperCase() }} · open
													preview</span
												>
											</span>
											<svg
												class="jv-artifact-go"
												width="15"
												height="15"
												viewBox="0 0 24 24"
												fill="none"
												stroke="currentColor"
												stroke-width="1.8"
												stroke-linecap="round"
												stroke-linejoin="round"
											>
												<path d="M9 18l6-6-6-6" />
											</svg>
										</button>
									</div>
									<!-- degrade notes for this artifact (e.g. a chart whose
									     placeholder was missing, or a letterhead not found):
									     shown deterministically so a degraded document is never
									     visually identical to a clean one. -->
									<div
										v-if="cv.notes && cv.notes.length"
										class="jv-artifact-notes"
										role="note"
									>
										<span
											v-for="(nt, ni) in cv.notes"
											:key="ni"
											class="jv-artifact-note"
											>{{ nt }}</span
										>
									</div>
								</template>
								<div v-if="skillsUsedOf(m).length" class="jv-skillused">
									<span
										v-for="(sk, si) in skillsUsedOf(m)"
										:key="si"
										class="jv-skillused-chip"
										:title="'This reply used the ' + sk + ' skill'"
										><svg
											width="11"
											height="11"
											viewBox="0 0 24 24"
											fill="none"
											stroke="currentColor"
											stroke-width="1.9"
											stroke-linecap="round"
											stroke-linejoin="round"
										>
											<path d="M12 2 4 7v10l8 5 8-5V7z" />
											<path d="M12 22V12M12 12 4 7M12 12l8-5" /></svg
										>{{ sk }}</span
									>
								</div>
								<div
									class="jv-metabar"
									:class="{ 'jv-metabar--last': m === _lastAssistant }"
								>
									<div
										v-if="!m.error && !m.streaming && modelBadgeOf(m)"
										class="jv-meta"
									>
										<!-- jarvis#560: names the model that actually wrote this
										     reply, shown only when it is not the one the chat is
										     set to now (a mid-thread switch, or a pool failover
										     the user never chose). -->
										<span
											v-if="modelBadgeOf(m)"
											class="jv-modelchip"
											:title="modelBadgeTitle(m)"
											><svg
												width="12"
												height="12"
												viewBox="0 0 24 24"
												fill="none"
												stroke="currentColor"
												stroke-width="1.8"
												stroke-linecap="round"
												stroke-linejoin="round"
											>
												<rect x="4" y="4" width="16" height="16" rx="4" />
												<circle cx="12" cy="12" r="2.6" /></svg
											>{{ modelBadgeOf(m) }}</span
										>
									</div>
									<ReplyActionRow
										v-if="replyBarParts(m).showBar"
										:final="replyBarParts(m).showCopy"
										:can-copy="canCopyReply(m)"
										:copy-label="replyCopyLabel(m.name)"
										:copy-state="
											copiedId === m.name
												? 'copied'
												: copyFailedId === m.name
												? 'failed'
												: ''
										"
										:can-read="reader.supported && canCopyReply(m)"
										:reading="speakingId === m.name"
										:reaction="reactionOf(m)"
										:can-share="canShareChat"
										:can-retry="m === _lastAssistant"
										:retry-busy="busy || retrying"
										:time="msgTime(m)"
										:time-full="msgTimeFull(m)"
										@copy="copyReplyMsg(m.name, m.content)"
										@read="reader.toggle(m.name, replyBodyText($event))"
										@react="onReact(m, $event)"
										@share="openChatShare(currentId, loadedConvTitle)"
										@retry="retry(m.name)"
									/>
								</div>
								<!-- Its own block under the row (not in the row's flex): the row is shrink-to-fit
								     and absolute on older replies, so inside it the card sat beside the icons. -->
								<BadReplyCard
									v-if="badCardFor === m.name"
									:key="'bad-' + m.name"
									class="jv-badcard-block"
									:class="{ 'jv-badcard-block--older': m !== _lastAssistant }"
									:message-id="m.name"
									@close="badCardFor = ''"
								/>
								<!-- the user's likely next messages, under the latest reply only
								     (jarvis.chat.suggest_replies); one tap sends it -->
								<SuggestedReplies
									v-if="suggestionsFor(m)"
									:key="'sr-' + m.name"
									:replies="suggestionsFor(m).replies"
									:disabled="busy"
									@send="sendSuggestion($event, m.name)"
								/>
								<!-- BASE-14: the agent made an offer (the server marked this reply):
								     one small "Not now" under the latest reply only -->
								<OfferNotNow
									v-if="agentMode && m === _lastAssistant && m.offer"
									:key="'offer-' + m.name"
									:agent="agentThread.agentRow"
									:offer="m.offer"
								/>
								<!-- Agents frame: Right / Wrong under the answer of a draft agent being tried -->
								<slot
									v-if="agentMode && !m.streaming"
									name="agent-answer"
									:question="questionBefore(mi)"
									:last="m === _lastAssistant"
									:send="send"
									:busy="busy"
									:proposal-waits="routineProposalWaits"
								/>
							</template>
						</Message>
						<!-- "You stopped this reply." is an event row (icon, words, time) like the
						     receipts, under the reply, not a line inside its steps box. Shown
						     exactly when the folded head carries the stopped sub-line. -->
						<div
							v-if="boxViewByMsg[m.name]?.head?.subline"
							class="jv-stopped"
							data-stopped-note
							role="status"
						>
							<FeatherIcon
								name="x-circle"
								class="jv-stopped-ico size-3.5"
								aria-hidden="true"
							/>
							<span class="jv-stopped-text">{{
								boxViewByMsg[m.name].head.subline
							}}</span>
							<Button
								v-if="canSendAgain(m)"
								class="-ml-[5px]"
								size="sm"
								variant="ghost"
								:disabled="busy || retrying"
								data-act="send-again"
								@click="sendAgain(mi)"
								>Send again</Button
							>
						</div>
						<!-- a File Box file's open questions, right after the reply whose turn
						     filed them (also on the Approval Board) -->
						<FileBoxWaits
							v-if="fileboxWaitGroups.byMessage[m.name]"
							:items="fileboxWaitGroups.byMessage[m.name]"
							:busy="fileboxWaitBusy"
							@decide="decideFileboxWait"
							@review="reviewFileboxSheet"
						/>
						<!-- Approval cards answered in this session, drawn in time order: right
						     after the row that was the last of the thread when the card was
						     answered, so the next row, the working loader and the reply all sit
						     below the done card (never above it). -->
						<ApprovalDone
							v-for="rec in settledBySlot.byRow[m.name]"
							:key="'settled-' + rec.token"
							v-bind="settledApprovalProps(rec)"
						/>
					</template>
					<!-- a File Box file's open questions that no loaded reply produced (filed
					     before any reply, or under a reply that is not loaded); the rest sit
					     under their own reply above -->
					<FileBoxWaits
						v-if="fileboxWaitGroups.rest.length"
						:items="fileboxWaitGroups.rest"
						:busy="fileboxWaitBusy"
						@decide="decideFileboxWait"
						@review="reviewFileboxSheet"
					/>
					<!-- background reports this chat started, until their results are shown -->
					<ReportRunCards
						v-if="reportRuns.length"
						:items="reportRuns"
						:busy="busy || convStreaming"
						@show="showReportResults"
					/>

					<!-- T5b (design canvas rules 1-2): the goto-morph line, the artifact
					     activity card, the generic tool/step line and the recovering
					     banner that used to render here are gone — each turn now gets
					     exactly ONE JarvisMark + ONE StepsBox: the real row's box is
					     boxViewByMsg[m.name], mounted in Message's #above-body above;
					     the synthetic in-flight row below (inFlightRowVisible) covers
					     the turn before that row exists. gotoMorph's latch
					     (dropGotoMorph, streamingGoto watch, settleGoto) still feeds
					     the steps-box override; only this line's markup is gone, and
					     the redirect it announced is the visible, cancellable
					     hand-off countdown on the card now (gotoCd); its copy
					     ("Taking you to the Dashboards builder") is reused verbatim by
					     boxViewFor's override (T5a). Recovering keeps its own steps too
					     (T5a's overrideFor + liveStepsForRun, keyed off msgId, not just
					     currentRunId). -->

					<!-- Compacting: CROSS-TURN only now (a manual Compact / /compact
					     with no turn running) — mid-turn compaction is the box's own
					     "Reorganising this chat" override step (T5a overrideFor), so
					     this banner steps aside whenever a turn already owns a row (the
					     real one or the synthetic in-flight one). The composer stays
					     LOCKED (a compact and a turn must never race the same context
					     write). -->
					<div
						v-if="compacting && !currentRunId && !inFlightRowVisible"
						style="display: flex; gap: 12px"
						data-testid="compacting-banner"
					>
						<JarvisMark
							:size="28"
							:radius="7"
							mood="thinking"
							style="margin-top: 2px"
						/>
						<div style="flex: 1; min-width: 0; padding-top: 3px">
							<div
								role="status"
								aria-live="polite"
								style="
									display: flex;
									align-items: center;
									gap: 7px;
									font-size: 12px;
									color: var(--text-3);
								"
							>
								<svg
									class="jv-spin"
									width="13"
									height="13"
									viewBox="0 0 24 24"
									fill="none"
									stroke="var(--text-3)"
									stroke-width="2"
									stroke-linecap="round"
								>
									<path d="M12 3a9 9 0 1 0 9 9" />
								</svg>
								Compacting this chat{{
									compactHintSeed ? " · “" + compactHintSeed + "”" : ""
								}}
							</div>
							<div class="jv-fold" aria-hidden="true">
								<i></i><i></i><i></i><i></i><i></i><i></i>
							</div>
						</div>
					</div>
					<div v-else-if="compactedChip" style="display: flex; justify-content: center">
						<span class="jv-ctx-chip" role="status"
							>Context compacted. The meter updates after your next message.</span
						>
					</div>

					<!-- SUX-3: immediate "change saved" acknowledgment after a confirm
					     write, so the card doesn't vanish into silence while the
					     continuation turn queues. Auto-clears (~3.5s). -->
					<div
						v-if="confirmedAck"
						role="status"
						aria-live="polite"
						style="
							display: flex;
							align-items: center;
							gap: 7px;
							font-size: 12px;
							color: var(--text-3);
							padding-left: 0;
						"
					>
						<svg
							width="13"
							height="13"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2.4"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M20 6 9 17l-5-5" />
						</svg>
						<span>Change saved</span>
					</div>

					<!-- The in-flight placeholder is a row of the thread above (threadRows):
					     it shares the real row's key, so run:start hands off without a remount. -->

					<!-- Text added while a reply runs: held here, sent when the reply ends. -->
					<div
						v-if="heldMessage"
						class="jv-held"
						style="display: flex; flex-direction: column; align-items: flex-end"
					>
						<Message variant="bubble" :text="heldMessage.text" :copyable="false" />
						<div
							style="
								display: flex;
								align-items: center;
								gap: 6px;
								margin-top: 4px;
								font-size: 12px;
								color: var(--text-3);
							"
						>
							<span class="jv-held-note">Sends when this reply ends</span>
							<Button
								class="jv-held-cancel"
								variant="subtle"
								size="sm"
								@click="cancelHeld"
							>
								Cancel
							</Button>
						</div>
					</div>

					<!-- action:pending - gated ERP writes parked awaiting the owner's
					     Confirm click (issue #186). The authoritative confirm UI: each
					     carries its own server-minted one-time token. A single turn can
					     park more than one, so we stack a card per queued token (#4). -->
					<div
						v-if="safetyUpdateNotice"
						class="jv-action jv-safety-update"
						role="status"
						aria-live="polite"
					>
						<div class="jv-action-head">
							<span class="jv-action-title">Action cancelled</span>
						</div>
						<div class="jv-pending-body">{{ safetyUpdateNotice.message }}</div>
						<div class="jv-action-foot">
							<button class="jv-action-primary" @click="dismissSafetyUpdateNotice">
								Done
							</button>
						</div>
					</div>
					<!-- Opened with ?agent_setup=1: the card sits in Jarvis's reply, below the person's
					     message, and the setup dialog opens over the chat at once. -->
					<AgentSetupCard
						v-if="agentSetupAuto && !showWelcome"
						:key="'auto' + agentSetupAuto"
						auto-open
					/>
					<!-- One line for each agent made from a setup card above. -->
					<AgentSetupCard v-for="row in setupDone" :key="row" :made-row="row" />
					<!-- Jarvis was asked for a new agent: its propose_agent answer becomes this button. -->
					<AgentSetupCard
						v-for="h in setupHandoffCards"
						:key="'handoff' + h.key"
						:handoff="h"
						@created="setupDone.push($event)"
					/>
					<!-- A new agent is set up in the dialog, not confirmed here. -->
					<AgentSetupCard
						v-for="pa in newAgentCards"
						:key="pa.token"
						@created="onNewAgentMade(pa, $event)"
					/>
					<!-- Approval cards already answered in this chat: header + one footer line (A6). -->
					<ApprovalDone
						v-for="rec in settledBySlot.trailing"
						:key="'settled-' + rec.token"
						v-bind="settledApprovalProps(rec)"
					/>
					<!-- Cards the Approval Board answered while the chat was away: one line each. -->
					<ApprovalDone
						v-for="rec in shownBoardAnswered"
						:key="'board-' + rec.token"
						v-bind="boardAnsweredProps(rec)"
					/>
					<!-- The routine run's own card in its task chat: one card for all its changes. -->
					<RoutineApprovalCard
						v-if="routineCardShown"
						:key="'routine-' + routineCard.request"
						:card="routineCard"
						@decided="routineChat.refresh()"
					/>
					<template v-for="(pa, pi) in visiblePendingActions" :key="pa.token">
						<!-- A server draft card (a card with a draft and no risk) is the shared
					     DraftCard; every other pending item keeps the card below. Create is
					     the confirm button, Cancel the discard button, and the card draws its
					     own typed-approval hint, so the hint further down is not drawn for it. -->
						<div v-if="isToolDraftItem(pa)" class="jv-tool-draft">
							<DraftCard
								:data-draft-token="pa.token"
								:card="cardOfItem(pa)"
								:ctx="draftCtxByToken[pa.token]"
								@create="createToolDraft(pa)"
								@review="previewToolDraft(pa)"
								@cancel="cancelToolDraft(pa)"
							/>
							<!-- Behavioural Learning fills on this draft: drawn by the desktop host,
							     not inside the shared DraftCard (the phone app imports DraftCard). -->
							<PatternFillsNote
								v-if="cardOfItem(pa)"
								:card="cardOfItem(pa)"
								:token="pa.token"
							/>
							<div v-if="pa.error" style="margin: 8px 0 12px">
								<ActionError
									:error="pa.error"
									:can-report="!!supportOn"
									@report="openActionErrorSupport"
								/>
							</div>
						</div>
						<!-- A sensitive change (card.risk): the safety confirm. Same confirm and discard
						     calls as the plain card; pay_approval, login and Approve & run keep theirs. -->
						<SafetyConfirm
							v-else-if="isSafetyCard(pa)"
							class="jv-safety"
							:busy="!!pa.busy"
							:disabled="pa.busy || convStreaming || pendingExpiredOf(pa)"
							:reason="
								convStreaming ? 'Waiting for the current reply to finish' : ''
							"
							:hint="
								pi === visiblePendingActions.length - 1 ? typedApprovalHint : ''
							"
							@confirm="confirmPending(pa)"
							@cancel="discardPending(pa)"
						>
							<template #meta>
								<span v-if="!isRecentCard(pa)" class="jv-pending-earlier"
									>Earlier</span
								>
								<span v-if="pendingAgeOf(pa)" class="jv-pending-age">{{
									pendingAgeOf(pa)
								}}</span>
								<span
									v-if="visiblePendingActions.length > 1"
									class="jv-pending-num"
								>
									{{ pi + 1 }} of {{ visiblePendingActions.length }}
								</span>
							</template>
							<div v-if="pendingExpiredOf(pa)" class="jv-pending-expired">
								This confirmation expired. Tell me the action again to retry it.
							</div>
							<PendingCard
								v-else
								:card="pendingCardOf(pa)"
								:details="pendingDetailsOf(pa)"
								:item-id="pa.token"
								@dismiss="discardPending(pa)"
								@signed-in="signedInPending(pa)"
							/>
							<div v-if="pa.error" style="margin: 8px 0">
								<ActionError
									:error="pa.error"
									:can-report="!!supportOn"
									@report="openActionErrorSupport"
								/>
							</div>
						</SafetyConfirm>
						<!-- One card for many records (create_doc docs=[...]): one list, each row made on
						     its own call, one receipt and one continuation when the card ends. -->
						<RecordsCard
							v-else-if="isRecordsItem(pa)"
							:card="pendingCardOf(pa)"
							:token="pa.token"
							:conversation="pa.conversation"
							:disabled="convStreaming || pendingExpiredOf(pa)"
							@started="noteSettleAnchor(pa.token)"
							@ended="onRecordsEnded(pa, $event)"
							@discard="discardPending(pa)"
						/>
						<ApprovalDone
							v-else-if="openApprovalState(pa)"
							v-bind="openApprovalProps(pa)"
							@retry="confirmPending(pa)"
							@cancel="discardPending(pa)"
						/>
						<ApprovalCard
							v-else
							:view="
								approvalViewOf(pendingCardOf(pa), {
									tool: pa.tool,
									summary: pendingSummaryOf(pa),
								})
							"
							:busy="!!pa.busy"
							:busy-kind="
								approveRunBusyToken === pa.token ? 'approveAll' : 'confirm'
							"
							:disabled="pa.busy || convStreaming || pendingExpiredOf(pa)"
							:reason="
								convStreaming ? 'Waiting for the current reply to finish' : ''
							"
							:hint="
								pi === visiblePendingActions.length - 1 ? typedApprovalHint : ''
							"
							:body-only="carriesOwnButtons(pendingCardOf(pa))"
							@confirm="confirmPending(pa)"
							@approve-all="approveAndRunPending(pa)"
							@cancel="discardPending(pa)"
						>
							<template #meta>
								<!-- Parked before the user's latest message: a bare "yes"/"no"
								     no longer binds it, only its number or its buttons. -->
								<span v-if="!isRecentCard(pa)" class="jv-pending-earlier"
									>Earlier</span
								>
								<!-- Cards never expire: one that has waited over an hour says so. -->
								<span v-if="pendingAgeOf(pa)" class="jv-pending-age">{{
									pendingAgeOf(pa)
								}}</span>
								<!-- The number is what a typed "confirm 1 and 3" selects by, so it
								     only appears when there is actually a choice to make. -->
								<span
									v-if="visiblePendingActions.length > 1"
									class="jv-pending-num"
								>
									{{ pi + 1 }} of {{ visiblePendingActions.length }}
								</span>
							</template>
							<div
								v-if="pendingSummaryOf(pa) && !pendingCardOf(pa)"
								class="jv-pending-summary"
							>
								{{ pendingSummaryOf(pa) }}
							</div>
							<div v-if="pendingExpiredOf(pa)" class="jv-pending-expired">
								This confirmation expired. Tell me the action again to retry it.
							</div>
							<template v-else>
								<!-- F9: the server-built "what will change" card (raw preview behind Details) -->
								<PendingCard
									v-if="pendingCardOf(pa)"
									:card="pendingCardOf(pa)"
									:details="pendingDetailsOf(pa)"
									:item-id="pa.token"
									:token="pa.token"
									@dismiss="discardPending(pa)"
									@signed-in="signedInPending(pa)"
								/>
								<template v-else>
									<div v-if="pendingNoteOf(pa)" class="jv-pending-note">
										{{ pendingNoteOf(pa) }}
									</div>
									<ul v-if="pendingBatchOf(pa)" class="jv-pending-batch">
										<li
											v-for="(a, i) in pendingBatchOf(pa).actions"
											:key="'a' + i"
										>
											Create <b>{{ a.doctype }}</b> "{{ a.name }}"
										</li>
									</ul>
									<!-- Raw dry-run JSON stays BEHIND an expander, as in PendingCard's own
									     "Details": a confirmation whose preview did not summarise must not
									     land as a wall of JSON above the button. -->
									<details
										v-else-if="pendingPreviewOf(pa)"
										class="jv-pending-details"
									>
										<summary>Details</summary>
										<pre class="jv-pending-preview">{{
											pendingPreviewOf(pa)
										}}</pre>
									</details>
								</template>
							</template>
							<div v-if="pa.error" style="margin: 8px 0">
								<ActionError
									:error="pa.error"
									:can-report="!!supportOn"
									@report="openActionErrorSupport"
								/>
							</div>
						</ApprovalCard>
					</template>
					<!-- The stack's hint, when the last card is a draft card that has no line for it
					     (editing, working, unreadable, turn running). -->
					<div v-if="orphanHint" class="jv-stack-hint">{{ orphanHint }}</div>
					<!-- A typed yes/no that bound no card went to Jarvis as a normal
					     message; say so without blocking anything (decision 13). The
					     live region stays mounted and only its text toggles, so the
					     change is announced. -->
					<div class="jv-pending-older-note" role="status" aria-live="polite">
						{{ olderCardsNoteText }}
					</div>
				</div>
			</div>

			<!-- Jump-to-latest: a real strip between the thread and the composer, NOT an
			     overlay, so it can never sit on top of a message's buttons (export Cancel
			     at 375/320 did). Jumps the thread to the newest message. -->
			<transition name="jv-sd">
				<div v-if="showScrollDown && !showWelcome && !booting" class="jv-jump-strip">
					<button
						type="button"
						class="jv-scrolldown"
						@click="jumpToBottom"
						title="Jump to latest"
						aria-label="Jump to latest message"
					>
						<svg
							width="18"
							height="18"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2.2"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M12 5v14" />
							<path d="m19 12-7 7-7-7" />
						</svg>
					</button>
				</div>
			</transition>

			<!-- ===== COMPOSER ===== -->
			<div
				class="jv-composer-wrap"
				style="
					position: relative;
					flex: none;
					padding: 12px 40px 16px;
					background: var(--surface);
					border-top: none;
				"
			>
				<div class="jv-composer-col">
					<!-- ONE note above the reply box, never a stack (chat errors redesign E3). The winner is
				     picked in lib/chatBanner.js: everything that stops the chat comes before every
				     heads-up, and a specific cause before a generic one. The red alert icon marks a
				     banner that greys out the reply box (see chatBlocked); grey info is a heads-up. -->
					<ChatBanner
						v-if="banner?.key === 'offline'"
						blocking
						title="You're offline"
						message="Check your connection. What you type stays here."
					/>
					<!-- A restored copy of another site: Jarvis is off here. -->
					<ChatBanner
						v-else-if="banner?.key === 'copy'"
						blocking
						:title="copyAlert.title"
						:message="
							reverifyError
								? `${copyAlert.message} ${reverifyError}`
								: copyAlert.message
						"
					>
						<Button
							v-if="canReverifySite"
							size="sm"
							variant="subtle"
							:loading="reverifying"
							:disabled="reverifying"
							@click="reverifySite"
						>
							Re-verify
						</Button>
					</ChatBanner>
					<!-- The account was reconnected on another site, so this one lost the workspace. -->
					<ChatBanner
						v-else-if="banner?.key === 'replaced'"
						blocking
						:title="replacedAlert.title"
						:message="replacedAlert.message"
					>
						<Button size="sm" variant="subtle" @click="goReconnect">Reconnect</Button>
					</ChatBanner>
					<!-- Upgrade maintenance hold (Stream E): a friendly "back shortly" while this tenant's
				     agent is being upgraded. The send gate refuses every send until it clears. -->
					<ChatBanner
						v-else-if="banner?.key === 'hold'"
						blocking
						title="Chat is paused"
						:message="holdText"
					/>
					<!-- Lapsed sub: container stopped, so every send would fail. -->
					<ChatBanner
						v-else-if="banner?.key === 'suspended'"
						blocking
						title="Chat is paused"
						:message="suspendedBannerView.message"
					>
						<Button
							v-if="suspendedBannerView.showRenew"
							size="sm"
							variant="subtle"
							@click="goRenew"
						>
							Renew
						</Button>
					</ChatBanner>
					<!-- Billing lifecycle: the expired phase stops chat, the earlier phases (plan ending,
				     overdue, retrying) are heads-ups. Replaces the suspended banner's admin wording,
				     which is wrong for a member who cannot renew. -->
					<ChatBanner
						v-else-if="banner?.key === 'billingBlock' || banner?.key === 'billingNote'"
						:blocking="banner.blocks"
						:title="billingAlert.title"
						:message="billingAlert.message"
					>
						<Button
							v-if="billingAlert.showRenew"
							size="sm"
							variant="subtle"
							@click="goRenew"
						>
							Renew
						</Button>
						<Button
							v-if="billingAlert.dismissible"
							size="sm"
							variant="ghost"
							@click="dismissBillingAlert"
						>
							Dismiss
						</Button>
					</ChatBanner>
					<!-- No model configured: the workspace was disconnected, or its credential expired.
				     The reply box is disabled alongside this - every send would fail at the agent.
				     This SPECIFIC banner carries the only route back to the AI models pane, so it
				     outranks the generic "may not work yet" one (readiness.spec.js pins the order). -->
					<ChatBanner
						v-else-if="banner?.key === 'noAi'"
						blocking
						title="No AI connected"
						:message="noAiConnectedMessage"
					>
						<Button
							v-if="canConnectModel"
							size="sm"
							variant="subtle"
							@click="goConnectModel"
						>
							Connect a model
						</Button>
					</ChatBanner>
					<!-- jarvis#885: the serving container is dead/unhealthy, which is not the same as
				     "still starting up", so it outranks the generic not-ready note. -->
					<ChatBanner
						v-else-if="banner?.key === 'container'"
						blocking
						title="Chat is temporarily unavailable"
						:message="notReadyNotice || 'We\'re working to bring your workspace back.'"
					/>
					<!-- Private network: an established workspace must re-pass the connection test. It
				     carries the only route to the Connect panel; admin's own sentence is the message. -->
					<ChatBanner
						v-else-if="banner?.key === 'network'"
						blocking
						title="Allow your Jarvis server"
						:message="notReadyNotice"
					>
						<Button
							v-if="canConnectModel"
							size="sm"
							variant="subtle"
							@click="goNetworkCheck"
						>
							Test connection
						</Button>
					</ChatBanner>
					<!-- A chat-subscription sign-in expired (jarvis.subscription_health). A member only gets
				     an entry while their chats are failing (the server drops it otherwise). -->
					<ChatBanner
						v-else-if="banner?.key === 'subscriptionExpired'"
						:title="subscriptionExpired.title"
						:message="subscriptionExpired.message"
					>
						<template v-if="subscriptionExpired.showReconnect">
							<Button
								v-if="subscriptionExpired.switchModel"
								size="sm"
								variant="subtle"
								@click="selectModel(subscriptionExpired.switchModel)"
							>
								Switch model
							</Button>
							<Button
								size="sm"
								variant="subtle"
								@click="goReconnectSubscription(subscriptionExpired.upstream)"
							>
								Reconnect
							</Button>
						</template>
					</ChatBanner>
					<!-- jarvis#825: the mid-apply window aged out without finishing: a stuck apply. A
				     Retry re-drives the saved config (resyncLlm), admin-gated; a member is pointed at
				     their admin. -->
					<ChatBanner
						v-else-if="banner?.key === 'llmApplyStuck'"
						title="Your last AI update didn't finish"
						:message="
							canRetryApply
								? 'It looks like the last change to your AI setup got stuck. Retry to finish it.'
								: 'It looks like the last change to your AI setup got stuck. Ask your administrator to retry it.'
						"
					>
						<Button
							v-if="canRetryApply"
							size="sm"
							variant="subtle"
							:disabled="retryingApply"
							@click="retryApply"
						>
							{{ retryingApply ? "Retrying…" : "Retry" }}
						</Button>
					</ChatBanner>
					<!-- Not chat-ready for a NON-billing reason (the connected account is out of quota, a
				     container is coming up). No button: the detail IS the admin's own diagnosis. -->
					<ChatBanner
						v-else-if="banner?.key === 'notReady'"
						title="Chat may not work yet"
						:message="notReadyNotice"
					/>
					<!-- jarvis C2: an established workspace's first pool/direct leg is mid-apply. A FIRST
				     direct->pool transition restarts the container (a 10-30s bounce). No button. -->
					<ChatBanner
						v-else-if="banner?.key === 'llmApplying'"
						busy
						title="Updating your AI setup"
						message="Chat may be briefly unavailable while this finishes."
					/>
					<!-- Soft worker warning (degraded / under-provisioned workers). Heads-up only: the
				     reply box stays enabled. -->
					<ChatBanner
						v-else-if="banner?.key === 'workersWarn'"
						title="Replies may be slow"
						:message="workersWarnNotice"
					/>
				</div>

				<!-- Agents frame: "Updating the agent" while the agent catches up after a settings change. -->
				<slot name="agent-sync-note" />
				<!-- Agents frame: "Try asking" chips of a draft agent; a click sends the question. -->
				<slot
					v-if="agentMode"
					name="agent-try"
					:send="send"
					:messages="visibleMessages"
					:busy="busy"
				/>
				<!-- A user agent chat with a goal: one pill (read when the chat opens and after each turn). -->
				<GoalPill
					v-if="agentMode && currentId"
					:conversation="currentId"
					:busy="busy"
					can-end
				/>
				<div class="jv-composer-col">
					<!-- DO NOT REMOVE `@submit="send()"`: the Send BUTTON's click is
					     `emit('submit')` inside Composer, so this binding is the
					     button's ONLY path to send(). (It is Composer's built-in
					     Enter→submit that is unreachable for chat — onKey
					     preventDefaults on Enter and calls send() itself — not the
					     click.) Composer's own test asserts the emit, not this
					     wiring, so deleting it would kill click-to-send silently. -->
					<Composer
						ref="composerRef"
						v-model="input"
						accent
						:attachments="composerAttachments"
						:busy="busy"
						:disabled="
							holdActive ||
							chatBlocked ||
							booting ||
							agentLocked ||
							agentThread.sync === 'syncing'
						"
						:canSend="canSend"
						:canSteer="canSteer"
						:sendTitle="voiceSendBlockReason"
						:placeholder="composerPlaceholder"
						:disclaimer="`${brand.agentName} can make mistakes. Verify important actions before submitting to ERPNext.`"
						@submit="send()"
						@stop="stopRun"
						@input="onInput"
						@keydown="onKey"
						@paste="onPaste"
						@files-added="uploadFiles"
						@remove-attachment="removeAttachment"
						@preview-attachment="openUserFile"
					>
						<template #inside-top>
							<ReplyQuote
								v-if="replyQuote"
								:text="replyQuote"
								:who="brand.agentName"
								@close="clearReplyQuote(true)"
							/>
						</template>
						<template #above>
							<!-- Create menu "Create a trigger": trigger-build mode. While this marker
							     is up every send carries {page:"triggers"} so the agent stays in
							     trigger-building mode; the composer shows a faded example placeholder
							     and the write it proposes lands as the Approve card below. -->
							<div v-if="triggerMode" class="jv-trigtag">
								<svg
									width="13"
									height="13"
									viewBox="0 0 24 24"
									fill="none"
									stroke="var(--cta)"
									stroke-width="1.9"
									stroke-linecap="round"
									stroke-linejoin="round"
								>
									<line x1="6" y1="3" x2="6" y2="15"></line>
									<circle cx="18" cy="6" r="3"></circle>
									<circle cx="6" cy="18" r="3"></circle>
									<path d="M18 9a9 9 0 0 1-9 9"></path>
								</svg>
								<span class="jv-trigtag-t">Trigger</span>
								<button
									class="jv-trigtag-x"
									title="Cancel trigger"
									aria-label="Cancel trigger creation"
									@click="triggerMode = false"
								>
									<svg
										width="12"
										height="12"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="2"
										stroke-linecap="round"
									>
										<path d="M6 6l12 12M18 6 6 18" />
									</svg>
								</button>
							</div>
							<!-- in-chat preference suggestion ("Make PDF your default?"): in the chat
							     column above the composer, like the wiki nudge below, so it lines up
							     with the chat on any screen width and never covers the input. Stays until
							     the user answers or closes it (PreferenceSuggestionCard). -->
							<PreferenceSuggestionCard
								v-if="prefCard && prefCard.conversation === currentId"
								:key="'pref-' + prefCard.name"
								:suggestion="prefCard"
								@done="onPrefCardDone"
							/>
							<!-- wiki nudge: "anything worth remembering?" card (realtime wiki:nudge
							     event, §voice/wiki). Own block ABOVE the composer so it never
							     shifts the input while a reply is streaming. -->
							<div
								v-if="nudge && nudge.conversationId === currentId"
								class="jv-nudge jv-nudge--compact"
							>
								<span class="jv-nudge-ico" aria-hidden="true">
									<svg
										width="15"
										height="15"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="1.6"
										stroke-linecap="round"
										stroke-linejoin="round"
									>
										<path d="M9 18h6M10 21h4" />
										<path
											d="M12 3a6 6 0 0 0-4 10.5c.6.6 1 1.3 1 2.1V16h6v-.4c0-.8.4-1.5 1-2.1A6 6 0 0 0 12 3z"
										/>
									</svg>
								</span>

								<!-- recording: live timer + stop + cancel -->
								<template v-if="nudge.mode === 'recording'">
									<span class="jv-mic-live jv-nudge-grow"
										><span class="jv-mic-dot"></span>{{ nudgeClock }}</span
									>
									<button
										class="jv-btn jv-btn--primary jv-nudge-go"
										title="Stop and transcribe"
										@click="stopNudgeMic"
									>
										Stop
									</button>
									<button
										class="jv-nudge-x"
										title="Cancel recording"
										aria-label="Cancel recording"
										@click="cancelNudgeMic"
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
								</template>

								<!-- transcribing: spinner -->
								<template v-else-if="nudge.mode === 'transcribing'">
									<span class="jv-nudge-grow jv-nudge-working">
										<svg
											class="jv-spin"
											width="14"
											height="14"
											viewBox="0 0 24 24"
											fill="none"
											stroke="var(--cta)"
											stroke-width="2.4"
											stroke-linecap="round"
										>
											<path d="M12 3a9 9 0 1 0 9 9" />
										</svg>
										Transcribing…
									</span>
									<button
										class="jv-nudge-x"
										title="Dismiss"
										aria-label="Dismiss"
										@click="dismissNudge"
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
								</template>

								<!-- idle / edit: the compact note row — the question lives in the placeholder -->
								<template v-else>
									<textarea
										ref="nudgeTaEl"
										v-model="nudge.text"
										rows="1"
										class="jv-nudge-input"
										:placeholder="`Note something to remember about ${nudgeLabels}…`"
										:aria-label="`Note something to remember about ${nudgeLabels}`"
										:disabled="nudge.saving"
										@input="autoGrowNudge"
										@keydown.enter="onNudgeEnter"
									></textarea>
									<!-- Voice notes not set up is an ACTIONABLE gap (an operator can fix
									     it), so the mic renders faded and says so on click rather than
									     vanishing; a browser that cannot record is not actionable, so
									     that case stays hidden. Not the `disabled` attribute — that is
									     unfocusable and usually swallows the title, leaving a dead grey
									     icon with no reason. -->
									<button
										v-if="nudgeRec.supported && !(nudge.text || '').trim()"
										class="jv-iconbtn jv-nudge-mic"
										:class="{ 'is-unset': !ui.stt_enabled }"
										:aria-disabled="!ui.stt_enabled ? 'true' : undefined"
										:title="
											ui.stt_enabled
												? `Record a voice note (saved for ${brand.agentName} to learn from)`
												: 'Voice notes are not set up on this workspace'
										"
										:aria-label="
											ui.stt_enabled
												? `Record a voice note about ${nudgeLabels}`
												: 'Voice notes are not set up on this workspace'
										"
										@click="
											ui.stt_enabled
												? startNudgeMic()
												: notify(
														`Voice notes aren't set up on this workspace. Ask your administrator.`,
														{ type: 'info' }
												  )
										"
									>
										<svg
											width="15"
											height="15"
											viewBox="0 0 24 24"
											fill="none"
											stroke="currentColor"
											stroke-width="1.7"
											stroke-linecap="round"
											stroke-linejoin="round"
										>
											<path
												d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"
											/>
											<path d="M19 10v2a7 7 0 0 1-14 0v-2" />
											<path d="M12 19v3" />
										</svg>
									</button>
									<button
										v-if="(nudge.text || '').trim()"
										class="jv-btn jv-btn--primary jv-nudge-go"
										:disabled="nudge.saving"
										@click="saveNudgeNote"
									>
										{{ nudge.saving ? "Saving…" : "Save" }}
									</button>
									<button
										class="jv-nudge-x"
										title="Dismiss"
										aria-label="Dismiss"
										@click="dismissNudge"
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
								</template>
							</div>
						</template>
						<template #overlay>
							<!-- mention dropdown (@ user, / doctype·tool) -->
							<div
								v-if="mention.open && mention.items.length"
								style="
									position: absolute;
									bottom: calc(100% + 6px);
									left: 0;
									min-width: 248px;
									max-height: 248px;
									overflow-y: auto;
									background: var(--surface);
									border: 1px solid var(--border-2);
									border-radius: 10px;
									box-shadow: 0 10px 28px rgba(20, 20, 30, 0.16);
									padding: 5px;
									z-index: 30;
								"
							>
								<template v-for="(it, i) in mention.items" :key="it.value">
									<div v-if="sectionAt(mention.items, i)" class="jv-mn-head">
										{{ sectionAt(mention.items, i) }}
									</div>
									<button
										class="jv-menuitem jv-mn-item"
										:class="{ on: i === mention.index }"
										@click="applyMention(it)"
										@mouseenter="mention.index = i"
									>
										<span class="jv-mn-label">{{ it.label || it.value }}</span>
										<span v-if="it.help" class="jv-mn-help">{{
											it.help
										}}</span>
									</button>
								</template>
							</div>
							<!-- clipboard held only a file PATH, not the image bytes -->
							<div
								v-if="pasteHint"
								style="
									font-size: 11.5px;
									color: var(--amber);
									padding: 4px 8px;
									line-height: 1.4;
								"
							>
								{{ pasteHint }}
							</div>
						</template>
						<template #below-input>
							<!-- transcribing pill: ONE per recording, right where its words will
						     land. M:SS is the RECORDING's length — there is no progress to
						     report and inventing one would be theatre. Past 10 s it also states
						     how long it has been waiting (a real number), and Cancel ends the
						     wait: the recording drops to its failed chip with the audio intact,
						     which is what un-blocks sending. -->
							<div
								v-if="ui.stt_enabled && voiceQ.transcribing.length"
								style="
									display: flex;
									flex-wrap: wrap;
									align-items: center;
									gap: 6px;
									margin: 2px 4px 6px;
								"
							>
								<span
									v-for="t in voiceQ.transcribing"
									:key="'tx-' + t.id"
									style="
										display: inline-flex;
										align-items: center;
										gap: 6px;
										padding: 3px 8px;
										border-radius: 999px;
										font-size: 12px;
										color: var(--text-3);
										background: rgba(127, 127, 127, 0.1);
										border: 1px solid rgba(127, 127, 127, 0.22);
									"
								>
									<svg
										class="jv-spin"
										width="12"
										height="12"
										viewBox="0 0 24 24"
										fill="none"
										stroke="var(--cta)"
										stroke-width="2.6"
										stroke-linecap="round"
									>
										<path d="M12 3a9 9 0 1 0 9 9" />
									</svg>
									Transcribing {{ recLength(t.durationS) }}…{{
										transcribingWait(t)
									}}
									<button
										class="jv-voicechip-quiet"
										title="Stop waiting for this transcription. The recording is kept, with Retry and Download"
										aria-label="Cancel this transcription"
										@click="cancelTranscribing(t.id)"
									>
										Cancel
									</button>
								</span>
							</div>
							<!-- recovery banner: a prior session left a recording un-transcribed. ONE
						     row per recording, each with its own length and its own actions. HIDDEN
						     while recording — the composer is already filling from a live take. A
						     recording whose FIRST fragment is missing can't be rebuilt into playable
						     audio, so it offers only Download (raw bytes) and Discard: never a
						     silent loss, and never a Transcribe button that can't work. -->
							<template v-if="ui.stt_enabled && micState !== 'recording'">
								<div
									v-for="t in recoveryTakes"
									:key="'rec-' + t.recordingId"
									style="
										display: flex;
										flex-wrap: wrap;
										align-items: center;
										gap: 8px;
										margin: 2px 4px 6px;
										padding: 6px 10px;
										border-radius: 8px;
										font-size: 12px;
										color: var(--text);
										background: rgba(127, 127, 127, 0.1);
										border: 1px solid rgba(127, 127, 127, 0.22);
									"
								>
									<span>{{ recoveryLabel(t) }}</span>
									<button
										v-if="t.complete"
										class="jv-voicechip-act"
										@click="recoverTake(t)"
									>
										Transcribe
									</button>
									<button class="jv-voicechip-act" @click="downloadTake(t)">
										Download
									</button>
									<!-- non-destructive escape: hide it for this tab session, keep
								     the audio. Without it the only ways out are to act now or see
								     the banner on every reload — pressure toward the one button
								     that deletes. -->
									<button class="jv-voicechip-act" @click="laterTake(t)">
										Later
									</button>
									<!-- destructive: quieter weight + confirm before deleting audio -->
									<button
										class="jv-voicechip-quiet"
										title="Permanently delete the saved audio"
										@click="discardTake(t)"
									>
										Discard
									</button>
								</div>
							</template>
							<!-- failed-recording chip: the take exhausted its transcription budget. The
						     audio is retained, so Retry re-sends the SAME bytes and Download saves
						     them, and the label carries the server's reason so a permanent fault
						     is distinguishable from a blip. Once a message has gone out without it
						     the label + Retry tooltip switch to the post-send wording — the two
						     states are otherwise indistinguishable and the chip reads as stuck
						     clutter. A take nothing was heard in (measured silent here, or an
						     empty transcript from the server) lands here too, reading "nothing was
						     heard" with "Transcribe anyway": a silence measurement is never
						     allowed to delete a recording, only the user is. -->
							<div
								v-if="ui.stt_enabled && voiceQ.failed.length"
								style="
									display: flex;
									flex-wrap: wrap;
									align-items: center;
									gap: 6px;
									margin: 2px 4px 6px;
								"
							>
								<span
									v-for="f in voiceQ.failed"
									:key="'fail-' + f.id"
									:title="failedChipTitle(f)"
									style="
										display: inline-flex;
										align-items: center;
										gap: 6px;
										padding: 3px 8px;
										border-radius: 999px;
										font-size: 12px;
										color: var(--text);
										background: rgba(220, 150, 40, 0.12);
										border: 1px solid rgba(220, 150, 40, 0.32);
									"
								>
									{{ failedChipLabel(f) }}
									<button
										class="jv-voicechip-act"
										:title="failedChipRetryTitle(f)"
										@click="retryRecording(f.id)"
									>
										{{ failedChipRetryLabel(f) }}
									</button>
									<button
										class="jv-voicechip-act"
										@click="downloadRecording(f.id)"
									>
										Download
									</button>
									<button
										class="jv-voicechip-quiet"
										title="Discard this recording"
										aria-label="Discard this recording"
										@click="discardRecording(f.id)"
									>
										✕
									</button>
								</span>
							</div>
							<!-- retained-recording chip: a transcribed recording whose words were edited
						     OUT of the message before sending. Its audio is retained (never lost) but
						     was otherwise actionless — Restore drops the words back into the composer,
						     Download saves the audio, ✕ discards it (and clears the leave guard). -->
							<div
								v-if="ui.stt_enabled && voiceQ.retained && voiceQ.retained.length"
								style="
									display: flex;
									flex-wrap: wrap;
									align-items: center;
									gap: 6px;
									margin: 2px 4px 6px;
								"
							>
								<span
									v-for="r in voiceQ.retained"
									:key="'ret-' + r.id"
									style="
										display: inline-flex;
										align-items: center;
										gap: 6px;
										padding: 3px 8px;
										border-radius: 999px;
										font-size: 12px;
										color: var(--text);
										background: rgba(90, 130, 200, 0.12);
										border: 1px solid rgba(90, 130, 200, 0.32);
									"
								>
									Recording {{ recLength(r.durationS) }} was edited out
									<button
										class="jv-voicechip-act"
										title="Put this recording's transcript back into the message"
										@click="restoreRecording(r.id)"
									>
										Restore
									</button>
									<button
										class="jv-voicechip-act"
										@click="downloadRecording(r.id)"
									>
										Download
									</button>
									<button
										class="jv-voicechip-quiet"
										title="Discard this recording"
										aria-label="Discard this recording"
										@click="discardRetainedRecording(r.id)"
									>
										✕
									</button>
								</span>
							</div>
							<!-- unsaved-audio chip: the recording could NOT be durably saved on this
						     device (storage full / private mode / IndexedDB blocked). Recording is
						     stopped; a crash or reload would otherwise lose this audio silently, so
						     it is surfaced as ACTIONABLE — Download keeps it, Retry re-attempts the
						     save once space is freed, ✕ drops it. Without that ✕ the chip had no
						     exit at all: it also arms the leave guard on every navigation, and
						     "send the message" / "free storage and Retry" are not affordances. -->
							<div
								v-if="
									ui.stt_enabled &&
									voiceQ.unpersisted &&
									voiceQ.unpersisted.length
								"
								style="
									display: flex;
									flex-wrap: wrap;
									align-items: center;
									gap: 6px;
									margin: 2px 4px 6px;
								"
							>
								<span
									v-for="u in voiceQ.unpersisted"
									:key="'unp-' + u.id"
									style="
										display: inline-flex;
										align-items: center;
										gap: 6px;
										padding: 3px 8px;
										border-radius: 999px;
										font-size: 12px;
										color: var(--text);
										background: rgba(210, 70, 70, 0.12);
										border: 1px solid rgba(210, 70, 70, 0.34);
									"
								>
									Recording {{ recLength(u.durationS) }} couldn't be saved on
									this device
									<button
										class="jv-voicechip-act"
										title="Try saving this recording's audio again (e.g. after freeing storage)"
										@click="retryPersistRecording(u.id)"
									>
										Retry
									</button>
									<button
										class="jv-voicechip-act"
										@click="downloadRecording(u.id)"
									>
										Download
									</button>
									<button
										class="jv-voicechip-quiet"
										title="Discard this recording"
										aria-label="Discard this recording"
										@click="discardUnpersistedRecording(u.id)"
									>
										✕
									</button>
								</span>
							</div>
						</template>
						<template #left-toolbar="{ pickFiles }">
							<!-- The "+" menu (Claude / ChatGPT style), the one place to add to a
							     message: files, a skill, a connector focus, and wiki grounding as a
							     check item. What is on shows as pills beside it (× clears). A chosen
							     skill rides on the next message as its "/skill_name" token (see
							     send(): withSkillToken); wiki is one-shot (groundNextTurn); the
							     connector focus holds for the chat (setConnectorFocus). -->
							<ComposerPlusMenu
								:disabled="holdActive"
								:attach-disabled="busy"
								:skills="customSkills"
								:selected-skill="armedSkill"
								:connectors="connectorFocusOptions"
								:focus="connectorFocus"
								:wiki-available="!!ui.wiki_enabled"
								:wiki-empty="wikiEmpty"
								:wiki-on="groundNextTurn"
								can-manage-skills
								can-browse-connectors
								@open="onPlusMenuOpen"
								@attach="pickFiles"
								@skill="armedSkill = $event ? $event.skill_name : ''"
								@connector="setConnectorFocus"
								@wiki="groundNextTurn = $event"
								@manage-skills="router.push('/skills')"
								@browse-connectors="browseConnectors"
							/>
							<!-- Auto mode (#581): last in this group, after connectors. Same shape and
							     on-state colour as the Wiki toggle; the icon is the two filled
							     triangles Claude Code shows for its auto mode. -->
							<button
								v-if="autoView.visible"
								class="jv-iconbtn"
								:title="autoModeTitle"
								:disabled="holdActive"
								:aria-disabled="autoView.locked ? 'true' : undefined"
								@click="onAutoModeClick"
								:aria-pressed="String(autoView.on)"
								:style="{
									height: '30px',
									display: 'flex',
									alignItems: 'center',
									gap: '4px',
									padding: autoView.on ? '0 8px' : '0',
									width: autoView.on ? 'auto' : '30px',
									justifyContent: 'center',
									background: 'transparent',
									border: autoView.on ? '1px solid var(--cta)' : 'none',
									borderRadius: '7px',
									cursor: autoView.locked ? 'default' : 'pointer',
									color: autoView.on ? 'var(--cta)' : 'var(--text-3)',
									fontSize: '12px',
									fontWeight: '500',
								}"
							>
								<svg
									width="16"
									height="16"
									viewBox="0 0 24 24"
									fill="currentColor"
									stroke="currentColor"
									stroke-width="1.6"
									stroke-linejoin="round"
								>
									<path d="M5 7.5v9l6-4.5z" />
									<path d="M13.5 7.5v9l6-4.5z" />
								</svg>
								<span v-if="autoView.on">{{ AUTO_MODE_COPY.label }}</span>
							</button>
							<!-- The composer's own "Get help from a human" button used to live
							     here (Task 6) - it's gone now that Support has one entry point,
							     the headphones icon in the header (see supportEntryVisible near
							     openSupport), which also carries the new copy-last-messages
							     prompt this composer button never had. Two controls opening the
							     same space would just be the button this request asked to move,
							     left behind a second time. -->
						</template>
						<template #right-toolbar>
							<!-- Dictation mic. Two DIFFERENT unavailable reasons, two treatments:
							     STT not configured is an actionable gap (an operator can set it
							     up), so the mic renders FADED and says so on click; a browser
							     that cannot record is not actionable, so it stays hidden. -->
							<button
								v-if="sttUnconfigured && micRec.supported"
								class="jv-iconbtn jv-micbtn jv-unavailable"
								aria-disabled="true"
								title="Voice dictation is not set up on this workspace"
								aria-label="Voice dictation is not set up on this workspace"
								style="
									width: 30px;
									height: 30px;
									display: flex;
									align-items: center;
									justify-content: center;
									background: transparent;
									border: none;
									border-radius: 7px;
									cursor: default;
									color: var(--text-3);
								"
								@click="explainSttUnavailable"
							>
								<svg
									width="17"
									height="17"
									viewBox="0 0 24 24"
									fill="none"
									stroke="currentColor"
									stroke-width="1.7"
									stroke-linecap="round"
									stroke-linejoin="round"
								>
									<path
										d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"
									/>
									<path d="M19 10v2a7 7 0 0 1-14 0v-2" />
									<path d="M12 19v3" />
								</svg>
							</button>
							<template v-if="ui.stt_enabled && micRec.supported">
								<button
									class="jv-iconbtn jv-micbtn"
									:class="{ rec: micState === 'recording' }"
									:title="
										micState === 'recording'
											? 'Stop dictation'
											: 'Dictate (voice to text)'
									"
									:disabled="holdActive && micState !== 'recording'"
									@click="micState === 'recording' ? stopMic() : startMic()"
									style="
										width: 30px;
										height: 30px;
										display: flex;
										align-items: center;
										justify-content: center;
										background: transparent;
										border: none;
										border-radius: 7px;
										cursor: pointer;
										color: var(--text-3);
									"
								>
									<svg
										width="17"
										height="17"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="1.7"
										stroke-linecap="round"
										stroke-linejoin="round"
									>
										<path
											d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"
										/>
										<path d="M19 10v2a7 7 0 0 1-14 0v-2" />
										<path d="M12 19v3" />
									</svg>
								</button>
								<template v-if="micState === 'recording'">
									<span class="jv-mic-live"
										><span class="jv-mic-dot"></span>{{ micClock }}</span
									>
									<button
										class="jv-mic-cancel"
										title="Cancel recording (Esc). Throws this whole recording away; text already in the box is kept"
										aria-label="Cancel recording"
										@click="cancelMic"
									>
										<svg
											width="12"
											height="12"
											viewBox="0 0 24 24"
											fill="none"
											stroke="currentColor"
											stroke-width="2.2"
											stroke-linecap="round"
											stroke-linejoin="round"
										>
											<path d="M18 6 6 18M6 6l12 12" />
										</svg>
									</button>
								</template>
								<!-- the transcribing indicator lives in #below-input, where the words
							     will actually land — one pill per recording, not a count here. -->
							</template>
							<!-- persona_enabled is the fleet-wide kill switch, read once at
							     mount (boot payload). The persona row inside the picker can
							     linger a session if an admin flips it, but the server clause
							     (_persona_clause) re-reads it every turn, so behaviour is always
							     correct - voice-only cosmetic lag that self-heals on next boot. -->
							<ContextRing
								:context="contextInfo"
								:compacting="compacting"
								:compacted="compactedChip"
								@compact="openCompactDialog('')"
							/>
							<UsagePill :usage="myUsage" />
							<!-- in an agent thread the agent's settings give the defaults; the
							     pill changes this chat only -->
							<ModelEffortPicker
								:model-override="modelOverride"
								:default-model="pickerDefaultModel"
								:default-thinking="pickerDefaultThinking"
								:thinking-override="thinkingOverride"
								:thinking-levels="thinkingLevels"
								:models-by-provider="modelsByProvider"
								:show-providers="showProviders"
								:persona-enabled="ui.persona_enabled"
								:can-add-provider="canConnectModel"
								:expired-models="expiredModels"
								@select-model="selectModel"
								@select-thinking="selectThinking"
								@add-provider="goConnectModel"
							/>
						</template>
					</Composer>
				</div>
			</div>
		</main>
		<!-- The side preview of a many-records card docks here, beside the chat (RecordsCard teleports it). -->
		<div id="jv-record-dock" class="jv-record-dock"></div>
		<!-- Agents frame: the agent panel column, only for an agent thread. -->
		<slot name="agent-panel" />
		<slot name="agent-pending" />

		<!-- ============ PROACTIVE MESSAGE TOAST (Jarvis started a chat) ============ -->
		<transition name="jv-fade">
			<div v-if="proactiveToast" class="jv-toast" @click="openProactive">
				<JarvisMark :size="30" :radius="8" />
				<div style="min-width: 0; flex: 1">
					<div class="jv-toast-title">{{ proactiveToast.title }}</div>
					<div class="jv-toast-preview">{{ proactiveToast.preview }}</div>
				</div>
				<button class="jv-toast-open" @click.stop="openProactive">Open</button>
				<button class="jv-toast-x" @click.stop="proactiveToast = null" title="Dismiss">
					<svg
						width="14"
						height="14"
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
		</transition>

		<!-- screen-reader-only announcements: turn completion / failure -->
		<div class="jv-sr" role="status" aria-live="polite">{{ srMessage }}</div>
		<!-- ============ NOTIFIER (reusable toasts: "Deleted", etc.) ============ -->
		<div class="jv-notes" aria-live="polite">
			<transition-group name="jv-note">
				<div
					v-for="n in notes"
					:key="n.id"
					class="jv-note"
					:class="n.type"
					:role="toastRole(n.type)"
				>
					<span class="jv-note-ic" aria-hidden="true">
						<svg
							v-if="n.type === 'success'"
							width="14"
							height="14"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2.6"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M20 6 9 17l-5-5" />
						</svg>
						<svg
							v-else-if="n.type === 'error'"
							width="14"
							height="14"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2.4"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<circle cx="12" cy="12" r="9" />
							<path d="M12 8v5M12 16.4v.01" />
						</svg>
						<svg
							v-else
							width="14"
							height="14"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2.4"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<circle cx="12" cy="12" r="9" />
							<path d="M12 16v-5M12 8v.01" />
						</svg>
					</span>
					<div class="jv-note-body">
						<div v-if="n.title" class="jv-note-title">{{ n.title }}</div>
						<div class="jv-note-msg">{{ n.message }}</div>
					</div>
					<Button
						v-if="n.action"
						size="sm"
						variant="subtle"
						data-note-action
						@click="runNoteAction(n)"
						>{{ n.action.label }}</Button
					>
					<button
						class="jv-note-x"
						@click="dismissNote(n.id)"
						title="Dismiss"
						aria-label="Dismiss"
					>
						<svg
							width="12"
							height="12"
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
			</transition-group>
		</div>

		<!-- CONFIRM DIALOG moved to the app shell (components/shell/ConfirmDialog.vue),
		     driven by composables/useConfirm.js — call confirm() from anywhere. -->

		<!-- SETTINGS dialog hoisted to the shell (components/shell/SettingsDialog.vue) -->

		<!-- Artifact preview panel — slides in from the right (PDF in a viewer, Excel as a table) -->
		<transition name="jv-slide">
			<div
				v-if="artifact"
				class="jv-artifact-overlay"
				@mousedown="onOverlayMouseDown"
				@click.self="onOverlayBackdropClick(closeArtifact)"
			>
				<aside class="jv-artifact-panel" ref="artifactPanelEl" tabindex="-1">
					<div class="jv-artifact-head">
						<svg
							width="15"
							height="15"
							viewBox="0 0 24 24"
							fill="none"
							stroke="var(--text-3)"
							stroke-width="1.8"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
							<path d="M14 2v6h6" />
						</svg>
						<span class="jv-artifact-head-title">{{ artifact.cv.title }}</span>
						<span class="jv-canvas-type">{{ artifact.cv.type }}</span>
						<a
							v-if="!artifact.sourceUnavailable"
							class="jv-art-act"
							:href="artifact.url"
							target="_blank"
							rel="noopener"
							title="Open in new tab"
							aria-label="Open in new tab"
						>
							<svg
								width="16"
								height="16"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path
									d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6M15 3h6v6M10 14 21 3"
								/>
							</svg>
						</a>
						<a
							v-if="!artifact.sourceUnavailable"
							class="jv-art-act"
							:href="artifact.url"
							:download="cvFile(artifact.cv)"
							title="Download"
							aria-label="Download"
						>
							<svg
								width="16"
								height="16"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path
									d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"
								/>
							</svg>
						</a>
						<!-- the same hand-off as the inline card, for the artifact that is
						     already open: this preview does not run the dashboard. The
						     conversation check is not belt-and-braces: this panel survives
						     a switch in the sidebar behind it, and the hand-off pairs the
						     CURRENT conversation with the OPEN artifact's message -->
						<button
							v-if="
								artifactSourceIsCurrent(artifact) &&
								canOpenDash(artifact.cv) &&
								artifact.conv === currentId
							"
							class="jv-art-act"
							@click="openInDashboards(artifact.m, artifact.cv, artifact)"
							title="Open in Dashboards"
							aria-label="Open in Dashboards"
						>
							<svg
								width="16"
								height="16"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.8"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path d="M18 20V10M12 20V4M6 20v-6" />
							</svg>
						</button>
						<!-- Reformat this PDF into another predefined template (per-document
						     override). User-driven; the picker is offered only for PDFs. -->
						<Dropdown
							v-if="artifact.kind === 'pdf' && pdfTemplateList.length"
							:options="reformatOptions"
							placement="bottom-end"
						>
							<template #trigger>
								<button
									class="jv-art-act"
									:disabled="reformatting"
									:title="
										reformatting
											? 'Reformatting…'
											: 'Reformat in another template'
									"
									aria-label="Reformat in another template"
								>
									<svg
										width="16"
										height="16"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="1.8"
										stroke-linecap="round"
										stroke-linejoin="round"
									>
										<rect x="3" y="3" width="18" height="18" rx="2" />
										<path d="M3 9h18M9 21V9" />
									</svg>
								</button>
							</template>
						</Dropdown>
						<span class="jv-art-divider" aria-hidden="true"></span>
						<button
							class="jv-art-close"
							@click="closeArtifact"
							title="Close preview (Esc)"
							aria-label="Close preview"
						>
							<svg
								width="17"
								height="17"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.9"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path d="M18 6 6 18M6 6l12 12" />
							</svg>
						</button>
					</div>
					<FileBoxUseAsSource
						v-if="
							artifact.conv === currentId &&
							fileboxConversation &&
							canSelectFileboxSource &&
							artifact.m?.role === 'user'
						"
						:key="artifact.conv + ':' + artifact.m.name + ':' + artifact.cv.name"
						:conversation="artifact.conv"
						:message="artifact.m.name"
						:attachment="artifact.cv"
						:can-select="canSelectFileboxSource"
						@availability="artifactSourceAvailability"
					/>
					<div class="jv-artifact-body">
						<div
							v-if="artifact.sourceUnavailable"
							class="jv-artifact-nopreview"
							role="status"
						>
							<p>This attachment is unavailable.</p>
							<p>Close this preview and attach another file.</p>
						</div>
						<iframe
							v-else-if="artifact.kind === 'pdf'"
							:src="artifact.url"
							class="jv-artifact-frame"
							title="PDF preview"
						></iframe>
						<img
							v-else-if="artifact.kind === 'image'"
							:src="artifact.url"
							class="jv-artifact-img"
							:alt="artifact.cv.title"
						/>
						<iframe
							v-else-if="artifact.kind === 'html' || artifact.kind === 'svg'"
							:srcdoc="artifact.content"
							sandbox="allow-scripts"
							class="jv-artifact-frame"
							title="Artifact preview"
						></iframe>
						<template v-else-if="artifact.kind === 'table'">
							<div v-if="artifact.sheets.length > 1" class="jv-sheet-tabs">
								<button
									v-for="(sh, si) in artifact.sheets"
									:key="si"
									:class="{ on: si === artifact.sheetIdx }"
									@click="setSheet(si)"
								>
									{{ sh.name }}
								</button>
							</div>
							<SheetCharts
								:charts="curCharts"
								:sheet-name="curSheet.name"
								:dark="effectiveDark"
							/>
							<div class="jv-sheet-scroll">
								<table class="jv-sheet">
									<thead v-if="curSheet.rows.length">
										<tr>
											<th v-for="(c, ci) in curSheet.rows[0]" :key="ci">
												{{ c }}
											</th>
										</tr>
									</thead>
									<tbody>
										<tr v-for="(row, ri) in curSheet.rows.slice(1)" :key="ri">
											<td v-for="(c, ci) in row" :key="ci">{{ c }}</td>
										</tr>
									</tbody>
								</table>
							</div>
						</template>
						<DocumentBlocks
							v-else-if="artifact.document"
							:document="artifact.document"
							:file-url="artifact.url"
						/>
						<pre v-else-if="artifact.kind === 'text'" class="jv-artifact-text">{{
							artifact.text
						}}</pre>
						<div v-else-if="artifact.kind === 'loading'" class="jv-artifact-loading">
							Loading preview…
						</div>
						<div v-else class="jv-artifact-nopreview">
							<p class="jv-preview-note">
								{{ artifact.error || "No inline preview for this file type." }}
							</p>
							<a
								:href="artifact.url"
								:download="cvFile(artifact.cv)"
								class="jv-canvas-dl"
								>Download {{ cvFile(artifact.cv) }}</a
							>
						</div>
					</div>
				</aside>
			</div>
		</transition>
		<!-- Record draft panel — the agent's proposed create/update, fully editable, applied directly -->
		<transition name="jv-slide">
			<div
				v-if="draftPanel && !draftPanel.tool"
				class="jv-artifact-overlay"
				@mousedown="onOverlayMouseDown"
				@click.self="onOverlayBackdropClick(dismissDraftPanel)"
			>
				<aside
					ref="draftPanelEl"
					class="jv-artifact-panel jv-draft-panel"
					:class="{ 'jv-draft-panel-resizing': draftResizing }"
					:style="{ width: draftPanelWidth + 'px' }"
					tabindex="-1"
				>
					<div
						class="jv-draft-resizer"
						:class="{ 'jv-draft-resizer-active': draftResizing }"
						title="Drag to resize"
						@mousedown.prevent="startDraftResize"
					/>
					<div class="jv-artifact-head">
						<svg
							width="15"
							height="15"
							viewBox="0 0 24 24"
							fill="none"
							stroke="var(--text-3)"
							stroke-width="1.8"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<rect x="3" y="4" width="18" height="16" rx="2" />
							<path d="M3 10h18M9 4v16" />
						</svg>
						<span class="jv-artifact-head-title"
							>{{ draftPanel.verb === "update" ? "Update" : "New" }}
							{{ draftPanel.doctype
							}}<template v-if="draftPanel.docName">
								· {{ draftPanel.docName }}</template
							></span
						>
						<span class="jv-draft-badge">{{
							draftPanel.tool && draftPanel.verb === "update"
								? draftBadgeText(true)
								: "Draft - not saved"
						}}</span>
						<button
							class="jv-art-close"
							@click="onDraftCloseClick"
							title="Close (draft stays in chat)"
							aria-label="Close"
						>
							<svg
								width="17"
								height="17"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="1.9"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<path d="M18 6 6 18M6 6l12 12" />
							</svg>
						</button>
					</div>
					<div v-if="draftPanelStale" role="alert" style="margin: 10px 14px 0">
						<Banner type="error" :message="DRAFT_STALE_TEXT" />
					</div>
					<!-- A server draft's form: a dead card, a form that cannot save, a record that
					     could not be loaded (lib/toolDraftHost toolPanelNotices). -->
					<div
						v-for="n in toolNotices"
						:key="n.text"
						:role="n.type === 'error' ? 'alert' : 'status'"
						style="margin: 10px 14px 0"
					>
						<Banner :type="n.type" :message="n.text" />
					</div>
					<DraftEditForm
						ref="draftFormEl"
						:model="draftPanel"
						:draft-link="draftLink"
						:palette="paletteVars"
						:link-error="draftLinkError"
						@link-search="onDraftLink"
						@link-blur="closeDraftLink"
						@link-pick="pickDraftLink"
						@link-close="draftLink.open = false"
					>
						<template #error>
							<ActionError
								:error="draftPanel.error"
								:can-report="!!supportOn"
								@report="openActionErrorSupport"
							/>
						</template>
					</DraftEditForm>
					<div v-if="!draftPanel.tool" class="jv-draft-foot">
						<Button
							variant="solid"
							:label="draftPanel.applying ? 'Saving…' : draftCta"
							:disabled="
								draftPanel.applying || !!draftPanel.parked || draftPanelStale
							"
							@click="applyDraft(0)"
						/>
						<Button
							v-if="draftPanel.submittable && draftPanel.verb === 'create'"
							variant="subtle"
							label="Create &amp; Submit"
							:disabled="
								draftPanel.applying || !!draftPanel.parked || draftPanelStale
							"
							@click="applyDraft(1)"
						/>
						<!-- A parked draft already became a confirmation card: Cancel draft would record
						     "nothing was saved" while that card stays confirmable. -->
						<Button
							variant="ghost"
							label="Cancel draft"
							:disabled="draftPanel.applying || !!draftPanel.parked"
							@click="discardDraft"
						/>
					</div>
					<!-- A server draft: Create / Save changes is the tool save, Cancel draft is the card's
					     Cancel. No Create & Submit. -->
					<div v-else class="jv-draft-foot">
						<Button
							variant="solid"
							:label="toolFoot.primaryLabel"
							:disabled="toolFoot.primaryDisabled"
							:title="toolFoot.primaryTitle"
							@click="saveToolDraft()"
						/>
						<Button
							variant="ghost"
							label="Cancel draft"
							:disabled="toolFoot.discardDisabled"
							@click="discardToolPanel()"
						/>
					</div>
				</aside>
			</div>
		</transition>
		<DraftPreview
			v-if="previewOpen && summaryState.model"
			:model="cardModel"
			:headline="(summaryState.view && summaryState.view.headline) || ''"
			:disabled="convStreaming || !!(cardModel && cardModel.applying)"
			@close="previewOpen = false"
			@edit="onPreviewEdit"
			@confirm="onPreviewConfirm"
		/>
		<!-- The one Review panel of a server draft card: the read view (the card's own numbers) and,
		     through Edit, the form, in the same place. Create is the card's Create or the form's Save. -->
		<DraftReviewPanel
			v-if="toolReviewModel"
			ref="toolReviewRef"
			:model="toolReviewModel"
			:mode="toolReviewMode"
			:create-label="toolReviewFoot.label"
			:create-disabled="toolReviewFoot.disabled"
			:create-title="toolReviewFoot.title"
			:cancel-disabled="toolReviewFoot.cancelDisabled"
			@close="onReviewClose"
			@create="onReviewCreate"
			@edit="onReviewEdit"
			@done="onReviewDone"
			@cancel="onReviewCancel"
		>
			<template #notices>
				<div v-if="draftPanel && draftPanel.tool">
					<div
						v-for="n in toolNotices"
						:key="n.text"
						:role="n.type === 'error' ? 'alert' : 'status'"
						style="margin-bottom: 10px"
					>
						<Banner :type="n.type" :message="n.text" />
					</div>
				</div>
			</template>
			<template #edit>
				<DraftEditForm
					v-if="draftPanel && draftPanel.tool"
					ref="draftFormEl"
					:model="draftPanel"
					:draft-link="draftLink"
					:palette="paletteVars"
					:link-error="draftLinkError"
					@link-search="onDraftLink"
					@link-blur="closeDraftLink"
					@link-pick="pickDraftLink"
					@link-close="draftLink.open = false"
				>
					<template #error>
						<ActionError
							:error="draftPanel.error"
							:can-report="!!supportOn"
							@report="openActionErrorSupport"
						/>
					</template>
				</DraftEditForm>
			</template>
		</DraftReviewPanel>

		<FileBoxSheetReview
			v-if="fileboxReviewSession"
			:key="fileboxReviewSession.id"
			:session="fileboxReviewSession"
			:onChanged="fileboxReviewChanged"
			:onClosed="closeFileboxReview"
		/>
		<ConnectPhoneDialog v-model="showConnect" />

		<CompactDialog
			v-model="compactDialogOpen"
			:busy-reason="compactBusyReason"
			:submitting="compactSubmitting"
			:initial-hint="compactHintSeed"
			@confirm="runCompact"
		/>

		<!-- What's-new panel (Slice 3b): opened by the version pill and the soft
		     banner via the shared whatsNewOpen ref in noticeGate. -->
		<WhatsNewDialog />

		<!-- Once-per-session "how did this session go?" popup: opened by
		     maybeCheckSessionFeedback below, following the same shared-ref
		     pattern as WhatsNewDialog/noticeGate. -->
		<SessionFeedbackDialog />
		<!-- aerele/jarvis#2191: the bar over text selected in a reply -->
		<SelectionActions
			:root="rootEl"
			selector=".jv-amsg .jv-md-body"
			:actions="selectionActions"
			@action="onSelectionAction"
		/>
		<!-- a selection being read has no button of its own to stop it from -->
		<button
			v-if="speakingId === 'selection'"
			type="button"
			class="jv-readstop"
			@click="reader.stop()"
		>
			<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
				<rect x="6" y="6" width="12" height="12" rx="2" />
			</svg>
			Stop reading
		</button>
		<!-- Periodic business-pulse survey: opened by maybeOpenPulseFeedback,
		     checked once per genuine chat-open event. -->
		<PulseFeedbackDialog />

		<!-- Preview a file the user attached in the composer (before send). Images
		     enlarge, PDFs/others render in-app; loads over the session cookie so a
		     private File just works. Sent-message attachments use the artifact
		     panel above via @open-attachment. -->
		<FilePreview
			v-model="userFilePreviewOpen"
			:fileUrl="userFilePreview.file_url"
			:fileName="userFilePreview.file_name"
		/>
		<!-- SupportCopyPromptDialog now mounts once in AppShell (above the router
		     view), not here - a route change away from Chat used to unmount it
		     mid-prompt and permanently wedge promptSupportCopy()'s module-scope
		     resolver (review finding: the copy-into-ticket feature going silently
		     dead for the rest of the session). Same fix ConfirmDialog already had
		     by living in AppShell from the start. -->
	</div>
</template>

<script setup>
import {
	reactive,
	ref,
	computed,
	h,
	inject,
	markRaw,
	provide,
	onMounted,
	onBeforeUnmount,
	onUnmounted,
	nextTick,
	watch,
	watchEffect,
} from "vue";
import {
	useRoute,
	useRouter,
	onBeforeRouteLeave,
	isNavigationFailure,
	NavigationFailureType,
} from "vue-router";
import { Badge, Button, Dropdown, FeatherIcon } from "frappe-ui";
import ContextRing from "@/components/chat/ContextRing.vue";
import DraftEditForm from "@/components/chat/DraftEditForm.vue";
import DateControl from "@/components/forms/DateControl.vue";
import { DRAFT_DATE_CONTROL } from "@/lib/draftSurface";
import ExportCard from "@/components/chat/ExportCard.vue";
import GotoCard from "@/components/chat/GotoCard.vue";
import GitHubResultCard from "@/components/chat/GitHubResultCard.vue";
import { githubCardsByAssistant } from "@/lib/githubResult";
import {
	connectorRowLabel,
	connectorFailedTitle,
	parsePendingConnectorSummary,
} from "@/lib/connectorActionLabels";
import { connectorFailureCopy } from "@/lib/connectorFailure";
import {
	doneStepLabel,
	plainStepLabel,
	replyStepsLine,
	stepRowsMeta,
	stepTag,
	toolIcon,
} from "@/lib/replySteps";
import { terminalFromRow } from "@/lib/terminalResult";
import ConnectCard from "@/components/chat/ConnectCard.vue";
import { parseConnect } from "@/lib/chatConnect";
import { createGotoCountdown, GOTO_COUNTDOWN_MS, PAUSE } from "@/lib/gotoCountdown";
import { exportSummary } from "@/lib/exportJobs.js";
import ReportScope from "@/components/chat/ReportScope.vue";
import { useConversationActivity } from "@/lib/useConversationActivity";
import { reportToolsByAssistant } from "@/lib/reportScope";
import { toolRowFromResult, upsertToolRow, withLiveToolRows } from "@/lib/liveToolRows";
import { collectDocRefs } from "@/lib/docRefs";
import {
	heldNewestSeq,
	mergeNewestPage,
	needsToolDetail,
	pendingSeedRows,
	prependOlderPage,
	promptRows,
	refreshNames,
	threadCounts,
	withToolDetail,
} from "@/lib/historyPaging";
import { markParked, parkedByCard, parkedNoteFor } from "@/lib/draftParked";
import {
	applyActionPayload,
	draftActionKey,
	draftIsDirty,
	draftSaveOutcome,
	liveDraftMessage,
	markDraftBaseline,
	openPanelFor,
	stampDraftModel,
} from "@/lib/draftSave";
import UsagePill from "@/components/chat/UsagePill.vue";
import GoalPill from "@/components/chat/GoalPill.vue";
import { myUsage, loadMyUsage, takeUsage } from "@/stores/usage";
import CompactDialog from "@/components/chat/CompactDialog.vue";
import { parseCompactCommand, compactOutcome } from "@/lib/compact";
import { isShowCardRequest } from "@/lib/showCardRequest";
import { isDraftRow, liveDraftRow } from "@/lib/liveDraft";
import { tailCard } from "@/lib/tailCard";
import { autoModeView, AUTO_MODE_COPY } from "@/lib/autoMode";
import { isMacroClosingMessage, retryLabel, retryTargetIndex } from "@/lib/retryTarget";
import { isReceiptEcho } from "@/lib/receiptEcho";
import {
	doneCardFor,
	rowCardOf,
	settleAnchorFor,
	settledSlots,
	settledUncovered,
} from "@/lib/doneCard";
import { firstSendPicks } from "@/lib/firstSendPicks";
import {
	CLEAR_HISTORY_CONFIRM,
	clearHistoryFailedNotice,
	clearHistoryOutcome,
} from "@/lib/clearHistory";
import { useAutoModeConsent } from "@/composables/useAutoModeConsent";
import { useConversationExport } from "@/composables/useConversationExport";
import * as api from "@/api";
import * as voice from "@/api/voice";
import { brand, workerWarningMessage } from "@/branding";
import { useAudioRecorder } from "@/composables/useAudioRecorder";
import { useDictationRecorder } from "@/composables/useDictationRecorder";
import { createVoiceDictationStore } from "@/utils/voiceDictationStore";
import { isNearSilent } from "@/utils/voiceSilenceGate";
import {
	promoteNewChatScope,
	planRejectedSend,
	pendingSends,
	injectPendingBubbles,
} from "@/utils/voiceSendGlue";
import {
	createVoiceAudioMirror,
	listOrphanRecordings,
	deleteOrphanRecording,
	LIVE_FRAGMENT_GRACE_MS,
} from "@/utils/voiceAudioMirror";
import { setMacroPrefill } from "@/composables/macroPrefill";
import { pendingChatPrefill, takeChatPrefill } from "@/composables/chatPrefill";
import { agentComposerFill, agentComposerSend } from "@/composables/agentComposer";
import AgentGreeting from "@/components/chat/AgentGreeting.vue";
import AgentSetupCard from "@/components/chat/AgentSetupCard.vue";
import AgentAvatar from "@/pages/agents/components/AgentAvatar.vue";
import { setDashboardPrefill } from "@/composables/dashboardPrefill";
import { useConfirm } from "@/composables/useConfirm";
import { promptSupportCopy } from "@/composables/useSupportCopyPrompt";
import { useSupportStore } from "@/stores/support";
import { formatRecentMessagesForSupport } from "@/lib/supportCopyFormat";
import { supportErrorDraft } from "../../../jarvis/public/js/shared/support_error_draft.mjs";
import {
	supportPillLabel as supportPillLabelFor,
	supportAwaitingPhrase,
	supportAwaitingRoute,
} from "@/lib/supportHeaderPill";
// timezone-safe: naive server datetimes must go through dayjsLocal (site tz)
import { formatDate, formatLocalMs, exactDate, dayLabel, toLocalMs } from "@/utils/datetime";
import { fenceReject, fenceAccept } from "@/utils/eventFence";
import { BOOT_TIMEOUT_MS, withDeadline } from "@/utils/bootDeadline";
import { createEnrichmentPending, ENRICHMENT_CUE_DELAY_MS } from "@/lib/enrichmentPending";
import { currentThreadModel, modelBadgeFor, modelBadgeTitleFor } from "@/utils/modelBadge";
import { renderMarkdown } from "@/markdown";
import { linkifyDocs as linkifyDocsIn } from "@/lib/docLinkify.js";
import { sectionAt, atItems, skillItem, toolItem, doctypeItem } from "@/lib/mentionMenu.js";
import { copyReply } from "@/lib/richCopy";
import { report as reportError } from "@/lib/errorReporter";
import JvChart from "@/charts/JvChart.vue";
import ConnectPhoneDialog from "@/components/ConnectPhoneDialog.vue";
import JarvisMark from "@/components/JarvisMark.vue";
import HolidayMark from "@/components/holiday/HolidayMark.vue";
import WelcomeHero from "@/components/holiday/WelcomeHero.vue";
import HolidayStage from "@/components/holiday/HolidayStage.vue";
import { holidayTouch } from "@/holidayTouch";
import { stageEligible, withFestiveCard } from "@/lib/holidayStage";
import WelcomeStarters from "@/components/chat/WelcomeStarters.vue";
import NewChatLoader from "@/components/NewChatLoader.vue";
import AgentChatLoader from "@/components/AgentChatLoader.vue";
import { useNewChatWarmup } from "@/composables/useNewChatWarmup";
import DraftPreview from "@/components/doc/DraftPreview.vue";
import SafetyConfirm from "@/components/chat/SafetyConfirm.vue";
import ApprovalCard from "@/components/chat/ApprovalCard.vue";
import ApprovalDone from "@/components/chat/ApprovalDone.vue";
import RoutineApprovalCard from "@/components/approvals/RoutineApprovalCard.vue";
import { useRoutineChatCard } from "@/composables/useRoutineChatCard";
import RecordsCard from "@/components/chat/RecordsCard.vue";
import { isRecordsCard } from "@/lib/recordsCardView";
import {
	approvalViewOf,
	approveAllCount,
	carriesOwnButtons,
	doneResultOf,
	failureReasonOf,
	foldStepEvent,
	stepViewOf,
} from "@/lib/approvalCardView";
import DraftReviewPanel from "@/components/chat/DraftReviewPanel.vue";
import ActionError from "@/components/ActionError.vue";
import Banner from "@/components/Banner.vue";
import ChatBanner from "@/components/chat/ChatBanner.vue";
import ReplyError from "@/components/chat/ReplyError.vue";
import { pickBanner, billingBannerKey } from "@/lib/chatBanner";
import { failStreak } from "@/lib/failStreak";
import { toastLifetime, toastRole } from "@/lib/toastLifetime";
import ThreadSkeleton from "@/components/chat/ThreadSkeleton.vue";
import { takeFirstLoad } from "@/lib/bootSplash";
import { useSkeletonGate } from "@/lib/skeletonGate";
import PendingCard from "@/components/PendingCard.vue";
import { listTeammates, signedInByHand } from "@/api/agentsFramework";
import DraftCard from "@/components/chat/DraftCard.vue";
import ReceiptChip from "@/components/ReceiptChip.vue";
import Message from "@/components/chat/Message.vue";
import SelectionActions from "@/components/chat/SelectionActions.vue";
import { cleanQuote, quoteMarkdown } from "@jsshared/reply_quote.mjs";
import ReplyQuote from "@/components/chat/ReplyQuote.vue";
import { createReader } from "@jsshared/read_aloud.mjs";
import {
	newSendRequestId,
	observeDelivery,
	deliveryFailureCopy,
	deliveryTimeoutError,
	DELIVERY_TOAST,
} from "@/lib/sendDelivery.js";
// How long a send, a same-request retry, and a delivery check wait before the
// bubble turns "not confirmed" and says so. The late answer still lands.
const SEND_DEADLINE_MS = 30000;
const CHECK_DEADLINE_MS = 15000;
import StepsBox from "@/components/chat/StepsBox.vue";
import ReplySteps from "@/components/chat/ReplySteps.vue";
import StepDetail from "@/components/chat/StepDetail.vue";
import {
	INFLIGHT_ROW,
	createHeadingLatch,
	isSessionTurn,
	keepLiveRow,
	rowKey,
	isWorkingRow,
	loaderWord,
	withoutBlankLiveRows,
} from "@/lib/liveRow";
import Composer from "@/components/chat/Composer.vue";
import ConnectorLogo from "@/components/settings/ConnectorLogo.vue";
import ComposerPlusMenu from "@/components/chat/ComposerPlusMenu.vue";
import { withSkillToken } from "@/lib/skillToken.js";
import FilePreview from "@/components/FilePreview.vue";
import FileBoxUseAsSource from "@/components/chat/FileBoxUseAsSource.vue";
import DocumentBlocks from "@/components/DocumentBlocks.vue";
import SheetCharts from "@/components/SheetCharts.vue";
import { chartsForSheet, tablePreviewFields } from "@/components/sheetCharts";
import ModelEffortPicker from "@/components/chat/ModelEffortPicker.vue";
import AskCard from "@/components/chat/AskCard.vue";
import SuggestedReplies from "@/components/chat/SuggestedReplies.vue";
import OfferNotNow from "@/components/chat/OfferNotNow.vue";
import PreferenceSuggestionCard from "@/components/chat/PreferenceSuggestionCard.vue";
import PatternFillsNote from "@/components/chat/PatternFillsNote.vue";
import { getPendingSuggestion } from "@/api/preferences";
import { suggestRepliesOn } from "@/lib/suggestRepliesPref";
import FileBoxWaits from "@/components/chat/FileBoxWaits.vue";
import FileBoxSheetReview from "@/components/chat/FileBoxSheetReview.vue";
import { useFileBoxWaits } from "@/composables/useFileBoxWaits";
import ReportRunCards from "@/components/chat/ReportRunCards.vue";
import VersionPill from "@/components/chat/VersionPill.vue";
import UpdateBanner from "@/components/chat/UpdateBanner.vue";
import AnnouncementBanner from "@/components/chat/AnnouncementBanner.vue";
import WhatsNewDialog from "@/components/chat/WhatsNewDialog.vue";
import SessionFeedbackDialog from "@/components/chat/SessionFeedbackDialog.vue";
import PulseFeedbackDialog from "@/components/chat/PulseFeedbackDialog.vue";
import { openSessionFeedback, sessionFeedbackOpen } from "@/lib/sessionFeedbackGate";
import { maybeOpenPulseFeedback } from "@/lib/pulseFeedbackGate";
import { showBanner } from "@/noticeGate";
import { showAnnouncement } from "@/announcementGate";

import {
	holdActive,
	holdText,
	raiseHold,
	clearHold,
	recheck as recheckMaintenance,
} from "@/maintenanceGate";
import { onLlmSwitch } from "@/llmSwitch";
import { parseAsk } from "@/lib/chatAsk";
import { rejectionCopy } from "@/lib/sendRejectionCopy";
import { shouldHideActivityTool, isCustomerFacingTool } from "@/lib/activityTools";
import {
	parseGoto,
	gotoFiredKey,
	claimGotoFire,
	answerBefore,
	builderSeed,
	requestBefore,
	gotoDecision,
	gotoCardCopy,
	gotoPageInfo,
	gotoCountdownCopy,
	hasInteractiveFence,
	focusInsideField,
	modalIsOpen,
	pruneGotoStamps,
} from "@/lib/chatGoto";
import { PAYMENT_CALENDAR_PAGE } from "../../../jarvis/public/js/shared/goto_pages.mjs";
import { normaliseAction } from "@/lib/chatAction";
import { draftBlockError } from "@/lib/chatAction";
import { isSilentRun, shouldStopSpinning, streamingRowIsLive } from "@/lib/silentRun";
import { markMissing } from "@/lib/docFields";
import { makeDraftModelBuilder } from "@/lib/draftModel";
import {
	patternFieldValues,
	patternFieldsPayload,
	withPatternFields as withPatternFieldsOf,
} from "@/lib/draftPatternFields";
import { useDraftLink } from "@/lib/useDraftLink";
import { alignComputedRows, blankComputedColumns, draftValues } from "@/lib/draftApply";
import { applyAutoOpen, markMissingRows } from "@/lib/draftTables";
import { stripBlocks } from "@/lib/chatBlocks";
import { replyBarParts, stampDeltaTime, useClientStamp } from "@/lib/replyBar";
import {
	isUpwardTouch,
	isUpwardWheel,
	needsJumpArrow,
	readerScroll,
	shouldFollowBottom,
} from "@/lib/chatScroll";
import { preConnectStatusLabel } from "@/lib/statusPhrase";
import { createRevealer } from "@/lib/streamReveal";
import { sortPendingCards } from "@/lib/sortPendingCards";
import { anchorFileboxWaits } from "@/lib/fileboxWaitAnchors";
import { reconcilePending } from "@/lib/pendingResync";
import {
	discardedTokens,
	isRecentCard,
	markCardsEarlier,
	typedApprovalHint as hintFor,
} from "@/lib/typedCardReply";
import { proposedLabel } from "@/lib/cardAge";
import { cardOfItem, isToolDraftItem } from "@/lib/toolDraft";
import { draftBadgeText } from "@/lib/draftBadge";
import { draftReceipt, isDraftReceiptRow } from "@/lib/draftReceipt";
import {
	DRAFT_STALE_TEXT,
	cancelToolItem,
	discardFromForm,
	hasParkedDraft as itemsHoldParkedDraft,
	nextPanelStale,
	openToolDraftPanel,
	openToolPreview,
	orphanStackHint,
	receiptReloadNeeded,
	saveToolDraft as saveToolPanel,
	toolDraftCtxMap,
	toolPanelDead,
	toolPanelNotices,
	withBusyKind,
} from "@/lib/toolDraftHost";
import { focusFirstMark, toolPrimaryLabel } from "@/lib/toolDraftPanel";
import {
	TOOL_FORM_POLL_MS,
	closeAsksFirst,
	previewPrimaryDisabled,
	toolFooterState,
	watchCalculatedCells,
} from "@/lib/toolDraftSheet";
import {
	firstEditable,
	openerButton,
	tabWrapTarget,
	toolPanelKeyAction,
} from "@/lib/toolDraftKeys";
import {
	chatSettledReason,
	confirmReplyOutcome,
	confirmationStorageUnavailable,
	dismissReplyOutcome,
	nextStepActedKeys,
	nextStepRefusal,
	receiptRecord,
	shouldHideNextStep,
	thrownCardError,
} from "@/lib/chatCardActions";
import { errMessage, turnErrorInfo } from "@/lib/errors";
import {
	actionErrorCopy,
	causeOf,
	micErrorCopy,
	nextStepOf,
	thrownActionError,
	uploadErrorCopy,
} from "@/lib/chatErrorCopy";
import { __ } from "@/lib/i18n";
import { conversationLoadFailure } from "@/lib/conversationLoadFailure";
import { openChatShare } from "@/composables/useChatSharing";
import ReplyActionRow from "@/components/chat/ReplyActionRow.vue";
import BadReplyCard from "@/components/chat/BadReplyCard.vue";
import { badCardAfterTap } from "@/lib/badReplyCard";
import { relativeTime } from "@/lib/relativeTime";
import { canOpenInDashboards, dashboardOpenRoute } from "@/lib/dashboardOpen";
import {
	dashboardThumbnailTransform,
	isDashboardBuildTurn,
	isDashboardCanvas,
	phaseTickIndex,
	toolBaseName,
} from "@/lib/dashboardBuildCard";
import {
	artifactBuildPhase,
	artifactPhaseList,
	detectArtifactKind,
} from "@/lib/artifactActivityCard";
import { canSelectFileBoxSource } from "@/lib/fileboxSourceOwner";
import {
	activityItems,
	addStep,
	applyToolArgs,
	candidateAfterDelta,
	foldedHead,
	hasSavedModelTools,
	isPreparingSession,
	liveBox,
	SESSION_PREP,
	splitNarration,
	stepsFromTexts,
	turnToolNames,
} from "@/lib/liveTurn";
import { mergeCanvasItems } from "@/lib/canvasMerge";
import { progressStatus, STOP_WHILE_WAITING } from "@/lib/macroRunOutcome";
import { candidateTextFor } from "@/lib/candidateSnap";
import { pickGreeting } from "@/lib/greeting";
import { dashboardForConversation } from "@/api/dashboards";
import {
	checkReady,
	readinessDetailOf,
	needsLlmConnection,
	isLlmApplying,
	isLlmApplyStuck,
	isContainerUnavailable,
	needsNetworkCheck,
	NETWORK_INTENT_URL,
	subscriptionExpiredBanner,
	forgetReady,
} from "@/onboarding/readiness.js";
import {
	subscriptionNotice,
	loadSubscriptionNotice,
	watchSubscriptionNotice,
	expiredModelMap,
} from "@/lib/subscriptionNotice";
import { suspensionNotice, SUSPENDED_FALLBACK } from "@/onboarding/steps.js";
import { billingBanner, suspendedBanner } from "@/account/format.js";
import {
	billingNoticeOf,
	replacedNoticeOf,
	replacedBanner,
	copyNoticeOf,
	copyBanner,
	RECONNECT_INTENT_URL,
} from "@/onboarding/readiness.js";
import { useShellStore } from "@/stores/shell";
import { useJarvisTheme } from "@/theme";
import { displayName } from "@/lib/user";
import {
	agentThread,
	clearAgentThread,
	isAgentThreadOn,
	isRootAgentThread,
	markAgentUnavailable,
	refusalLocksThread,
	syncAgentThread,
} from "@/lib/agentThread";
import { bareToolName, recordLine, stepLabel, stepLabelFor, workingLine } from "@/lib/toolLabels";
import {
	summarize,
	batchFromPreview,
	pendingCardOf,
	verbSentence,
	pendingExpiry,
	plainSummary,
	toolFailureCopy,
} from "@/lib/actionSummary";

import { setupHandoffs } from "@/lib/setupHandoff";
import { isRoutineProposal } from "@/lib/routineProposal";

const session = inject("$session");
const socket = inject("$socket");
// The desktop draws a draft form's Date / Datetime / Time fields with frappe-ui's pickers (#833).
// The shared draft components cannot import them (the phone has none), so the host hands them down.
provide(DRAFT_DATE_CONTROL, markRaw(DateControl));
const route = useRoute();
const router = useRouter();
// A new-agent proposal is answered by the setup dialog, never by the old Confirm card.
const isNewAgentCard = (pa) => {
	const c = pendingCardOf(pa);
	return c?.kind === "agent" && c.action === "create";
};
// Agents made from a setup card in this chat: each stays as one line after its card is gone.
const setupDone = ref([]);
function onNewAgentMade(pa, row) {
	setupDone.value.push(row);
	discardPending(pa);
}
// ?agent_setup=1 opens the setup over the chat. The query goes at once, so a reload does not reopen it.
// It works on every chat route (/ and /c/<id>): the frame is reused between them, so the query is
// watched, not read once.
const agentSetupAuto = ref(0);
watch(
	() => route.query.agent_setup,
	(on) => {
		if (!on) return;
		agentSetupAuto.value++;
		const rest = { ...route.query };
		delete rest.agent_setup;
		router.replace({ name: route.name, params: route.params, query: rest, hash: route.hash });
	},
	{ immediate: true }
);

// Shared shell state (DESIGN-V3 §4): the sidebar/conversation list lives in
// the app shell now; ChatView is the only writer of currentConvId /
// streamingConvId. The global notifier also applies remote sidebar updates;
// useConversationActivity mirrors this view's local lifecycle decisions (#591).
const store = useShellStore();

const currentId = ref(null);
// New-chat warm-up: loader + composer lock while the server warms a fresh chat.
const warmup = useNewChatWarmup(currentId);
const {
	pending: warmupPending,
	showLoader: warmupLoader,
	locked: warmupLocked,
	slow: warmupSlow,
	finishing: warmupFinishing,
	stages: warmupStages,
} = warmup;
// An agent chat is never locked by the warm-up: a message typed early is queued server-side
// and runs once the agent is synced and warm. Plain new chats keep the short lock.
const warmupBlocksSend = computed(() => warmupLocked.value && !agentMode.value);
// Receipt next-step controls are scoped to the conversation view. Declare their
// state with the other view identity state so the synchronous switch fence can
// clear it before any old async continuation settles.
const nextBusyKey = ref("");
const nextStepGone = ref(new Set());
// A conversation id can repeat after A → B → A. Keep a monotonic view identity
// so an old A request cannot write into the later A view.
let chatViewGeneration = 0;
// Messages can stay painted while a different conversation loads. Treat them as
// display-only until an accepted snapshot explicitly stamps this generation.
const directActionViewGeneration = ref(chatViewGeneration);
const hasCurrentMessageSnapshot = computed(
	() => directActionViewGeneration.value === chatViewGeneration
);
function captureChatView(token = "") {
	return {
		generation: chatViewGeneration,
		conversation: currentId.value,
		token,
	};
}
function chatViewIsCurrent(view) {
	return (
		!!view && chatViewGeneration === view.generation && currentId.value === view.conversation
	);
}
function pendingActionIsCurrent(view) {
	return (
		chatViewIsCurrent(view) &&
		(inflightTokens.has(view.token) ||
			pendingActions.value.some(
				(card) => card.token === view.token && card.conversation === view.conversation
			))
	);
}
// A normal Vue watcher can batch A → B → A into no observable change. Count
// the switch synchronously, then let the existing watcher reset state as before.
watch(
	currentId,
	(id, previous) => {
		if (id !== previous) {
			chatViewGeneration++;
			directActionViewGeneration.value = -1;
			// The ordinary watcher can batch A → B → A. Reset confirmation-only
			// state here too, so no old card, busy control, or Done notice reaches
			// the new generation before its load begins.
			pendingActions.value = [];
			inflightTokens.clear();
			approveRunBusyToken.value = null;
			safetySettledTokens.value = new Set();
			safetyUpdateNotice.value = null;
			safetyUpdateQueue.value = [];
			loadingOlder.value = false;
			fileboxWaits.value = [];
			fileboxWaitBusy.value = "";
			fileboxWaitInFlight.clear();
			nextBusyKey.value = "";
			nextStepGone.value = new Set();
			retrying.value = false;
			compactSubmitting.value = false;
			compactDialogOpen.value = false;
			compactHintSeed.value = "";
			toolOpen.value = {};
			// Draft panels, summaries, previews, and their action identity are just
			// as view-scoped as a pending confirmation. Clear them synchronously so
			// an A build or apply response cannot paint B (or a later A view).
			resetDraftActionState();
		}
	},
	{ flush: "sync" }
);
// Remember the open chat per-device so a refresh — or a duplicated tab — restores
// it instead of jumping to whatever sorts first in the sidebar (e.g. a starred
// chat). Also lets a duplicated tab land on the SAME in-progress conversation.
// Also mirrors the selection into the shell store (sidebar active row) — the
// global notifier reads it as "the conversation on screen" on the chat home —
// and clears the sidebar's unread dot for the conversation being opened.
watch(currentId, (id) => {
	store.currentConvId = id;
	if (id) store.clearUnread(id);
	// Phase-0 admission: the queued chip belongs to the conversation we sent
	// from; never carry it into a different chat.
	queuedTurn.value = null;
	confirmedAck.value = false;
	// The context meter's transient state is per-conversation too: a chip, a
	// compacting lock, or a stale token count from the chat we left must never
	// bleed into the one we just opened. Not every currentId change routes
	// through loadConversation() (newChat() does not), so null contextInfo
	// here rather than relying on that reload to do it; whichever load path
	// does run (loadConversation, or loadContext directly) repopulates it off
	// server truth.
	contextInfo.value = null;
	compactedChip.value = false;
	compacting.value = false;
	// History paging (#715 F13): older pages and fetched tool details belong to the
	// chat they were read for.
	historyPaging.value = { conv: null, hasMore: false, before: null, newest: null };
	toolDetails.value = {};
	recentPrompts = [];
	try {
		id
			? localStorage.setItem("jarvis-last-conv", id)
			: localStorage.removeItem("jarvis-last-conv");
	} catch (e) {}
});
const messages = ref([]);
function currentMessageSnapshotIsCurrent(view) {
	return hasCurrentMessageSnapshot.value && chatViewIsCurrent(view);
}
function messageActionIsCurrent(view) {
	return (
		currentMessageSnapshotIsCurrent(view) &&
		!!view?.token &&
		messages.value.some((message) => message.name === view.token)
	);
}
// History paging (#715 F13): `messages` holds the newest page plus any older pages
// the reader scrolled up to (@/lib/historyPaging). `conv` is the chat this state
// was read for: a resync keeps older rows only for that same chat.
const historyPaging = ref({ conv: null, hasMore: false, before: null, newest: null });
const loadingOlder = ref(false);
// Whole input/output of compact tool rows, fetched when the row is expanded.
const toolDetails = ref({});
// The user messages older than the newest page (its recent_prompts), so Up-arrow
// recall reaches a long chat's earlier prompts without loading their pages.
let recentPrompts = [];
const input = ref("");
// Per-conversation composer drafts: switching chats stashes the leaving
// chat's unsent text here and restores the target chat's own draft, so a
// draft never bleeds into another conversation (and is never lost on an
// accidental switch).
const drafts = ref({});
// Up/Down recall of previously sent prompts (shell-style history).
const promptHistory = ref([]);
const histIdx = ref(null);
const histDraft = ref("");
const sending = ref(false);

// ---- once-per-session feedback popup (server decides when it is due) ----
const feedbackEvaluated = new Set(); // message names already checked for the popup
async function maybeCheckSessionFeedback(m) {
	if (!m || m.role !== "assistant" || m.error || m.stopped) return;
	// One-shot guard: a reply already evaluated (belt-and-braces alongside the
	// CDX-3 run:end fence upstream) never re-polls the server.
	if (feedbackEvaluated.has(m.name)) return;
	const view = captureChatView(m.name);
	const feedbackViewIsCurrent = () =>
		chatViewIsCurrent(view) && messages.value.some((row) => row.name === view.token);
	const conv = view.conversation;
	if (!conv) return;
	let due = false;
	try {
		const status = await api.sessionFeedbackStatus(conv);
		due = !!(status && status.due);
	} catch (e) {
		due = false; // offline / error: no popup
	}
	// The user may have switched conversations while this read was in flight.
	// Never surface a popup for a chat no longer on screen, and re-check the
	// guard in case a second run:end for this same reply raced in during the await.
	if (!feedbackViewIsCurrent() || feedbackEvaluated.has(m.name)) return;
	if (due) {
		feedbackEvaluated.add(m.name); // gate this reply exactly once
		openSessionFeedback(conv);
	}
}
const waiting = ref(false);
// Phase-0 admission (chat concurrency): when a send is accepted but QUEUED
// (all in-flight slots taken), the reply hasn't started - we show a "~N ahead"
// chip with a Cancel button instead of the streaming spinner. Cleared when the
// turn is promoted (run:start), cancelled, or errors out.
// { run_id, message_id, position } | null
const queuedTurn = ref(null);
// Transient "Change saved" acknowledgment after a confirm write (SUX-3), shown
// immediately so the card doesn't vanish into silence while the continuation
// turn queues. Auto-clears.
const confirmedAck = ref(false);
let _confirmedAckTimer = null;
const ui = ref({});
// The model picker snapshots ui at mount. When AI-model settings change in the
// settings dialog (a pool save, or a subscription connect/disconnect), the shell
// store bumps llmConfigVersion; re-fetch so the pin reflects the new model list
// without a full page reload. Fields the picker reads (pool_models,
// catalog_models, llm_model, ...) all live on this object, and getChatUiSettings
// is the same call the mount used, so a reassign is safe. Registered here in
// synchronous setup scope (NOT inside onMounted, which is async - a watch created
// after its first await loses the effect scope and would never auto-dispose).
watch(
	() => store.llmConfigVersion,
	async () => {
		const next = await api.getChatUiSettings().catch(() => null);
		if (next) ui.value = next;
	}
);
// Renew-banner copy when the subscription has lapsed; null while entitled.
// The composer is disabled alongside it (no send can succeed while stopped).
const suspendedNotice = ref(null);
// Soft, non-blocking worker warning: worker_warning fires when workers are
// under-provisioned/degraded. The composer stays enabled - canSend must never
// gate on this (see the "never gates canSend" test) - this is a heads-up only,
// not a stop sign. Self-heals: cleared on the next successful retry/send, never
// re-derived from a re-poll (checkReady() is memoized). Null while healthy.
const workersWarnShown = ref(false);
const workersWarnNotice = computed(() =>
	workersWarnShown.value ? workerWarningMessage(brand.agentName) : null
);
// A DIFFERENT not-ready reason (container_provisioning - e.g. the connected LLM
// account itself ran out of quota, or a container is still coming up) - never a
// billing lapse, so it gets its own quiet copy instead of suspendedNotice's "Chat is
// paused" / Renew framing (2026-07-23 trace: a customer who forced their way past
// onboarding's "Continue to Jarvis" while genuinely not ready used to land here to
// dead silence - the real reason existed the whole time, nobody rendered it).
const notReadyNotice = ref("");
// jarvis#885: true when admin's health cron confirmed the serving container is
// dead/unhealthy (chat_readiness "Unavailable" -> reason "container_unavailable").
// Its own flag rather than folding into notReadyNotice: that banner's generic
// "Chat may not work yet" title undersells a dead container as a maybe-slow one,
// so this gets its own outage-framed banner, checked BEFORE the generic one in
// the v-else-if chain below (order pinned the same way noAiConnected is). The
// message body still reads notReadyNotice's text - readinessDetailOf() now
// covers this reason too, so admin's own words are never duplicated.
const containerUnavailable = ref(false);
// Private network: the workspace must re-pass the connection test (readiness reason
// network_check_required). Own flag so the banner can carry a route to the Connect panel; the
// message body is still admin's sentence from notReadyNotice.
const networkCheckRequired = ref(false);
// No AI connected at all (is_ready_for_chat reason "llm_credentials"): the customer
// disconnected their model, or the credential expired. Until now this reason was
// handled by NEITHER the onboarding gate (correctly - see readiness.js) nor any
// banner, so the workspace looked fine and every send failed on arrival. Its own
// flag rather than reusing notReadyNotice: that one carries admin's sentence about a
// container, and this one has its own copy and its own call to action.
const noAiConnected = ref(false);
// jarvis C2: an established workspace's LLM leg is mid-apply for the first time
// (e.g. a model just added in Settings > AI models). A first direct->pool
// transition bounces the container (stop/restart, 10-30s) rather than keeping
// the previous config serving, so this is a quiet heads-up, not a working-chat
// guarantee - no CTA, no composer-disable. See isLlmApplying (readiness.js).
const llmApplying = ref(false);
// jarvis#825: the established-workspace apply llmApplying covered aged past the
// server's soft window without ever converging or failing terminally (fleet-agent
// down, a sync that hangs). Unlike llmApplying this is NOT a quiet heads-up: chat
// genuinely cannot answer, and before #825 it silently bounced the customer to the
// setup wizard. Its own honest banner with a Retry that re-drives the saved config.
const llmApplyStuck = ref(false);
// True while a Retry (resyncLlm) is in flight, so the button shows progress and
// cannot be double-clicked into the server's 180s throttle for no reason.
const retryingApply = ref(false);
// Retry is gated the same as the other admin actions here: resyncLlm hits
// require_jarvis_admin() server-side, so a member gets the state NAMED but no
// button that would only 403 (canRetryApply below drives the copy too).
const canRetryApply = !!(window.is_jarvis_admin || window.is_system_manager);
// Re-drive the saved AI config, then re-read readiness so the banner reflects the
// new state without a page reload. resyncLlm probes admin first (converged ->
// nothing to do) and only re-pushes otherwise, restamping last_sync_requested_at,
// which flips the server reason back to llm_applying: so a successful retry visibly
// swaps this banner for the quiet "Updating your AI configuration" one. All
// outcomes (converged/queued/throttled) resolve the same way - forget the memoized
// verdict and re-derive both flags.
//
// The Desk widget (jarvis/public/js/jarvis_chat/widget/Panel.vue) carries a
// near-identical retryApply for the same stuck-apply state. The two cannot share a
// helper - the widget is plain .mjs served into Desk and cannot import from
// frontend/src (see panel_readiness.mjs's header) - so keep the retry SEMANTICS in
// sync by hand, the same convention readiness.js <-> panel_readiness.mjs already use.
async function retryApply() {
	if (retryingApply.value || !canRetryApply) return;
	retryingApply.value = true;
	try {
		await api.resyncLlm();
	} catch (e) {
		/* fall through to the re-read: a throttle or transient error still resolves
		   by re-checking readiness rather than leaving the banner stale */
	}
	try {
		forgetReady();
		llmApplyStuck.value = await isLlmApplyStuck();
		llmApplying.value = await isLlmApplying();
	} catch (e) {
		/* leave the last known state */
	} finally {
		retryingApply.value = false;
	}
}
// Connecting a model is gated on require_jarvis_admin() server-side. A member who
// cannot reach the AI models pane still gets the banner (their chat IS broken and
// they should know why), just without a button that would only bounce them back to
// General.
const canConnectModel = !!(window.is_jarvis_admin || window.is_system_manager);
// The button above is already role-gated; the COPY needs to be too. The original
// single message ("Connect a model to start chatting again") told a member to do
// something the server would refuse, with the one button that could have routed
// them anywhere already hidden - just a dead-end sentence. A member gets told to
// ask an admin instead; an admin keeps the original actionable wording.
const noAiConnectedMessage = computed(() =>
	canConnectModel
		? "Connect a model to start chatting again"
		: "Ask your administrator to reconnect a model"
);
function goNetworkCheck() {
	// A full load, like the desk banner's link: the wizard re-reads readiness on mount.
	window.location.assign(NETWORK_INTENT_URL);
}
function goConnectModel() {
	store.openSettings("aimodels");
}
// Expired chat-subscription sign-in (jarvis.subscription_health). Shared reading, loaded on mount and
// refetched on the jarvis:subscription_health realtime event (see onMounted / onBeforeUnmount).
let unwatchSubscriptionNotice = () => {};
const subscriptionExpired = computed(() =>
	subscriptionExpiredBanner(subscriptionNotice.expired, canConnectModel, modelOverride.value)
);
// The card and the banner know the upstream, the pool knows account_refs: take the first expired
// account of that upstream. No match opens the pane without the link.
function goReconnectSubscription(upstream) {
	const entry = subscriptionNotice.expired.find((e) => e.upstream === upstream);
	store.openSettings(
		"aimodels",
		entry && entry.account_ref ? { reconnect: entry.account_ref } : null
	);
}
// Billing lifecycle banner. Dismissal is session-only (a ref, not storage): the
// pre-expiry nudge should return on the next visit, since the deadline has not.
const billingNotice = ref({});
// Set by the readiness poll when this site's account moved elsewhere.
const replacedNotice = ref({});
const replacedAlert = computed(() => replacedBanner(replacedNotice.value));
// Set by the readiness poll when this site is a restored copy of another one.
const copyNotice = ref(null);
const copyAlert = computed(() => copyBanner(copyNotice.value));
// Re-verify asks admin to prove this is the registered site (System Manager only,
// matching jarvis.chat.site_pin.reverify). A pass clears the block; a refusal keeps it.
const canReverifySite = !!window.is_system_manager;
const reverifying = ref(false);
const reverifyError = ref("");
async function reverifySite() {
	if (reverifying.value || !canReverifySite) return;
	reverifying.value = true;
	reverifyError.value = "";
	try {
		const res = await api.reverifySite();
		if (
			res &&
			res.proved &&
			!res.blocked &&
			copyNotice.value?.instance_changed &&
			!res.pin_rebound
		) {
			// Proof passed but nothing rebound the agent's pin (an older control plane
			// or a failed rebind): the site would be blocked again, so keep the banner.
			reverifyError.value =
				"This site is verified, but Jarvis could not reconnect it yet. Try again in a minute, or contact support if this keeps happening.";
		} else if (res && res.proved && !res.blocked) {
			forgetReady();
			copyNotice.value = null;
		} else if (res && res.error === "unreachable") {
			reverifyError.value =
				"Could not reach Jarvis to verify this site. Try again in a minute.";
		} else {
			reverifyError.value = "Re-verify did not confirm this site.";
		}
	} catch (e) {
		reverifyError.value = "Could not reach Jarvis to verify this site. Try again in a minute.";
	} finally {
		reverifying.value = false;
	}
}
function goReconnect() {
	// The wizard owns the reconnect flow; land on it rather than duplicating the
	// code-entry screen here. The flag matters: without it the wizard resumes down
	// its own path, and a site whose key was rotated away fails to sign in and
	// lands on a support-only card instead of the reconnect it was sent for.
	window.location.assign(RECONNECT_INTENT_URL);
}
const billingDismissedPhase = ref("");
// Renewing is gated on require_jarvis_admin(), which accepts Jarvis Admin OR
// System Manager - match it, or a System Manager who CAN renew is told to ask
// their admin.
const canRenewPlan = !!(window.is_jarvis_admin || window.is_system_manager);
const billingAlert = computed(() => {
	const b = billingBanner(billingNotice.value, canRenewPlan);
	if (!b || billingDismissedPhase.value === b.phase) return null;
	return b;
});
// The readiness-driven "Chat is paused" banner (suspendedNotice) carries
// ADMIN-framed copy ("Renew to restore access"); split it by audience so a
// member gets an "ask your admin" message and no Renew button, matching
// billingAlert. suspendedNotice stays the raw ref for its truthy-flag readers.
const suspendedBannerView = computed(() =>
	suspendedBanner(suspendedNotice.value || "", canRenewPlan)
);
function dismissBillingAlert() {
	billingDismissedPhase.value = (billingAlert.value && billingAlert.value.phase) || "";
}

// ---- Release-nudge soft banner (Slice 3b) ----------------------------------
// The version pill (header) exposes { getEl, pulse }; the soft banner reaches
// for it to minimise-into-pill on dismiss.
const versionPillRef = ref(null);
// Browser connectivity, for the offline banner (E3). Starts from the browser's own flag.
const online = ref(typeof navigator === "undefined" ? true : navigator.onLine !== false);
const setOnline = () => (online.value = navigator.onLine !== false);
onMounted(() => {
	window.addEventListener("online", setOnline);
	window.addEventListener("offline", setOnline);
});
onBeforeUnmount(() => {
	window.removeEventListener("online", setOnline);
	window.removeEventListener("offline", setOnline);
});
// The one note above the reply box (lib/chatBanner.js has the priority list).
const banner = computed(() =>
	pickBanner({
		offline: !online.value,
		copy: !!copyAlert.value,
		replaced: !!replacedAlert.value,
		hold: holdActive.value,
		suspended: !!suspendedNotice.value,
		[billingBannerKey(billingAlert.value)]: !!billingAlert.value,
		noAi: noAiConnected.value,
		container: containerUnavailable.value,
		network: networkCheckRequired.value,
		subscriptionExpired: !!subscriptionExpired.value,
		workersWarn: !!workersWarnNotice.value,
		notReady: !!notReadyNotice.value,
		llmApplying: llmApplying.value,
		llmApplyStuck: llmApplyStuck.value,
	})
);
// A red-icon banner means the chat can't run: the reply box greys out and nothing can be sent
// (offline excepted, see below).
// Offline is red too, but typing stays allowed: only Send waits (see canSend and send()).
const chatBlocked = computed(() => !!banner.value?.blocks && banner.value.key !== "offline");
// Composer-region alerts that make the chat genuinely UNUSABLE or paused - a
// "please update" nudge on top of one of these is noise, so the soft banner
// yields to them. llmApplyStuck is one of these: its own ref comment says chat
// "genuinely cannot answer" (an aged-out apply, not a still-converging one), so
// the update banner yields to it too. It does NOT yield to the soft,
// chat-still-works heads-ups - workersWarnNotice (a bench low on workers, which
// would otherwise NEVER show the update banner) and llmApplying (a quiet "still
// converging" heads-up): those render above the composer, don't visually
// conflict with the top-of-chat banner, and chat still works under them.
const hasUrgentAlert = computed(
	() =>
		!!(
			// An active upgrade maintenance hold pauses chat too (Stream E), so the
			// release-nudge soft banner yields to the "back shortly" banner.
			(
				holdActive.value ||
				copyAlert.value ||
				replacedAlert.value ||
				billingAlert.value ||
				suspendedNotice.value ||
				noAiConnected.value ||
				containerUnavailable.value ||
				networkCheckRequired.value ||
				llmApplyStuck.value ||
				notReadyNotice.value
			)
		)
);
// The operator announcement banner shares the top-of-chat slot and the same
// suppressors as the update banner (yield to greeting/booting/urgent alerts),
// but WINS the slot when both want it (the update banner yields below via
// `!announcementVisible`) - an operator's fleet-wide notice outranks a version
// nudge. Shows over the welcome screen too.
const announcementVisible = computed(
	() =>
		showAnnouncement.value &&
		!booting.value &&
		!bizGreeting.value.show &&
		!hasUrgentAlert.value
);
// The soft banner shows whenever it's a not-snoozed soft/severe notice AND the
// top-of-chat region is otherwise clear (no greeting/booting) AND no urgent
// alert is competing for attention AND the announcement banner isn't taking the
// slot - it also shows over the welcome screen (the highest-traffic surface),
// which no longer suppresses it. The pill stays regardless.
const updateBannerVisible = computed(
	() =>
		showBanner.value &&
		!bizGreeting.value.show &&
		!booting.value &&
		!hasUrgentAlert.value &&
		!announcementVisible.value
);
// Which builder page started this thread ("dashboards" / "triggers" / ""),
// from get_conversation. A Dashboards build is an ordinary conversation in
// this list; this is the only thing that says its html artifacts are
// dashboards, and it is what gates the "Open in Dashboards" affordance.
const originPage = ref("");
// ...and WHICH conversation that origin was read for. get_conversation answers a
// full round trip after currentId already names the conversation being switched
// to, so the flag alone would still be describing the previous thread while the
// previous thread's cards are on screen. Written together with originPage, only
// when the fetch lands, and compared against currentId at the gate: a switch (or
// a fetch that never lands) fails closed, while a refresh of the conversation
// already open — message:enriched, the resync on every tab focus — invalidates
// nothing.
const originOf = ref("");
// The <Composer> instance. It owns the textarea and auto-grow; this view still
// owns everything around them, so it reaches in for the two things a parent
// legitimately needs: `composerRef.value.el` (the raw textarea, for the caret
// math behind mention insertion and edit-and-resend) and `focusInput()`.
const composerRef = ref(null);
const threadEl = ref(null);
const threadInnerEl = ref(null);
const rootEl = ref(null);
// Jump-to-latest arrow: shown when the thread is scrolled up away from the newest
// message. `pinnedToBottom` tracks whether we should auto-stick to the bottom as
// content grows (streaming replies, late-loading images/charts) — true until the
// user deliberately scrolls up.
const showScrollDown = ref(false);
const pinnedToBottom = ref(true);

// ---- Reusable notifier -----------------------------------------------------
// notify("Deleted", { type: "success" }) drops a lightweight toast that stacks
// bottom-right and auto-dismisses. (The confirm dialog it used to sit beside now
// lives app-wide in composables/useConfirm.js + the shell's ConfirmDialog — call
// confirm() from anywhere.)
const notes = ref([]);
let _noteSeq = 0;
function notify(message, opts = {}) {
	const id = ++_noteSeq;
	notes.value = [
		...notes.value,
		{
			id,
			message,
			type: opts.type || "info",
			title: opts.title || "",
			action: opts.action || null,
		},
	];
	// Plain toasts fade after 5 s; an error toast with an action stays until closed.
	const ttl = toastLifetime({ type: opts.type, action: opts.action, duration: opts.duration });
	if (ttl > 0) setTimeout(() => dismissNote(id), ttl);
	return id;
}
// A toast's button: runs the action, then the toast has done its job.
function runNoteAction(n) {
	dismissNote(n.id);
	n.action?.run?.();
}
function dismissNote(id) {
	notes.value = notes.value.filter((n) => n.id !== id);
}
// Announce to screen readers via the visually-hidden live region. Clears first
// so an identical repeated message (e.g. two "Jarvis replied." in a row) still
// re-announces.
function announceSR(msg) {
	srMessage.value = "";
	nextTick(() => {
		srMessage.value = msg;
	});
}
// Confirm dialog now lives app-wide (composables/useConfirm.js + the single
// <ConfirmDialog> in AppShell) — this view just calls confirm(). Escape/backdrop
// dismissal and rendering are owned by that component.
const { confirm } = useConfirm();
const showConnect = ref(false);

// Support entry point (header icon). Same two-flag model UserMenu's old menu
// entry used - supportOn (usable) vs supportUnconfigured (an operator can still
// set it up, so stay visible and say why rather than vanishing outright); a
// site with support truly off/erroring shows neither and the button is absent.
const supportOn = window.support_available && window.has_support_access;
const supportUnconfigured = window.support_state === "unconfigured" && !!window.has_support_access;
const supportEntryVisible = supportOn || supportUnconfigured;
// Singleton store (stores/support.js) - already kept fresh by the sidebar's
// UserMenu poll timer (always mounted alongside chat), so this view just reads
// it rather than running a second poller.
const supportStore = supportOn ? useSupportStore() : null;

// "Copy this chat into your ticket?" - only asked when there IS a chat to copy
// (an active conversation with visible messages) and the user hasn't already
// answered "don't ask again". Formats the last few turns as plain text; the
// New Ticket page's existing ?body= prefill (query.body -> plainToHtml) does
// the rest, same mechanism a macro/prefill link already uses. The formatting
// itself lives in lib/supportCopyFormat.js (pure, unit-tested on its own).
function recentMessagesForSupport() {
	return formatRecentMessagesForSupport(messages.value, brand.agentName);
}
// Guards the async gap below (a settings fetch, maybe a dialog await) against
// a double-click firing openSupport() twice concurrently: without this, a
// second click could race the first to SupportNew before the first's prompt
// even resolves.
const openSupportInFlight = ref(false);
async function openSupport() {
	if (!supportOn) {
		// Unconfigured-but-visible state (see supportEntryVisible): explain rather
		// than navigate into a route the guard would just bounce back from. Same
		// helper + toast as every other "not set up yet" control in this header.
		explainUnavailable("Support");
		return;
	}
	// This function is the NEW-TICKET action specifically: with a waiting reply
	// the header button opens a menu instead of calling this directly (see
	// supportMenuOptions below), and its "New ticket from this chat" row calls
	// straight into this same function - so openSupport() itself never needs to
	// know which of the two paths got it here.
	if (openSupportInFlight.value) return;
	openSupportInFlight.value = true;
	try {
		const recent = recentMessagesForSupport();
		if (!recent.length) {
			await router.push({ name: "SupportNew" });
			return;
		}
		let copyBody = "";
		// Cached on the support store (fetched once, updated locally on write)
		// rather than a fresh getMySettings() on every click - see setCopyPref.
		const pref = await supportStore.getCopyPref();
		if (pref === "Yes") {
			copyBody = recent.join("\n\n");
		} else if (pref === "No") {
			copyBody = "";
		} else {
			const answer = await promptSupportCopy({ preview: recent.join("\n\n") });
			// Dismissing the prompt (X / Escape / click-away -> "cancel") backs out
			// of opening Support entirely; "No" still files the ticket, just without
			// the chat. Return before the router.push below so a dismiss doesn't
			// silently navigate the user somewhere they were backing out of.
			if (answer === "cancel") return;
			if (answer === "yes") copyBody = recent.join("\n\n");
			if (answer === "dontask") {
				// Don't-ask-again defaults to not copying: a permanent, silent "share my
				// chat" default is the wrong side to fail toward for conversation content
				// that can carry anything the user typed, including things they'd want to
				// choose to include rather than have auto-attached from now on.
				supportStore.setCopyPref("No");
			}
		}
		await router.push({ name: "SupportNew", query: copyBody ? { body: copyBody } : {} });
	} finally {
		openSupportInFlight.value = false;
	}
}

function canReportError(m) {
	const id = currentId.value;
	// During selection, currentId/route can already name the next chat while the
	// old history remains on screen. Never pair those IDs in a support draft.
	if (!supportOn || !id || _shownConvId !== id || (route.params.id && route.params.id !== id))
		return false;
	const row = m?.name && messages.value.find((item) => item.name === m.name);
	return !!(
		row &&
		row.role === "assistant" &&
		row.error &&
		!row.hidden &&
		!row.stopped &&
		!row.streaming &&
		errorInfo(row).code !== "cancelled" &&
		// Only a failure no one on the workspace can fix: the card shows the step for the rest.
		// Three failed tries in a row also earn the button ("This keeps failing").
		(errorInfo(row).support === true || failStreakOf(row) >= 3)
	);
}

async function openErrorSupport(m) {
	if (openSupportInFlight.value || !canReportError(m)) return;
	const row = messages.value.find((item) => item.name === m.name);
	const info = errorInfo(row);
	const conversation = currentId.value;
	openSupportInFlight.value = true;
	try {
		// Support works from the ticket alone, so it carries the server's scrubbed copy of the error
		// and the run id. A failed read still opens the ticket, with the references only.
		let details = null;
		try {
			const res = await api.getErrorReportDetails(conversation, row.name);
			details = res && res.data ? res.data : null;
		} catch {
			details = null;
		}
		const draft = supportErrorDraft({
			code: info.code,
			upstream: info.upstream,
			conversation,
			message: row.name,
			at: row.modified || row.creation,
			details,
		});
		if (!draft) return;
		await router.push({ name: "SupportNew", query: draft });
	} catch {
		notify(__("Could not open Support. Try again."), { type: "error" });
	} finally {
		openSupportInFlight.value = false;
	}
}
// Report error on a failed action card (confirm, run, discard, save): the same ticket
// draft as a failed turn, with the card's failure reference as the message reference.
async function openActionErrorSupport({ reference } = {}) {
	if (openSupportInFlight.value || !supportOn) return;
	openSupportInFlight.value = true;
	try {
		const draft = supportErrorDraft({
			code: "internal",
			conversation: currentId.value,
			message: reference || "",
		});
		if (draft) await router.push({ name: "SupportNew", query: draft });
	} catch {
		notify(__("Could not open Support. Try again."), { type: "error" });
	} finally {
		openSupportInFlight.value = false;
	}
}
// Waiting-reply count pill (header headphones button). awaiting_count is a
// cheap poll-driven number (stores/support.js's refreshAwaiting, already run
// by UserMenu's 60s poll timer - no second poller started here); reading
// zero for a not-yet-primed store is the correct "nothing waiting" default.
// The label/phrase/routing math itself lives in lib/supportHeaderPill.js,
// pure and unit-tested there (the same split lib/supportCopyFormat.js already
// uses for this button's copy-to-ticket formatting) - this view just wires
// the store's numbers through it.
const supportAwaitingCount = computed(() => (supportStore ? supportStore.awaitingCount : 0));
const supportHasAwaiting = computed(() => supportAwaitingCount.value > 0);
const supportPillLabel = computed(() => supportPillLabelFor(supportAwaitingCount.value));
const supportAwaitingPhraseText = computed(() =>
	supportAwaitingPhrase(supportAwaitingCount.value)
);
function goToAwaitingTickets() {
	router.push(supportAwaitingRoute());
}
const supportMenuOptions = computed(() => [
	{
		group: "Support",
		hideLabel: true,
		items: [
			{
				label: "Tickets awaiting reply",
				icon: "life-buoy",
				onClick: goToAwaitingTickets,
				slots: {
					// The raw count, not the "9+"-capped supportPillLabel: this row has
					// room for it, and UserMenu's sibling "Support tickets · N" row
					// already shows the uncapped number, so the two should never disagree.
					suffix: () =>
						h(
							"span",
							{ class: "text-ink-red-4 font-medium tabular-nums" },
							String(supportAwaitingCount.value)
						),
				},
			},
			{
				label: "New ticket from this chat",
				icon: "plus",
				onClick: openSupport,
			},
		],
	},
]);
// This view only READS supportStore.awaitingCount - the 60s poll that keeps
// it fresh belongs to UserMenu.vue (always mounted alongside chat), so no
// second poller starts here. But that poller is on a timer, not a mount
// hook, so the pill's FIRST paint here could be showing a stale/empty count
// for up to 60s. It could also simply be wrong on any load where UserMenu
// isn't mounted at all (collapsed/off-canvas sidebar on phone), not only
// that one case. One extra one-shot refresh on this view's own mount closes
// that gap without adding a second timer. It DOES fire on every normal load
// alongside UserMenu's own immediate call - refreshAwaiting() in
// stores/support.js de-dupes concurrent callers into one request, so this
// never becomes two round trips for the same number. .catch() for the same
// reason as SupportThreadPage's calls: an un-awaited rejection here would
// otherwise be unhandled (the real store already catches its own errors, so
// this is belt-and-braces).
onMounted(() => {
	loadMyUsage();
	store.loadAutoModeSettings();
	if (supportOn) supportStore.refreshAwaiting().catch(() => {});
});
// One-shot "ground on wiki": when armed, the NEXT message carries a
// context.ground_wiki flag so the backend injects relevant wiki page bodies
// into that turn. Cleared after each send (see send()).
const groundNextTurn = ref(false);
// The skill picked in the composer's "+" menu (its skill_name), or "". Folded into the
// NEXT main-composer message as "/skill_name" (send()), then cleared, like a typed one.
const armedSkill = ref("");
const groundSelectionVersion = ref(0);
watch(
	groundNextTurn,
	() => {
		groundSelectionVersion.value++;
	},
	{ flush: "sync" }
);
// Per-chat auto mode (#581). `convAutoMode` mirrors the server's flag for the
// shown chat (get_conversation, or the send response); `autoModeArmed` is the
// local pre-send choice, pre-armed from the account default on an empty chat and
// reset on every chat switch. messageCount ignores the optimistic/failed bubbles
// so the toggle stays editable until the server confirms the first message.
const convAutoMode = ref(0);
const autoModeArmed = ref(false);
// True once the server accepted a first message for the shown chat. The choice is
// made from that moment, although the optimistic bubble keeps its tmp- name until
// the reply starts (which can be a minute on a first session); without this the
// toggle stayed visible and clickable on a chat that can no longer change.
const autoModeDecided = ref(false);
const { ensureAutoModeConsent } = useAutoModeConsent();
const autoView = computed(() => {
	const saved = messages.value.filter(
		(m) => !m.failed && !String(m.name || "").startsWith("tmp-")
	).length;
	return autoModeView({
		messageCount: autoModeDecided.value ? Math.max(1, saved) : saved,
		convAutoMode: convAutoMode.value,
		armed: autoModeArmed.value,
	});
});
const autoModeTitle = computed(() =>
	autoView.value.locked
		? AUTO_MODE_COPY.tipLocked
		: autoView.value.on
		? AUTO_MODE_COPY.tipArmed
		: AUTO_MODE_COPY.tipOff
);
// A chat with no messages and no auto mode starts from the account default;
// anything else starts off.
function resetAutoModeFor(isEmptyChat, serverAutoMode = 0) {
	autoModeDecided.value = false;
	convAutoMode.value = serverAutoMode ? 1 : 0;
	autoModeArmed.value = !!isEmptyChat && !serverAutoMode && !!store.defaultAutoMode;
}
async function onAutoModeClick() {
	const view = captureChatView();
	const v = autoView.value;
	// Locked: a chat in auto mode never turns it off. aria-disabled (not the
	// disabled attribute) keeps the tooltip and colour, so the click is a no-op.
	if (v.locked) return;
	if (v.on) {
		autoModeArmed.value = false;
		return;
	}
	if (!(await ensureAutoModeConsent())) return;
	if (!chatViewIsCurrent(view)) return;
	autoModeArmed.value = true;
}
// The account default can arrive (or change in Settings) after an empty chat
// was already shown; follow it there so "start new chats in auto mode" holds.
watch(
	() => store.defaultAutoMode,
	(v) => {
		if (!convAutoMode.value && autoView.value.visible) autoModeArmed.value = !!v;
	}
);
// Connector-focus pill (composer control, MCP_CONNECTORS_PLAN.md): scopes this
// conversation to ONE connected+enabled connector. Each turn sent with it is
// bound to that connector: the bench refuses every other tool for the turn
// (jarvis.chat.connector_focus). { key, label, preset } | null. Persisted per
// conversation (see connectorFocusStore below) so it survives across turns
// until the user clears it, unlike the one-shot groundNextTurn above.
const connectorFocus = ref(null);
const connectorFocusOptions = ref([]);
const connectorFocusLoaded = ref(false);
// (sidebar collapse machinery, per-conversation ⋯ menu and inline rename
// moved to the app shell — stores/shell.js + components/shell/*, §3.7)
const modelOverride = ref("");
// Reasoning effort for this conversation. "" = inherit Jarvis Settings.
const thinkingOverride = ref("");

// ---- recurring business-note greeting banner ----
// Fires on every third genuinely-new chat (server-counted) while the user has
// no Business voice note and hasn't dismissed it. No conversation of its own,
// no snooze state: the cadence itself IS the "maybe later" - the card just
// comes back on the next multiple-of-three chat. The server owns eligibility;
// this only tracks what to draw for the current mount.
const bizGreeting = ref({ show: false });

// Probe on mount and again after every genuinely-new chat. Never blocks chat:
// a failure just means no card.
async function probeGreeting() {
	try {
		const res = await api.maybeGreet();
		bizGreeting.value = { show: !!res?.show_card };
	} catch (e) {
		/* greeting is never load-bearing */
	}
}

function greetingShowMeWhere() {
	router.push({ path: "/skills", hash: "#business" });
}

// "Maybe later" hides instantly, then records the current cadence tick on the
// server so a refresh can't re-show a card the user just closed. Fire-and-
// forget: if the call fails the worst case is the old behaviour (card back on
// refresh), never a blocked click.
function greetingLater() {
	bizGreeting.value = { ...bizGreeting.value, show: false };
	api.hideGreeting().catch(() => {});
}

async function greetingNeverAsk() {
	bizGreeting.value = { ...bizGreeting.value, show: false };
	try {
		await api.dismissGreeting();
	} catch (e) {
		/* ignore */
	}
}

// ---- settings panel (agent-style console) ----
// The overlay is bound to the SHELL's settingsOpen (D9): the user menu opens
// it from any route via store.openSettings(router); Esc/close write through.
const settingsOpen = computed({
	get: () => store.settingsOpen,
	set: (v) => {
		store.settingsOpen = v;
	},
});
const settingsTab = ref("overview");
// AI models is the ONLY pane that can change the chat-readiness verdict: every
// connect, rotate and disconnect goes through LlmPoolEditor, which only that pane
// renders (SettingsDialog.vue PANES). Closing the dialog is one of the most common
// actions in the app, so remember whether that pane was actually opened during
// this visit rather than paying for a readiness round-trip every time someone
// glances at the theme and closes. Tracked across the whole visit, not read at
// close time, because the customer can disconnect and then navigate to another
// pane before closing.
let aiModelsPaneVisited = false;
const SETTINGS_READINESS_SECTION = "aimodels";
watch(
	() => store.settingsSection,
	(section) => {
		if (store.settingsOpen && section === SETTINGS_READINESS_SECTION) {
			aiModelsPaneVisited = true;
		}
	}
);
watch(
	() => store.settingsOpen,
	async (open) => {
		if (!open) {
			// The AI models pane lives in this dialog, so connecting or disconnecting a
			// model happens while chat is still mounted behind it. The readiness verdict
			// is memoized for the page load, so without dropping it here the composer
			// would stay dead after a reconnect, or stay live after a disconnect until
			// the customer reloaded. Best-effort, exactly like the boot read.
			if (!aiModelsPaneVisited) return;
			aiModelsPaneVisited = false;
			forgetReady();
			try {
				noAiConnected.value = await needsLlmConnection();
			} catch (e) {
				/* leave the last known state */
			}
			// ...and the llm_applying half (jarvis C2): a model add/reconnect in this
			// same pane can flip the workspace into the mid-apply window, and without
			// this the quiet banner only ever appeared after a full page reload, never
			// in the live add-a-model-then-close flow it was built for. Both calls ride
			// the SAME memoized verdict forgetReady() just dropped, so this is still one
			// round trip, not two.
			try {
				llmApplying.value = await isLlmApplying();
			} catch (e) {
				/* leave the last known state */
			}
			// ...and the stuck half (jarvis#825): a model add that never converges
			// can leave this pane on a stuck apply, so re-derive it here too off the
			// same dropped verdict.
			try {
				llmApplyStuck.value = await isLlmApplyStuck();
			} catch (e) {
				/* leave the last known state */
			}
			return;
		}
		// openSettings(section) writes both refs in the same tick, so the section
		// watcher above may not fire for a dialog opened DIRECTLY on AI models (the
		// "Connect a model" banner button does exactly that, and the section is
		// sticky, so it can already hold "aimodels" from a previous visit). Seed the
		// flag from the section the dialog is opening on instead of relying on a
		// change event that may never come.
		aiModelsPaneVisited = store.settingsSection === SETTINGS_READINESS_SECTION;
	}
);
// get_usage reads every message the user has, and only the Usage pane shows a
// number from it here (avgTokensPerMsg), so fetch when that pane is shown, not on
// every Settings open. "billing" is SettingsDialog's legacy alias for Usage.
watch(
	() => store.settingsOpen && ["usage", "billing"].includes(store.settingsSection),
	async (usageShown) => {
		if (!usageShown) return;
		try {
			usage.value = await api.getUsage(currentId.value);
		} catch (e) {
			/* usage stays null → the section shows a dash */
		}
	}
);

// --- Custom skills (Skills settings tab + "/" composer menu) ---
const customSkills = ref([]);

async function loadCustomSkills() {
	try {
		customSkills.value = (await api.listCustomSkills()) || [];
	} catch (e) {
		/* keep prior */
	}
}

// --- Macros (customer-authored prompt sequences run as chained turns) ---
const macros = ref([]);
// (approvals badge → store.refreshApprovalsCount; legacy #hash deep-links →
// router-level redirects, §9)

// The live macro-run banner: { run, conversation, step, total, label, status }.
const macroRun = ref(null);
let _macroDoneTimer = null;

async function loadMacros() {
	try {
		macros.value = (await api.listMacros()) || [];
	} catch (e) {
		/* keep prior */
	}
}

async function stopMacro() {
	const macro = macroRun.value;
	const view = captureChatView(macro?.run || "");
	if (
		!macro ||
		!currentMessageSnapshotIsCurrent(view) ||
		macro.conversation !== view.conversation
	)
		return;
	try {
		await api.stopMacroRun(macro.run);
	} catch (e) {
		/* ignore */
	}
}

// ---- Macro run history dashboard (settings → Macro runs) ----
const MACRO_RUN_PAGE = 30;
const macroRuns = ref([]);
const macroRunStats = ref(null);
const macroRunStatus = ref(""); // "" = all
const macroRunMacro = ref(""); // "" = all macros
const macroRunStart = ref(0);
const macroRunHasMore = ref(false);
const macroRunsLoading = ref(false);
const MACRO_RUN_STATUSES = ["", "running", "completed", "failed", "stopped"];

async function loadMacroRunStats() {
	try {
		macroRunStats.value = await api.macroRunStats();
	} catch (e) {
		/* keep prior */
	}
}
// reset=true starts a fresh page-1 load (also refreshes stats + the macro
// filter options); reset=false appends the next page ("Load more").
async function loadMacroRuns(reset = true) {
	if (macroRunsLoading.value) return;
	macroRunsLoading.value = true;
	if (reset) {
		macroRunStart.value = 0;
		loadMacroRunStats();
		if (!macros.value.length) loadMacros(); // populate the macro filter dropdown
	}
	try {
		const r = await api.listMacroRuns({
			status: macroRunStatus.value,
			macro: macroRunMacro.value,
			limit: MACRO_RUN_PAGE,
			start: macroRunStart.value,
		});
		const rows = (r && r.runs) || [];
		macroRuns.value = reset ? rows : [...macroRuns.value, ...rows];
		macroRunHasMore.value = !!(r && r.has_more);
		macroRunStart.value += rows.length;
	} catch (e) {
		/* keep the last-good list */
	} finally {
		macroRunsLoading.value = false;
	}
}
function setMacroRunStatus(s) {
	macroRunStatus.value = s;
	loadMacroRuns(true);
}
function setMacroRunMacro(e) {
	macroRunMacro.value = e.target.value;
	loadMacroRuns(true);
}

// Row actions -------------------------------------------------------------
async function openRunConversation(run) {
	if (!run.conversation) return;
	settingsOpen.value = false;
	await store.loadConversations();
	await selectConversation(run.conversation);
}
async function rerunFromHistory(run) {
	try {
		const res = await api.runMacro(run.macro);
		const data = (res && res.data) || res || {};
		settingsOpen.value = false;
		await store.loadConversations();
		if (data.conversation) await selectConversation(data.conversation);
		macroRun.value = {
			run: data.macro_run,
			conversation: data.conversation,
			step: 0,
			total: 0,
			label: "",
			status: "running",
		};
	} catch (e) {
		notify(actionErrorCopy("Couldn't run that again", e), { type: "error" });
	}
}
async function stopRunFromHistory(run) {
	try {
		await api.stopMacroRun(run.name);
		run.status = "stopped"; // optimistic patch
		loadMacroRunStats();
	} catch (e) {
		notify(actionErrorCopy("Couldn't stop that run", e), { type: "error" });
	}
}

// Formatters --------------------------------------------------------------
function macroRunBadge(status) {
	return (
		{ completed: "ok", failed: "err", running: "run", queued: "run", stopped: "stop" }[
			status
		] || "stop"
	);
}
function fmtAgo(dt) {
	if (!dt) return "";
	const t = new Date(String(dt).replace(" ", "T")).getTime();
	if (isNaN(t)) return "";
	const s = Math.max(0, Math.floor((Date.now() - t) / 1000));
	if (s < 60) return "just now";
	const m = Math.floor(s / 60);
	if (m < 60) return `${m}m ago`;
	const h = Math.floor(m / 60);
	if (h < 24) return `${h}h ago`;
	const d = Math.floor(h / 24);
	if (d < 7) return `${d}d ago`;
	return new Date(t).toLocaleDateString();
}
function fmtDuration(sec) {
	if (sec == null) return "";
	sec = Math.max(0, Math.round(sec));
	if (sec < 60) return `${sec}s`;
	const m = Math.floor(sec / 60),
		s = sec % 60;
	if (m < 60) return s ? `${m}m ${s}s` : `${m}m`;
	const h = Math.floor(m / 60);
	return `${h}h ${m % 60}m`;
}
// Elapsed for a run that hasn't finished (running/queued) — shows "· 18s".
function macroRunElapsed(run) {
	if (run.duration_s != null || !run.started_at) return fmtDuration(run.duration_s);
	const t = new Date(String(run.started_at).replace(" ", "T")).getTime();
	if (isNaN(t)) return "";
	return fmtDuration((Date.now() - t) / 1000) + " elapsed";
}
// Live-patch an open dashboard from macro:progress / macro:done events.
function patchMacroRunRow(p, done) {
	if (!settingsOpen.value || settingsTab.value !== "macroruns") return;
	const row = macroRuns.value.find((r) => r.name === p.macro_run);
	if (row) {
		if (p.step != null) row.current_step = p.step;
		row.status = done ? p.status || "completed" : progressStatus(p);
	}
	loadMacroRunStats();
}
// Load the dashboard when the user enters the Macro runs tab (fresh each time).
watch(
	() => settingsOpen.value && settingsTab.value === "macroruns",
	(active) => {
		if (active) loadMacroRuns(true);
	}
);
const usage = ref(null); // { estimated, chat_tokens, month_tokens, total_tokens, budget_monthly, month_label }

// ---- chat context meter + Compact (sub-project B) ----
const contextInfo = ref(null); // get_conversation_context payload for the open chat
const compacting = ref(false); // a compaction we started (or one the runtime is doing mid-turn)
const compactedChip = ref(false); // after-chip + pill "Compacted" until the next run:end
const compactDialogOpen = ref(false);
const compactSubmitting = ref(false);
const compactHintSeed = ref("");
const compactBusyReason = computed(() => {
	if (compacting.value) return "Already compacting this chat";
	if (sending.value || waiting.value || currentRunId.value)
		return "A reply is in progress, try again in a moment";
	return "";
});

// Best-effort context refresh for the open chat. The ring stays mounted through
// a compacting/compacted transition (ContextRing only hides on !context.fresh):
// a payload that hasn't been measured yet (fresh:false, e.g. right after
// context:compacted, before the runtime re-measures) must NOT overwrite the
// last fresh snapshot, or the pill would vanish mid-transition instead of
// showing the compacted state.
// `applyCompacting` is true only from the conversation-open path
// (loadConversation): there, a fetch may CLEAR the optimistic lock, since it
// is the authoritative read for a chat that just came on screen. Anywhere
// else a stale, slow GET racing a fresh compact click must not flip a live
// lock back off - such a fetch may only turn compacting ON, never off; the
// run:end / run:error / run:recovering / context:compacted /
// context:compact_failed events (plus the dropped-frame progress guards in
// assistant:delta / tool:start) are the only other clearers.
async function loadContext({ applyCompacting = false } = {}) {
	const view = captureChatView();
	const id = view.conversation;
	if (!id) {
		if (chatViewIsCurrent(view)) contextInfo.value = null;
		return;
	}
	try {
		const c = await api.getConversationContext(id);
		// Stale-response guard (mirrors loadConversation): a slow response for a
		// chat the user has since left must not stamp ITS compacting/context state
		// onto whichever chat is on screen now. The generation also rejects an
		// old A response after A → B → A.
		if (!chatViewIsCurrent(view)) return;
		takeUsage(c);
		if (c && c.fresh) contextInfo.value = c;
		if (applyCompacting) {
			compacting.value = !!(c && c.compacting);
		} else if (c && c.compacting) {
			compacting.value = true;
		}
	} catch {
		/* meter is best-effort */
	}
}

function openCompactDialog(seed = "") {
	compactHintSeed.value = seed;
	compactDialogOpen.value = true;
}

async function runCompact(hint) {
	const view = captureChatView();
	if (!view.conversation) return;
	compactSubmitting.value = true;
	try {
		const res = await api.compactConversation(view.conversation, hint);
		if (!chatViewIsCurrent(view)) return;
		if (!res || !res.ok) {
			{
				const o = compactOutcome(res && res.reason);
				notify(o.text, { type: o.type });
			}
			return;
		}
		compacting.value = true;
		compactedChip.value = false;
		compactHintSeed.value = hint || "";
		compactDialogOpen.value = false;
	} catch (e) {
		if (chatViewIsCurrent(view))
			notify(actionErrorCopy("Couldn't compact this chat", e), { type: "error" });
	} finally {
		if (chatViewIsCurrent(view)) compactSubmitting.value = false;
	}
}

// Compact token count: 1234 → "1.2k", 2_500_000 → "2.5M".
function fmtTokens(n) {
	n = Number(n || 0);
	if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
	if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k";
	return String(n);
}
const usagePct = computed(() => {
	const u = usage.value;
	if (!u || !u.budget_monthly) return 0;
	return Math.min(100, Math.round((u.month_tokens / u.budget_monthly) * 100));
});
// theme: the shared composable (module singleton, src/theme.js) replaces the
// old private palette copy (D34). It also bridges `data-theme` onto <html>
// for frappe-ui; the .jv-dark class + inline paletteVars below keep the jv-*
// scoped styles untouched.
const { theme, effectiveDark, paletteVars, setTheme, toggleTheme } = useJarvisTheme();

// Phase 1: streaming/metrics, live tool activity, file input, mentions, stop
const runStartMs = ref(0);
const nowMs = ref(0); // ticks every 1s while busy → drives the live elapsed timer
const currentRunId = ref(null);
const stoppedRunId = ref(null);
const stoppedMsgIds = ref(new Set()); // assistant rows the user stopped — ignore later (incl. "recovered") events for them
const currentMsgId = ref(null); // in-flight assistant row id (from run:start) — lets Stop pin the reply even before the first token
const errorMeta = ref({}); // { [message_id]: { code, changed_data } } from a live run:error (not persisted; a refresh falls back to classifying the error string)
// Pump streaming (Relay Pump) end-to-end epoch/seq fence (CDX-3 + CDX-12). The pure fence
// logic lives in @/utils/eventFence.js (extracted so it is unit-tested by a real node test
// — see frontend/src/utils/eventFence.test.js).
// The fence is RUN-SCOPED — ONE entry per run_id — and is applied to EVERY pump event type
// (deltas, run:start/recovering/error/end, and ALL tool events incl. jarvis__*). CDX-12:
// the FIRST terminal at the current epoch is accepted on seq equality (it shares the delta
// watermark's seq), and a REPEAT terminal is then rejected one-shot; without this the
// normal terminal was bounced and the run:end UI cleanup never ran (stuck spinner / Stop
// state / duplicate activity block — F3). Legacy events (no pump_epoch) bypass entirely.
const eventFence = ref({}); // { [run_id]: { epoch, seq, terminated } }
function pumpFenceReject(p, isTerminal) {
	return fenceReject(eventFence.value, p, isTerminal);
}
function pumpFenceAccept(p, isTerminal) {
	fenceAccept(eventFence.value, p, isTerminal);
}
// F3 (defensive resync parity): tear down the live streaming-activity block (jv-mark +
// tool tally) + composer/streaming state for a run whose assistant reply is settled, even
// if run:end was never processed (a missed/late terminal). The run:end handler already
// does this on the happy path; this guard makes a settled message ALWAYS collapse the
// orphan activity container so the live DOM matches what a reload renders.
function clearStreamingActivity() {
	waiting.value = false;
	sending.value = false;
	statusPhase.value = null;
	activeTools.value = [];
	currentRunId.value = null;
	store.streamingConvId = null;
	recovering.value = null;
	// review C3: no separate snapCandidateInto needed here — this only runs
	// once settledByFence/settledByRow is already true (the fence terminated
	// or m.streaming is already false), which means the real terminal
	// (run:end/run:error/stopRun) already ran its own snap+flush for this
	// row inside that same synchronous handler, or the row's content is
	// server-authoritative from a reload and about to be replaced anyway.
	flushReveal(); // nothing is streaming anymore, so nothing may stay mid-reveal
}
// Tool events are only meaningful while their run is live. The CDX-3 pump fence
// deliberately lets an epoch-less tool event through, so a straggler or replayed
// tool:start arriving AFTER run:end (which clears activeTools) used to push a
// fresh `running` entry that no tool:end would ever settle. The live activity
// block renders on activeTools.length alone, so the user got an expanded tool row
// with a spinner they never opened, stuck until the next turn. That is the
// intermittent "the tool list is showing on its own".
//
// A tool event is stale when no run is in flight, or when it names a different
// run than the one on screen. An event with no run_id is trusted while a run is
// live, which keeps the legacy epoch-less path working.
function toolEventIsStale(p) {
	if (!currentRunId.value) return true;
	return !!p.run_id && p.run_id !== currentRunId.value;
}
function tearDownActivityIfSettled() {
	const rid = currentRunId.value;
	if (!rid) return;
	const f = eventFence.value[rid];
	const settledByFence = f && f.terminated != null; // a terminal was accepted for this run
	const mid = currentMsgId.value;
	const m = mid ? messages.value.find((x) => x.name === mid) : null;
	const settledByRow = m && m.streaming === false; // the assistant row is no longer streaming
	if (settledByFence || settledByRow) clearStreamingActivity();
}
// SUX-7: a settled reply whose enrichment (canvas/attachments/title) is still running.
// run:end carries enrichment_pending; message:enriched clears it. Drives a subtle
// "finishing…" affordance so a late pop-in is signalled, not silent.
//
// jarvis#681: that affordance is BOUNDED, because message:enriched is one best-effort
// push at the end of a chain of best-effort effects. Any of them stalling (the usage
// poll retries by design, which is exactly what a live credential change produces)
// held the line up for as long as the pump watchdog took to burn the retry budget, and
// forever wherever that cron is not running. A permanent "Finishing…" on a finished
// answer says the reply is incomplete when it is not, so the deadline in
// @/lib/enrichmentPending drops it and resyncs once instead. The tracker owns the
// deadlines; this ref is only what the template reads.
const enrichmentPending = ref(new Set()); // message_ids awaiting message:enriched
const enrichmentTracker = createEnrichmentPending({
	// Enrichment lands in 4-12 s (the usage poll) with nothing to show on a
	// plain answer, so the cue only appears once it is actually stuck.
	showAfterMs: ENRICHMENT_CUE_DELAY_MS,
	onChange: (ids) => {
		enrichmentPending.value = ids;
	},
	// Nothing told us enrichment finished, so pull the conversation once: whatever
	// late canvas / attachments / title DID land still gets rendered, and a reply
	// whose enrichment truly died just loses a label it should never have kept.
	// Freshness-guarded, since the deadline can fire long after the user moved on.
	onExpire: (messageId) => {
		if (!currentId.value || !messages.value.some((m) => m.name === messageId)) return;
		loadConversation(currentId.value);
		// Same idle re-render pass the other two reload sites do: loadConversation
		// runs processMermaid once, but a late re-render can swap a freshly-rendered
		// mermaid node back to raw source, and this catches that race.
		scheduleMermaid(captureChatView(), 300);
	},
});
onUnmounted(() => enrichmentTracker.reset());
const recovering = ref(null); // { message_id, reason } while a turn is parked for background recovery — the composer stays UNLOCKED so the user isn't trapped
const retrying = ref(false); // guards the error-card Retry against a double-enqueue while one is in flight
const srMessage = ref(""); // visually-hidden aria-live text (turn completion / failure) for screen readers
// ── Smooth reveal ───────────────────────────────────────────────────────────
// assistant:delta carries the CUMULATIVE reply, and assigning it straight to the
// row made the text move at whatever rate the socket delivered it: a word, a
// stall, then a paragraph in a single frame. The revealer holds the newest text
// as a target and a frame loop walks the row toward it, absorbing bursts.
// lib/streamReveal.js owns the cursor arithmetic and the snap rules; this owns
// the frame loop and the DOM writes.
const revealer = createRevealer();
let _revealRaf = 0;
function _applyRevealed(id, text) {
	const m = messages.value.find((x) => x.name === id);
	if (m) m.content = text;
	return !!m;
}
// A painted frame costs a full markdown re-parse plus a v-html rewrite of the
// whole message, so painting all 60 frames a second is several times the work the
// old socket-rate rendering did and a long reply visibly stutters. Paint at ~25/s
// instead, and hand tick() the frames that were skipped so the reveal moves at the
// same SPEED with a fraction of the render cost. 40ms is still well inside what
// reads as continuous for text appearing.
const REVEAL_PAINT_MS = 40;
const FRAME_MS = 1000 / 60;
let _lastPaintMs = 0;
function revealFrame() {
	_revealRaf = 0;
	const now = performance.now();
	const dt = now - _lastPaintMs;
	if (dt < REVEAL_PAINT_MS) {
		// Too soon to repaint, but the reveal is not finished: keep the loop alive.
		_revealRaf = requestAnimationFrame(revealFrame);
		return;
	}
	// Frames' worth of catch-up owed since the last paint, so a slow frame (or a
	// throttled tab) does not slow the text down, it just moves further per paint.
	const frames = Math.max(1, Math.round(dt / FRAME_MS));
	_lastPaintMs = now;
	let painted = false;
	for (const id of revealer.pending()) {
		const step = revealer.tick(id, frames);
		if (!step) continue;
		// The row went away (conversation switch, reload). Stop animating into
		// nothing rather than holding the loop open forever.
		if (!_applyRevealed(id, step.text)) revealer.drop(id);
		else painted = true;
	}
	// The reveal is the streamed answer writing itself; it must NOT chase the
	// bottom. Following the reveal dragged the line being read up and off the top
	// of a long answer (the "text keeps moving up" report), in an already-full
	// chat just as much as a fresh one. The answer grows downward instead; only
	// the jump-to-latest arrow is kept honest so the reader can snap to the newest
	// when they choose. The one-time land on the new turn still happens at send.
	if (painted) showScrollDown.value = arrowNeeded();
	if (revealer.pending().length) _revealRaf = requestAnimationFrame(revealFrame);
}
function pumpReveal() {
	if (_revealRaf || !revealer.pending().length) return;
	// Start the clock now: a timestamp left over from the previous reply would
	// otherwise make this burst's first paint either instant or a frame late.
	if (!_lastPaintMs || performance.now() - _lastPaintMs > 1000)
		_lastPaintMs = performance.now() - REVEAL_PAINT_MS;
	_revealRaf = requestAnimationFrame(revealFrame);
}
// Snap one message (or every message) to its full text. Every terminal calls
// this: a cursor still mid-walk when the run settles would truncate the answer.
function flushReveal(id) {
	if (id) {
		const full = revealer.flush(id);
		if (full != null) _applyRevealed(id, full);
		return;
	}
	for (const [mid, full] of revealer.flushAll()) _applyRevealed(mid, full);
	if (_revealRaf) {
		cancelAnimationFrame(_revealRaf);
		_revealRaf = 0;
	}
}
const activeTools = ref([]); // [{ id, name, status }] for the in-flight run
// Live COUNT + current-tool name exclude the agent's built-ins so the tally matches the
// settled accordion (no 3→2 jump); raw activeTools still drives the "is working" gating.
const visibleActiveTools = computed(() =>
	activeTools.value.filter((t) => isCustomerFacingTool(t.name))
);
// Live activity shows ONE tool at a time: the most-recently-started tool that's
// still running, plus a compact count of the ones already finished this turn.
const currentTool = computed(
	() => [...visibleActiveTools.value].reverse().find((t) => t.status === "running") || null
);
// Live step list (T5a, plan .claude/workflow/plans/2026-09-28-live-turn-steps.md):
// the model's own "what I'm doing" sentences (run:step), recorded for the whole
// turn instead of a single replaced line (@/lib/liveTurn's addStep dedupes a
// repeat/grows the last one). `msgId` (T5b) rides alongside `runId` so a
// recovering row (T5a's run:recovering clears currentRunId, by design — no
// run is "live" from the fence's point of view once parked) can still show
// what it already did: stepsFor(m) below falls back to msgId when the runId
// gate misses. Never persisted client-side; a reload reseeds it from the
// server's live_steps (see loadConversation below).
const liveSteps = ref({ runId: null, msgId: null, steps: [] });
// The steps a box should show for row `m` (or the in-flight synthetic row,
// m === null): the current run's own steps while it IS the current run, else
// — only for a real row — whatever was last recorded for THIS message (a
// recovering row, parked after currentRunId was cleared).
function stepsFor(m) {
	if (liveSteps.value.runId && liveSteps.value.runId === currentRunId.value)
		return liveSteps.value.steps;
	if (m && liveSteps.value.msgId === m.name) return liveSteps.value.steps;
	return [];
}
// Narration currently typing into the current step, not yet decided to be a
// step or the answer (splitNarration, @/lib/liveTurn). Tied to the run/msg
// the same way liveSteps is above; run:end below reads the RAW ref (before
// currentRunId is cleared) to snap in a short final answer that never grew
// past a step-candidate sentence.
const liveCandidate = ref({ runId: null, msgId: null, text: "", full: "" });
function candidateFor(m) {
	if (liveCandidate.value.runId && liveCandidate.value.runId === currentRunId.value)
		return liveCandidate.value.text;
	if (m && liveCandidate.value.msgId === m.name) return liveCandidate.value.text;
	return "";
}
// Review C3: a still-typing narration candidate never reached the revealer
// (assistant:delta only ever paces the ANSWER half of splitNarration in), so
// flushReveal(messageId) alone snaps to "" for as long as the shown text
// still looked like a step — the bubble the user watched stream in goes
// blank. Every terminal for a live message (run:end, run:error, stopRun)
// must call this FIRST, before its own flushReveal, so the flush has real
// text to snap to. candidateTextFor (@/lib/candidateSnap) is the pure
// belongs-to-this-message decision; this just applies it and clears the ref
// (a harmless no-op when the candidate already promoted to the answer on the
// last delta — candidateTextFor returns null once there is nothing to feed).
function snapCandidateInto(messageId) {
	const full = candidateTextFor(liveCandidate.value, messageId, currentRunId.value);
	if (full == null) return;
	revealer.receive(messageId, full);
	liveCandidate.value = { runId: null, msgId: null, text: "", full: "" };
}
// The run the server said is creating the chat's agent session (run:status
// "waking", published before run:start): the box shows "Preparing your
// session" for it until anything of the turn shows (sessionTurnFor below).
const sessionPrepWaking = ref(false); // latched for the turn: a flip back to Thinking at run:start is what made the label blink
// One key per turn, shared by the placeholder and the real row (see rowKey), and the
// per-turn heading latch (Preparing -> Thinking -> step, never backwards).
const inflightKey = ref("turn-0");
let _turnCounter = 0;
const rowKeys = {};
const headingLatch = createHeadingLatch();
const threadKey = (m) => rowKey(m, rowKeys, inflightKey.value);
// Tool rows the bench published live (tool:result) for the running reply,
// merged into `transcript` below so the box count, its details and "Reports
// consulted" are right before the answer lands (@/lib/liveToolRows).
const liveToolRows = ref({ msgId: null, rows: [] });
// The order this tab saw the running turn's steps and tool results in, so the
// expanded head can place each step before the tool it led to (activityItems).
let _activityOrd = 0;
const nextActivityOrd = () => ++_activityOrd;
// The turn that just ended, captured at run:end before teardown: its elapsed
// seconds and the tools seen live. The settled head reads its seconds ahead
// of the saved duration (the same span, within rounding) so the number the
// tab showed while the answer streamed never changes when the turn settles
// or the enrichment reload lands, and its tools until that reload brings
// every tool row (flow review F2).
const finishedRun = ref({ msgId: null, seconds: null, tools: [] });
// The run's elapsed seconds on the clock the live box shows (nowMs ticks once a
// second while busy), so the head keeps the number it last showed when the turn
// settles. A turn parked for recovery stops the clock (busy goes false), so its
// late answer reads the real time instead of the frozen one.
function shownRunSeconds() {
	if (!runStartMs.value) return null;
	const now = busy.value && nowMs.value ? nowMs.value : Date.now();
	return (now - runStartMs.value) / 1000;
}
// Turn states past streaming: the model is done writing (get_conversation's
// turn_state for a reply row that has not settled yet).
const RUN_ENDED_STATES = new Set([
	"terminal_observed",
	"finalizing",
	"done",
	"errored",
	"cancelled",
]);
// ── Live status line ────────────────────────────────────────────────────────
// Real progress instead of a blanket "Thinking…": phase transitions come from
// the run's realtime events (run:start → tool:start/end → assistant:delta).
// Faithful by construction: tool phrases derive from the tool NAME plus
// agent's own arg summary (tool_title, e.g. "get_list Sales Invoice") —
// nothing is invented client-side.
const statusPhase = ref(null); // 'model' | 'analyzing' | null
// The words come from workingLine (@/lib/toolLabels): the tool's plain label, with the record
// type when the call names one (BASE-3 moment 1).
function toolPhrase(tool) {
	if (!tool) return "";
	return workingLine(tool.name, { args: tool.args, title: tool.title });
}
// Recovery banner copy: compaction (context overflow, retrying) vs a connection
// hiccup. Both mean "still working, in the background" — not an error.
// Renew CTA → the billing page, the only surface that takes payment.
function goRenew() {
	// A route push, not a full page load: renewal now happens in-SPA, so throwing
	// the customer out to Desk to pay is exactly the trip this page removed. The
	// Renew button only shows for someone who can actually renew.
	router.push({ name: "Billing" });
}
const recoveringLabel = computed(() =>
	recovering.value && recovering.value.reason === "compacting"
		? "That was a big one, reorganizing the conversation and retrying…"
		: "Reconnecting. Your answer will appear here when it's ready."
);
// Failure taxonomy → a plain-language headline + "what you can do" hint. The
// raw string still shows behind "Show details". `code` comes from the live
// run:error event; a refresh (which only has the persisted string)
// reclassifies it. See lib/errors.js turnErrorInfo (#702) - the single,
// tested source for this mapping, shared with errorInfo() below.
// Phase-0 admission (chat concurrency): the ONLY place a Turn's internal state
// name maps to user-facing copy (SUX-8). No raw internal state name
// ("dispatching", "queued", …) ever renders in the UI. `queued` takes a
// position and reads "~N ahead" (approximate, SUX-2).
// Phase-0 WIRES `queued` (the chip) and `cancelled` (cancelQueued toast + the
// turn:cancelled fallback). `dispatching`/`errored`/`done` are defined for the
// full state set but are NOT reached in Phase 0 (run:start jumps straight to the
// pre-existing "Thinking…" UI; reply errors flow through turnErrorInfo
// (lib/errors.js); a done reply renders normally), kept so the mapping is
// complete for WP-1 (SUXI-7).
const TURN_STATE_COPY = {
	queued: (pos) => (pos && pos > 0 ? `Queued, ~${pos} ahead` : "Queued"),
	// SUXF-3: the pump introduces a queued->preparing->ready window (prompt assembly
	// + session bootstrap) between "queued" and the stream. Give it copy so the chip
	// reads "Starting…" instead of freezing on a stale "~N ahead" / going silent.
	preparing: () => "Starting…",
	ready: () => "Starting…",
	dispatching: () => "Starting…",
	cancelled: () => "Cancelled",
	errored: () => "Something went wrong",
	done: () => "",
};
function queuedChipLabel(pos, state) {
	// SUXF-3: once a turn leaves `queued` (preparing/ready/dispatching) the position
	// is meaningless — show "Starting…" so the chip never contradicts what's actually
	// happening while the message is being prepared.
	if (state && TURN_STATE_COPY[state] && state !== "queued") return TURN_STATE_COPY[state]();
	return TURN_STATE_COPY.queued(pos);
}
// #702: {code, headline, hint} for one message's turn error - `turnErrorInfo`
// (lib/errors.js) is the single, tested classifier; this only adds the
// `noChange` flag, which is per-event metadata, not part of the taxonomy.
// Memoised on the inputs that can change the answer: the template reads this
// several times per failed message per render, and classification is a regex
// walk over the (capped) error text.
const errorInfoCache = new Map();
const expiredModels = computed(() => expiredModelMap(subscriptionNotice.expiredModels));
function errorInfo(m) {
	const meta = errorMeta.value[m.name] || {};
	// An admin also learns which subscription upstreams the workspace has, so a stray sign-in-looking
	// error for one it does not use falls back to the plain authentication copy. A member gets null
	// (unknown): the rule's strong signals are specific enough on their own.
	const known = subscriptionNotice.upstreams;
	// Models whose sign-in the site already holds as expired: a generic failure on one of them is
	// that sign-in (CLIProxy's dead-sign-in 503 reaches us as a bare "provider internal error").
	const key = `${m.name}\u0000${m.error}\u0000${meta.code || ""}\u0000${
		meta.changed_data
	}\u0000${m.provider || ""}\u0000${canConnectModel ? 1 : 0}\u0000${
		known ? known.join(",") : "-"
	}\u0000${m.model || ""}\u0000${m.modified || m.creation || ""}\u0000${Object.entries(
		expiredModels.value
	)
		.map(([id, e]) => `${id}:${e.upstream}`)
		.join(",")}`;
	let info = errorInfoCache.get(key);
	if (!info) {
		info = {
			...turnErrorInfo(m.error, meta.code, {
				provider: m.provider,
				admin: canConnectModel,
				subscriptionUpstreams: known || undefined,
				model: m.model,
				expiredModels: expiredModels.value,
				failedAtMs: toLocalMs(m.modified || m.creation) || undefined,
			}),
			noChange: meta.changed_data === false,
		};
		if (errorInfoCache.size > 500) errorInfoCache.clear();
		errorInfoCache.set(key, info);
	}
	return info;
}
// A reply a gateway restart cut off keeps what it had written above the error card, so the
// customer sees how far it got before sending the message again. Every other error hides it.
function keepsPartial(m) {
	return !!m.content && errorInfo(m).code === "restarted";
}
// Live elapsed timer shown next to the status line so a long turn reads as
// "still working" (time ticking) rather than a frozen spinner. Hidden for the
// first few seconds so quick turns don't flash a "0s".
const liveElapsedLabel = computed(() => {
	if (!busy.value || !runStartMs.value || !nowMs.value) return "";
	const s = (nowMs.value - runStartMs.value) / 1000;
	return s >= 3 ? fmtDuration(s) : "";
});
const runMeta = ref({}); // { [message_id]: { ms, tools, names } } — survives reloads
const canvasContent = ref({}); // { `${msgName}::${canvasName}`: srcdoc html (html/svg) | data-url (pdf/image/file) }
const fileboxConversation = ref(false);
const canSelectFileboxSource = computed(() =>
	canSelectFileBoxSource(currentId.value, store.conversations)
);
const pendingFiles = ref([]); // [{ file_url, file_name }] attachments to send
// Per-file upload state. This was a single `uploading` boolean, which could
// only ever say "something is happening somewhere" - no file name, no way to
// show more than one at a time, and no place at all to record a FAILURE (the
// old code caught upload errors and dropped them on the floor).
const uploadingFiles = ref([]); // [{ id, name }] in flight
const failedUploads = ref([]); // [{ id, name, error }] shown until dismissed
let _uploadSeq = 0;
// Identity keys of uploads currently in flight, so re-picking the same file
// while it uploads is a no-op instead of a second copy.
const _inflightKeys = new Set();
// Frappe's own default ceiling (frappe/core/api/file.py::get_max_file_size).
// Checked client-side purely so an oversize file fails with a readable sentence
// instead of a bare 413; the server remains the authority.
const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;
const mention = ref({ open: false, type: "", query: "", start: 0, items: [], index: 0 });
// Tool names for the "Tools available" count + the /tool autocomplete. Seeded
// with the core set as a fallback, then replaced on mount with the live bench
// registry (jarvis.chat.api.list_tools) so it reflects every registered tool
// instead of drifting from a hardcoded list.
const jarvisTools = ref([
	"get_list",
	"get_doc",
	"get_schema",
	"query",
	"run_report",
	"create_doc",
	"update_doc",
	"submit_doc",
	"cancel_doc",
	"amend_doc",
	"delete_doc",
]);

// Shared with the shell via @/lib/user (see the cookie double-decode note there).
const fullName = displayName(session.user);
const firstName = computed(() => fullName.trim().split(/\s+/)[0]);
// The empty-chat greeting. `now` is captured ONCE per mount, not read per render:
// the phrase must not change under the user while they sit on the screen (and a
// session left open past midnight keeping its line is the calmer behaviour).
// lastChatAt is the newest EXISTING conversation's activity — list_conversations
// only returns conversations that already have a message, so the empty one being
// started right now cannot mask a real gap. See lib/greeting.js for the rules.
const _greetingNow = Date.now();
const lastChatAt = computed(() => {
	let newest = null;
	for (const c of store.conversations || []) {
		const t = c && c.last_active_at;
		if (t && (!newest || t > newest)) newest = t;
	}
	return newest;
});
const greeting = computed(() => pickGreeting({ now: _greetingNow, lastChatAt: lastChatAt.value }));

// ---- empty-state history: resume card + synthesised prompt suggestions ----

// Server-cached, model-synthesised starters (jarvis.chat.suggestions). Fetched
// once per mount and best-effort: an empty list simply renders no strip, which is
// the correct look for a workspace with no history yet.
const promptSuggestions = ref([]);
// The starter cards' icon tiles. The old cards had a fixed category per card;
// these are synthesised, so the tint cycles by POSITION instead — same visual
// rhythm, no pretence of knowing the category. Deterministic, so a card keeps
// its colour across re-renders.
const _STARTER_TINTS = [
	{
		bg: "var(--cta-bg)",
		fg: "var(--cta)",
		icon: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="M18 9l-5 5-3-3-4 4"/></svg>',
	},
	{
		bg: "var(--green-bg)",
		fg: "var(--green)",
		icon: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>',
	},
	{
		bg: "var(--amber-bg)",
		fg: "var(--amber)",
		icon: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>',
	},
	{
		bg: "rgba(139,92,246,.12)",
		fg: "#8b5cf6",
		icon: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
	},
];
const starterTint = (i) => _STARTER_TINTS[i % _STARTER_TINTS.length];
// The original static cards, kept as the no-history fallback. A brand-new
// workspace has nothing to synthesise from, and four good defaults are a better
// first impression than a bare screen, and they teach the four things the
// agent can do. Only the copy lives here: colour and icon come from position via
// starterTint, which is exactly where these four cards' own tints came from, so
// the fallback renders pixel-identical to the pre-synthesis design.
const DEFAULT_STARTERS = [
	{
		category: "analyse",
		title: "Analyse data",
		prompt: "Which sales orders are overdue this month?",
	},
	{ category: "action", title: "Take an action", prompt: "Draft a document for me to review" },
	{ category: "search", title: "Search records", prompt: "Search for a customer or contact" },
	{ category: "draft", title: "Draft content", prompt: "Write a follow-up email to a lead" },
];
// What the welcome grid renders: this user's synthesised starters when the
// backend returned any, else the defaults above. Never empty, so the grid always
// has something to show.
const starterCards = computed(() =>
	promptSuggestions.value.length ? promptSuggestions.value : DEFAULT_STARTERS
);
// A card was chosen. Fills the composer, never sends (do-not-regress).
function onWelcomeSuggestion(s) {
	fillInput(s.prompt);
}
api.getPromptSuggestions()
	.then((r) => {
		const list = (r && r.data && r.data.suggestions) || [];
		if (Array.isArray(list))
			promptSuggestions.value = list.filter((s) => s && typeof s.prompt === "string");
	})
	.catch(() => {});
// Empty override = "Auto": the backend falls back to Jarvis Settings.llm_model.
const modelLabel = computed(() => modelOverride.value || "Auto");
const availableModels = computed(
	() => ui.value.subscription_models?.[ui.value.llm_provider] || []
);

// Effort levels the SERVER accepts. Never hard-code these: Jarvis Conversation
// .thinking_override is a Select limited to low/medium/high, and offering a
// level it rejects (agent itself also knows xhigh/max) would fail the save.
const thinkingLevels = computed(() => ui.value.thinking_levels || ["low", "medium", "high"]);
const thinkingLabel = computed(() => thinkingOverride.value || "auto");
// The picker's fallbacks: in an agent thread the agent's own, else the workspace's. The
// model is named as the picker rows name it, without its provider.
const pickerDefaultModel = computed(() => {
	const ref_ = agentMode.value ? agentThread.modelRef : "";
	return ref_ ? ref_.slice(ref_.indexOf("/") + 1) : ui.value.llm_model || "";
});
const pickerDefaultThinking = computed(() =>
	agentMode.value ? agentThread.thinkingLevel || "medium" : ""
);

// The pickable models: the configured LLM pool when present, else the
// provider's subscription allowlist. Deduped on provider+model because a
// subscription pool legitimately holds one row per ACCOUNT, not per model.
//
// The pool rows come FIRST and keep their order, because row 0 is the primary
// the container actually defaults to and the rest are its failover chain. The
// catalog rows appended after them are other models on a provider the customer
// has ALREADY configured: the agent serves a model id the pool spec never named,
// so switching within a provider needs no re-save (`catalog_models`, keyed by the
// same provider id these rows carry). They are marked `extra` so the menu can
// separate "your models" from "also available".
//
// Only the server decides what lands in catalog_models. Never widen this to every
// provider in the catalog: a provider with no credential in the container answers
// model_not_found, which does not fail over, so the turn dies (#498).
const pickableModels = computed(() => {
	const pool = ui.value.pool_models || [];
	if (pool.length) {
		const seen = new Set();
		const out = [];
		for (const r of pool) {
			const key = `${r.provider}/${r.model}`;
			if (seen.has(key)) continue;
			seen.add(key);
			out.push(r);
		}
		const catalog = ui.value.catalog_models || {};
		for (const r of pool) {
			for (const c of catalog[r.provider] || []) {
				const key = `${r.provider}/${c.model}`;
				if (seen.has(key)) continue;
				seen.add(key);
				out.push({
					provider: r.provider,
					model: c.model,
					label: c.label,
					tier: "",
					extra: true,
				});
			}
		}
		return out;
	}
	return availableModels.value.map((m) => ({
		provider: ui.value.llm_provider || "",
		model: m,
		tier: "",
	}));
});

// Show the provider grouping only when the customer actually has a choice.
// A subscription pool stores provider="" on every row, so without this the
// menu would render a "Provider" header above a single blank group.
const showProviders = computed(() => !!ui.value.multi_provider);
const modelsByProvider = computed(() => {
	const groups = new Map();
	for (const r of pickableModels.value) {
		const p = r.provider || ui.value.llm_provider || "default";
		if (!groups.has(p)) groups.set(p, []);
		groups.get(p).push(r);
	}
	return [...groups.entries()].map(([provider, models]) => ({ provider, models }));
});

// Title of the conversation loadConversation() last fetched, straight from
// get_conversation's payload. The recent-list (store.conversations) omits
// zero-message conversations, so a titled-but-empty chat opened via an agent
// run's "Open chat" is NOT in that list - its title is only knowable from the
// fetch. Cleared on the new-chat (no id) path so the welcome still shows there.
const loadedConvTitle = ref("");
// The user agent this chat is bound to, by name, from the same fetch ("" for an ordinary
// chat). Read from the list row first, as the title is, and from the fetch for a chat
// the list omits because it has no message yet.
const loadedUserAgentName = ref("");
const currentUserAgentName = computed(
	() =>
		store.conversations.find((c) => c.name === currentId.value)?.user_agent_name ||
		loadedUserAgentName.value ||
		""
);
// An agent thread (the caller's one chat with an agent): the Agents frame adds the strip and
// the panel, and the controls that would leave the thread are hidden. Normal chats: false.
// currentId is set late in a reload's boot: the URL's chat decides until then, so the header and
// composer already read as the agent's, not as "New chat".
const agentMode = computed(() => isAgentThreadOn(currentId.value || route.params.id));
// An agent thread whose agent the caller can no longer use (unshared): readable, not writable.
const agentLocked = computed(() => agentMode.value && !agentThread.agentRow);
const currentTitle = computed(
	() =>
		store.conversations.find((c) => c.name === currentId.value)?.title ||
		loadedConvTitle.value ||
		"New chat"
);
// The page title: "Agents / <name>" for an agent thread, the chat's title otherwise.
const headerTitle = computed(() =>
	agentMode.value && agentThread.agentName
		? "Agents / " + agentThread.agentName
		: currentTitle.value
);
// An EXISTING conversation (e.g. routed to from an agent run's "Open chat")
// that has a real persisted title - as opposed to a brand-new chat, which is
// either id-less or still titled the backend's literal "New chat" default
// (jarvis/chat/api.py's create_conversation). Zero messages on one of these
// means "not loaded yet" or "titled but empty", never "blank", so showWelcome
// below must not treat it the same as a fresh chat. currentTitle already
// resolves the title from the recent list OR, for a zero-message conversation
// the list omits, from the last loadConversation fetch (loadedConvTitle), so
// reuse it as the single source rather than re-deriving the lookup here.
const isExistingTitledConv = computed(
	() => !!currentId.value && currentTitle.value !== "New chat"
);

// supportOn/supportUnconfigured (the same dual kill-switch router/index.js's
// supportGuard uses) now live once, near openSupport - this file used to
// declare them a second time down here for the composer's own "Get help from
// a human" button, which duplicated the header entry point and has been
// removed.

// STT is UNCONFIGURED specifically — not deliberately off, not a transient CP blip.
// Only that case earns a faded control: the other two would either nag an admin who
// switched voice off on purpose, or turn a self-healing hiccup into a permanent-looking
// misconfiguration. Reading the state (not `!stt_enabled`) also avoids the faded mic
// FLASHING on every page load, since `ui` starts empty and `stt_enabled` is briefly
// undefined — `stt_state` is simply absent until the settings land.
const sttUnconfigured = computed(() => ui.value?.stt_state === "unconfigured");
// The wiki feature is ON but nobody has written a page yet — the one unavailable
// state the user can resolve themselves, so it earns a faded pill + a nudge.
const wikiEmpty = computed(() => ui.value?.wiki_state === "empty");

// One message shape for every not-set-up feature, so the wording cannot drift between
// the surfaces (a user with STT off sees the nudge mic and the composer mic at once).
function explainUnavailable(feature) {
	notify(`${feature} isn't set up on this workspace yet. Ask your administrator.`, {
		type: "info",
	});
}
function explainSttUnavailable() {
	explainUnavailable("Voice dictation");
}

// A FAILED tool call with no assistant turn ahead of it in the thread, keyed by
// message name → the copy to render. The Activity accordion is anchored to an
// assistant message, so a tool row that arrives before any assistant text has
// nowhere to hang and renders NOWHERE — which is exactly the shape an autonomous
// delegate produces when its very first call is refused. Those rows are surfaced
// inline instead; everything else keeps the accordion behaviour untouched. The
// server writes plain, customer-facing text into error.message / error.hint for
// this surface, so both are shown as-is; a refusal written for the model carries
// error.person_message, which is shown instead (toolFailureCopy).
const orphanToolFailures = computed(() => {
	const out = {};
	let cur = null;
	for (const m of messages.value) {
		if (m.role === "user") cur = null;
		else if (m.role === "assistant") cur = m.name;
		else if (m.role === "tool" && !cur && !m.action_outcome && m.tool_status === "error") {
			out[m.name] =
				connectorFailureCopy(
					m,
					_connectorRowArgs(m),
					connectorOptionFor(_connectorRowArgs(m)?.connector)
				) || toolFailureCopy(m.tool_result);
		}
	}
	return out;
});
const visibleMessages = computed(() =>
	messages.value.filter((m) => {
		// Receipt-chip rows (a confirmed / discarded / failed gated write) render
		// inline in the thread; every OTHER role=tool row belongs to the collapsed
		// Activity accordion, not the main thread — except an orphaned FAILURE,
		// which the accordion cannot hold.
		if (m.role === "tool") return !!m.action_outcome || !!orphanToolFailures.value[m.name];
		if (m.role !== "user" && m.role !== "assistant") return false;
		// A blank streaming assistant row is either the live turn's own row —
		// it IS the steps box now (run:start upserts it above; T5b mounts
		// boxViewFor/StepsBox off it directly) — or a STALE one. Before T5a a
		// separate "Working on it…" indicator rendered beside the thread and
		// this row was always hidden while blank, which is why drawing both
		// used to show the assistant logo twice (once blank, once beside the
		// status). Only the stale case still hides: another still-streaming
		// placeholder that is not (or no longer) the turn THIS tab has live —
		// a missed terminal, a different in-flight turn, or a reload landing
		// between runs. A placeholder that has text, an error, or a canvas is
		// a real reply and always renders regardless. So does the row parked for
		// background recovery: its "Finishing in the background" copy renders
		// inside it (overrideFor), and run:recovering clears currentRunId.
		if (
			m.role === "assistant" &&
			m.streaming &&
			!(m.content || "").trim() &&
			!m.error &&
			!(m.canvas && m.canvas.length) &&
			!(currentRunId.value && m.name === currentMsgId.value) &&
			recovering.value?.message_id !== m.name
		)
			return false;
		return true;
	})
);
// Group role=tool messages under the assistant turn they belong to, so each
// answer can show an expandable "Activity" list of the tool calls (with input
// + output) that produced it — agent-style. Tool rows follow their
// assistant placeholder in seq order, so we attach to the most recent
// assistant message and reset on each user message. Both read `transcript`:
// the loaded messages plus the running reply's live tool rows.
const transcript = computed(() => withLiveToolRows(messages.value, liveToolRows.value));
const reportToolsByTurn = computed(() => reportToolsByAssistant(transcript.value));
const githubCardsByTurn = computed(() => githubCardsByAssistant(transcript.value));

const activityByAssistant = computed(() => {
	const map = {};
	let cur = null;
	for (const m of transcript.value) {
		if (m.role === "user") cur = null;
		else if (m.role === "assistant") {
			cur = m.name;
			if (!map[cur]) map[cur] = [];
		}
		// action_outcome rows show inline as chips; no-I/O agent built-ins expand to nothing — skip both.
		else if (m.role === "tool" && cur && !m.action_outcome && !shouldHideActivityTool(m))
			(map[cur] || (map[cur] = [])).push(m);
	}
	return map;
});
// The expanded head of reply `m`: its steps (saved with the reply at
// settlement, or the live ones before the reload brings them) in order with
// its tool rows (activityItems).
function activityDetailsFor(m) {
	const saved = Array.isArray(m.steps) ? m.steps : [];
	const steps = saved.length
		? saved
		: liveSteps.value.msgId === m.name
		? liveSteps.value.steps
		: [];
	return activityItems(steps, activityByAssistant.value[m.name] || []);
}
const activityOpen = ref({});
const toolOpen = ref({});
// Whether replies reveal which tools + skills produced them. When off, the
// chat shows only a generic "Thinking…/Working…" indicator and hides the
// per-reply tool/skill chips. Persisted per device.
// These device prefs now live in the shell store (owned there so the hoisted
// settings dialog's GeneralPane toggle and this view's live gating stay in sync
// same-tab — a pane-local ref could not notify this view). This view only READS
// them (to gate the tool-activity rows); the toggles are driven from GeneralPane
// via store.setActivityDetail / store.toggleNotify. The actual notification
// dispatch on reply-ready no longer lives here — it moved to the app-scoped
// notifier (notify/globalNotifier.js, attached by AppShell) so it also fires
// for background conversations and non-chat routes.
const notifyEnabled = computed(() => store.notifyEnabled);

// Danger zone: wipe every conversation + message (macros/skills untouched). The
// server can retain a live reply or physical-count evidence; clearHistory decides
// the user-safe explanation.
const clearingHistory = ref(false);
async function clearAllHistory() {
	if (
		!(await confirm({
			title: "Delete your chats?",
			message: CLEAR_HISTORY_CONFIRM,
			confirmLabel: "Delete my chats",
			danger: true,
		}))
	)
		return;
	clearingHistory.value = true;
	try {
		const outcome = clearHistoryOutcome(await api.clearChatHistory(), currentId.value);
		if (outcome.notice)
			notify(outcome.notice, {
				type: outcome.failed ? "error" : "info",
				duration: 9000,
			});
		if (outcome.openChatKept) {
			// The open chat was not deleted (it has a live reply, retained physical
			// count evidence, or a delete failure). Leave it as it is and refresh the
			// sidebar.
			settingsOpen.value = false;
			store.loadConversations();
			return;
		}
		messages.value = [];
		originPage.value = "";
		originOf.value = "";
		currentId.value = "";
		settingsOpen.value = false;
		newChat(); // also reloads store.conversations
	} catch (e) {
		// The server deletes chat by chat: some may be gone although the request
		// failed, so say so and show the list as it now is.
		notify(
			[clearHistoryFailedNotice(causeOf(e) || "Couldn't delete your history"), nextStepOf(e)]
				.filter(Boolean)
				.join(" "),
			{ type: "error" }
		);
		store.loadConversations();
	} finally {
		clearingHistory.value = false;
	}
}
// In-flight wording shown while a turn runs (tool-activity hidden). Kept to a
// single neutral "Thinking\u2026" \u2014 no task-describing phrases that could overclaim.
const THINK_WORDS = ["Thinking\u2026"];
const thinkTick = ref(0);
let _thinkTimer = null;
const thinkingWord = computed(() => THINK_WORDS[thinkTick.value % THINK_WORDS.length]);
// Persisted per-reply duration so it survives a refresh (runMeta is
// live-session only), on ONE baseline shared with the live timer (CDX-20).
// The live value (runMeta.ms) is the client-side run:start -> run:end span;
// the persisted value (reply_duration_ms, stamped at settlement) is the
// server-side dispatching_at(run:start) -> settlement span — the SAME
// boundary, so a reloaded reply matches its live reading within network
// tolerance. reply_duration_ms is NULL on legacy (non-pump) rows, which fall
// back to the modified-creation span (creation is NO LONGER rewritten as a
// metric). Feeds the folded head's seconds (foldedHead, boxViewFor) — the
// per-reply tool COUNT moved there too (toolNames.length), so toolCountOf
// (T5c) is gone.
function elapsedOf(m) {
	const live = runMeta.value[m.name] && runMeta.value[m.name].ms;
	if (live) return (live / 1000).toFixed(1);
	if (m.reply_duration_ms != null && m.reply_duration_ms !== "") {
		const d = Number(m.reply_duration_ms) / 1000;
		if (d >= 0 && d < 1800) return d.toFixed(1);
	}
	// Legacy fallback: rows with no persisted duration (pre-pump / legacy transport)
	// use the assistant row's modified-minus-creation span.
	if (m.creation && m.modified) {
		const d =
			(new Date(m.modified.replace(" ", "T")) - new Date(m.creation.replace(" ", "T"))) /
			1000;
		if (d >= 0 && d < 1800) return d.toFixed(1);
	}
	return "";
}
// Per-reply model attribution (jarvis#560). m.model / m.provider are stamped on
// the assistant row at finalize and name the model that ACTUALLY answered, which
// is not always the one the user picked: an unpinned thread keeps the agent's
// failover chain live, so a substitution otherwise leaves no trace anywhere. The
// show/hide rule lives in @/utils/modelBadge (unit-tested there) because a rule
// that hides too eagerly would suppress the whole signal without failing.
const threadModel = computed(() => currentThreadModel(messages.value, modelOverride.value));
function modelBadgeOf(m) {
	return modelBadgeFor(m, threadModel.value);
}
function modelBadgeTitle(m) {
	return modelBadgeTitleFor(m);
}
// Open state falls back to the pref until the user explicitly toggles a turn.
function isActivityOpen(name) {
	return name in activityOpen.value ? activityOpen.value[name] : false;
}
function toggleActivity(name) {
	activityOpen.value = { ...activityOpen.value, [name]: !isActivityOpen(name) };
}
function toggleTool(name) {
	if (!messageActionIsCurrent(captureChatView(name))) return;
	toolOpen.value = { ...toolOpen.value, [name]: !toolOpen.value[name] };
	if (toolOpen.value[name]) loadToolDetail(name);
}
// A history page sends a large tool result compact (#715 F13): the whole input and
// output load the first time its row is expanded, and stay for this chat.
const _toolDetailInflight = new Set();
async function loadToolDetail(name) {
	const view = captureChatView(name);
	const row = transcript.value.find((m) => m.name === name);
	if (
		!messageActionIsCurrent(view) ||
		!needsToolDetail(row, toolDetails.value) ||
		_toolDetailInflight.has(name)
	)
		return;
	const detailViewIsCurrent = () => messageActionIsCurrent(view);
	_toolDetailInflight.add(name);
	try {
		const d = await api.getToolDetail(name);
		if (detailViewIsCurrent() && d && d.name === name)
			toolDetails.value = { ...toolDetails.value, [name]: d };
	} catch (e) {
		if (!detailViewIsCurrent()) return;
		toolOpen.value = { ...toolOpen.value, [name]: false };
		notifyActionError("Couldn't load this step's details", e);
	} finally {
		_toolDetailInflight.delete(name);
	}
}
// A row opened while its turn was live held the whole result; the settle reload
// brings it back compact, so fetch the detail of any row still open.
watch(transcript, (rows) => {
	for (const m of rows) if (toolOpen.value[m.name]) loadToolDetail(m.name);
});
function toolShown(row) {
	return withToolDetail(row, toolDetails.value);
}
function toolLoading(row) {
	return needsToolDetail(row, toolDetails.value);
}
function toolLabel(n) {
	return bareToolName(n || "tool");
}
// Connector tool calls (list_connector_actions, call_connector) otherwise show
// their bare Python name, unlike every other tool's already-readable label.
// list_connector_actions takes no arg worth surfacing, so it gets one fixed
// phrase; call_connector's label is DERIVED from its own tool_args (the
// connector key + action it invoked), resolved against the connectors this
// device already loaded for the @-connector picker (connectorFocusOptions) so
// it reads as "GitHub - search_repositories" rather than the bare key. Never
// throws and never blanks: a parse failure, a stale/unresolved key, or a
// missing arg all fall back to toolLabel's plain name, same as any other tool.
function _connectorRowArgs(t) {
	if (!t || !t.tool_args) return null;
	try {
		// tool_args is a JSON string once persisted, but a still-streaming row
		// (before its first reload) can carry the already-parsed object — same
		// dual shape prettyJson() above guards against.
		const v = typeof t.tool_args === "string" ? JSON.parse(t.tool_args) : t.tool_args;
		return v && typeof v === "object" ? v : null;
	} catch (e) {
		return null;
	}
}
// {key, label, preset, ...} for a connector this device already knows about
// (loaded once onMounted — see loadConnectorFocusOptions), or null when it
// hasn't loaded yet or the key is unrecognised/disabled.
function connectorOptionFor(key) {
	if (!key) return null;
	return connectorFocusOptions.value.find((r) => r.key === key) || null;
}
// "GitHub could not open a pull request in aerele/jarvis" for a connected app, else "<tool> didn't run".
function toolFailTitle(t) {
	const args = toolLabel(t && t.tool_name) === "call_connector" ? _connectorRowArgs(t) : null;
	if (args && (args.connector || args.action)) {
		const known = connectorOptionFor(args.connector);
		return connectorFailedTitle(args, {
			known: { label: args.label || (known && known.label) || "" },
		});
	}
	return `${toolCallLabel(t)} didn't run`;
}

function toolCallLabel(t) {
	const bare = toolLabel(t && t.tool_name);
	if (bare === "list_connector_actions") return "Checked connected apps";
	if (bare === "call_connector") {
		const args = _connectorRowArgs(t);
		const key = args && args.connector;
		const action = args && args.action;
		if (!key && !action) return stepLabel(bare);
		const known = connectorOptionFor(key);
		const label = (args && args.label) || (known && known.label) || "";
		return connectorRowLabel(args, { known: { label } });
	}
	if (bare === "compute") {
		// The one-sentence description the model gave for its code; the code itself
		// stays in the row's args. Falls back to the plain name like any other tool.
		const args = _connectorRowArgs(t);
		const text = args && typeof args.description === "string" ? args.description.trim() : "";
		return text ? text.slice(0, 160) : stepLabelFor(bare, args);
	}
	const rowArgs = _connectorRowArgs(t);
	return recordLine(bare, rowArgs) || stepLabelFor(bare, rowArgs);
}
// The connector preset (for ConnectorLogo) behind a call_connector row, or ""
// for every other tool, or one whose connector this device can't resolve.
function toolCallPreset(t) {
	if (toolLabel(t && t.tool_name) !== "call_connector") return "";
	const args = _connectorRowArgs(t);
	const known = connectorOptionFor(args && args.connector);
	return (known && known.preset) || "";
}
// args/result are stored as JSON strings — pretty-print, and trim very large
// payloads so a 10k-row result doesn't blow up the chat.
function prettyJson(s) {
	if (s == null || s === "") return "";
	let v = s;
	try {
		v = typeof s === "string" ? JSON.parse(s) : s;
	} catch (e) {
		return String(s).slice(0, 4000);
	}
	let out = "";
	try {
		out = JSON.stringify(v, null, 2);
	} catch (e) {
		out = String(s);
	}
	return out.length > 4000 ? out.slice(0, 4000) + "\n… (truncated)" : out;
}
// True only until the initial conversation load finishes — keeps the welcome
// screen from flashing on refresh before the open chat appears.
const booting = ref(true);
// A chat that has an id to open (the URL, or the last one) shows a quiet skeleton while it loads,
// never the welcome hero or a blank column; the first page load shows it at once.
const expectsThread = (() => {
	if (route.params.id) return true;
	try {
		return !!localStorage.getItem("jarvis-last-conv");
	} catch (_e) {
		return false;
	}
})();
const bootSkeleton = useSkeletonGate(() => booting.value, {
	delay: takeFirstLoad() ? 0 : undefined,
});
// Every boot await races a deadline (utils/bootDeadline.js): the composer and send() are gated
// on `booting`, so one never-settling boot request would otherwise lock the composer for good.
// window.__JARVIS_BOOT_TIMEOUT_MS is the e2e override (tests/e2e/chat-bootstrap.spec.js).
let _bootTimedOut = false;
function bootStep(p) {
	return withDeadline(p, window.__JARVIS_BOOT_TIMEOUT_MS || BOOT_TIMEOUT_MS, () => {
		_bootTimedOut = true;
	});
}
const showWelcome = computed(
	() =>
		!booting.value &&
		(!currentId.value || (visibleMessages.value.length === 0 && !isExistingTitledConv.value))
);

// The scene-day stage layout (lib/holidayStage.js): decided from the answer, the phone
// flag and white label, plus whether a hold was showing when this welcome screen opened.
// A hold that starts later does not swap the layout; the stage just settles its scene.
const holdAtWelcomeMount = ref(false);
watch(
	showWelcome,
	(on) => {
		if (on) holdAtWelcomeMount.value = holdActive.value;
	},
	{ immediate: true }
);
const stageOn = computed(() =>
	stageEligible({
		answer: holidayTouch.answer.value,
		phone: store.mobile,
		whiteLabel: brand.isWhitelabeled,
		holdAtMount: holdAtWelcomeMount.value,
	})
);
// The festive greeting card replaces the last starter on the holiday itself (never on a
// lead-up day or a birthday, though both can use the stage).
const welcomeCards = computed(() =>
	stageOn.value
		? withFestiveCard(starterCards.value, holidayTouch.answer.value)
		: starterCards.value
);

// settings/overview derived metrics (all from data we already hold)
const convCount = computed(() => store.conversations.length);
// Paged history (#715 F13): the shown rows on screen plus the ones the server counted
// below the oldest loaded page, so the totals cover the whole chat (as on develop,
// which held every row) while only some pages are loaded.
const threadTotals = computed(() =>
	threadCounts(
		visibleMessages.value,
		historyPaging.value.conv === currentId.value ? historyPaging.value : null
	)
);
const msgCount = computed(() => threadTotals.value.total);
const toolCount = computed(() => jarvisTools.value.length);
const userMsgCount = computed(() => threadTotals.value.user);
const assistantMsgCount = computed(() => threadTotals.value.assistant);
const avgTokensPerMsg = computed(() => {
	const n = msgCount.value;
	if (!usage.value || !n) return "-";
	return fmtTokens(Math.round((usage.value.chat_tokens || 0) / n));
});
const starredCount = computed(() => store.conversations.filter((c) => c.starred).length);
// Recent tool runs and the per-chat tool-call total are NOT published here any
// more. Both used to be read off runMeta, which is stamped on the live run:end
// event and therefore empty for every turn this mount did not itself watch, so
// the settings panes reported zero tool calls over a transcript still rendering
// ten tool cards (#551). They now come from the persisted rows via
// jarvis.chat.api.get_tool_activity / get_usage.chat_tool_calls.
const headerSub = computed(() => {
	const n = msgCount.value;
	const count = n ? `${Math.ceil(n / 2)} message${n > 2 ? "s" : ""}` : "";
	// A chat with one of the user's own agents names it where the line otherwise reads
	// "Your AI Teammate".
	const agent = currentUserAgentName.value;
	if (agent) return count ? `${agent} · ${count}` : agent;
	return count || "Your AI Teammate";
});
const canSend = computed(
	() =>
		!booting.value &&
		// New chat still warming: typing is fine, Send waits for the session.
		!warmupBlocksSend.value &&
		(input.value.trim().length > 0 || pendingFiles.value.length > 0 || !!armedSkill.value) &&
		!sending.value &&
		// A compaction (auto mid-turn, or one we started) must never race a turn
		// writing the same context — Composer has no bare `disabled` prop, so this
		// is the equivalent binding: fold `compacting` into the same gate `sending`
		// already uses.
		!compacting.value &&
		// Suspended: the server rejects every send, so keep the button dead.
		!suspendedNotice.value &&
		// Maintenance hold (Stream E HARD block): the server refuses every send during an
		// upgrade, so disable Send too (the composer is also greyed via :disabled below). This
		// reverses the earlier soft-block (composer-stays-enabled); see readiness.spec.js.
		!holdActive.value &&
		// A red banner above the box: the chat can't run (offline, paused, no AI, container down).
		!chatBlocked.value &&
		// Offline: the text stays in the box and Send waits; there is no outbox.
		online.value &&
		// No model configured: nothing on the other end can answer, so prevent the
		// send rather than reporting the failure after the fact.
		!noAiConnected.value &&
		// A dictation that hasn't landed yet blocks the send inside send() anyway (its words
		// would be dropped). Disable the button too, with the reason on its tooltip: leaving it
		// lit and swallowing the click behind a fading toast is the button lying about what it
		// does — and record→stop→read→record-more is the flow dictation actively encourages.
		// (Enter still routes through send(), which keeps the toast for that path.)
		!voiceSendBlockReason.value
);
const busy = computed(() => sending.value || waiting.value);
// While a reply runs, text in the box can be held for after it (text only: no files, no skill).
const heldMessage = ref(null);
const canSteer = computed(
	() =>
		busy.value &&
		!booting.value &&
		!!currentId.value &&
		input.value.trim().length > 0 &&
		!pendingFiles.value.length &&
		!armedSkill.value &&
		!compacting.value &&
		!suspendedNotice.value &&
		!holdActive.value &&
		!chatBlocked.value &&
		online.value &&
		!noAiConnected.value &&
		!voiceSendBlockReason.value
);
// A parked write's Confirm dispatches a follow-up agent turn (continuation).
// The action:pending card is published MID-TURN (the gate parks inside the
// model's tool callback while the parent reply is still streaming), so a click
// then would run a second turn concurrent with the parent on the same
// conversation. Gate Confirm on the streaming conversation, which stays set for
// the whole run (unlike `waiting`, which clears at the first streamed token);
// the button re-enables the instant the parent turn ends. #223 review.
const convStreaming = computed(() => store.streamingConvId === currentId.value);
// The routine run's approval card in the agent's task chat (routine_task chats only).
const routineChat = useRoutineChatCard(currentId, convStreaming);
const routineCard = routineChat.card;
const routineCardShown = routineChat.shown;

// Inline action blocks the agent emits: a rich ```jarvis-action JSON card (a doc
// create/update confirm, or an email draft), or a simple ```confirm label as a
// fallback. The chat renders them as cards with buttons and strips the raw block
// from the visible prose.
const _ACTION_RE = /```jarvis-action[ \t]*\n([\s\S]*?)```/;
const _CONFIRM_RE = /```confirm[ \t]*\n([\s\S]*?)```/;
// Interactive clarifying questions: the agent emits a ```jarvis-ask JSON block
// (a list of questions, each single/multi/yesno with up to a few options); the
// chat renders it as option cards with one Submit (<AskCard>), and strips the
// raw block. Parsing lives in @/lib/chatAsk so every surface agrees.
// A ```jarvis-cards block: a list of record cards the chat renders as a
// horizontally-scrollable card strip instead of a wide Markdown table.
const _CARDS_RE = /```jarvis-cards[ \t]*\n([\s\S]*?)```/;
// The agent declares which skill(s) it used to shape a reply in a ```jarvis-skill
// block; the chat shows a small chip and strips the raw block.
const _SKILL_RE = /```jarvis-skill[ \t]*\n([\s\S]*?)```/;
// A ```jarvis-macro block: the agent proposes a reusable macro (name +
// description + ordered steps); the chat renders a "Save as macro" card that
// opens the macro editor pre-filled, and strips the raw JSON from the prose.
const _MACRO_RE = /```jarvis-macro[ \t]*\n([\s\S]*?)```/;
// A ```jarvis-chart block: a high-level chart spec the chat renders inline with
// ECharts (themed by chartTheme; the agent never sends raw ECharts options).
const _CHART_RE = /```jarvis-chart[ \t]*\n([\s\S]*?)```/g;
const _CHART_TYPES = new Set([
	"bar",
	"line",
	"area",
	"pie",
	"donut",
	"scatter",
	"bubble",
	"heatmap",
	"boxplot",
	"radar",
	"funnel",
	"gauge",
]);
// The agent keeps emitting ```mermaid xychart-beta for DATA charts instead of
// jarvis-chart. Mermaid renders xychart unstyled and crams the axis labels, so
// we intercept those blocks, parse the fixed xychart-beta grammar into a
// jarvis-chart spec, and render them through the themed ECharts path instead.
const _XYCHART_RE = /```mermaid[ \t]*\n([\s\S]*?)```/g;
function _xySplit(s) {
	const out = [];
	const re = /"([^"]*)"|'([^']*)'|([^,]+)/g;
	let m;
	while ((m = re.exec(s))) {
		const v = (m[1] ?? m[2] ?? m[3] ?? "").trim().replace(/^["']|["']$/g, "");
		if (v) out.push(v);
	}
	return out;
}
function parseXychart(body) {
	const text = String(body || "");
	if (!/^\s*xychart-beta\b/.test(text)) return null;
	const horizontal = /xychart-beta[ \t]+horizontal\b/.test(text);
	const tM = text.match(/title[ \t]+"([^"]*)"/);
	const yM = text.match(/y-axis[ \t]+"([^"]*)"/);
	const yLabel = yM ? yM[1].trim() : undefined;
	let x = [];
	const xM = text.match(/x-axis[ \t]+\[([^\]]*)\]/);
	if (xM) x = _xySplit(xM[1]);
	const series = [];
	let anyBar = false;
	const re = /\b(bar|line)[ \t]+(?:"([^"]*)"[ \t]+)?\[([^\]]*)\]/g;
	let m;
	while ((m = re.exec(text))) {
		const data = _xySplit(m[3])
			.map(Number)
			.filter((n) => !Number.isNaN(n));
		if (!data.length) continue;
		if (m[1] === "bar") anyBar = true;
		series.push({ name: m[2] || yLabel || "Value", data });
	}
	if (!series.length) return null;
	const spec = { type: anyBar ? "bar" : "line", x, series };
	if (tM) spec.title = tM[1].trim();
	if (horizontal) spec.options = { horizontal: true };
	return spec;
}
// Moved to lib/chatBlocks.js so the streaming rule (hold an unterminated block
// instead of letting marked render it as raw JSON) is unit-testable.
const _skillUsedCache = new Map();
function skillsUsedOf(m) {
	const content = (m && m.content) || "";
	if (!content.includes("jarvis-skill")) return [];
	if (_skillUsedCache.has(content)) return _skillUsedCache.get(content);
	let names = [];
	const mt = content.match(_SKILL_RE);
	if (mt) {
		names = mt[1]
			.split(/[\n,]+/)
			.map((s) => s.trim().replace(/^[-*]\s*/, ""))
			.filter(Boolean)
			.map((s) => s.replace(/^custom-/, "")) // hide the internal prefix
			.slice(0, 6);
		names = [...new Set(names)];
	}
	_skillUsedCache.set(content, names);
	return names;
}
const _cardsCache = new Map();
function cardsOf(m) {
	const content = (m && m.content) || "";
	if (!content.includes("jarvis-cards")) return null;
	if (_cardsCache.has(content)) return _cardsCache.get(content);
	let res = null;
	const mt = content.match(_CARDS_RE);
	if (mt) {
		try {
			const a = JSON.parse(mt[1].trim());
			const list = Array.isArray(a) ? a : a && a.cards;
			if (Array.isArray(list)) {
				const cards = list
					.slice(0, 60)
					.map((c) => ({
						title: String(c.title || c.name || "").trim(),
						subtitle: String(c.subtitle || "").trim(),
						doctype: String(c.doctype || "").trim(),
						name: String(c.name || "").trim(),
						fields: Array.isArray(c.fields)
							? c.fields.slice(0, 12).map((f) => ({
									label: String(f.label || ""),
									value: String(f.value != null ? f.value : ""),
							  }))
							: [],
					}))
					.filter((c) => c.title || c.fields.length);
				if (cards.length) res = { title: String((a && a.title) || ""), cards };
			}
		} catch (e) {
			res = null;
		}
	}
	_cardsCache.set(content, res);
	return res;
}
// Card-strip pagination: past a page of cards the horizontal scroll loses your
// place, so long lists page instead (‹ 1–6 of 50 ›). Page index per message.
const CARD_PAGE_SIZE = 6;
const cardPage = ref({}); // message name -> 0-based page
function cardPageOf(m) {
	return cardPage.value[m.name] || 0;
}
function pagedCards(m) {
	const cs = cardsOf(m);
	if (!cs) return [];
	const p = cardPageOf(m);
	return cs.cards.slice(p * CARD_PAGE_SIZE, (p + 1) * CARD_PAGE_SIZE);
}
function stepCardPage(m, dir) {
	if (!messageActionIsCurrent(captureChatView(m?.name || ""))) return;
	const cs = cardsOf(m);
	if (!cs) return;
	const last = Math.max(0, Math.ceil(cs.cards.length / CARD_PAGE_SIZE) - 1);
	const next = Math.min(last, Math.max(0, cardPageOf(m) + dir));
	cardPage.value = { ...cardPage.value, [m.name]: next };
}
const _macroCardCache = new Map();
// "Save as macro" — the macro editor now lives on /macros, so these stash a
// draft (via macroPrefill) and navigate there; MacrosView opens it pre-filled.
const canSaveAsMacro = computed(
	() =>
		hasCurrentMessageSnapshot.value &&
		!!currentId.value &&
		messages.value.some(
			(m) => m.role === "user" && m.content && !m.content.startsWith("▶ Running macro")
		)
);
// The macro takes every eligible prompt in the chat. With paged history (#715 F13)
// the rows on screen may be only the newest pages, so it reads the whole thread
// first (the unpaged get_conversation, owner-gated like every read of it).
async function saveConversationAsMacro() {
	const view = captureChatView();
	if (!view.conversation || !currentMessageSnapshotIsCurrent(view)) return;
	const id = view.conversation;
	let rows = messages.value;
	if (id && (historyPaging.value.conv !== id || historyPaging.value.hasMore)) {
		try {
			const d = await api.getWholeConversation(id);
			if (!currentMessageSnapshotIsCurrent(view)) return;
			rows = d?.messages || [];
		} catch (e) {
			notifyActionError("Couldn't read this chat", e);
			return;
		}
	}
	const steps = rows
		.filter((m) => m.role === "user" && m.content && !m.content.startsWith("▶ Running macro"))
		.map((m) => ({ label: "", prompt: m.content }));
	if (!steps.length || !currentMessageSnapshotIsCurrent(view)) return;
	setMacroPrefill({
		macro_name:
			currentTitle.value && currentTitle.value !== "New chat" ? currentTitle.value : "",
		steps,
	});
	router.push("/macros/new");
}
// An agent-proposed ```jarvis-macro card's "Save as macro" button.
function openMacroFromCard(card, messageId) {
	const view = captureChatView(messageId || "");
	if (!messageActionIsCurrent(view)) return;
	setMacroPrefill({
		macro_name: card.name || "",
		description: card.description || "",
		steps: (card.steps || []).map((s) => ({ label: s.label || "", prompt: s.prompt || "" })),
	});
	router.push("/macros/new");
}

// ── Create menu (header): Save as macro | Create a trigger ───────────────────
// Groups the two things you can make from a chat. "Save as macro" reuses
// saveConversationAsMacro (routes to the /macros editor, prefilled). "Create a
// trigger" arms triggerMode: every send then carries {page:"triggers"} so the
// agent stays in trigger-building mode across the whole Q&A (the same priming
// the Triggers page's Create-with-chat pane uses), and the gated create it
// proposes surfaces as the existing action:pending Approve card. Cleared on New
// chat / conversation switch / dismiss.
const { downloadMenuOption } = useConversationExport(() => currentId.value);
const triggerMode = ref(false);
// While building a trigger the composer placeholder becomes a faded example (the
// "Ask Jarvis" style) instead of a chip list, and a small marker sits above it.
const TRIGGER_PLACEHOLDER = "e.g. Warn me when a Sales Invoice over 1 lakh is submitted";
const composerPlaceholder = computed(() =>
	agentLocked.value
		? "You can no longer use this agent."
		: booting.value
		? "Loading conversation…"
		: agentMode.value && (warmupLoader.value || warmupPending.value)
		? "Getting ready… send now, it goes first"
		: warmupLocked.value
		? "Getting ready… you can start typing"
		: compacting.value
		? "Compacting this chat, try again in a moment"
		: triggerMode.value
		? TRIGGER_PLACEHOLDER
		: agentMode.value && agentThread.agentName
		? `Ask ${agentThread.agentName}…` // agent thread: the agent's name, not the brand
		: `Ask ${brand.agentName}`
);
function onCreateMacro() {
	saveConversationAsMacro();
}
function startTriggerCreation() {
	triggerMode.value = true;
	nextTick(() => composerRef.value?.focusInput?.());
}
// The header's one More menu (chat revamp, option C): everything the header used to spread over
// five buttons. Every row keeps its old handler. Plain frappe-ui, so the teleported menu needs no
// palette rebind.
// Whether this chat can be shared: the More menu's Share row and the reply row's Share icon.
const canShareChat = computed(
	() =>
		!agentMode.value &&
		store.conversations.some(
			(c) => c.name === currentId.value && !c.file_box && c.origin_page !== "dashboards"
		)
);
const moreMenuOptions = computed(() => {
	const canShare = canShareChat.value;
	const support = supportHasAwaiting.value
		? supportMenuOptions.value[0].items
		: [
				{
					label: "Support",
					icon: "life-buoy",
					description: supportUnconfigured
						? "Not set up on this workspace yet"
						: undefined,
					onClick: openSupport,
				},
		  ];
	return [
		{
			group: "Chat",
			hideLabel: true,
			items: [
				{
					label: "Save as macro",
					icon: "layers",
					description: "Reuse these prompts on demand",
					condition: () => canSaveAsMacro.value,
					onClick: onCreateMacro,
				},
				{
					label: "Create a trigger",
					icon: "git-branch",
					description: "Runs by itself on a record event",
					onClick: startTriggerCreation,
				},
				{
					label: __("Share…"),
					key: "share",
					condition: () => canShare,
					onClick: () => openChatShare(currentId.value, loadedConvTitle.value),
				},
				downloadMenuOption.value,
			],
		},
		{
			group: "More",
			hideLabel: true,
			items: [
				{
					label: "Connect phone",
					icon: "smartphone",
					onClick: () => (showConnect.value = true),
				},
				...(supportEntryVisible ? support : []),
				{
					label: "Change theme",
					icon: effectiveDark.value ? "sun" : "moon",
					onClick: toggleTheme,
				},
				{
					label: "Open ERPNext Desk in a new tab",
					icon: "external-link",
					onClick: openErpDesk,
				},
			],
		},
	];
});

function macroCardOf(m) {
	const content = (m && m.content) || "";
	if (!content.includes("jarvis-macro")) return null;
	if (_macroCardCache.has(content)) return _macroCardCache.get(content);
	let res = null;
	const mt = content.match(_MACRO_RE);
	if (mt) {
		try {
			const a = JSON.parse(mt[1].trim());
			const rawSteps = Array.isArray(a) ? a : a && a.steps;
			if (Array.isArray(rawSteps)) {
				const steps = rawSteps
					.slice(0, 40)
					.map((s) => ({
						label: String((s && s.label) || "").trim(),
						prompt: String((s && (s.prompt != null ? s.prompt : s)) || "").trim(),
					}))
					.filter((s) => s.prompt);
				if (steps.length) {
					res = {
						name: String((a && (a.name || a.macro_name)) || "").trim(),
						description: String((a && a.description) || "").trim(),
						steps,
					};
				}
			}
		} catch (e) {
			res = null;
		}
	}
	_macroCardCache.set(content, res);
	return res;
}
const _chartsCache = new Map();
function chartsOf(m) {
	const content = (m && m.content) || "";
	if (!content.includes("jarvis-chart") && !content.includes("xychart-beta")) return [];
	if (_chartsCache.has(content)) return _chartsCache.get(content);
	const specs = [];
	for (const mt of content.matchAll(_CHART_RE)) {
		try {
			const s = JSON.parse(mt[1].trim());
			if (
				s &&
				typeof s === "object" &&
				_CHART_TYPES.has(s.type) &&
				Array.isArray(s.series)
			) {
				specs.push(s);
			}
		} catch (e) {
			/* incomplete mid-stream JSON: skip until the closing fence arrives */
		}
	}
	for (const mt of content.matchAll(_XYCHART_RE)) {
		const s = parseXychart(mt[1]);
		if (s) specs.push(s);
	}
	_chartsCache.set(content, specs);
	return specs;
}

function askOf(m) {
	return parseAsk((m && m.content) || "");
}
function gotoOf(m) {
	return parseGoto((m && m.content) || "");
}
function connectOf(m) {
	return m && m.role === "assistant" ? parseConnect(m.content || "") : null;
}
// The Dashboards leg of openGotoAction (the card's button and the hand-off
// countdown's open both reach it through that dispatcher): stash the restated
// request for the Dashboards builder to pick up on its own mount, then navigate
// there. A calendar goto lands here too when the user cannot open the calendar
// (gotoDecision's action is then "dashboards"), with the same prompt.
//
// jarvis#912: the card button has no per-click guard (the countdown opens it
// once, live, but the card stays clickable on every
// later visit to the transcript), so a second/third click used to build a
// brand-new builder conversation each time - discarding the in-progress one
// and burning a fresh ~78k-token agent session per click. The fired stamp
// (see lib/chatGoto.js) now remembers which builder conversation the FIRST
// hand-off for this message landed on: a later trigger navigates there
// instead of building again. `messageId` is optional only for callers that
// predate #912's stamp lookup; every real caller passes it.
//
// jarvis#912 round 2: TWO triggers for the same message this close together
// (a double-click - the card still has no per-click guard) used to both read
// "no stamp" and each start a build. claimGotoFire() closes that: it is the
// ONE place a fresh build ever gets stamped, so the second caller in the
// window always sees the first one's claim, whichever of the two fired
// first. When the claim is already someone else's and no conversation is
// recorded yet (that someone's send() is still in flight), this only
// navigates - the prefill slot is left alone so the claimant's own payload
// (set moments earlier, in the same tick or the one before) is what the
// single resulting mount actually consumes.
//
// The builder is sent the restatement with the user's own words and the chat's answer
// under it (builderSeed), so a dropped detail or the chat's method still reaches the build.
//
// Storage can throw (private mode, blocked site data): a failed read counts as
// "no stamp" and a failed write is skipped, so the hand-off itself still works.
function readGotoStamp(key) {
	try {
		return localStorage.getItem(key);
	} catch (e) {
		return null;
	}
}
function writeGotoStamp(key, value) {
	try {
		localStorage.setItem(key, value);
		pruneGotoStamps(localStorage);
	} catch (e) {
		// the stamp is a guard against repeats, not a requirement for the hand-off
	}
}
function gotoDashboards(prompt, messageId) {
	const view = captureChatView(messageId || "");
	if (!messageActionIsCurrent(view)) return;
	const text = builderSeed(
		prompt,
		requestBefore(messages.value, messageId),
		answerBefore(messages.value, messageId)
	);
	const key = messageId ? gotoFiredKey(messageId) : null;
	const claim = key ? claimGotoFire(readGotoStamp(key)) : { build: true };
	if (claim.build) {
		if (key) writeGotoStamp(key, claim.stamp);
		setDashboardPrefill({ text, autoSend: true, messageId });
	} else if (claim.conv) {
		setDashboardPrefill({ text, resume: true, conv: claim.conv, messageId });
	}
	// Caught like the calendar's push: a caller that ignores the promise must not leave an
	// unhandled rejection; a caller that waits on it still sees the failure.
	const pushed = router.push("/dashboards");
	pushed.catch(() => {});
	return pushed;
}
// The calendar hand-off: navigate to the fixed route from the page map. Nothing is
// stashed for a builder (the calendar reads no prefill), a card click is never
// limited by the 45 s claim window above - it always navigates - and no stamp is
// written: the automatic open's exactly-once is the ownership token openGotoAction
// consumes. `fromChat` lets the page move focus to its title on arrival. The push
// promise is returned: the countdown settles on a failed navigation (a stale route
// chunk, say), and a caller that ignores it must not leave an unhandled rejection.
function gotoPaymentCalendar(messageId) {
	const view = captureChatView(messageId || "");
	if (!messageActionIsCurrent(view)) return;
	const pushed = router.push({
		...gotoPageInfo(PAYMENT_CALENDAR_PAGE).route,
		state: { fromChat: true, chatConv: view.conversation },
	});
	pushed.catch(() => {});
	return pushed;
}
// The one dispatcher for a goto's navigation: the card click and the countdown's
// auto-open (timer expiry, Open now) both go through it, with the action
// gotoDecision chose. It returns the push promise. `auto` is the countdown's
// open: for the calendar it consumes this run's ownership token FIRST
// (before anything can fail), so a replayed run:end or a reload finds no ownership
// and the page never opens twice; a card click never touches it.
function openGotoAction(goto, action, messageId, { auto = false, runId = "" } = {}) {
	if (action === PAYMENT_CALENDAR_PAGE) {
		if (auto) ownRuns.delete(runId);
		return gotoPaymentCalendar(messageId);
	}
	return gotoDashboards(goto.prompt, messageId);
}
// The existing boot flag, strictly: the page itself re-checks it in its route
// guard and the backend gates the data. Read at call time (it is not reactive).
function canViewCalendar() {
	return window.can_view_payment_calendar === true;
}
// Run ids of the turns THIS tab sent (filled from the accepted send's response).
// A second tab, a reload, and a turn started by anything else are not "own", so
// they get the card only.
const ownRuns = new Set();
// A long session must not grow the set without bound: keep the newest runs only
// (a Set iterates in insertion order, so the first entry is the oldest).
const OWN_RUNS_MAX = 50;
function rememberOwnRun(runId) {
	ownRuns.add(runId);
	while (ownRuns.size > OWN_RUNS_MAX) ownRuns.delete(ownRuns.values().next().value);
}
// Something half-written or open that an automatic page change would destroy: the
// composer's text, an attachment, or a recording; any OTHER field in the chat view
// being typed in (the focused composer alone is not a draft - its text is checked
// above, and it keeps focus after every send); or a dialog open anywhere (dialogs
// are teleported out of the chat view, so the whole document is searched).
function composerHasDraft() {
	return (
		input.value.trim().length > 0 ||
		pendingFiles.value.length > 0 ||
		micState.value === "recording" ||
		focusInsideField(document.activeElement, rootEl.value, composerRef.value?.el) ||
		modalIsOpen(document)
	);
}
// A parked confirmation of THIS turn is on screen: the user has a card to answer.
function turnHasParkedCard(runId) {
	return pendingActions.value.some(
		(pa) => pa.conversation === currentId.value && !!runId && pa.run_id === runId
	);
}
// The inputs gotoDecision needs for a LIVE turn (the streaming latch and run:end).
function gotoInputs(m, runId) {
	return {
		canView: canViewCalendar(),
		ownTurn: ownRuns.has(runId),
		draft: composerHasDraft(),
		queued: !!queuedTurn.value,
		interactive: hasInteractiveFence(m.content) || turnHasParkedCard(runId),
		live: true,
		error: !!m.error,
		stopped: !!m.stopped,
		stamp: readGotoStamp(gotoFiredKey(m.name)),
	};
}
// What the card shows for a message. A calendar goto the user cannot open reads as
// an information-only card (no button); see gotoCardCopy.
function gotoCardOf(m) {
	const goto = gotoOf(m);
	return gotoCardCopy(goto, gotoDecision(goto, { canView: canViewCalendar() }));
}
// Every click on the card navigates, however old the message.
function openGotoCard(m) {
	const goto = gotoOf(m);
	if (!goto) return;
	const decision = gotoDecision(goto, { canView: canViewCalendar() });
	// the no-access calendar card has no button; never hand off to Dashboards
	if (goto.page === PAYMENT_CALENDAR_PAGE && decision.action !== PAYMENT_CALENDAR_PAGE) return;
	openGotoAction(goto, decision.action, m.name);
}
// Canonicalised at the single _ACTION_RE parse point so every consumer (render
// gate, build watcher, buildDraftModel, edit panel, apply) sees ONE shape. See
// lib/chatAction.js for which model slips are absorbed and why.
function actionOf(m) {
	const mt = ((m && m.content) || "").match(_ACTION_RE);
	if (!mt) return null;
	try {
		const a = JSON.parse(mt[1].trim());
		return a && typeof a === "object" ? normaliseAction(a) : null;
	} catch (e) {
		return null;
	}
}
function confirmLabel(m) {
	const mt = ((m && m.content) || "").match(_CONFIRM_RE);
	return mt ? mt[1].trim() : "";
}
// render() is memoized so an unrelated re-render of this monolithic component
// (e.g. flipping the model menu) does NOT re-parse markdown for every visible
// message. Correctness: (a) render still reads docNameRegex.value, so Vue's
// dependency tracking is unchanged — when a tool call adds a doc ref, docNameRegex
// recomputes to a NEW RegExp instance, the identity check swaps in a fresh cache,
// and stale linkification is impossible; (b) a streaming message's content changes
// every tick, so it cache-misses exactly as today — no regression, while stable
// messages become O(1) map hits on menu toggles; (c) the 800-entry clear caps
// memory across long conversations. Keyed on the raw text string deliberately:
// identical content in two messages renders identically.
let _renderCacheRegex = undefined;
let _renderCache = new Map();
function render(text, streaming = false) {
	const re = docNameRegex.value;
	if (re !== _renderCacheRegex) {
		_renderCacheRegex = re;
		_renderCache = new Map();
	}
	// The same text renders two ways: mid-stream an unterminated block is held
	// back, once settled it is shown. So the flag is part of the cache key, or a
	// reply would keep the held version for the rest of the session.
	const key = (streaming ? "S:" : "F:") + text;
	const hit = _renderCache.get(key);
	if (hit !== undefined) return hit;
	// copyCode: every code block gets its header and copy button, handled by Message.vue
	// (#2170). A block still streaming is marked open: caret shown, Copy waits until it closes.
	const out = linkifyDocs(
		renderMarkdown(stripBlocks(text, streaming), { copyCode: true, recordNames: true })
	);
	if (_renderCache.size >= 800) _renderCache.clear();
	_renderCache.set(key, out);
	return out;
}
// {document name → DocType} harvested from THIS conversation's tool calls,
// the running reply's live ones included (`transcript`), so its record names
// are links as the answer lands rather than after the enrichment reload.
const docRefs = computed(() => collectDocRefs(transcript.value));
const _escapeRegex = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
// Compiled once per docRefs change: matches any known doc name as a whole token
// (not a substring of a longer id/word). Capped so a huge get_list can't build a
// pathological alternation.
const docNameRegex = computed(() => {
	const names = Object.keys(docRefs.value)
		.sort((a, b) => b.length - a.length)
		.slice(0, 400);
	if (!names.length) return null;
	try {
		return new RegExp(`(?<![\\w&-])(${names.map(_escapeRegex).join("|")})(?![\\w-])`, "g");
	} catch (e) {
		return null; // e.g. a browser without lookbehind — degrade to no links
	}
});
const _deskSlug = (dt) => String(dt).toLowerCase().replace(/ /g, "-");
// linkifyDocs(html, refs, re): lib/docLinkify.js
const linkifyDocs = (html) => linkifyDocsIn(html, docRefs.value, docNameRegex.value);
// The one message that may show Retry: the last visible one, not counting a macro
// run's closing message (lib/retryTarget.js says why). For Retry only; the cards
// below keep their own "last assistant" rule.
const retryIdx = computed(() =>
	hasCurrentMessageSnapshot.value ? retryTargetIndex(visibleMessages.value) : -1
);
// "Retry", or "Retry this step" under a macro's closing message (retryLabel).
const retryText = computed(() =>
	hasCurrentMessageSnapshot.value ? retryLabel(visibleMessages.value) : ""
);
// The retry button's words, two at most: "Try again", or "Retry step" under a macro's closing message.
const retryButtonLabel = computed(() =>
	retryText.value === "Retry" ? "Try again" : "Retry step"
);
// Failed replies in a row for this question (a retry adds a new reply, it never edits the old one).
function failStreakOf(m) {
	const rows = visibleMessages.value;
	const at = rows.findIndex((r) => r.name === m.name);
	return at < 0
		? 0
		: failStreak(
				rows,
				at,
				(r) =>
					r.role === "assistant" &&
					!!r.error &&
					!r.hidden &&
					!r.stopped &&
					errorInfo(r).code !== "cancelled"
		  );
}
// "Send again" sits on the latest reply only, whatever rows (receipts, cards) trail it.
function canSendAgain(m) {
	if (!hasCurrentMessageSnapshot.value) return false;
	const rows = visibleMessages.value;
	for (let i = rows.length - 1; i >= 0; i--) {
		if (rows[i].role === "assistant" && !isMacroClosingMessage(rows[i]))
			return rows[i].name === m.name;
	}
	return false;
}
// "Send again" under a stopped or cancelled reply: the question before it goes out again as typed.
function sendAgain(mi) {
	if (busy.value || retrying.value) return;
	const rows = visibleMessages.value;
	for (let i = mi - 1; i >= 0; i--) {
		if (rows[i].role === "user") {
			const text = String(rows[i].content || "").trim();
			if (text) send(text);
			return;
		}
	}
}
// The last assistant message (finished, turn idle) decides which card is live —
// once the user clicks, a new message lands and the card retires automatically.
// The question a reply answers: the text of the user message just before it (for the Agents frame,
// which marks the answer of a draft agent right or wrong).
function questionBefore(mi) {
	for (let i = mi - 1; i >= 0; i--) {
		const m = visibleMessages.value[i];
		if (m.role === "user") return m.content || "";
	}
	return "";
}
const _lastAssistant = computed(() => {
	if (!hasCurrentMessageSnapshot.value || busy.value) return null;
	// visibleMessages now also carries receipt-chip tool rows (a confirmed /
	// discarded / failed gated write), and a discard fires no continuation, so a
	// chip can be the tail. Scan back past any trailing tool rows to the real
	// last turn message before deciding which assistant owns the live card.
	const vm = visibleMessages.value;
	let last = null;
	for (let i = vm.length - 1; i >= 0; i--) {
		if (vm[i].role === "tool") continue;
		last = vm[i];
		break;
	}
	return last && last.role === "assistant" && !last.streaming ? last : null;
});
// The queue of parked confirmations (action:pending cards) and what of it this screen draws.
// Declared here, ahead of _liveDraft, because the typed draft's gate (hasParkedDraft) reads
// them when the first watcher below sets up. The write-safety notes stay at the
// "action:pending confirm card" section further down.
const pendingActions = ref([]);
// A close migration can settle a card while it is cached on this page. Keep
// its token locally after the terminal receipt arrives, so a late socket frame
// cannot restore a Confirm card before the next durable resync completes.
const safetySettledTokens = ref(new Set());
// Only the cards belonging to the conversation on screen render (a parked write
// from another chat must not show here). The queue is already pruned to the
// current conversation on load, but filter defensively for the template v-for.
// Sorted in mint order (created_at, the token breaking a same-second tie;
// expires_at is only the fallback for a pre-P0c record with no created_at), so the
// numbers never shuffle: a typed "confirm 1 and 3" binds to the tokens THIS screen
// numbered (approval_tokens), and a resync merges cards in whatever order the store
// returned them.
// Cards the Approval Board answered (server record, last hour): { token, verdict, by, tool, card, at }.
// A card answered there is never live here, whatever the verdict: its buttons are gone while the
// answered line is drawn (an approved action may still be running).
const boardAnswered = ref([]);
const boardAnsweredTokens = computed(() => new Set(boardAnswered.value.map((r) => r.token)));
const shownPendingActions = computed(() =>
	// Ordered by the shared, unit-tested comparator (sortPendingCards): stable
	// numbers for a typed "confirm N". See lib/sortPendingCards.js.
	sortPendingCards(
		pendingActions.value.filter(
			(pa) =>
				pa.conversation === currentId.value &&
				!safetySettledTokens.value.has(pa.token) &&
				!boardAnsweredTokens.value.has(pa.token)
		)
	)
);
// A new-agent proposal gets the setup card; every other card keeps the confirm card.
const setupHandoffCards = computed(() => setupHandoffs(messages.value));
const newAgentCards = computed(() => shownPendingActions.value.filter(isNewAgentCard));
const visiblePendingActions = computed(() =>
	shownPendingActions.value.filter((pa) => !isNewAgentCard(pa) && !routineChat.hides(pa))
);
// A new routine's proposal card waits in this chat: the agents frame holds its repeat offer back.
const routineProposalWaits = computed(() =>
	visiblePendingActions.value.some((pa) => isRoutineProposal(pa.preview?.card))
);
// This chat has a server draft card on screen (lib/toolDraftHost): then no typed draft is live
// (_liveDraft), and a typed edit panel that is open turns stale (draftPanelStale).
const hasParkedDraft = computed(() => itemsHoldParkedDraft(visiblePendingActions.value));
// The newest unsaved draft row (lib/liveDraft, the one rule the phone and the server
// share): kept through later replies until it is saved, cancelled or replaced. Null
// whenever _lastAssistant is, so nothing shows mid-turn. It reads the loaded rows as the
// server counts them (`messages`: every role, every tool row), never visibleMessages,
// which drops the tool rows that have no receipt chip. A draft cancelled here whose card
// would still show (the server answered `already`, or the reload failed) stays hidden for
// this session (hiddenDrafts, keyed by the draft row's name).
const hiddenDrafts = ref(new Set());
const _liveDraft = computed(() => {
	const live = liveDraftMessage(messages.value, _lastAssistant.value);
	// One card always: a server draft card on screen retires every typed draft (the rows of a
	// realtime push carry no draft_card flag, so the pending list is what tells us).
	if (hasParkedDraft.value) return null;
	return live && !hiddenDrafts.value.has(live.name) ? live : null;
});
// The last message's own action block that is not a draft (an email draft, a gated verb's
// legacy note, an unknown verb's error card). It wins the tail over a kept draft.
const _tailOwnAction = computed(() => {
	const last = _lastAssistant.value;
	return last && !isDraftRow(last) && actionOf(last) ? last : null;
});
// One card at the tail (lib/tailCard): the last message's own card (action block, ask or
// confirm strip) hides a KEPT draft card until it is answered. A draft in the last
// message itself still wins.
const _tailCard = computed(() => {
	const last = _lastAssistant.value;
	return tailCard({
		tailHasOwnAction: !!_tailOwnAction.value,
		hasDraft: !!_liveDraft.value,
		draftIsTail: !!last && !!_liveDraft.value && _liveDraft.value.name === last.name,
		tailHasAsk: !!last && !!askOf(last),
		tailHasConfirm: !!last && !!confirmLabel(last),
	});
});
// The message that owns the card: the last message when it has its own action block (as
// before this rule), else the live draft row. Every save and cancel
// names THIS row; the card is drawn under actionAnchor.
const _cardMessage = computed(() => {
	const last = _lastAssistant.value;
	if (!last) return null;
	const live = _liveDraft.value;
	if (live && live.name === last.name) return live;
	if (_tailOwnAction.value) return last;
	return _tailCard.value === "draft" ? live : null;
});
// The message the card and the draft error alert are drawn under: always the last
// assistant message, so the card sits at the bottom of the thread.
const actionAnchor = computed(() =>
	_cardMessage.value && _lastAssistant.value ? _lastAssistant.value.name : ""
);
// `messages` intentionally stays visible while a different conversation loads.
// Do not let its old action card remain actionable in that new view. A raw action
// re-enables itself only when the new view receives its own message snapshot.
// A draft block we cannot show (broken JSON, unreadable fields or tables, unknown
// verb) gets ONE red error card and no live draft: _rawActiveAction is null for it,
// so the summary card, the model build watcher and the edit panel never start.
const draftBlockErrorText = computed(() => {
	const m = _cardMessage.value;
	if (!m) return "";
	return draftBlockError(m.content || "", actionOf(m), brand.agentName);
});
const _rawActiveAction = computed(() =>
	_cardMessage.value && !draftBlockErrorText.value ? actionOf(_cardMessage.value) : null
);
const activeAction = computed(() =>
	hasCurrentMessageSnapshot.value ? _rawActiveAction.value : null
);
const actionFor = computed(() => (activeAction.value ? _cardMessage.value.name : null));
// Behavioural Learning fills for the in-chat create draft (jarvis.learning.draft_fills):
// fetched whenever the draft's doctype / values change and shown under the summary as
// "filled from a pattern". On Create, apply_action fills only the pattern fields the
// draft model itself was built with (model.patternFields, lib/draftPatternFields
// patternFieldsPayload): one the person turned off with "Don't fill", one that was
// never shown (a value they cleared), or one that arrived after the panel opened,
// stays blank.
const actionFills = ref(null);
function toggleActionFill(field, off) {
	const f = actionFills.value;
	if (!f) return;
	f.skipped = off ? [...new Set([...f.skipped, field])] : f.skipped.filter((x) => x !== field);
}
// "Use it" on a suggested value: Create fills it like an auto-filled one.
function toggleActionUse(field, on) {
	const f = actionFills.value;
	if (!f) return;
	f.used = on ? [...new Set([...f.used, field])] : f.used.filter((x) => x !== field);
}
// The pattern values the draft shows as its own fields: lib/draftPatternFields.
function withPatternFields(a) {
	return withPatternFieldsOf(a, actionFills.value);
}
const patternFieldsSig = computed(() =>
	JSON.stringify(patternFieldValues(actionFills.value, activeAction.value))
);
function _actionFillsKey() {
	const a = activeAction.value;
	return a && a.verb === "create" && a.doctype
		? JSON.stringify([a.doctype, a.values || {}, a.fields || [], a.tables || []])
		: "";
}
watch(
	_actionFillsKey,
	async (key) => {
		actionFills.value = null;
		if (!key) return;
		const a = activeAction.value;
		try {
			const { getDraftFills } = await import("@/api/draftFills");
			const out = await getDraftFills(
				a.doctype,
				a.values || {},
				a.fields || [],
				a.tables || [],
				currentId.value
			);
			if (_actionFillsKey() !== key) return; // the draft moved on meanwhile
			const fills = out?.fills || [];
			if (!fills.length && !out?.copied) return;
			actionFills.value = {
				doctype: a.doctype,
				pattern_fills: fills.filter((f) => f.mode === "auto"),
				pattern_suggestions: fills.filter((f) => f.mode === "suggest"),
				pattern_matches: fills.filter((f) => f.mode === "matched"),
				copied_from: out.copied,
				skipped: [],
				used: [],
			};
		} catch {
			// best-effort: the draft works without the hint
		}
	},
	{ immediate: true }
);
function captureDraftActionView(
	a = activeAction.value,
	messageKey = actionFor.value || "",
	actionKey = a ? draftActionKey(a) : ""
) {
	return { ...captureChatView(actionKey), messageKey, actionKey };
}
function draftActionViewIsCurrent(view) {
	const action = activeAction.value;
	return (
		chatViewIsCurrent(view) &&
		!!view?.actionKey &&
		!!action &&
		actionFor.value === view.messageKey &&
		draftActionKey(action) === view.actionKey
	);
}
function draftModelViewIsCurrent(view, model) {
	return (
		draftActionViewIsCurrent(view) &&
		!!model &&
		model.actionKey === view.actionKey &&
		(model.messageKey || "") === (view.messageKey || "")
	);
}
const confirmFor = computed(() =>
	_lastAssistant.value &&
	!activeAction.value &&
	!draftBlockErrorText.value &&
	confirmLabel(_lastAssistant.value)
		? _lastAssistant.value.name
		: null
);
function actionSend(text, messageId) {
	if (!messageActionIsCurrent(captureChatView(messageId || ""))) return;
	send(text);
}
function answerConfirm(ok, label, messageId) {
	if (!messageActionIsCurrent(captureChatView(messageId || ""))) return;
	// Echo the card's own wording so the transcript reads like what the user
	// clicked ("Yes — Confirm and save") instead of a canned "go ahead".
	const l = (label || "").trim();
	send(ok ? (l ? `Yes: ${l}` : "Yes, go ahead.") : "No, cancel that.");
}
function answerAsk(answer, messageId) {
	if (!messageActionIsCurrent(captureChatView(messageId || ""))) return;
	send(answer);
}

// Suggested replies (jarvis.chat.suggest_replies, after Frappe Flow): the user's likely
// next messages, stored on the reply and pushed over realtime (message:replies). Shown
// under the LATEST finished reply only (_lastAssistant: none mid-turn), and not while
// that reply already offers its own next step: a clarifying question (AskCard), a
// confirmation card or an unsaved draft. One tap sends that chip's text as the next message.
function suggestionsFor(m) {
	if (!suggestRepliesOn.value || !m || m !== _lastAssistant.value) return null;
	const s = m.suggested_replies;
	if (!s || !Array.isArray(s.replies) || !s.replies.length) return null;
	if (activeAsk.value || visiblePendingActions.value.length || _liveDraft.value) return null;
	return s;
}
function sendSuggestion(text, messageId) {
	if (!text || !messageActionIsCurrent(captureChatView(messageId || ""))) return;
	send(text);
}

// --- Field-control helpers shared by the confirm card and the record draft
// panel (chip → side panel; see buildDraftModel / openDraftPanel below).
function _isLongVal(v) {
	const s = String(v == null ? "" : v);
	return s.length > 55 || s.includes("\n");
}
// --- Record draft panel: the action JSON is the draft; edits are local; apply
// posts to actions_api (no LLM round-trip). ---
const draftPanel = ref(null);
// Drafts the server turned into a gated confirmation card (sensitive
// configuration): message name -> the note. Waiting, not saved, never re-applied.
const parkedDrafts = ref(new Map());
// Also after a reload: the waiting card carries the draft's message (from_draft).
const activeParkedNote = computed(
	() =>
		parkedNoteFor(parkedDrafts.value, actionFor.value) ||
		parkedByCard(pendingActions.value, actionFor.value)
);
// The edit form (components/chat/DraftEditForm.vue) owns the body's template ref; the save
// focuses the parked-note region through the form's exposed `parkedRegion`.
const draftFormEl = ref(null);
const draftParkedRegion = computed(() => draftFormEl.value?.parkedRegion ?? null);

// Resizable edit panel — drag the inner (left) edge. Clamped to [min, max],
// snaps to the default within +/-10px, width persisted to localStorage. Scoped
// to the draft panel only (the artifact viewer shares .jv-artifact-panel but
// keeps its CSS width, since this width is applied inline on the draft aside).
const DRAFT_DEFAULT_WIDTH = 720;
const DRAFT_MIN_WIDTH = 440;
const DRAFT_WIDTH_KEY = "jarvis-draftpanel-width";
const draftPanelEl = ref(null);
// The overlay fills the chat column, not the window: beside the in-flow sidebar
// the column is narrower than the viewport, and a width clamped to the viewport
// let the panel's left edge run under the sidebar (jarvis-admin-v2#776). While
// the panel is closed the column is unknown, so the number falls back to the
// window; .jv-draft-panel's percentage max-width caps the paint, and the watcher
// below re-clamps once the panel is in the DOM.
const draftHostWidth = () => draftPanelEl.value?.parentElement?.clientWidth || window.innerWidth;
const draftMaxWidth = () => Math.min(1100, Math.round(draftHostWidth() * 0.92));
const clampDraftWidth = (w) => Math.min(draftMaxWidth(), Math.max(DRAFT_MIN_WIDTH, w));
const _storedDraftW = Number(localStorage.getItem(DRAFT_WIDTH_KEY));
const draftPanelWidth = ref(clampDraftWidth(_storedDraftW || DRAFT_DEFAULT_WIDTH));
const draftResizing = ref(false);
let _draftPanelRight = 0;
watch(
	() => !!draftPanel.value,
	async (open) => {
		if (!open) return;
		await nextTick();
		draftPanelWidth.value = clampDraftWidth(draftPanelWidth.value);
	}
);

function onDraftResizeMove(e) {
	draftResizing.value = true;
	let w = _draftPanelRight - e.clientX;
	if (w > DRAFT_DEFAULT_WIDTH - 10 && w < DRAFT_DEFAULT_WIDTH + 10) w = DRAFT_DEFAULT_WIDTH;
	draftPanelWidth.value = clampDraftWidth(w);
}
function onDraftResizeUp() {
	document.body.classList.remove("jv-col-resizing");
	localStorage.setItem(DRAFT_WIDTH_KEY, String(draftPanelWidth.value));
	draftResizing.value = false;
	document.removeEventListener("mousemove", onDraftResizeMove);
	document.removeEventListener("mouseup", onDraftResizeUp);
}
function startDraftResize() {
	// capture the panel's right edge so width is correct regardless of overlay offset
	_draftPanelRight = draftPanelEl.value
		? draftPanelEl.value.getBoundingClientRect().right
		: window.innerWidth;
	document.body.classList.add("jv-col-resizing");
	document.addEventListener("mousemove", onDraftResizeMove);
	document.addEventListener("mouseup", onDraftResizeUp);
}
onBeforeUnmount(() => {
	document.removeEventListener("mousemove", onDraftResizeMove);
	document.removeEventListener("mouseup", onDraftResizeUp);
});

// Backdrop-click dismiss must ignore the tail of an in-panel drag. When a resize
// drag starts on a panel's handle (inside the panel) and the mouse is released
// over the dimmed backdrop — which is exactly what stretching the panel does —
// the browser dispatches the `click` on the common ancestor of the down/up
// targets, i.e. the overlay. A bare @click.self would then read that
// drag-release as an outside-click and close the panel. Gate the close on the
// press ALSO having started on the backdrop (recorded on the overlay's own
// mousedown; @click.self already guarantees the release resolved to it).
let _overlayPressOnBackdrop = false;
function onOverlayMouseDown(e) {
	_overlayPressOnBackdrop = e.target === e.currentTarget;
}
function onOverlayBackdropClick(close) {
	if (_overlayPressOnBackdrop) close();
}

// The draft form builder (lib/draftModel.js) with this view's API calls. It is made here, above
// useDraftLink, because the link menu below is handed fillRuleValues while the view is set up.
// The form-meta cache it returns lives as long as this view, as the closure's did.
const {
	buildDraftModel,
	fillRuleValues,
	formMetaCache: _formMetaCache,
} = makeDraftModelBuilder({
	getDoctypeFormMeta: (doctype) => api.getDoctypeFormMeta(doctype),
	loadDocForEdit: (doctype, name) => api.loadDocForEdit(doctype, name),
	ruleValues: (doctype, table, links) => api.ruleValues(doctype, table, links),
});

// The form's link-search state and handlers (one shared menu), the same composable the phone calls.
const { draftLink, draftLinkError, onDraftLink, pickDraftLink, closeDraftLink, resetDraftLink } =
	useDraftLink({
		draftPanel,
		searchLink: (...args) => api.searchLink(...args),
		fillRuleValues,
	});
// Open the editable panel for an action, via the shared buildDraftModel.
async function openDraftPanel(a, capturedView = null) {
	// The draft this panel edits, captured before the build: actionFor goes null
	// while a turn runs and moves on with the next reply, so read later it would
	// name another draft (the server sends "fixing it in the panel" once per draft).
	const messageKey = actionFor.value || "";
	const card = activeAction.value || null;
	const actionKey = draftActionKey(a);
	const view = capturedView || captureDraftActionView(a, messageKey, actionKey);
	if (!draftActionViewIsCurrent(view)) return false;
	// The panel already edits this very draft (Edit clicked again, a failed Confirm, or
	// the agent re-sending the same proposal): keep it, with the person's edits and the
	// marked fields, instead of rebuilding it from the agent's proposal. Its stamp stays
	// too, so the draft keeps one identity for parking and the server's once-per-draft
	// note. Returns whether it rebuilt.
	if (openPanelFor(draftPanel.value, actionKey)) return false;
	let model;
	// The pattern values the panel is built with (none when Edit opens before the fills
	// arrive): Create sends exactly these, never fills the panel does not hold.
	const patternFields = patternFieldsPayload(actionFills.value, a);
	// Deliberate: swallow to the SAME dead-end the old `if (!model) return` gave, so
	// a guard throw cannot escape a @click handler. The summary card already shows
	// the error. Do not "fix" this into a rethrow.
	try {
		model = await buildDraftModel(withPatternFields(a));
	} catch (e) {
		return false;
	}
	if (!model || !draftActionViewIsCurrent(view)) return false;
	model.patternFields = patternFields;
	markDraftBaseline(model);
	// An update's changed rows (1 to 3) open on the first build, or when a re-emit changes
	// what the agent proposed (the same draft re-sent keeps its panel above). A rebuild
	// closes every row, so the same proposal opens none again; focus never moves. A throw
	// here must not stop the panel opening. Opening rows is not an edit: the baseline is
	// draftValues, which never carries a row's `__` keys.
	try {
		applyAutoOpen(model, draftPanel.value);
	} catch (e) {
		console.warn("Jarvis card: could not auto-open the changed rows", e);
	}
	// Only the open panel can be edited after a failure (R2-9, lib/draftSave).
	if (!draftActionViewIsCurrent(view)) return false;
	draftPanel.value = stampDraftModel(model, { messageKey, card, editable: true, actionKey });
	return true;
}

// A click outside the panel closes it only when nothing would be lost. With edits it
// stays open (the dimmed chat behind it, its card's buttons included, is not a way
// out); the X still closes it on purpose.
function dismissDraftPanel() {
	if (draftIsDirty(draftPanel.value)) {
		if (draftPanelEl.value) draftPanelEl.value.focus();
		return;
	}
	closeDraftPanel();
}
function closeDraftPanel() {
	draftPanel.value = null;
	resetDraftLink();
}
// The X button only (every other way out calls closeDraftPanel and stays silent): a server
// draft's form with edits asks first, the way the phone's sheet does. The ask is one at a time,
// and the form closes only if it is still the same panel when the person answers.
let draftCloseAsking = false;
async function onDraftCloseClick() {
	const panel = draftPanel.value;
	if (draftCloseAsking) return;
	if (!closeAsksFirst(panel, { dead: draftPanelDead.value })) {
		closeDraftPanel();
		return;
	}
	draftCloseAsking = true;
	try {
		const ok = await confirm({
			title: "Discard your changes?",
			confirmLabel: "Discard",
			cancelLabel: "Keep editing",
			danger: true,
		});
		if (ok && draftPanel.value === panel) closeDraftPanel();
	} finally {
		draftCloseAsking = false;
	}
}

const draftCta = computed(() => {
	const p = draftPanel.value;
	if (!p) return "";
	return p.verb === "update" ? "Update" : "Create";
});
// Summary-first: the read-only model + view for the current create/update action.
function blankSummaryState() {
	return { key: "", messageKey: "", model: null, view: null, error: "" };
}
const summaryState = ref(blankSummaryState());
// What the card's Confirm and Preview act on: the open panel when it edits this draft
// (lib/draftSave openPanelFor), else the card's own read-only copy.
const cardModel = computed(() => {
	const m = summaryState.value.model;
	return (m && openPanelFor(draftPanel.value, m.actionKey)) || m;
});
async function ensureActionSummary(a) {
	const key = draftActionKey(a);
	const messageKey = actionFor.value || ""; // this draft's message, before the build
	const card = activeAction.value || null;
	const view = captureDraftActionView(a, messageKey, key);
	if (!draftActionViewIsCurrent(view)) return;
	const fillsSig = patternFieldsSig.value;
	const same = () =>
		summaryState.value.key === key &&
		summaryState.value.messageKey === messageKey &&
		summaryState.value.fillsSig === fillsSig;
	if (same()) return;
	const prev = summaryState.value;
	// Only the fills changed (a late fills reply, a value kept or turned off): keep the
	// card's current model and buttons while the new one builds, and never swap the model
	// under a Create already in flight (applyDraft checks the summary still holds it).
	const sameDraft = prev.key === key && prev.messageKey === messageKey && !!prev.model;
	if (sameDraft && prev.model.applying) return;
	summaryState.value = {
		key,
		messageKey,
		model: sameDraft ? prev.model : null,
		view: sameDraft ? prev.view : null,
		error: "",
		fillsSig,
	};
	const shown = withPatternFields(a);
	const patternFields = patternFieldsPayload(actionFills.value, a);
	let model;
	try {
		model = await buildDraftModel({ verb: a.verb || "create", ...shown });
	} catch (e) {
		const msg = (e && e.jvUserMessage) || "Could not load this draft. Tell me to try again.";
		if (draftActionViewIsCurrent(view) && same() && !summaryState.value.model?.applying)
			summaryState.value = {
				key,
				messageKey,
				model: null,
				view: null,
				error: msg,
				fillsSig,
			};
		return;
	}
	if (!model) {
		if (draftActionViewIsCurrent(view) && same() && !summaryState.value.model?.applying)
			summaryState.value = {
				key,
				messageKey,
				model: null,
				view: null,
				error: "Could not load this draft. Tell me to try again.",
				fillsSig,
			};
		return;
	}
	if (!draftActionViewIsCurrent(view) || !same()) return; // a newer action, view or fill superseded this build
	if (summaryState.value.model && summaryState.value.model.applying) return; // a Create started meanwhile
	// The pattern values THIS model holds: Create sends exactly these (lib/draftPatternFields).
	model.patternFields = patternFields;
	stampDraftModel(model, { messageKey, card, editable: false, actionKey: key });
	summaryState.value = {
		key,
		messageKey,
		model,
		view: summarize(model, shown),
		error: "",
		fillsSig,
	};
	if (model.verb === "create") fillComputedCells(key, model, shown, view);
}
// A create card's blank read-only cells (amounts, tax totals) are what ERPNext
// computes on save: ask a dry run for them and show them on the card, marked as
// calculated (#647). Display only - Confirm still sends what the card proposes.
// Latest wins: a newer action's card is never touched; any failure keeps the blanks.
async function fillComputedCells(
	key,
	model,
	a,
	view = captureDraftActionView(a, model?.messageKey || actionFor.value, key)
) {
	const columns = blankComputedColumns(model);
	if (
		!Object.keys(columns).length ||
		!view.conversation ||
		!draftModelViewIsCurrent(view, model)
	)
		return;
	let r;
	try {
		r = await api.draftComputed({
			doctype: model.doctype,
			conversation: view.conversation,
			values: draftValues(model),
			columns,
		});
	} catch (e) {
		return;
	}
	if (
		!r ||
		!r.ok ||
		!draftModelViewIsCurrent(view, model) ||
		summaryState.value.key !== key ||
		summaryState.value.model !== model
	)
		return;
	const computed = {};
	for (const t of model.tables) {
		const rows = alignComputedRows(t, (r.tables || {})[t.fieldname]);
		if (rows) computed[t.fieldname] = rows;
	}
	// Through the reactive state, so an open Preview shows them too.
	summaryState.value.model.computed = computed;
	summaryState.value = { ...summaryState.value, view: summarize(model, a) };
}
function isEditVerb(a) {
	return !!a && (!a.verb || a.verb === "create" || a.verb === "update");
}
async function confirmSummary() {
	const model = summaryState.value.model;
	// Captured before the round-trip: a newer turn may replace the active action.
	const a = activeAction.value;
	const view = captureDraftActionView(
		a,
		model?.messageKey || actionFor.value,
		model?.actionKey || (a ? draftActionKey(a) : "")
	);
	if (
		!model ||
		model.applying ||
		cancellingDraft.value ||
		convStreaming.value ||
		!draftModelViewIsCurrent(view, model)
	)
		return;
	// The panel is open on this draft: Confirm saves what the person sees there (their
	// edits, not the card's copy), and a failure marks the fields in that same panel.
	const panel = openPanelFor(draftPanel.value, model.actionKey);
	if (panel) {
		await applyDraft(0, panel, view);
		return;
	}
	await applyDraft(0, model, view);
	const stillShown = draftModelViewIsCurrent(view, model) && summaryState.value.model === model;
	if (model.error && model.error.fields && stillShown)
		await openDraftForMissing(a, model.error, view);
}
// Confirm failed on empty required fields: open the edit panel on them, so the
// person fills them in instead of hitting a dead end (#603). A fresh model, like the
// Edit button, so panel edits never leak into the card.
async function openDraftForMissing(a, error, capturedView = null) {
	if (!a) return;
	const key = draftActionKey(a);
	const view = capturedView || captureDraftActionView(a, actionFor.value || "", key);
	if (!draftActionViewIsCurrent(view)) return;
	await openDraftPanel({ verb: a.verb || "create", ...a }, view);
	if (!draftActionViewIsCurrent(view)) return;
	const p = draftPanel.value;
	if (!p || !draftModelViewIsCurrent(view, p)) return;
	markMissing(p, error.fields, (_formMetaCache[p.doctype] || {}).fields);
	markMissingRows(p, error.fields);
	p.error = error;
}

// Read-only preview: opens DraftPreview over the current summary's model.
const previewOpen = ref(false);
// A server draft card retires the typed draft, and the typed Preview (which holds no edits) with it.
watch(hasParkedDraft, (parked) => {
	if (parked) previewOpen.value = false;
});
function resetDraftActionState() {
	// This is called by the synchronous conversation-switch fence. It must not
	// use closeDraftPanel(), which is for a user action in the current view.
	resetDraftLink();
	draftPanel.value = null;
	summaryState.value = blankSummaryState();
	previewOpen.value = false;
	parkedDrafts.value = new Map();
}
function previewSummary() {
	if (!summaryState.value.model) return;
	previewOpen.value = true;
}
async function onPreviewConfirm() {
	previewOpen.value = false;
	await confirmSummary();
}
function onPreviewEdit() {
	previewOpen.value = false;
	const a = activeAction.value;
	if (a) openDraftPanel({ verb: a.verb || "create", ...a });
}

// Summary-first default (Task 1.3): a fresh create/update action builds the
// read-only summary card, NOT the editable panel. If the panel is already
// open (the user clicked Edit) and the action re-emits, refresh it in place
// - this also covers loading an old conversation that ends on a pending
// draft while mid-edit.
watch(actionFor, () => {
	const a = activeAction.value;
	// Gate on EXACTLY what the template renders the summary card on: not an email
	// block, and isEditVerb(). These two used to disagree: the card drew for any
	// edit verb while the build additionally required kind === "doc", so a block
	// missing `kind` rendered a card whose model was never built and sat on
	// "Preparing summary..." indefinitely. Keep them mirrored: whatever draws a
	// summary card must also attempt its model, so an unbuildable shape produces
	// the error card instead of a permanent placeholder.
	if (!a || a.kind === "email" || !isEditVerb(a)) return;
	const view = captureDraftActionView(a, actionFor.value || "", draftActionKey(a));
	ensureActionSummary(a); // keep the summary card in sync with the latest action
	// (A server draft card's form is not the typed draft's panel: a typed draft that comes back
	// after that card died must never replace it, and with it the person's edits.)
	if (draftPanel.value && !draftPanel.value.tool) {
		// panel is open (user is editing) and the action re-emitted: rebuilt only when the
		// agent proposed something different (openDraftPanel keeps the same draft's edits)
		openDraftPanel({ verb: a.verb || "create", ...a }, view).then((rebuilt) => {
			if (rebuilt && draftModelViewIsCurrent(view, draftPanel.value))
				draftPanel.value.updatedToast = true;
		});
	}
});

// A pattern value kept, turned off or chosen with "Use it": the card shows it (or
// stops showing it) as one of the draft's fields.
watch(patternFieldsSig, () => {
	const a = activeAction.value;
	if (!a || a.kind === "email" || !isEditVerb(a)) return;
	ensureActionSummary(a);
});

// --- apply wiring: draft panel create/update round-trip via apply_action ---

async function applyDraft(submitFlag, model = draftPanel.value, capturedView = null) {
	const p = model;
	if (!p || p.applying) return;
	// read_only gating, coercion and the changed-only update payload live in
	// lib/draftApply (unit-tested there): a read_only field is submitted only when
	// the agent proposed it on a create; permlevel>0 fields stay guarded by Frappe's
	// insert-time reset (see test_permlevel_leak: TestCreateDocPermlevelWriteReset).
	const values = draftValues(p);
	// Which draft this is: stamped when the model was built (actionFor drifts once a
	// reply lands), else the current one, captured before the round-trip.
	const draftKey = p.messageKey || actionFor.value;
	const actionKey =
		p.actionKey || (activeAction.value ? draftActionKey(activeAction.value) : "");
	const view = capturedView || captureDraftActionView(activeAction.value, draftKey, actionKey);
	const draftStillCurrent = () =>
		draftModelViewIsCurrent(view, p) &&
		(draftPanel.value === p || summaryState.value.model === p);
	if (!draftStillCurrent()) return;
	const card = p.card || activeAction.value;
	const waiting =
		parkedNoteFor(parkedDrafts.value, draftKey) ||
		parkedByCard(pendingActions.value, draftKey);
	if (waiting) {
		// Already a waiting card: say so instead of doing nothing.
		p.parked = waiting;
		return;
	}
	p.applying = true;
	p.error = null;
	holdLoader(view.conversation);
	try {
		const r = await api.applyAction(
			applyActionPayload(p, {
				values,
				submit: submitFlag,
				conversation: view.conversation,
				fallback: { messageKey: draftKey, card },
				patternFields: p.verb === "create" ? p.patternFields || [] : [],
			})
		);
		if (!draftStillCurrent()) return;
		const outcome = draftSaveOutcome(r, brand.agentName);
		if (outcome.kind === "closed") {
			// R2-9: no value in the panel fixes this one (a business rule, a
			// permission) or part of it was saved: the panel closes and the reply in
			// the chat explains (or the note says to ask, when it could not be sent).
			closeDraftPanel();
			notify(outcome.note, { type: "error" });
			await loadConversation(view.conversation);
			if (!chatViewIsCurrent(view)) return;
			store.loadConversations();
			showQueuedContinuation(r);
			return;
		}
		if (outcome.kind === "keep") {
			// apply_action returns the enriched {ok:false, error} envelope (rich
			// detail + hint, and nothing was saved) instead of throwing a raw Frappe
			// 403/417. Keep the panel open so the values are editable (R2-9: the
			// assistant is only told the user is fixing it here).
			p.applying = false;
			p.error = outcome.error;
			markMissing(p, p.error.fields, (_formMetaCache[p.doctype] || {}).fields);
			markMissingRows(p, p.error.fields);
			return;
		}
		// Sensitive configuration: nothing was saved, a confirmation card now waits in
		// the chat. Say so where the person clicked (no silent close) and mark the
		// draft so it can't park a second card.
		if (outcome.kind === "parked") {
			const parked = outcome.note;
			p.applying = false;
			p.parked = parked;
			parkedDrafts.value = markParked(parkedDrafts.value, draftKey, parked);
			await nextTick();
			if (!draftStillCurrent()) return;
			if (draftParkedRegion.value) draftParkedRegion.value.focus();
			if (!draftStillCurrent()) return;
			await loadConversation(view.conversation);
			return;
		}
		closeDraftPanel();
		await loadConversation(view.conversation);
		if (!chatViewIsCurrent(view)) return;
		store.loadConversations();
		showQueuedContinuation(r);
	} catch (e) {
		if (!draftStillCurrent()) return;
		p.applying = false;
		p.error = thrownActionError(e, "Could not save your changes.");
	} finally {
		// the receipt card has been loaded (or the save failed): the next turn's loader may show
		releaseLoader(view.conversation);
	}
}

// SUX-3/SUXI-2: the panel's continuation turn queued: show the chip + lock the
// composer instead of the panel vanishing into silence.
function showQueuedContinuation(r) {
	if (!r || !r.queued) return;
	queuedTurn.value = {
		run_id: r.run_id,
		message_id: r.message_id,
		position: r.queued_position || null,
	};
	sending.value = true;
}

// Cancel on the draft card: the server records it (a "discarded" receipt), so the card
// is gone on both apps and after a reload. Always the DRAFT row's name (actionFor), never
// the tail's. One click at a time, and not while a save is running.
const cancellingDraft = ref(false);
function cancelDraft() {
	return cancelDraftFor(actionFor.value);
}
// The edit panel's Discard is the same Cancel. The panel names the draft it was opened on
// (stamped then), so it still names it while a turn runs.
function discardDraft() {
	return cancelDraftFor(draftPanel.value?.messageKey || actionFor.value);
}
async function cancelDraftFor(key) {
	if (!key || cancellingDraft.value || cardModel.value?.applying || draftPanel.value?.applying)
		return;
	// Parked (its confirmation card waits, perhaps parked from another device while this panel
	// was open): cancelling the draft would say nothing was saved while that card stays live.
	if (parkedNoteFor(parkedDrafts.value, key) || parkedByCard(pendingActions.value, key)) return;
	const view = captureDraftActionView(activeAction.value, key);
	cancellingDraft.value = true;
	try {
		try {
			await api.dismissDraft(view.conversation, key);
		} catch {
			if (chatViewIsCurrent(view)) {
				notify("Couldn't cancel this draft. Try again.", { type: "error" });
			}
			return;
		}
		// Cancelled for good on the server. A reload that fails now is not a failed cancel.
		if (!chatViewIsCurrent(view)) return;
		closeDraftPanel();
		previewOpen.value = false;
		try {
			await loadConversation(view.conversation);
		} catch (e) {
			console.warn("Jarvis: could not reload after cancelling a draft", e);
		}
		if (!chatViewIsCurrent(view)) return;
		// Still the live draft (the server answered `already`, or the reload failed): hide
		// it here for this session, so Cancel never looks dead. The rule itself, on the loaded
		// rows: _liveDraft is null while a turn runs (a panel Discard mid-turn).
		if (liveDraftRow(messages.value)?.name === key) hiddenDrafts.value.add(key);
		store.loadConversations();
	} finally {
		cancellingDraft.value = false;
	}
}

// Drafts a typed "show it" already took the person to: the next one is sent as a message.
const draftsShownOnRequest = new Set();
// The draft card, or its error card, is the one `.jv-action.jv-summary` in the thread.
function scrollDraftCardIntoView() {
	const el = threadEl.value?.querySelector(".jv-action.jv-summary");
	if (!el) return scrollBottom(true);
	const reduced =
		window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
	el.scrollIntoView?.({ block: "nearest", behavior: reduced ? "auto" : "smooth" });
}

// --- action:pending confirm card (write-safety gate, issue #186) ---
// A gated ERP write (create/update/submit/cancel/delete/amend/run_method/
// send_email) is parked server-side; the owner gets a realtime action:pending
// event carrying a one-time token. confirm_tool(token) is the ONLY path that
// runs the parked call. Discard just drops the card - the token expires server
// side, no backend call needed.
// A QUEUE of parked confirmations, keyed by token (issue #186, R3 fix for #4):
// a single turn can park more than one gated write, and each keeps its OWN
// confirmable card + busy/error state. Each item:
// { conversation, token, tool, summary, preview, run_id, busy, error }.
const safetyUpdateNotice = ref(null);
const safetyUpdateQueue = ref([]);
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
function enqueueSafetyUpdateNotice(notice) {
	if (!safetyUpdateNotice.value) {
		safetyUpdateNotice.value = notice;
		return;
	}
	safetyUpdateQueue.value = [...safetyUpdateQueue.value, notice];
}
function observePassiveSafetyUpdates(rows) {
	for (const row of rows || []) {
		const notice = passiveSafetyUpdate(row);
		if (!notice) continue;
		settleSafetyUpdateNotice(notice.token, notice.message);
	}
}
function dismissSafetyUpdateNotice() {
	safetyUpdateNotice.value = safetyUpdateQueue.value[0] || null;
	safetyUpdateQueue.value = safetyUpdateQueue.value.slice(1);
}
// Which card's Approve & run is in flight. pa.busy alone disables BOTH of a
// runnable card's buttons (so a double-click can't fire twice) but can't say
// WHICH one is running - this is just the label disambiguator (P1, skill
// approve-and-run).
const approveRunBusyToken = ref(null);

// What the hint offers depends on how many cards are stacked: with one there
// is nothing to select, with several the useful thing to teach is that both
// all-at-once and pick-a-few work.
// An "Earlier" card (parked before the user's latest message) never gets the
// bare-phrase hint: only its number binds it (lib/typedCardReply.js).
const typedApprovalHint = computed(() => hintFor(visiblePendingActions.value));
// The conversation whose last send was a typed yes/no that bound no card. The note
// stays while an older card is still on screen there, and clears with the last one.
const olderCardsNoteFor = ref("");
const showOlderCardsNote = computed(
	() =>
		!!olderCardsNoteFor.value &&
		olderCardsNoteFor.value === currentId.value &&
		visiblePendingActions.value.some((pa) => !isRecentCard(pa))
);
const olderCardsNoteText = computed(() =>
	showOlderCardsNote.value
		? "An earlier action card is still waiting. Use its buttons or the Approval Board."
		: ""
);
// What DraftCard is told about each server draft card on screen, built once per change of its
// inputs (not once per render, which a streamed token triggers): its state, its place in the
// stack and the stack's hint, whether its form is open ("Editing") and whether its form or
// preview is being built.
const draftCtxByToken = computed(() =>
	toolDraftCtxMap({
		items: visiblePendingActions.value,
		streaming: convStreaming.value,
		stackHint: typedApprovalHint.value,
		editingToken: draftPanel.value?.tool ? draftPanel.value.token : "",
		buildingToken: toolDraftBuilding.value,
	})
);
// The receipt of a decided server draft card says what the State Table says (S6 to S10). A decided
// row carries no card, so the server stamps it `draft_receipt` (lib/draftReceipt isDraftReceiptRow).
// A decided row only ever reaches the screen from a reload that carries the stamp (a live tool:result
// with an outcome is dropped, the chat reloads after every decision), so nothing is remembered here.
// Any other row: null, the chip as before.
function draftReceiptFor(m) {
	return isDraftReceiptRow(m) ? draftReceipt(m) : null;
}
// The stack's hint, drawn under the stack when its last card is a draft card with no line for it.
const orphanHint = computed(() =>
	orphanStackHint({
		items: visiblePendingActions.value,
		ctxMap: draftCtxByToken.value,
		stackHint: typedApprovalHint.value,
	})
);
// A typed edit panel that was open when a server draft card arrived: its Save has no typed
// draft to act on. The panel stays open, shows DRAFT_STALE_TEXT, and its save buttons are off;
// the X still closes it, which clears the flag.
const draftPanelStale = ref(false);
// The form of a server draft card (`panel.tool`) is not stale because a draft is parked: it IS
// the parked draft's form, with its own dead-token rule (draftPanelDead below).
watch([hasParkedDraft, draftPanel], ([parked, panel], [, previous]) => {
	draftPanelStale.value = nextPanelStale(draftPanelStale.value, {
		panelOpen: !!panel && !panel.tool,
		panelChanged: panel !== previous,
		parked,
	});
});

// A legacy container (persona v0.39, pre write-safety) may still emit a
// jarvis-action card for a gated write verb / an email whose own action button
// was removed. During the rollout window we render this note in place of the
// dead button instead of a card that can never act (R3 fix for #12/#13).
const LEGACY_GATE_NOTE =
	"Waiting for the confirmation card. If it does not appear shortly, ask me to try again.";

// The card's headline: the event's own summary, or the described-intent's.
// A sensitive change gets the safety confirm. Payment, sign-in and Approve & run keep their own cards.
function isSafetyCard(pa) {
	const c = pendingCardOf(pa);
	return (
		!!c &&
		c.risk === "sensitive" &&
		!c.approve_run &&
		!["pay_approval", "login_request", "login_consent"].includes(c.kind)
	);
}

function pendingSummaryOf(pa) {
	if (!pa) return "";
	const call = parsePendingConnectorSummary(pa.summary || (pa.preview && pa.preview.summary));
	if (call) {
		const key = call.connector;
		return connectorRowLabel(
			{ ...call, args: pa.args },
			{ tense: "present", known: connectorOptionFor(key) }
		);
	}
	// A card with no structured form still reads in plain words, never as a raw tool id.
	return plainSummary(pa.summary || (pa.preview && pa.preview.summary) || "", pa.tool) || "";
}
// The "will send/execute on confirm" caption carried on either preview shape.
function pendingNoteOf(pa) {
	const pv = pa && pa.preview;
	return (pv && pv.note) || "";
}
// For a previewable dry-run, show the would-be result; described-intent
// (send_email) has no dry-run doc, so nothing extra to dump.
function pendingPreviewOf(pa) {
	const pv = pa && pa.preview;
	if (!pv || pv.described) return "";
	const w = pv.would;
	if (w == null) return "";
	return typeof w === "string" ? w : prettyJson(w);
}
// A create_docs card renders as bullet lines (one per created record) rather than
// a raw JSON dump. Returns null for every other tool, so the <pre> fallback runs.
// The model-authored notes are NOT rendered here - see batchFromPreview.
function pendingBatchOf(pa) {
	if (!pa || pa.tool !== "create_docs") return null;
	return batchFromPreview(pa.preview);
}
// The raw dry-run preview JSON, shown behind the card's Details expander (the
// same string the pre-F9 card dumped directly).
function pendingDetailsOf(pa) {
	return pendingPreviewOf(pa);
}
// Wall-clock expiry (F15), legacy Redis cards only: a coarse tick flips one to its
// "expired" state once its 15-min token TTL lapses. A pending-action card carries
// no expires_at and never expires. Real enforcement stays server-side.
const pendingNowMs = ref(Date.now());
let _expiryTick = null;
onMounted(() => {
	_expiryTick = setInterval(() => {
		pendingNowMs.value = Date.now();
	}, 15000);
	// Phase-0 admission: refresh the queued chip's position when the tab
	// regains focus (poll-on-focus fallback for a missed queue:position push).
	window.addEventListener("focus", refreshQueuePositionOnFocus);
});
onUnmounted(() => {
	if (_expiryTick) clearInterval(_expiryTick);
	stopPendingPoll();
	window.removeEventListener("focus", refreshQueuePositionOnFocus);
});
function pendingExpiredOf(pa) {
	return pendingExpiry(pa && pa.expires_at, pendingNowMs.value).expired;
}
function pendingAgeOf(pa) {
	return proposedLabel(pa && pa.created_at, pendingNowMs.value);
}
// Drop one card from the queue by its token (confirm-success / discard / expiry).
function removePending(token) {
	if (!token) return;
	pendingActions.value = pendingActions.value.filter((x) => x.token !== token);
}

function settleSafetyUpdateNotice(token, message) {
	const seen = safetySettledTokens.value.has(token);
	safetySettledTokens.value = new Set(safetySettledTokens.value).add(token);
	// A direct response can arrive after its passive terminal receipt. Always
	// repair the card state, but enqueue the Done-only explanation once.
	removePending(token);
	if (!seen) {
		enqueueSafetyUpdateNotice({
			token,
			message: message || SAFETY_UPDATE_COPY,
		});
	}
}

// A direct Confirm, Approve & run, or Discard can race a close migration. The
// endpoint then returns the same terminal safety_update envelope as a durable
// receipt (lib/chatCardActions outcome.safety). Treat it as that receipt
// immediately: exclude only its token, drop only its card, and give the person
// the one Done-only explanation. A later transcript reload sees the exclusion
// and cannot add a duplicate notice.
// Enqueue a parked confirmation, deduped by token (a resync + a live event can
// both carry the same card).
// PR-1: build a confirm-card queue item from a durable pending action-row (a
// role="tool" Jarvis Chat Message with tool_status="pending"), so the card renders
// from the reliable message pipeline. pendingCardOf reads preview.card unchanged.
function _rowExpiresEpoch(s) {
	if (!s) return null;
	// The row's expires_at is a site-timezone datetime string; parse to epoch seconds
	// for the countdown. Best-effort: a live push carries the authoritative epoch and
	// the server enforces the real TTL, so null here just omits the client countdown.
	const t = Date.parse(String(s).replace(" ", "T"));
	return Number.isFinite(t) ? Math.round(t / 1000) : null;
}
function pendingActionFromRow(m, convId) {
	return {
		conversation: convId,
		token: m.tool_call_id,
		tool: m.tool_name,
		summary: "",
		preview: { card: m.pending_card },
		run_id: null,
		// Server epoch on every pending row (a legacy one: its own creation); never a
		// local-time parse (sortPendingCards falls back to expires_at when null).
		created_at: m.created_at ?? null,
		expires_at: _rowExpiresEpoch(m.expires_at),
		seq: m.seq ?? null,
		recent: m.recent !== false,
		pending_card_safe: m.pending_card_safe === true,
	};
}
function seedPendingFromRows(msgs, convId) {
	for (const m of msgs || []) {
		if (
			m &&
			m.role === "tool" &&
			m.tool_status === "pending" &&
			m.pending_card &&
			m.pending_card_safe === true &&
			m.tool_call_id
		) {
			enqueuePending(pendingActionFromRow(m, convId));
		}
	}
}
// Tokens with a Confirm/Discard RPC currently in flight (confirmPending /
// discardPending / approveAndRunPending). While a token is in here, the 2.5 s
// pending poll / resync must not re-show its card: the RPC's own response
// already removed it, but a STALE resync request issued just before the RPC
// committed can still return the token as live and race the removal, re-adding
// a card the user already acted on. Cleared once the acting function's whole
// settle sequence (removePending + reload) has run.
const inflightTokens = new Set();

function enqueuePending(card) {
	if (!card || !card.token || card.pending_card_safe !== true) return;
	if (safetySettledTokens.value.has(card.token)) return;
	if (inflightTokens.has(card.token)) return;
	if (pendingActions.value.some((x) => x.token === card.token)) return;
	pendingActions.value.push({
		conversation: card.conversation,
		token: card.token,
		tool: card.tool,
		summary: card.summary || "",
		preview: card.preview || null,
		run_id: card.run_id || null,
		created_at: card.created_at || null,
		expires_at: card.expires_at || null,
		seq: card.seq ?? null,
		recent: card.recent !== false,
		pending_card_safe: true,
		busy: false,
		error: null,
	});
}

// Applies what lib/chatCardActions decided for a card's Confirm / Approve & run / Discard answer
// (confirmReplyOutcome, dismissReplyOutcome): the safety-update notice, a kept card with its error
// and toast, or a spent card taken off the list (with its toast, or a reload of the chat, and the
// queued chip of a continuation that is waiting for a slot).
async function applyCardOutcome(out, { token, view, cardById }) {
	if (out.safety) {
		settleSafetyUpdateNotice(token, out.safety.message);
		return;
	}
	if (out.fate === "kept") {
		const card = cardById();
		if (card) card.error = out.cardError;
		notify(out.message, { type: "error" });
		return;
	}
	removePending(token);
	if (out.toast) {
		notify(out.message, { type: "error" });
		return;
	}
	if (out.reload) {
		await loadConversation(view.conversation);
		if (!chatViewIsCurrent(view)) return;
		store.loadConversations();
	}
	// SUX-3/SUXI-2: the continuation turn queued (all slots taken). Show the
	// standard queued chip + lock the composer so the card doesn't vanish into
	// silence after the "Change saved" ack clears (mirrors send()'s r.queued).
	if (out.queued) {
		queuedTurn.value = out.queued;
		sending.value = true;
	}
}

function isRecordsItem(pa) {
	return !isSafetyCard(pa) && isRecordsCard(pendingCardOf(pa));
}
// The one-card create ended on the server (the last row made, "Leave them", or the last open row
// left out): settle it like any other confirm, from the reply of the call that ended it.
async function onRecordsEnded(pa, r) {
	if (!pa) return;
	const token = pa.token;
	const view = captureChatView(token);
	if (pa.conversation !== view.conversation || !pendingActionIsCurrent(view)) return;
	const cardById = () =>
		pendingActions.value.find(
			(x) => x.token === token && x.conversation === view.conversation
		);
	inflightTokens.add(token);
	try {
		const left = r && r.pa_status === "Discarded";
		const out = left
			? dismissReplyOutcome(r)
			: confirmReplyOutcome(r, { draft: false, expired: false });
		if (!left) settledFromConfirm(pa, r, out, false);
		await applyCardOutcome(out, { token, view, cardById });
	} finally {
		if (chatViewIsCurrent(view)) inflightTokens.delete(token);
	}
}

async function confirmPending(pa) {
	if (!pa || pa.busy) return;
	// Defense in depth behind the disabled button: never dispatch a continuation
	// turn while the parent turn is still streaming this conversation (#223).
	if (convStreaming.value) return;
	// This confirm acts on THIS card's specific token. A realtime action:pending
	// event or a resync can add/remove other cards while the request is in flight
	// - only the same-token card's state is touched on resolve, so a slow older
	// call can never clear/error a different unconfirmed card (in-flight-race
	// guard, R1/Task7).
	const token = pa.token;
	const view = captureChatView(token);
	if (pa.conversation !== view.conversation || !pendingActionIsCurrent(view)) return;
	const cardById = () =>
		pendingActions.value.find(
			(x) => x.token === token && x.conversation === view.conversation
		);
	pa.busy = true;
	pa.error = null;
	inflightTokens.add(token);
	noteSettleAnchor(token);
	holdLoader(view.conversation);
	try {
		const r = await api.confirmTool(token, view.conversation);
		if (!pendingActionIsCurrent(view)) return;
		const out = confirmReplyOutcome(r, {
			draft: isToolDraftItem(pa),
			expired: pendingExpiry(pa.expires_at, Date.now()).expired,
		});
		settledFromConfirm(pa, r, out, false);
		await applyCardOutcome(out, { token, view, cardById });
	} catch (e) {
		if (!pendingActionIsCurrent(view)) return;
		const card = cardById();
		if (card) card.error = thrownCardError(e, "confirm");
	} finally {
		releaseLoader(view.conversation);
		// The switch watcher already dropped this view's in-flight token. Do not
		// delete a same-token action started by a later A view after A → B → A.
		if (chatViewIsCurrent(view)) {
			const card = cardById();
			if (card) card.busy = false;
			inflightTokens.delete(token);
		}
	}
}
// Approve & run (P1, skill approve-and-run): modeled on confirmPending above,
// but calling the SIBLING endpoint jarvis.chat.actions_api.approve_and_run,
// which both confirms this card's step 1 AND opens the armed skill's
// uninterrupted run (D-RUN) - covered writes after this one then execute with
// receipts instead of parking their own cards. Same {ok,...}/
// InvalidConfirmation/storage-unavailable envelope as confirm_tool, so it reads
// the reply with the same confirmReplyOutcome - the two must not drift in what a
// failure looks like to the user. Only reachable from this
// card's own "Approve & run" button - never from the typed go-ahead path.
async function approveAndRunPending(pa) {
	if (!pa || pa.busy) return;
	// Same defense in depth as confirmPending (#223): never dispatch while the
	// parent turn is still streaming this conversation.
	if (convStreaming.value) return;
	const token = pa.token;
	const view = captureChatView(token);
	if (pa.conversation !== view.conversation || !pendingActionIsCurrent(view)) return;
	const cardById = () =>
		pendingActions.value.find(
			(x) => x.token === token && x.conversation === view.conversation
		);
	pa.busy = true;
	pa.error = null;
	approveRunBusyToken.value = token;
	inflightTokens.add(token);
	noteSettleAnchor(token);
	holdLoader(view.conversation);
	try {
		const r = await api.approveAndRun(
			token,
			view.conversation,
			approveAllCount(pendingCardOf(pa))
		);
		if (!pendingActionIsCurrent(view)) return;
		const out = confirmReplyOutcome(r, {
			draft: isToolDraftItem(pa),
			expired: pendingExpiry(pa.expires_at, Date.now()).expired,
		});
		settledFromConfirm(pa, r, out, true);
		await applyCardOutcome(out, { token, view, cardById });
	} catch (e) {
		if (!pendingActionIsCurrent(view)) return;
		const card = cardById();
		if (card) card.error = thrownCardError(e, "approve");
	} finally {
		releaseLoader(view.conversation);
		// See confirmPending: this continuation must not clear a later view's
		// matching token when the user leaves and returns while it is in flight.
		if (chatViewIsCurrent(view)) {
			const card = cardById();
			if (card) card.busy = false;
			if (approveRunBusyToken.value === token) approveRunBusyToken.value = null;
			inflightTokens.delete(token);
		}
	}
}
// Resolution shared by the typed go-ahead and the Confirm button, so the two
// ways of approving a card cannot drift apart in what the user then sees.
// `r` is the envelope from the confirmation itself, already stripped of its card.
// `view` is captured before the typed message is sent. A response must never
// resync or queue a continuation in a chat selected after that send, including
// an A → B → A return while the server is resolving the typed confirmation.
async function onTypedConfirmResolved(r, view = captureChatView()) {
	if (!chatViewIsCurrent(view)) return;
	if (r && r.ok === false) {
		// A storage wobble means the write did NOT run, and the card has already
		// been retired on screen, so say so plainly rather than leave them guessing.
		if (confirmationStorageUnavailable(r)) {
			notify(r.error.message, { type: "error" });
			await resyncPendingConfirmations(view.conversation);
			if (!chatViewIsCurrent(view)) return;
			return;
		}
		if (r.error && r.error.type === "InvalidConfirmation") {
			// Mirrors confirmPending's InvalidConfirmation branch: a settled card
			// carrying a specific reason_code says why, not the opaque guess.
			notify(
				chatSettledReason(r) ||
					"That confirmation is no longer valid. Ask me to try the action again.",
				{ type: "error" }
			);
			return;
		}
		// The token was spent and the write failed. A durable "failed" receipt chip
		// is already in the transcript; reload so it is what the user sees.
		await loadConversation(view.conversation);
		if (!chatViewIsCurrent(view)) return;
		store.loadConversations();
		return;
	}
	await loadConversation(view.conversation);
	if (!chatViewIsCurrent(view)) return;
	store.loadConversations();
	// The continuation turn queued behind other work. Same chip the button raises,
	// so an approved action never vanishes into silence.
	if (r && r.queued) {
		queuedTurn.value = {
			run_id: r.run_id,
			message_id: r.message_id,
			position: r.queued_position || null,
		};
		sending.value = true;
	}
}
// Dismiss: consume the token server-side (closes the 15-min replay window and
// stops the card re-surfacing on reload), leave a durable "discarded" receipt
// chip, and queue a note so the agent's next turn learns it was vetoed. Fires NO
// agent turn. Storage/transport failures keep the card visible so an outage is
// not mistaken for a successful discard; the server-side token still self-expires.
async function discardPending(pa, { byHand = false } = {}) {
	if (!pa || pa.busy) return;
	const token = pa.token;
	const view = captureChatView(token);
	if (pa.conversation !== view.conversation || !pendingActionIsCurrent(view)) return;
	const cardById = () =>
		pendingActions.value.find(
			(card) => card.token === token && card.conversation === view.conversation
		);
	pa.busy = true;
	// Outer try/finally guards the WHOLE settle sequence (including the reload
	// below), not just the RPC, so a stale resync in flight during that reload
	// still can't re-add this token (see inflightTokens above).
	inflightTokens.add(token);
	noteSettleAnchor(token);
	try {
		const r = byHand
			? await signedInByHand({ card: token, conversation: view.conversation })
			: await api.dismissTool(token, view.conversation);
		if (!pendingActionIsCurrent(view)) return;
		// Re-fetch (applyCardOutcome) so the durable "discarded" chip shows in the thread.
		const out = dismissReplyOutcome(r);
		if (out.fate === "gone" && !out.safety && !out.toast) recordSettled(pa, "cancelled");
		await applyCardOutcome(out, { token, view, cardById });
	} catch (e) {
		if (!pendingActionIsCurrent(view)) return;
		const card = cardById();
		if (card) card.error = thrownCardError(e, "dismiss");
	} finally {
		// A stale direct dismissal must leave a later view's in-flight guard
		// untouched. The synchronous switch reset owns the old guard instead.
		if (chatViewIsCurrent(view)) {
			const card = cardById();
			if (card) card.busy = false;
			inflightTokens.delete(token);
		}
	}
}

// The person signed in by hand: the same settle, but the agent is not told they declined.
function signedInPending(pa) {
	return discardPending(pa, { byHand: true });
}

// Next step offered on a create receipt (#621). The button opens the normal
// confirm card (the server parks the same card the assistant's own submit /
// workflow call gets, as the person), then the card is pulled in with the usual
// resync. It is hidden once a later receipt in the thread acted on that record.
// The records a submit / workflow receipt already acted on (confirmed, or auto-applied
// without a card; a failed or discarded one leaves the step open), plus any step a
// refusal said is gone.
const nextStepActed = computed(() => {
	return nextStepActedKeys(visibleMessages.value, nextStepGone.value);
});
function nextStepDone(m) {
	if (m.tool_name !== "create_doc") return false;
	const me = receiptRecord(m);
	return nextStepActed.value.has(`${me.doctype}|${me.name}`);
}
function hideNextStep(step) {
	nextStepGone.value = new Set(nextStepGone.value).add(`${step.doctype}|${step.name}`);
}
async function proposeNext(m, step) {
	const view = captureChatView(m?.name || "");
	if (nextBusyKey.value || !messageActionIsCurrent(view)) return;
	nextBusyKey.value = view.token;
	try {
		const r = await api.proposeNextAction(view.conversation, step);
		if (!messageActionIsCurrent(view) || nextBusyKey.value !== view.token) return;
		if (r && r.ok === false) {
			const refusal = nextStepRefusal(r);
			notify(refusal.message, { type: "error" });
			if (shouldHideNextStep(refusal)) hideNextStep(step);
			return;
		}
		await resyncPendingConfirmations(view.conversation);
		if (!messageActionIsCurrent(view) || nextBusyKey.value !== view.token) return;
	} catch (e) {
		if (!messageActionIsCurrent(view) || nextBusyKey.value !== view.token) return;
		notify(actionErrorCopy("Couldn't open that step", e), { type: "error" });
		hideNextStep(step);
	} finally {
		if (messageActionIsCurrent(view) && nextBusyKey.value === view.token)
			nextBusyKey.value = "";
	}
}

// The buttons of a server draft card and its form. Create is the Confirm button's handler and
// Cancel the Discard button's, each with the item's busyKind set around it
// (lib/toolDraftHost.withBusyKind) so the card shows its working state and ignores a second
// press. Every reply, a refusal, an already-decided card and a thrown error are handled by
// confirmPending / discardPending. Edit and Preview build the form's model (lib/toolDraftHost
// openToolDraftPanel / openToolPreview: build, snapshot, guard, then show); Save, Discard and
// the dead-token rule of the form are in the same file.
// ---- approval cards after the click (A6) ----------------------------------------------------
// A card the server spent leaves pendingActions at once, so the thread would only keep the receipt
// chip. This session keeps one record per answered card (done, failed, cancelled) and draws it
// where the card was: the header and one footer line. Memory only; a reload shows the receipt.
const settledApprovals = ref([]);
const shownSettledApprovals = computed(() =>
	settledUncovered(
		settledApprovals.value.filter((r) => r.conversation === currentId.value),
		visibleMessages.value
	)
);
// Where each record is drawn: after the thread row it was answered under (record.after), so a row
// that arrives later (the working loader, the reply) sits below it. A record whose row is gone
// (reload, another chat state) keeps the old place, after the whole thread.
const settledBySlot = computed(() =>
	settledSlots(
		shownSettledApprovals.value,
		threadRows.value.map((m) => m.name)
	)
);
// The anchor is taken at the click, not when the server answers: by then the continuation turn's
// own row may already be in the thread, and the card would be drawn below its loader.
const settleAnchors = new Map();
function noteSettleAnchor(token) {
	settleAnchors.set(token, settleAnchorFor(token, messages.value, visibleMessages.value));
}
function recordSettled(pa, state, extra = {}) {
	if (!pa || isToolDraftItem(pa) || isSafetyCard(pa) || isNewAgentCard(pa)) return;
	const card = pendingCardOf(pa);
	const after = settleAnchors.has(pa.token)
		? settleAnchors.get(pa.token)
		: settleAnchorFor(pa.token, messages.value, visibleMessages.value);
	settleAnchors.delete(pa.token);
	settledApprovals.value = [
		...settledApprovals.value.filter((r) => r.token !== pa.token),
		{
			token: pa.token,
			conversation: pa.conversation,
			card,
			tool: pa.tool,
			summary: pendingSummaryOf(pa),
			state,
			at: Date.now(),
			// the last row of the thread now: the card was drawn below it (see settledBySlot)
			after,
			...extra,
		},
	].slice(-20);
}
// The server's answer to Confirm / Approve all, read for the record: a tool that failed after
// the token was spent comes back as ok:false with its reason; anything else gone is done.
function settledFromConfirm(pa, r, out, approveAll) {
	if (out.fate !== "gone" || out.safety || out.toast) return;
	if (r && r.ok === false) {
		// The token is spent (the server moved the card to Failed), so there is nothing to retry:
		// the record says why and the footer says to ask again.
		recordSettled(pa, "failed", { reason: failureReasonOf(r) });
		return;
	}
	const name = r && (r.name || (r.doc && r.doc.name) || "");
	// Approve all: step 1 is done, the other steps run in the turn that follows; the record stays
	// "running" (with a tick per finished step) until that turn ends (finishApproveRuns).
	recordSettled(pa, approveAll ? "running" : "done", {
		approveAll,
		result: doneResultOf(pendingCardOf(pa), { name, href: (r && r.doc_url) || "" }),
		// The words the saved tool row will draw ("Created Task TASK-1", Open link), so the hand-off
		// from this record to that row changes nothing on screen. Only when the reply names a
		// record to link (rowCardOf); otherwise the record keeps its own words.
		rowCard: approveAll ? null : rowCardOf(pa.tool, r),
	});
}
// "Approve all" progress, folded per approved card from the run's events; an event that lands
// before its record exists is kept here and read when the record is drawn.
const approveProgress = ref({});
function onApproveStep(p) {
	if (!p || !p.token) return;
	approveProgress.value = {
		...approveProgress.value,
		[p.token]: foldStepEvent(approveProgress.value[p.token], p),
	};
}
// The turn after an Approve all ended (run:end / run:error): the records still running are over.
// A step that did not finish makes the record a failure; otherwise it is done.
function finishApproveRuns(conversation) {
	if (
		!settledApprovals.value.some(
			(r) => r.state === "running" && r.conversation === conversation
		)
	)
		return;
	settledApprovals.value = settledApprovals.value.map((r) => {
		if (r.state !== "running" || r.conversation !== conversation) return r;
		const failed = stepViewOf(approveProgress.value[r.token]).failed;
		return failed
			? { ...r, state: "failed", reason: `Stopped at: ${failed.label}`, at: Date.now() }
			: { ...r, state: "done", at: Date.now() };
	});
}
// `at` is fixed when the card is first seen so the relative time does not drift on each poll.
const shownBoardAnswered = computed(() =>
	boardAnswered.value.filter((r) => r.conversation === currentId.value)
);
function applyBoardAnswered(conversation, rows) {
	const seen = new Map(boardAnswered.value.map((r) => [r.token, r]));
	const mine = (Array.isArray(rows) ? rows : [])
		.filter((r) => r && r.token)
		.map((r) => ({
			token: r.token,
			verdict: r.verdict === "rejected" ? "rejected" : "approved",
			by: r.by || "",
			tool: r.tool || "",
			card: r.card || null,
			conversation,
			at: (seen.get(r.token) || {}).at || Date.now() - (Number(r.age_s) || 0) * 1000,
		}));
	boardAnswered.value = [
		...boardAnswered.value.filter((r) => r.conversation !== conversation),
		...mine,
	];
}
// "Send email, by Priya Accounts": the action's fixed title, then who answered.
function boardSubOf(rec) {
	const title = approvalViewOf(rec.card, { tool: rec.tool }).title;
	return rec.by ? `${title}, by ${rec.by}` : title;
}
function boardAnsweredProps(rec) {
	return {
		state: "board",
		title: "Answered on the Approval Board",
		sub: boardSubOf(rec),
		verdict: rec.verdict,
		at: rec.at,
		now: pendingNowMs.value,
	};
}
function approvalViewFor(pa, card) {
	return approvalViewOf(card || pendingCardOf(pa), {
		tool: pa.tool,
		summary: pa.summary || "",
	});
}
// The state a still-open card is in when it is no longer an ask: expired, running (Approve all),
// or failed (the server kept it and said why).
function openApprovalState(pa) {
	if (pendingExpiredOf(pa)) return "expired";
	if (pa.busy && approveRunBusyToken.value === pa.token) return "running";
	if (pa.error && !pa.busy) return "failed";
	return "";
}
function openApprovalProps(pa) {
	const state = openApprovalState(pa);
	const view = approvalViewFor(pa);
	const ph = view.phases;
	if (state === "expired")
		return { state, title: "This request expired", footer: "Ask Jarvis again to redo it." };
	if (state === "running")
		return {
			state,
			title: ph.done,
			footer: "Delete and cancel will still ask",
			runningLabel: "Running…",
		};
	return {
		state,
		title: `Couldn't ${ph.failed}`,
		sub: (pa.error && pa.error.message) || "",
		canRetry: true,
	};
}
function settledApprovalProps(rec) {
	const view = approvalViewOf(rec.card, { tool: rec.tool, summary: rec.summary });
	const ph = view.phases;
	const base = { state: rec.state, at: rec.at, now: pendingNowMs.value };
	const steps = stepViewOf(approveProgress.value[rec.token]);
	if (rec.state === "running")
		return {
			...base,
			title: ph.done,
			sub: steps.sub,
			ticks: steps.ticks,
			footer: "Delete and cancel will still ask",
			runningLabel: "Running…",
		};
	if (rec.state === "done")
		return {
			...base,
			title: rec.rowCard ? rec.rowCard.title : ph.done,
			// the one-card create's id range and "k failed" line, as the saved row draws it
			sub: (rec.rowCard && rec.rowCard.sub) || "",
			ticks: steps.ticks,
			result: (rec.rowCard && rec.rowCard.result) || rec.result || { label: "", href: "" },
		};
	if (rec.state === "failed")
		return {
			...base,
			title: `Couldn't ${ph.failed}`,
			sub: rec.reason || "",
			ticks: steps.ticks,
			canRetry: false,
			footer: "Ask Jarvis to try again.",
		};
	return { ...base, state: "cancelled", title: ph.cancelled, footer: ph.nothing };
}

async function createToolDraft(pa) {
	const started = await withBusyKind(pa, "create", confirmPending);
	// A Create that spends the card without a receipt (State S10: the record changed after the
	// draft was made) takes the card off the list and toasts the reason; the decided row, which
	// carries the "Not saved ..." receipt, is only loaded by a reload. confirmPending stays as it is.
	if (
		started &&
		receiptReloadNeeded({
			token: pa.token,
			conversation: pa.conversation,
			currentConversation: currentId.value,
			items: pendingActions.value,
			rows: messages.value,
		})
	)
		await loadConversation(pa.conversation);
}
const toolDraftBuilding = ref("");
// The preview of a server draft card: { token, model } (the model's calculated cells are the card's).
const toolPreview = ref(null);
const toolPreviewItem = computed(() =>
	toolPreview.value
		? pendingActions.value.find((x) => x.token === toolPreview.value.token)
		: undefined
);
// A preview holds no edits: it closes when its card goes (confirmed, discarded, replaced, chat switched).
watch(
	() => !!toolPreview.value && !toolPreviewItem.value,
	(gone) => {
		if (gone) toolPreview.value = null;
	}
);
// The open form of a server draft card whose card is no longer pending: the banner, Save off,
// the fields stay (never closed or rebuilt silently).
const draftPanelDead = computed(() =>
	toolPanelDead(draftPanel.value, visiblePendingActions.value)
);
const toolNotices = computed(() => toolPanelNotices(draftPanel.value, draftPanelDead.value));
// The footer of the form of a server draft: the primary's words and which buttons are off
// (lib/toolDraftSheet.js, shared with the phone's sheet).
const toolFoot = computed(() =>
	toolFooterState(draftPanel.value, {
		dead: draftPanelDead.value,
		streaming: convStreaming.value,
	})
);
// What the lib doors need from this view.
const toolDeps = {
	find: (token, conversation) =>
		pendingActions.value.find((x) => x.token === token && x.conversation === conversation),
	capture: captureChatView,
	pendingCurrent: pendingActionIsCurrent,
	chatCurrent: chatViewIsCurrent,
	panel: () => draftPanel.value,
	setPanel: (model) => {
		draftPanel.value = model;
	},
	closePanel: () => closeDraftPanel(),
	build: (action) => buildDraftModel(action),
	autoOpen: (model) => applyAutoOpen(model, null),
	building: () => toolDraftBuilding.value,
	setBuilding: (token) => {
		toolDraftBuilding.value = token;
	},
	setPreview: (preview) => {
		toolPreview.value = preview;
	},
	notify: (text, opts) => notify(text, opts),
	warn: (...args) => console.warn(...args),
	streaming: () => convStreaming.value,
	inflight: inflightTokens,
	removePending: (token) => removePending(token),
	reload: (conversation) => loadConversation(conversation),
	refreshChats: () => store.loadConversations(),
	showQueued: (r) => showQueuedContinuation(r),
	save: (token, conversation, values) => api.saveDraftCard(token, conversation, values),
	agent: () => brand.agentName,
	thrown: (e, fallback) => thrownActionError(e, fallback),
	metaFields: (doctype) => (_formMetaCache[doctype] || {}).fields,
	afterMarks: (mark) =>
		nextTick(() => focusFirstMark(toolPreviewPanel() || draftPanelEl.value, mark)),
	create: (pa) => createToolDraft(pa),
	discard: (pa) => withBusyKind(pa, "cancel", discardPending),
};
function cancelToolDraft(pa) {
	return cancelToolItem(pa, toolDeps);
}
async function openToolDraft(pa) {
	rememberToolOpener(pa, "Edit");
	const result = await openToolDraftPanel(pa, toolDeps);
	if (result === "failed") focusAfterFailedOpen();
	return result;
}
function previewToolDraft(pa) {
	rememberToolOpener(pa, "Preview");
	return openToolPreview(pa, toolDeps);
}
function saveToolDraft(panel = draftPanel.value) {
	return saveToolPanel(panel, toolDeps);
}
function discardToolPanel(panel = draftPanel.value) {
	return discardFromForm(panel, toolDeps);
}
function onToolPreviewConfirm() {
	const pa = toolPreviewItem.value;
	toolPreview.value = null;
	if (pa) createToolDraft(pa);
}
// Edit in the Review panel: the form is built first and the read view stays up until it is ready,
// so the panel is never closed and reopened between the two.
async function onToolPreviewEdit() {
	const pa = toolPreviewItem.value;
	if (!pa) return;
	const result = await openToolDraftPanel(pa, toolDeps);
	if (result !== "failed") toolPreview.value = null;
}

// ---- the one Review panel (DraftReviewPanel) over a server draft ---------------------------
// The read view shows the preview's model (the card's own numbers); once the form is built, the same
// panel shows it (mode "edit"); Done goes back to the read view of the form's model, edits kept.
const toolReviewRef = ref(null);
const toolReviewModel = computed(() =>
	draftPanel.value && draftPanel.value.tool
		? draftPanel.value
		: toolPreview.value
		? toolPreview.value.model
		: null
);
const toolReviewMode = computed(() =>
	draftPanel.value && draftPanel.value.tool && !draftPanel.value.reviewRead ? "edit" : "read"
);
const toolReviewFoot = computed(() => {
	const form = draftPanel.value && draftPanel.value.tool ? draftPanel.value : null;
	if (form)
		return {
			label: toolFoot.value.primaryLabel,
			disabled: toolFoot.value.primaryDisabled,
			title: toolFoot.value.primaryTitle,
			cancelDisabled: toolFoot.value.discardDisabled,
		};
	const busy = !!(toolPreviewItem.value && toolPreviewItem.value.busy);
	return {
		label: toolPreview.value ? toolPrimaryLabel(toolPreview.value.model) : "Create",
		disabled: previewPrimaryDisabled({ streaming: convStreaming.value, busy }),
		title: "",
		cancelDisabled: busy,
	};
});
function onReviewClose() {
	if (draftPanel.value && draftPanel.value.tool) return onDraftCloseClick();
	toolPreview.value = null;
}
function onReviewCreate() {
	if (draftPanel.value && draftPanel.value.tool) return saveToolDraft();
	return onToolPreviewConfirm();
}
function onReviewEdit() {
	if (draftPanel.value && draftPanel.value.tool) {
		draftPanel.value.reviewRead = false;
		return undefined;
	}
	return onToolPreviewEdit();
}
function onReviewDone() {
	if (draftPanel.value && draftPanel.value.tool) draftPanel.value.reviewRead = true;
}
async function onReviewCancel() {
	if (draftPanel.value && draftPanel.value.tool) return discardToolPanel();
	const pa = toolPreviewItem.value;
	toolPreview.value = null;
	if (pa) await cancelToolDraft(pa);
	return undefined;
}
// ---- the keyboard, focus and upkeep of the panels of a server draft card -------------------
// (lib/toolDraftKeys; the typed edit panel and the typed Preview are not touched.)
// The element of the Review panel (read view and form alike), or null while it is not open.
const toolPreviewPanel = () => (toolReviewRef.value && toolReviewRef.value.panelEl) || null;
const toolFormOpen = computed(() => !!draftPanel.value && !!draftPanel.value.tool);

// Escape closes an open Link menu first, then the Preview and a clean form; a form with edits stays (as a click on the
// backdrop does) and takes focus back. Tab stays inside the open panel. A key something inside
// the panel already took (a link menu, a row form) or an open dialog is left alone.
function onToolPanelKey(e) {
	if (!toolPreview.value && !toolFormOpen.value) return;
	if (e.key === "Tab") {
		if (e.defaultPrevented || e.isComposing || store.settingsOpen || modalIsOpen(document))
			return;
		const root = toolPreview.value
			? toolPreviewPanel()
			: toolPreviewPanel() || draftPanelEl.value;
		const to = tabWrapTarget(root, document.activeElement, e.shiftKey);
		if (to) {
			e.preventDefault();
			to.focus();
		}
		return;
	}
	const action = toolPanelKeyAction({
		key: e.key,
		defaultPrevented: e.defaultPrevented,
		composing: e.isComposing || e.keyCode === 229,
		dialogOpen: !!store.settingsOpen || modalIsOpen(document),
		preview: !!toolPreview.value,
		form: toolFormOpen.value,
		dirty: toolFormOpen.value && draftIsDirty(draftPanel.value),
		linkMenu: !toolPreview.value && draftLink.value.open && draftLink.value.items.length > 0,
	});
	if (!action) return;
	e.preventDefault();
	// closeDraftLink is the blur handler (it keeps the menu while its input has focus), so the menu
	// is closed the way the panel's own @link-close does
	if (action === "close-menu") draftLink.value = { ...draftLink.value, open: false };
	else if (action === "close-preview") toolPreview.value = null;
	else if (action === "close-form") closeDraftPanel();
	else if (toolPreviewPanel() || draftPanelEl.value)
		(toolPreviewPanel() || draftPanelEl.value).focus();
}
onMounted(() => window.addEventListener("keydown", onToolPanelKey));
onBeforeUnmount(() => window.removeEventListener("keydown", onToolPanelKey));

// Focus goes into a panel when it opens (the form: its first editable field; the Preview: its first
// control) and back to the card button that opened it when it closes, or to the composer when
// the card is gone or its button cannot take focus.
let toolOpener = null;
function rememberToolOpener(pa, label) {
	toolOpener = { token: pa.token, conversation: pa.conversation, label };
}
watch(
	() => (toolFormOpen.value ? draftPanel.value.token : ""),
	async (token) => {
		if (!token) return;
		await nextTick();
		const el = firstEditable(toolPreviewPanel() || draftPanelEl.value);
		if (el && typeof el.focus === "function") el.focus({ preventScroll: true });
	}
);
watch(
	() => (toolPreview.value ? toolPreview.value.token : ""),
	async (token) => {
		if (!token) return;
		await nextTick();
		const el = tabWrapTarget(toolPreviewPanel(), null, false);
		if (el) el.focus({ preventScroll: true });
	}
);
watch(
	[toolFormOpen, () => !!toolPreview.value],
	async ([form, preview], [wasForm, wasPreview]) => {
		if (!((wasForm && !form) || (wasPreview && !preview))) return;
		// the panel that closed is about to be replaced by another (Preview, then its Edit): leave focus to it
		if (form || preview || toolDraftBuilding.value) return;
		const opener = toolOpener;
		await nextTick();
		returnToolFocus(opener);
	}
);
// Back to the card button that opened a panel, else the composer. Nothing moves while another
// panel is open or building.
function returnToolFocus(opener) {
	if (toolFormOpen.value || toolPreview.value || toolDraftBuilding.value) return;
	if (!opener || opener.conversation !== currentId.value) return;
	const button = openerButton(document, opener.token, opener.label);
	if (button) button.focus();
	else composerRef.value?.focusInput?.();
}
// The form could not be built (a Preview that led to Edit has already closed): the focus watcher
// skipped its return while the build ran, so it goes back here.
function focusAfterFailedOpen() {
	return returnToolFocus(toolOpener);
}

// While the form is open its card can be replaced, confirmed or cancelled elsewhere: the pending
// list is re-read every few seconds, so the dead-draft banner shows without waiting for a focus
// event. Nothing is polled while no form is open.
let _toolFormPoll = null;
function stopToolFormPoll() {
	if (_toolFormPoll) clearInterval(_toolFormPoll);
	_toolFormPoll = null;
}
watch(
	() => (toolFormOpen.value ? draftPanel.value.token : ""),
	(token) => {
		stopToolFormPoll();
		if (!token) return;
		_toolFormPoll = setInterval(() => {
			if (currentId.value) resyncPendingConfirmations(currentId.value, "auto");
		}, TOOL_FORM_POLL_MS);
	}
);
onBeforeUnmount(stopToolFormPoll);

// The cells the card shows and the draft left blank (Hrs on a Timesheet) follow the person's edits:
// blank while their row is edited, the card's number while it is as drafted (see settleCalculatedCells).
watchCalculatedCells(watch, () => draftPanel.value);

// Resync (R3 fix for #3): re-fetch the current conversation's live parked
// confirmations so a reload / reconnect re-surfaces the cards that a realtime
// action:pending event delivered before the page was open. Deduped by token
// against whatever is already queued; freshness-guarded against a mid-flight
// conversation switch.
async function resyncPendingConfirmations(id, source) {
	const view = captureChatView();
	if (!id || id !== view.conversation) return;
	let items = null;
	let answered = [];
	try {
		const r = await api.listPendingConfirmations(view.conversation, source);
		// ok:false is a transient store blip (the strict owner-index read). Keep
		// whatever is already on screen and let the next poll tick retry; never
		// wipe the queue on a single bad read (that was the fail-closed hole that
		// hid every card the live push missed).
		if (r && r.ok === false) return;
		items = (r && r.data && r.data.pending) || [];
		answered = (r && r.data && r.data.answered) || [];
	} catch (e) {
		return;
	}
	if (!chatViewIsCurrent(view)) return; // navigated away, or returned to the same id, while in flight
	applyBoardAnswered(view.conversation, answered);
	if (!Array.isArray(items)) return;
	// A clean list is authoritative only for positively attested cards. Do not
	// let an old/raw list item bypass the per-card enqueue gate or retain a
	// cached Confirm card.
	items = items.filter(
		(it) => it?.pending_card_safe === true && it.conversation === view.conversation
	);
	// Reconcile the on-screen queue to the server's authoritative live set for
	// THIS conversation: DROP cards the store no longer holds (confirmed/expired,
	// or a stale token orphaned by a model restage) and ADD any a dropped
	// action:pending push missed. Cards for other conversations, and in-flight
	// (busy) confirms, are left untouched. Server truth (not a caught socket
	// frame) decides what shows. A token whose Confirm/Discard RPC is in flight
	// is never (re)added (P0c in-flight suppression) - see reconcilePending.
	const removedByCleanResync = pendingActions.value.some(
		(pa) =>
			pa.conversation === id &&
			!inflightTokens.has(pa.token) &&
			!items.some((it) => it.token === pa.token)
	);
	const { kept, toAdd } = reconcilePending(pendingActions.value, id, items, inflightTokens);
	// Server truth also says which kept cards are still "recent" (decision 6).
	const fresh = new Map(items.map((it) => [it.token, it]));
	for (const pa of kept)
		if (pa.conversation === id && fresh.has(pa.token))
			pa.recent = fresh.get(pa.token).recent !== false;
	pendingActions.value = kept;
	for (const it of toAdd) {
		enqueuePending({
			conversation: it.conversation,
			token: it.token,
			tool: it.tool,
			summary: it.summary || "",
			preview: it.preview || null,
			run_id: it.run_id || null,
			created_at: it.created_at || null,
			expires_at: it.expires_at || null,
			seq: it.seq ?? null,
			recent: it.recent,
			pending_card_safe: it.pending_card_safe,
		});
	}
	// A missing formerly-visible token can be a passive close migration. Fetch
	// the terminal receipt once so the person gets the Done-only explanation.
	if (removedByCleanResync && chatViewIsCurrent(view)) loadConversation(view.conversation);
}

// Authoritative pull. A confirmation card (and therefore its Confirm button AND
// the approval_tokens a typed "go ahead" needs) must not depend on catching one
// best-effort action:pending socket frame. While a turn is live (and for a few
// ticks after it settles) re-read the parked list from durable server state on
// a short interval, so a card whose push was dropped still appears within a
// couple seconds without a manual reload. Self-stops when the chat goes idle so
// a quiet conversation is not polled forever. Confirming stays sequential
// server-side (one live card per conversation), so this poll never surfaces more
// than the flow intends; it just stops losing the one card the chain waits on.
let _pendingPoll = null;
let _pendingPollIdle = 0;
const PENDING_POLL_MS = 2500;
const PENDING_POLL_TRAILING = 2; // reconciles to run after a run settles, then stop
function startPendingPoll() {
	if (_pendingPoll) {
		_pendingPollIdle = 0; // a fresh signal: reset the idle countdown
		return;
	}
	_pendingPollIdle = 0;
	_pendingPoll = setInterval(() => {
		if (!currentId.value) {
			stopPendingPoll();
			return;
		}
		// "auto" tags the silent auto-heal poll (matches the PWA + widget), so the server's
		// per-source rescue signal attributes recoveries correctly; auto is never logged.
		resyncPendingConfirmations(currentId.value, "auto");
		// Keep polling while a run is live; once it settles, run a couple of
		// trailing reconciles (a terminal frame can be the dropped one) then stop.
		if (currentRunId.value) _pendingPollIdle = 0;
		else if (++_pendingPollIdle > PENDING_POLL_TRAILING) stopPendingPoll();
	}, PENDING_POLL_MS);
}
function stopPendingPoll() {
	if (_pendingPoll) clearInterval(_pendingPoll);
	_pendingPoll = null;
	_pendingPollIdle = 0;
}

// Resync the queued chip from server truth (SUXI-1). The chip + its Cancel
// affordance are otherwise client-only state, lost on reload / conversation
// switch / a second tab / a WS reconnect — leaving a still-queued turn with no
// visible position and no way to cancel, and a re-enabled empty composer that
// invites a duplicate send. Mirrors resyncPendingConfirmations: called from
// loadConversation. Repopulates queuedTurn (and keeps the composer locked) when
// the conversation's own turn is queued; a dispatching turn is covered by
// loadConversation's existing streaming resume.
async function resyncQueuedTurn(id) {
	const view = captureChatView();
	if (!id || id !== view.conversation) return;
	let active = null;
	try {
		const r = await api.getActiveTurn(view.conversation);
		active = (r && r.ok && r.active) || null;
	} catch (e) {
		return; // best-effort — never block the load
	}
	if (!chatViewIsCurrent(view)) return; // navigated away, or returned to the same id, while in flight
	// SUXF-3: keep the chip (and the composer lock) through the whole pre-stream
	// window — queued AND the new preparing/ready stages — so a reload during
	// prompt-assembly/session-bootstrap shows "Starting…" rather than going silent
	// and re-enabling an empty composer that could invite a duplicate send. Once the
	// turn is dispatching/streaming, loadConversation's streaming resume owns it.
	if (active && ["queued", "preparing", "ready"].includes(active.state)) {
		queuedTurn.value = {
			run_id: active.run_id,
			message_id: active.message_id,
			position: active.position || null,
			state: active.state,
		};
		// Keep the composer locked while a turn is pre-stream so the re-enabled empty
		// composer can't invite a duplicate send.
		sending.value = true;
		waiting.value = false;
	} else if (queuedTurn.value) {
		// The turn we were showing has since dispatched/settled — drop the chip;
		// the streaming/run:end events reconcile the rest.
		queuedTurn.value = null;
	}
}

// --- interactive clarifying questions (card on the last assistant message) ---
const activeAsk = computed(() =>
	_lastAssistant.value && !activeAction.value && !draftBlockErrorText.value
		? askOf(_lastAssistant.value)
		: null
);
const askFor = computed(() => (activeAsk.value ? _lastAssistant.value.name : null));
// The draft state, readiness and answer formatting live in <AskCard> +
// @/lib/chatAsk, shared with the Dashboards builder pane.
function copyText(t) {
	const s = t || "";
	// navigator.clipboard only exists in a secure context (https / localhost).
	// Over plain http (e.g. jarvis-test.localhost) it's undefined, so the old
	// `navigator.clipboard?.writeText` silently did nothing — that's why Copy
	// "didn't work". Fall back to the legacy execCommand path in that case.
	try {
		if (navigator.clipboard && window.isSecureContext) {
			navigator.clipboard.writeText(s).catch(() => fallbackCopy(s));
			return;
		}
	} catch (e) {
		/* fall through to legacy copy */
	}
	fallbackCopy(s);
}
function fallbackCopy(s) {
	try {
		const ta = document.createElement("textarea");
		ta.value = s;
		ta.setAttribute("readonly", "");
		ta.style.position = "fixed";
		ta.style.top = "-9999px";
		document.body.appendChild(ta);
		ta.select();
		ta.setSelectionRange(0, s.length);
		document.execCommand("copy");
		document.body.removeChild(ta);
	} catch (e) {
		/* clipboard truly unavailable */
	}
}
// Per-message timestamp (hover-revealed with the msgbar; full date on its own
// hover). Server rows carry a site-tz `creation` (rendered via utils/datetime's
// dayjsLocal path); optimistic tmp rows carry `creation_browser` (a local
// epoch) until the server copy reconciles them.
//
// An assistant row's `creation` is stamped at run start (≈ the user's send
// time), so showing it makes the reply look like it landed the instant the
// question was sent. The reply's real "appeared on screen" moment is its
// `modified` — the timestamp of the final streamed-content write (the same
// span elapsedOf() treats as the generation duration). So replies show
// `modified`; user rows keep `creation` (their send time).
function msgStamp(m) {
	// A streaming reply shows the latest delta's client time; the server value
	// (which can be the run start on a resumed row) rules once it has settled.
	if (m.role === "assistant" && useClientStamp(m)) return null;
	if (m.role === "assistant" && m.modified) return m.modified;
	return m.creation;
}
// Relative times ("5 minutes ago") move on their own: one tick a minute re-reads the clock.
const relNow = ref(Date.now());
const relTimer = setInterval(() => (relNow.value = Date.now()), 60 * 1000);
onBeforeUnmount(() => clearInterval(relTimer));
function msgTime(m) {
	const ts = msgStamp(m);
	const ms = ts ? toLocalMs(ts) : m.creation_browser || 0;
	return relativeTime(ms, relNow.value);
}
function msgTimeFull(m) {
	const ts = msgStamp(m);
	if (ts) return exactDate(ts);
	if (m.creation_browser) return formatLocalMs(m.creation_browser, "ddd, MMM D, YYYY h:mm A");
	return "";
}
// The thumbs choice on a reply: what the row carries (Good / Bad), over by this tab's own taps.
const reactionTaps = ref({});
// The reply whose "What went wrong?" card is open (Bad opens it; Good, clearing or Skip close it).
const badCardFor = ref("");
function reactionOf(m) {
	const own = reactionTaps.value[m.name];
	if (own !== undefined) return own;
	return String(m.reaction || "").toLowerCase();
}
// One choice per reply: tapping the other thumb swaps it, tapping the same one clears it.
// The choice is stored on the row (setReplyReaction); the rating also goes to admin as before.
function onReact(m, value) {
	if (!m?.name) return;
	const view = captureChatView(m.name);
	if (!messageActionIsCurrent(view)) return;
	const prev = reactionOf(m);
	const next = prev === value ? "" : value;
	reactionTaps.value = { ...reactionTaps.value, [m.name]: next };
	badCardFor.value = badCardAfterTap(badCardFor.value, m.name, next);
	api.setReplyReaction(m.name, next || "clear").catch((e) => {
		reactionTaps.value = { ...reactionTaps.value, [m.name]: prev };
		notifyActionError("Couldn't save that", e);
	});
	if (next) api.submitFeedback(m.name, next === "good" ? "up" : "down", "").catch(() => {}); // best-effort
}
// Day bucket for a message (timezone-safe via dayLabel), for the "Today /
// Yesterday / 3 July" separators between message groups (UX #23). Empty for a
// dateless streaming placeholder.
function msgDay(m) {
	return dayLabel(msgStamp(m) || (m.creation_browser ? new Date(m.creation_browser) : null));
}
// Precompute a divider label per visible message in ONE pass: a label shows only
// on the first message of a new day. A dateless row (streaming placeholder) is
// skipped without resetting the running day, so it can't split a day group.
const dayDividers = computed(() => {
	const out = [];
	let prev = null;
	for (const m of visibleMessages.value) {
		const d = msgDay(m);
		if (d && d !== prev) {
			out.push(d);
			prev = d;
		} else {
			out.push("");
		}
	}
	return out;
});
// Per-message Copy with a brief "copied" tick, and Edit (load a previous
// command back into the composer to tweak and resend).
const copiedId = ref("");
let _copyTimer = null;
function copyMsg(id, text) {
	copyText(text);
	showCopied(id);
}
// An export card message has nothing to copy: its text is only the "Export started" placeholder.
function canCopyReply(m) {
	return replyBarParts(m).showCopy && !exportSummary(m);
}
// A reply copies as its rendered form (lib/richCopy.js); the tick shows only
// once the clipboard took it, and a refusal says so instead of staying silent.
const copyFailedId = ref("");
function copyReplyMsg(id, content) {
	copyReply(id, content, {
		render: (text) => render(text, false),
		onCopied: showCopied,
		onFailed: (failedId, reason) => {
			copiedId.value = "";
			copyFailedId.value = failedId;
			announceSR(
				reason === "empty"
					? "Nothing to copy."
					: "Couldn't copy. Select the text and copy it instead."
			);
			clearTimeout(_copyTimer);
			_copyTimer = setTimeout(() => {
				copyFailedId.value = "";
			}, 2500);
		},
		report: (reason) =>
			reportError({
				surface: "chat",
				error_code: "copy_reply_failed",
				message: reason,
				conversation: currentId.value,
			}),
	});
}
// A code block's copy button (Message.vue) has no text of its own to change, so
// its result is read out through the same live region as the reply Copy.
function announceCodeCopy(ok) {
	announceSR(ok ? "Code copied." : "Couldn't copy the code. Select it and copy it instead.");
}
function replyCopyLabel(id) {
	if (copiedId.value === id) return "Copied";
	if (copyFailedId.value === id) return "Couldn't copy. Select the text and copy it instead.";
	return "Copy";
}
function showCopied(id) {
	copyFailedId.value = "";
	copiedId.value = id;
	announceSR("Copied.");
	clearTimeout(_copyTimer);
	_copyTimer = setTimeout(() => {
		copiedId.value = "";
	}, 1300);
}
// aerele/jarvis#2191: Reply, offered on text selected in a reply, shows that text as a
// quote card in the composer (WhatsApp / Claude style); the message carries it as a
// leading Markdown blockquote, so the agent gets the exact text and the history keeps
// it, and the user bubble draws it as a quote. A new Reply replaces an unsent quote.
// Read aloud reads the selection; a floating Stop reading chip stops it.
// Computed: read lazily, after `reader` below exists.
const selectionActions = computed(() => [
	{ key: "reply", label: "Reply" },
	...(reader.supported ? [{ key: "read", label: "Read aloud" }] : []),
]);
function onSelectionAction(key, text) {
	if (key === "reply") replyWith(text);
	else if (key === "read") reader.speak("selection", text);
}
// The quote the next message replies to: shown as a card in the composer (ReplyQuote),
// sent as a leading Markdown blockquote. Cleared on send, on its close button and on a
// chat switch.
const replyQuote = ref("");
watch(currentId, () => (replyQuote.value = ""));
// Read aloud, under each reply: the browser's own voice (shared/read_aloud.mjs); no
// button where the browser has none. One reading at a time; it stops on a chat switch,
// on leaving and on Escape.
const reader = createReader(window);
const speakingId = ref(null);
reader.subscribe((id) => (speakingId.value = id));
watch(currentId, () => reader.stop());
onBeforeUnmount(() => reader.stop());
function stopReadingOnEscape(e) {
	if (e.key === "Escape" && speakingId.value) reader.stop();
}
document.addEventListener("keydown", stopReadingOnEscape);
onBeforeUnmount(() => document.removeEventListener("keydown", stopReadingOnEscape));
// The reply as it reads on screen (tables, lists and links as text, no Markdown).
function replyBodyText(e) {
	const body = e?.currentTarget?.closest?.(".jv-amsg")?.querySelector?.(".jv-md-body");
	return body ? body.innerText : "";
}
function replyWith(text) {
	const quote = cleanQuote(text);
	if (!quote) return;
	replyQuote.value = quote;
	nextTick(() => composerRef.value?.focusInput?.());
}
function clearReplyQuote(focus = false) {
	replyQuote.value = "";
	if (focus) nextTick(() => composerRef.value?.focusInput?.());
}
function editCommand(m) {
	if (!messageActionIsCurrent(captureChatView(m?.name || ""))) return;
	input.value = m.content || "";
	nextTick(() => {
		const el = composerRef.value?.el;
		if (el) {
			el.focus();
			const p = input.value.length;
			el.setSelectionRange(p, p);
		}
	});
}
// Cached render payload for an artifact: HTML srcdoc (html/svg) or a base64
// data-url (pdf/image/file). Keyed by `${msgName}::${canvasName}::${theme}` —
// the theme is in the key because the backend themes the srcdoc shell (dark
// preview bg), so a toggle refetches instead of showing the stale scheme.
function cvOf(m, cv) {
	return canvasContent.value[m.name + "::" + cv.name + "::" + (effectiveDark.value ? 1 : 0)];
}
// What to feed the renderer. html/svg need the fetched srcdoc content (sandboxed
// iframe). pdf / image / file render straight from the on-site file_url instead:
// Chrome won't render a base64 data: PDF inline, and a real same-origin URL also
// avoids holding big files as base64 in memory. Every canvas item carries
// file_url (private File on this site, auth-gated by the session cookie).
function cvSrc(m, cv) {
	if (cv.type === "html" || cv.type === "svg") return cvOf(m, cv);
	return cv.file_url || cvOf(m, cv);
}
// Basename (with extension) for a download filename / file card label.
function cvFile(cv) {
	return (cv.name || "file").split("/").pop();
}
// ---- artifact preview side panel (ChatGPT/Claude-style: click a card → slide-
// in panel on the right; PDF/image render directly, xlsx/csv as a table) ----
// { m, cv, url, kind, conv, content?, sheets?, charts?, sheetIdx?, text? }
// `conv` is the conversation the artifact was opened FROM. The overlay is
// absolutely positioned inside the ChatView container, so the AppShell's
// conversation sidebar stays clickable behind it: the panel routinely outlives
// the conversation it belongs to, and any action that mixes it with the current
// conversation (the Dashboards hand-off) would act on a mismatched pair.
const artifact = ref(null);
const artifactPanelEl = ref(null);
// Move focus into the panel when it opens so keyboard users land inside it
// and Escape closes it right away (handled in onGlobalKey).
watch(
	() => !!artifact.value,
	(open) => {
		if (open) nextTick(() => artifactPanelEl.value && artifactPanelEl.value.focus());
	}
);
const curSheet = computed(() => {
	const a = artifact.value;
	if (!a || a.kind !== "table" || !a.sheets?.length) return { rows: [] };
	return a.sheets[a.sheetIdx] || { rows: [] };
});
// charts the backend read from the xlsx, for the sheet on screen
const curCharts = computed(() => {
	const a = artifact.value;
	return a?.kind === "table"
		? chartsForSheet(
				a.charts,
				curSheet.value.name,
				a.sheets.map((s) => s.name)
		  )
		: [];
});
function artifactSourceAvailability({ conversation, message, item, file_url, available }) {
	const current = artifact.value;
	if (
		current &&
		current.conv === currentId.value &&
		current.conv === conversation &&
		current.m.name === message &&
		current.cv.name === item &&
		current.cv.file_url === file_url
	)
		current.sourceUnavailable = !available;
}
function closeArtifact() {
	artifact.value = null;
}
function setSheet(si) {
	if (artifact.value) artifact.value = { ...artifact.value, sheetIdx: si };
}
function artifactSourceIsCurrent(source) {
	return (
		!!source?.view &&
		source.m?.name === source.view.token &&
		source.conv === source.view.conversation &&
		messageActionIsCurrent(source.view)
	);
}
async function openArtifact(m, cv) {
	const view = captureChatView(m?.name || "");
	if (!messageActionIsCurrent(view)) return;
	const url = cv.file_url || cvOf(m, cv);
	const t = cv.type;
	const conv = view.conversation;
	if (t === "pdf" || t === "image") {
		artifact.value = { m, cv, url, conv, view, kind: t };
		if (t === "pdf") ensurePdfTemplates();
		return;
	}
	if (t === "html" || t === "svg") {
		let content = cvOf(m, cv);
		let pending;
		if (!content) {
			artifact.value = { m, cv, url, conv, view, kind: "loading" };
			const loading = artifact.value;
			pending = loading;
			await ensureCanvas(m);
			if (!messageActionIsCurrent(view) || artifact.value !== loading) return;
			content = cvOf(m, cv);
		}
		if (!messageActionIsCurrent(view)) return;
		artifact.value = {
			...pending,
			m,
			cv,
			url,
			conv,
			view,
			kind: content ? t : "nopreview",
			content,
		};
		return;
	}
	// "file" (xlsx / csv / txt / …) → ask the backend for a tabular/text preview.
	artifact.value = { m, cv, url, conv, view, kind: "loading" };
	const loading = artifact.value;
	let previewError = "";
	try {
		const r = await api.previewFile(cv.file_url);
		if (!messageActionIsCurrent(view) || artifact.value !== loading) return;
		previewError = r?.error || "";
		if (r && r.kind === "table" && Array.isArray(r.sheets) && r.sheets.length) {
			artifact.value = {
				...loading,
				m,
				cv,
				url,
				conv,
				view,
				kind: "table",
				...tablePreviewFields(r),
				sheetIdx: 0,
			};
			return;
		}
		if (r && r.kind === "text") {
			artifact.value = {
				...loading,
				m,
				cv,
				url,
				conv,
				view,
				kind: "text",
				text: r.text || "",
				document: r.document,
			};
			return;
		}
	} catch (e) {
		if (!messageActionIsCurrent(view) || artifact.value !== loading) return;
	}
	if (!messageActionIsCurrent(view) || artifact.value !== loading) return;
	artifact.value = {
		...loading,
		m,
		cv,
		url,
		conv,
		view,
		kind: "nopreview",
		error: previewError,
	};
}

// --- Per-document PDF template override (jarvis.pdf_templates.rerender_document).
// The predefined set is fetched lazily the first time a PDF preview opens; picking
// one re-renders the SAME content in that template and swaps the open document +
// its canvas card in place with the freshly rendered File. User-driven; the source
// File's ownership is re-checked server-side. ---
const pdfTemplateList = ref([]);
const reformatting = ref(false);
// Grouped shape (matches supportMenuOptions, the proven Dropdown usage in this
// view) so the menu never renders empty on a flat/grouped shape mismatch.
const reformatOptions = computed(() => [
	{
		group: "Reformat as",
		items: (pdfTemplateList.value || []).map((t) => ({
			label: t.label,
			onClick: () => reformatArtifact(t.key),
		})),
	},
]);
async function ensurePdfTemplates() {
	if (pdfTemplateList.value.length) return;
	try {
		const res = await api.listPdfTemplates();
		pdfTemplateList.value = (res && res.data && res.data.templates) || [];
	} catch (e) {
		/* leave empty: the download + open-in-tab actions still work without the picker */
	}
}
async function reformatArtifact(key) {
	const a = artifact.value;
	if (!key || reformatting.value || !a || !a.cv || !a.cv.name) return;
	reformatting.value = true;
	try {
		const res = await api.rerenderDocument(a.cv.name, key);
		const env = (res && res.data) || {};
		if (!env.file_url) throw new Error("No document returned");
		// Mutate the shared canvas entry (the inline card renders the same object)
		// and re-point the open viewer at the new File so the iframe reloads.
		const cv = a.cv;
		cv.name = env.name || cv.name;
		cv.title = env.title || cv.title;
		cv.file_url = env.file_url;
		cv.notes = Array.isArray(env.notes) ? env.notes : [];
		artifact.value = { ...a, cv, url: env.file_url, kind: "pdf" };
		notify("Reformatted", { type: "success" });
	} catch (e) {
		notifyActionError("Couldn't reformat this document", e);
	} finally {
		reformatting.value = false;
	}
}
// ---- "Open in Dashboards" (a Dashboards-builder conversation opened here) ----
// The preview in this thread renders the document but never runs it: main chat's
// canvas has no query-tool bridge. The Dashboards page does, so hand the artifact
// over to it — as the saved dashboard it became, or as this exact canvas message
// for the builder to replay.
function canOpenDash(cv) {
	return canOpenInDashboards({
		originPage: originPage.value,
		originOf: originOf.value,
		conversation: currentId.value,
		cv,
	});
}
// Origin alone misses a real case: jarvis/chat/canvas.py's persist_canvases
// runs unconditionally at the end of every turn (no origin check), and the
// jarvis-persona dashboards skill is discoverable by ordinary description
// match in ANY chat, not only a builder-page conversation (jarvis#858
// review). So the thumbnail/click-through gate on BOTH signals: the
// existing builder-origin rule above, OR the canvas itself carrying the
// dashboards skill's own hosted-embed marker regardless of which
// conversation produced it (isDashboardCanvas, dashboardBuildCard.js).
function canPromoteDashCanvas(cv) {
	return canOpenDash(cv) || isDashboardCanvas(cv);
}
// ---- "Building dashboard…" live card (issue #858) — a dashboard build
// watched from main chat, same origin binding as canOpenDash above but
// evaluated before any canvas exists yet (the turn is still running). Phase
// comes from the SAME real tool-activity signals the generic "Working on
// it…" line already keeps (activeTools/statusPhase/waiting) — never a timer.
const dashboardBuildTurn = computed(() =>
	isDashboardBuildTurn({
		originPage: originPage.value,
		originOf: originOf.value,
		conversation: currentId.value,
	})
);
// ---- pre-redirect morph line (jarvis#884) ─────────────────────────────────
// The moment the turn CURRENTLY streaming into this conversation carries a
// COMPLETE ```jarvis-goto block that will actually navigate (gotoDecision's
// autoOpen, off the live inputs), the generic "Working on it…" line morphs in
// place into the page's own line ("Taking you to the Dashboards builder" / "…the
// Payment Calendar"; see gotoPageInfo). gotoOf only returns truthy once the
// closing fence has actually arrived (chatGoto.js requires it), so "complete"
// falls out of the existing parser for free - nothing here holds back an
// unterminated block itself.
//
// Rendering off `streamingGoto` directly would drop the line the instant
// run:end flips `m.streaming` false, which lands BEFORE the hand-off countdown
// (below) runs out and opens the page - exactly the "instant between run:end and
// navigation" the line is required to survive, and a lazy-loaded route chunk can
// turn that instant into a real visible gap. So this is a LATCH: once a turn
// earns the morph, `gotoMorph` stays truthy until the next turn starts, errors,
// is stopped, the conversation is left, the countdown ends without opening
// (Stay, Esc, typing, a refusal, a failed navigation: settleGoto), or the run:end
// handler finds no navigation coming (dropGotoMorph) - never cleared by run:end
// itself when it DOES start the countdown, since surviving that is the entire
// point.
const streamingMessage = computed(
	() => [...messages.value].reverse().find((m) => m.role === "assistant" && m.streaming) || null
);
const streamingGoto = computed(() => {
	const m = streamingMessage.value;
	return m ? gotoOf(m) : null;
});
const gotoMorph = ref(null);
watch(streamingGoto, (g) => {
	// Only a goto that will actually navigate earns the morph line. The latch carries its
	// message id, so an exit only drops a latch that still belongs to it.
	if (g && gotoDecision(g, gotoInputs(streamingMessage.value, currentRunId.value)).autoOpen)
		gotoMorph.value = { ...g, messageId: streamingMessage.value?.name };
});
// Cancels the running hand-off countdown as well: a cleared latch with a live
// countdown would still redirect a user who moved on. `reason` is only for
// the countdown's exit callback ("switch": a new turn or a chat switch).
function dropGotoMorph(reason = "switch") {
	gotoMorph.value = null;
	gotoCd.cancel(reason);
}
onUnmounted(() => dropGotoMorph("unmount"));
// ---- hand-off countdown (UX-D1) ───────────────────────────────────────────
// The automatic open is a visible 3 s countdown on the card (lib/gotoCountdown.js
// is the state machine, components/chat/GotoCard.vue the card). Stay, Esc, typing
// and a new send cancel it; hovering or focusing the card, or a hidden tab, pause
// it. `gotoCdState` mirrors the running countdown for the card; `gotoOpening` is
// the card's "Opening…" state between the open and the arrival.
const gotoCdState = ref(null);
const gotoOpening = ref(null);
const gotoCd = createGotoCountdown({
	durationMs: GOTO_COUNTDOWN_MS,
	// Monotonic: a system clock change cannot make the countdown early or late.
	now: () => performance.now(),
	setInterval: (fn, ms) => setInterval(fn, ms),
	clearInterval: (id) => clearInterval(id),
	onTick: (s) => {
		gotoCdState.value = s;
	},
	onExpire: onGotoExpire,
	onOpenNow: onGotoOpenNow,
	onCancel: (s, reason) => settleGoto(s, reason),
});
// The mounted GotoCards by message id: to scroll one into view and to focus its Open button.
const gotoCardRefs = new Map();
function setGotoCardRef(id, el) {
	if (el) gotoCardRefs.set(id, el);
	else gotoCardRefs.delete(id);
}
// The card gets countdown copy only for the message that holds the countdown.
function gotoCountdownOf(m) {
	const s = gotoCdState.value;
	return s && s.messageId === m.name ? gotoCountdownCopy(s.page, s.secondsLeft, s.paused) : null;
}
// ... and the Opening text only for the message that is opening.
function gotoOpeningOf(m) {
	const s = gotoOpening.value;
	return s && s.messageId === m.name ? gotoCountdownCopy(s.page, 1)?.opening || "" : "";
}
function clearGotoOpening(messageId) {
	if (gotoOpening.value?.messageId === messageId) gotoOpening.value = null;
}
// The ONE place every exit ends (cancel, expiry, Open now, navigation failure): the card
// returns to normal, and unless the page really opened the run's ownership and the morph
// latch go too - or a replayed run:end or a reload would open the page late. The state
// guard keeps a late navigation failure from clearing another message's countdown, and the
// latch is dropped only while it still belongs to this message.
//
// `outcome` is "opened" or the reason the page did not open ("stay", "esc", "typing",
// "send", "switch", "unmount", "claimed", "refused", "navfail"). Only "opened" changes
// behaviour; the rest differ in the debug line and in what the user is told.
function settleGoto(state, outcome) {
	window.removeEventListener("storage", onGotoStamp);
	console.debug("jarvis goto", {
		messageId: state.messageId,
		page: state.page,
		outcome: outcome === "opened" ? "opened" : "not-opened",
		reason: outcome,
	});
	if (gotoCdState.value && gotoCdState.value.messageId === state.messageId)
		gotoCdState.value = null;
	if (outcome === "opened") return;
	ownRuns.delete(state.runId);
	if (gotoMorph.value?.messageId === state.messageId) gotoMorph.value = null;
	// The user chose to stay (or the open was refused): say so once, so a screen-reader user
	// is not left wondering whether the page will still open.
	if (["stay", "esc", "typing", "refused"].includes(outcome)) {
		const copy = gotoCountdownCopy(state.page, 1);
		if (copy) announceSR(copy.staying);
	}
}
// A second tab claimed this hand-off's Dashboards build while this one counted down: this tab
// must not start another (E12). The storage event never fires in the tab that wrote the stamp.
function onGotoStamp(e) {
	const id = gotoCd.state()?.messageId;
	if (id && e.key === gotoFiredKey(id) && e.newValue) gotoCd.cancel("claimed");
}
// The message a countdown belongs to, as it is NOW (a reload may have replaced it); null
// when it or its goto is gone.
function resolveGotoFor(state) {
	const m = messages.value.find((x) => x.name === state.messageId);
	const goto = m ? gotoOf(m) : null;
	return goto ? { m, goto } : null;
}
// A navigation that failed for real (a stale route chunk, a guard that aborted): tell the user,
// on both the toast and the live region, and let the card be clicked again. A cancelled or
// duplicated navigation is not a failure (something else navigated, or we are already there).
function gotoNavFailed(state, action, why) {
	console.warn("Jarvis goto: navigation failed", action, why);
	clearGotoOpening(state.messageId);
	settleGoto(state, "navfail");
	const copy = gotoCountdownCopy(action, 1);
	if (!copy) return;
	notify(copy.failed, { type: "error" });
	announceSR(copy.failed);
}
// Runs only after the countdown has cleared itself. Returns "opened" when a navigation
// started, else "refused" (the chat view moved on). The card shows "Opening…" until the push
// settles.
function openGotoFromCountdown(state, goto, action) {
	const pushed = openGotoAction(goto, action, state.messageId, {
		auto: true,
		runId: state.runId,
	});
	if (!pushed) return "refused";
	gotoOpening.value = { messageId: state.messageId, page: action };
	Promise.resolve(pushed).then(
		(result) => {
			clearGotoOpening(state.messageId);
			const failed =
				isNavigationFailure(result) &&
				!isNavigationFailure(
					result,
					NavigationFailureType.cancelled | NavigationFailureType.duplicated
				);
			if (failed) gotoNavFailed(state, action, result);
		},
		(err) => gotoNavFailed(state, action, err)
	);
	return "opened";
}
// Both exits settle in a finally: whatever throws, the row cannot stick and Esc is never
// permanently swallowed.
function onGotoExpire(state) {
	let outcome = "refused";
	try {
		const found = resolveGotoFor(state);
		if (!found || found.goto.page !== state.page) return;
		// Only the timer is refused for a draft; the Open now button never is.
		if (composerHasDraft()) return;
		const stillOpen =
			found.goto.page === PAYMENT_CALENDAR_PAGE
				? gotoDecision(found.goto, gotoInputs(found.m, state.runId)).autoOpen
				: // Dashboards: a second tab may have claimed the build while this one counted down.
				  !readGotoStamp(gotoFiredKey(state.messageId));
		if (stillOpen) outcome = openGotoFromCountdown(state, found.goto, state.action);
	} finally {
		settleGoto(state, outcome);
	}
}
// Open now opens the goto as it is now: its own prompt. A calendar goto whose access was lost
// meanwhile is refused (no hand-off to Dashboards), the same outcome the timer expiry gives.
function onGotoOpenNow(state) {
	let outcome = "refused";
	try {
		const found = resolveGotoFor(state);
		if (!found) return;
		const { action } = gotoDecision(found.goto, { canView: canViewCalendar() });
		const lost = found.goto.page === PAYMENT_CALENDAR_PAGE && action !== PAYMENT_CALENDAR_PAGE;
		if (action && !lost) outcome = openGotoFromCountdown(state, found.goto, action);
	} finally {
		settleGoto(state, outcome);
	}
}
// Only when the card is in the LAST message and the list follows the bottom: a user who
// scrolled up to read must not be yanked back, and a card in older history is not where the
// turn ended. 'auto' (not 'instant') under reduced motion: no animation either way.
function scrollGotoCardIntoView(id) {
	const last = messages.value[messages.value.length - 1];
	if (!last || last.name !== id || !pinnedToBottom.value) return;
	nextTick(() => {
		const el = gotoCardRefs.get(id)?.$el;
		const reduced =
			window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
		el?.scrollIntoView?.({ block: "nearest", behavior: reduced ? "auto" : "smooth" });
	});
}
// Called from run:end once gotoDecision says autoOpen. Returns the countdown's copy when
// one started (its announcement replaces "… replied."), else null. A tab nobody can see, or
// a composer with a draft in it, gets the card only: a countdown could only run to a silent
// refusal. The message is marked handled so no later run:end starts one.
function startGotoCountdown(m, goto, decision, runId) {
	if (document.visibilityState !== "visible" || composerHasDraft()) {
		gotoCd.markHandled(m.name);
		return null;
	}
	const started = gotoCd.start({
		messageId: m.name,
		runId,
		page: goto.page,
		action: decision.action,
	});
	if (!started) return null;
	if (goto.page !== PAYMENT_CALENDAR_PAGE) window.addEventListener("storage", onGotoStamp);
	// Latch explicitly: when the block lands WITH the terminal, the streaming watcher
	// never saw it.
	gotoMorph.value = { ...goto, messageId: m.name };
	const copy = gotoCountdownCopy(goto.page, gotoCd.state().secondsLeft);
	announceSR(copy.announce);
	scrollGotoCardIntoView(m.name);
	return copy;
}
// run:end that started no countdown for its message (and was no repeat): nothing opens by
// itself, so a calendar run gives up its ownership - or a replayed run:end after the composer
// clears would open the page late - and the morph latch goes, or the line would animate
// forever with no redirect coming. A countdown running for ANOTHER message is not this
// run's to cancel; only a latch that is not that countdown's goes.
function giveUpGotoAtRunEnd(p, goto) {
	if (goto && goto.page === PAYMENT_CALENDAR_PAGE) ownRuns.delete(p.run_id);
	const running = gotoCd.state();
	if (!running || running.messageId === p.message_id) dropGotoMorph();
	else if (gotoMorph.value?.messageId !== running.messageId) gotoMorph.value = null;
}
// Stay (the button, or Esc): cancel and, when focus was in the card, give it back to the
// Open button that the countdown row replaced.
function stayInChat(focusCard, reason = "stay") {
	const id = gotoCd.state()?.messageId;
	gotoCd.cancel(reason);
	if (focusCard && id) nextTick(() => gotoCardRefs.get(id)?.focusOpen?.());
}
// The Stay button: a keyboard activation (a click event with detail 0) returns focus to the
// card's Open button; a pointer click hands it to the composer, where the user goes next.
function onGotoStay(event) {
	if (event && event.detail === 0) return stayInChat(true);
	stayInChat(false);
	nextTick(() => composerRef.value?.focusInput?.());
}
function gotoCardHasFocus() {
	const id = gotoCd.state()?.messageId;
	const el = id && gotoCardRefs.get(id)?.$el;
	return !!el && el.contains(document.activeElement);
}
// Only the card that holds the countdown may pause or resume it: a late resume from an
// older card (its countdown prop just went null) must not resume the new countdown.
function onGotoCardPause(m, reason) {
	if (gotoCd.state()?.messageId === m.name) gotoCd.pause(reason);
}
function onGotoCardResume(m, reason) {
	if (gotoCd.state()?.messageId === m.name) gotoCd.resume(reason);
}
// ---- common artifact activity card (jarvis#884) ───────────────────────────
// Generalizes the #874 dashboard-only live card to any artifact-producing
// main-chat turn: whichever write tool actually ran (or the builder-origin
// dashboard gate above) names the kind, and the SAME real activeTools/
// statusPhase/waiting signals the generic activity line reads drive its
// phase. The goto morph line above wins outright — a goto turn produces no
// artifact — so artifactKind nulls out under the latch rather than needing a
// second exclusion wired through every consumer below.
const artifactKind = computed(() =>
	gotoMorph.value
		? null
		: detectArtifactKind(activeTools.value, { dashboardTurn: dashboardBuildTurn.value })
);
const artifactPhaseKey = computed(() =>
	artifactBuildPhase(artifactKind.value, {
		activeTools: activeTools.value,
		statusPhase: statusPhase.value,
		waiting: waiting.value,
	})
);
const artifactPhases = computed(() => artifactPhaseList(artifactKind.value));
const artifactTickIndex = computed(() =>
	phaseTickIndex(artifactPhaseKey.value, artifactPhases.value)
);
// ── Turn view builders (T5a; T5b mounts these into StepsBox) ───────────────
// One steps box per turn (design canvas rule 2): boxViewFor(m) is what a
// single assistant row shows — live while it is the currently-running turn's
// own row, folded once it has settled (or once mid-turn its answer is
// showing with no tool running); inFlightView + inFlightRowVisible cover the
// turn that is running but has no assistant row yet (before run:start's
// upsert above gives it one).
const MEDIA_YIELD_TOOLS = new Set([
	"image_generate",
	"imagegen",
	"video_generate",
	"music_generate",
]);
// The live box's `override`: whichever state currently owns the CURRENT
// step, in precedence order. Only one ever applies to a given row at a time.
function overrideFor(m, allowPrep = true) {
	if (gotoMorph.value) return { text: gotoPageInfo(gotoMorph.value.page).morph };
	if (recovering.value && m && recovering.value.message_id === m.name) {
		// agent-yield after a media tool means the model handed back control
		// waiting on the asset (image/video/music), not a stalled connection.
		const mediaSeen = activeTools.value.some((t) =>
			MEDIA_YIELD_TOOLS.has(toolBaseName(t.name))
		);
		return {
			text:
				recovering.value.reason === "agent-yield" && mediaSeen
					? "Waiting for the image"
					: "Finishing in the background",
			sub: recoveringLabel.value,
		};
	}
	if (compacting.value)
		return {
			text: "Reorganising this chat",
			sub: compactHintSeed.value ? `“${compactHintSeed.value}”` : "",
		};
	const preConnect = preConnectStatusLabel(statusPhase.value);
	if (preConnect) return { text: "Starting", sub: preConnect };
	if (
		allowPrep &&
		isPreparingSession({
			sessionTurn: sessionTurnFor(m),
			steps: stepsFor(m),
			candidate: candidateFor(m),
			activeTools: activeTools.value,
			savedTools: !!m && hasSavedModelTools(messages.value, m.name),
			answer: m ? m.content : "",
		})
	)
		return SESSION_PREP;
	return null;
}
// Whether the running turn (row `m`, or the in-flight row when null) is the
// one setting up the chat's agent session: the chat's first reply (known the
// moment it is sent), or a run the server flagged with run:status "waking"
// (still statusPhase before run:start, sessionPrepRunId after it; covers a
// chat whose session was recreated).
function sessionTurnFor(m) {
	return isSessionTurn({
		waking: sessionPrepWaking.value,
		messages: messages.value,
		ownName: m ? m.name : currentMsgId.value,
	});
}
// The live signals shared by every row that is currently the running turn —
// the real row once one exists, and the synthetic in-flight row before it
// does (`m` is null there, so overrideFor only skips its recovering branch,
// and stepsFor/candidateFor only skip their msgId fallback, both of which
// need a real message anyway). liveBox (@/lib/liveTurn) turns them into one
// view.
function liveBoxViewFor(m) {
	const build = (allowPrep) =>
		liveBox({
			steps: stepsFor(m),
			candidate: candidateFor(m),
			activeTools: visibleActiveTools.value,
			waiting: waiting.value,
			statusPhase: statusPhase.value,
			artifactKind: artifactKind.value,
			elapsed: liveElapsedLabel.value,
			toolPhrase: currentTool.value ? toolPhrase(currentTool.value) : "",
			override: overrideFor(m, allowPrep),
			idleText: thinkingWord.value,
		});
	// The placeholder and the real row of a turn are one turn: one key, one latch, so the
	// heading only moves forward (Preparing, Thinking, a step) across the hand-off.
	const ov = overrideFor(m);
	return headingLatch.apply(m ? threadKey(m) : inflightKey.value, build, {
		idle: thinkingWord.value,
		overridden: !!ov && ov !== SESSION_PREP,
	});
}
/**
 * The StepsBox view for one assistant row. Live while it is the
 * currently-running turn's own row and either has no visible answer text yet
 * or a tool is running (rule 6: the box folds once the answer shows AND no
 * tool runs, and reopens if a tool starts again — re-evaluated every render,
 * so no explicit "reopen" state is needed). Folded (the saved activity
 * strip) once settled or mid-turn-but-answering. Null when there is nothing
 * worth a line (foldedHead's own "old reply, no duration, no tools" case).
 */
// Saved tool rows plus tools seen live, never counted twice (liveTurn.turnToolNames).
const toolRowAssistants = computed(() => {
	const set = new Set();
	let cur = null;
	for (const m of transcript.value) {
		if (m.role === "user") cur = null;
		else if (m.role === "assistant") {
			cur = m.name;
			if (Array.isArray(m.steps) && m.steps.length) set.add(cur);
		} else if (m.role === "tool" && cur) set.add(cur);
	}
	return set;
});
function anyToolRowFor(m) {
	return (
		toolRowAssistants.value.has(m.name) ||
		(liveSteps.value.msgId === m.name && liveSteps.value.steps.length > 0)
	);
}
function toolNamesFor(m, liveTools) {
	return turnToolNames(activityByAssistant.value[m.name] || [], liveTools);
}
function boxViewFor(m) {
	if (!m || m.role !== "assistant") return null;
	const isRecovering = recovering.value && recovering.value.message_id === m.name;
	const isLive = isRecovering || (currentRunId.value && m.name === currentMsgId.value);
	// A stopped or errored message is SETTLED the moment it stops/fails,
	// whatever currentRunId still says (review C4): stopRun sets m.stopped
	// synchronously but only clears currentRunId later, via the run's own
	// eventual terminal event or the next turn's run:start, so isLive can
	// stay true right after a Stop/error click. Route unconditionally to the
	// same settled/folded branch below — one code path computes the
	// stopped/failed head; the live-fold branch never sees these flags.
	if (!isLive || m.stopped || m.error) {
		const fin = finishedRun.value.msgId === m.name ? finishedRun.value : null;
		const head = foldedHead({
			seconds: (fin && fin.seconds) || elapsedOf(m),
			toolNames: toolNamesFor(m, fin && fin.tools),
			finishing: enrichmentPending.value.has(m.name),
			stopped: !!m.stopped,
			failed: !!m.error && errorInfo(m).code !== "cancelled",
			// Hide the bar only when we KNOW nothing ran: no tool row of any kind
			// (activityByAssistant drops chips and no-I/O built-ins) and no saved steps.
			settled: !anyToolRowFor(m),
		});
		return head ? { mode: "folded", head } : null;
	}
	const answerShowing = !!(m.content || "").trim();
	if (!answerShowing || currentTool.value) return { mode: "live", ...liveBoxViewFor(m) };
	// The answer is showing and nothing is running: fold. The head reads the
	// run clock, still ticking while the answer streams, which is the span
	// run:end stamps into finishedRun and the server saves, so the number
	// never jumps when the turn settles (it used to freeze at the moment the
	// answer first showed and then jump to the full span at run:end). A tab
	// reloaded mid-answer reads the same reload-seeded clock.
	// No tool or step so far: nothing to show, so no bar to vanish at settle.
	const head = foldedHead({
		seconds: runStartMs.value ? (nowMs.value - runStartMs.value) / 1000 : null,
		toolNames: toolNamesFor(m, visibleActiveTools.value),
		settled: !anyToolRowFor(m),
	});
	return head ? { mode: "folded", head } : null;
}
// A turn is in flight (queued, or sent and waiting on run:start) but has no
// assistant row yet to hang a box on — the synthetic row T5b renders (one
// JarvisMark + StepsBox) reads these instead. False again the instant
// run:start's upsert (above) gives the turn a real row.
const inFlightRowVisible = computed(() => {
	if (!queuedTurn.value && !busy.value) return false;
	return !(currentMsgId.value && messages.value.some((m) => m.name === currentMsgId.value));
});
// What the thread's v-for walks: the rows plus, while a turn waits for its row, a
// placeholder that takes the real row's key at run:start (rowKeys), so the box is
// patched, not remounted.
// A Confirm / Approve & run whose answer has not been drawn yet, per chat. The turn that follows can
// announce itself first (run:start beats the HTTP answer), and its loader row would then sit above
// the card's done state; so that chat's loader waits until the card has settled and drawn.
const loaderHolds = ref({});
function holdLoader(conversation) {
	const n = loaderHolds.value[conversation] || 0;
	loaderHolds.value = { ...loaderHolds.value, [conversation]: n + 1 };
}
function releaseLoader(conversation) {
	const next = { ...loaderHolds.value };
	if ((next[conversation] || 0) > 1) next[conversation]--;
	else delete next[conversation];
	loaderHolds.value = next;
}
const threadRows = computed(() => {
	const hold = (loaderHolds.value[currentId.value] || 0) > 0;
	const rows = hold
		? withoutBlankLiveRows(visibleMessages.value, recovering.value?.message_id)
		: visibleMessages.value;
	if (hold || !inFlightRowVisible.value) return rows;
	return [
		...rows,
		{
			name: INFLIGHT_ROW,
			role: "assistant",
			content: "",
			// A queued turn shows the same loader row as a running one (the position is not shown).
			streaming: true,
		},
	];
});
watch(
	inFlightRowVisible,
	(on) => {
		if (!on) return;
		inflightKey.value = `turn-${++_turnCounter}`;
		headingLatch.clear();
	},
	{ flush: "sync" }
);
const inFlightView = computed(() =>
	queuedTurn.value
		? {
				mode: "queued",
				label: queuedChipLabel(queuedTurn.value.position, queuedTurn.value.state),
		  }
		: { mode: "live", ...liveBoxViewFor(null) }
);
// T5b: one call to boxViewFor per visible assistant row, memoised as a map
// (not a per-render template call) so every #above-body reads the same
// object instead of recomputing it once per row per re-render.
const boxViewByMsg = computed(() =>
	Object.fromEntries(
		threadRows.value
			.filter((m) => m.role === "assistant")
			.map((m) => [m.name, m.name === INFLIGHT_ROW ? inFlightView.value : boxViewFor(m)])
	)
);
// Does the reply's grey box have a steps line to show? A folded turn with no head renders nothing,
// so a reply with no text and no head gets no (empty) box.
function boxHasHead(m) {
	const v = boxViewByMsg.value[m.name];
	return (!!v && v.mode === "queued") || !!replyStepsByMsg.value[m.name];
}
// K9: a finished reply's steps line. Count and list both come from the saved tool rows the reply
// shows (activityByAssistant), so the line never promises a step the list cannot open. No rows,
// no line. The heading's time is the folded head's own (finished run, else the reply's clock).
function replySecondsFor(m) {
	const fin = finishedRun.value.msgId === m.name ? finishedRun.value : null;
	return (fin && fin.seconds) || elapsedOf(m);
}
const replyStepsByMsg = computed(() => {
	const out = {};
	for (const m of threadRows.value) {
		if (m.role !== "assistant" || m.name === INFLIGHT_ROW || isWorkingRow(m)) continue;
		const view = boxViewByMsg.value[m.name];
		if (!view || view.mode !== "folded") continue;
		const rows = activityByAssistant.value[m.name] || [];
		if (!rows.length) continue;
		const line = replyStepsLine({
			seconds: replySecondsFor(m),
			steps: rows.length,
			failed: rows.filter((r) => r.tool_status === "error").length,
			tone: view.head?.tone || "done",
		});
		if (line) out[m.name] = { line };
	}
	return out;
});
const STEP_STATE = { completed: "ok", running: "run" };
function replyItemsFor(m) {
	return activityDetailsFor(m).map((item) => {
		if (item.kind === "step") return { key: item.key, kind: "note", text: item.text };
		const row = item.row;
		const state = STEP_STATE[row.tool_status] || "err";
		const exit = terminalFromRow(row)?.exit;
		return {
			key: row.name,
			kind: "tool",
			row,
			icon: toolIcon(row),
			tag: stepTag(row),
			state,
			label:
				state === "err"
					? plainStepLabel(toolFailTitle(row))
					: state === "ok"
					? doneStepLabel(row, toolCallLabel(row))
					: plainStepLabel(toolCallLabel(row)),
			meta: exit != null ? `Exit ${exit}` : stepRowsMeta(row, toolLoading(row)),
			openable: hasCurrentMessageSnapshot.value,
			open: !!toolOpen.value[row.name],
		};
	});
}
// What a failed step says once opened: the app's own words and what to do, read from the whole row.
function replyFailureFor(row) {
	if (!row || row.tool_status !== "error") return null;
	const shown = toolShown(row);
	if (toolLoading(row)) return null;
	const args = _connectorRowArgs(shown);
	return (
		connectorFailureCopy(shown, args, connectorOptionFor(args?.connector)) ||
		toolFailureCopy(shown.tool_result)
	);
}
// The one word of a working row (C-20): a step's friendly label, else the turning idle words.
// Reads the heading latch's view, so "Preparing your session" stays first-turn only.
function loaderWordFor(m) {
	if (!isWorkingRow(m)) return "";
	const own = m.name === INFLIGHT_ROW ? null : m;
	const ov = overrideFor(own);
	return loaderWord({
		view: boxViewByMsg.value[m.name],
		toolPhrase: currentTool.value ? toolPhrase(currentTool.value) : "",
		overrideText: ov ? ov.text : "",
		tick: thinkTick.value,
	});
}
// Jarvis's own chat paints its bubble, composer border and Send like an agent chat does with its
// face colour. An agent chat gets the --agent-* tokens from its frame, so this adds nothing there.
// Jarvis keeps its purple (owner 2026-12-16, not the orange of the option C canvas). White on
// #7c3aed is 5.7:1; the dark #a78bfa takes a dark arrow.
const JARVIS_ACCENT = { light: "#7c3aed", dark: "#a78bfa" };
const jarvisBubbleVars = computed(() => {
	if (agentMode.value) return {};
	const dark = effectiveDark.value;
	const [accent, tint, line] = dark
		? [JARVIS_ACCENT.dark, 20, 38]
		: [JARVIS_ACCENT.light, 11, 26];
	return {
		"--agent-bubble": `color-mix(in srgb, ${accent} ${tint}%, var(--surface))`,
		"--agent-bubble-line": `color-mix(in srgb, ${accent} ${line}%, var(--surface))`,
		"--agent-line": accent,
		"--agent-accent": accent,
		"--agent-accent-hover": dark ? "#c4b5fd" : "#6d28d9",
		"--agent-on-accent": dark ? "#1c1c22" : "#ffffff",
	};
});
// Scaled-preview geometry for the finished-canvas thumbnail card (below);
// fixed source viewport since the canvas itself has no set design width.
const dashboardThumbGeom = computed(() => dashboardThumbnailTransform(220));
// cvOf's cache key carries the theme (canvasContent is keyed by
// `${msg}::${cv}::${dark}` — the backend themes the srcdoc shell), and the
// thumbnail above is the first place that reads it PASSIVELY: every other
// reader (openArtifact) re-fetches itself on a cache miss because a click
// triggered it. A theme toggle alone would otherwise strand every dashboard
// thumbnail already on screen on its loading shimmer until an unrelated
// resync (tab focus, socket reconnect, conversation switch) happened to
// call ensureCanvas again.
watch(effectiveDark, () => {
	for (const m of messages.value) {
		if (Array.isArray(m.canvas) && m.canvas.some((cv) => canPromoteDashCanvas(cv)))
			ensureCanvas(m);
	}
});
async function openInDashboards(m, cv, source = null) {
	const view = captureChatView(m?.name || "");
	if (
		!messageActionIsCurrent(view) ||
		(source && (!artifactSourceIsCurrent(source) || source.m !== m || source.cv !== cv)) ||
		!canPromoteDashCanvas(cv)
	)
		return;
	let dashboard = null;
	try {
		dashboard = await dashboardForConversation(view.conversation);
	} catch (e) {
		// A lookup that fails (offline, a dashboard since moved out of scope)
		// must never leave a dead button: fall through to the builder promotion,
		// which needs nothing but the transcript.
		dashboard = null;
	}
	if (
		!messageActionIsCurrent(view) ||
		(source && (!artifactSourceIsCurrent(source) || source.m !== m || source.cv !== cv))
	)
		return;
	closeArtifact();
	// m.creation decides the fork: a conversation keeps building after its first
	// save, so a click on a LATER artifact must promote that artifact, not reopen
	// the older saved row (which would silently answer with a different document).
	// The saved row's name rides along on that fork (`dash`) so the builder can
	// keep editing it rather than starting a second row for the same dashboard.
	router.push(
		dashboardOpenRoute({
			dashboard,
			conversation: view.conversation,
			messageId: m.name,
			messageCreation: m.creation,
		})
	);
}
// Lazily fetch each artifact's render payload (srcdoc content for html/svg, a
// data-url for pdf/image/file) and cache it.
async function ensureCanvas(m) {
	if (!m || !Array.isArray(m.canvas) || !m.canvas.length) return;
	for (const cv of m.canvas) {
		// pdf / image / file render from file_url directly — only html/svg need
		// the fetched srcdoc content.
		if (cv.file_url && cv.type !== "html" && cv.type !== "svg") continue;
		const dark = effectiveDark.value ? 1 : 0;
		const key = m.name + "::" + cv.name + "::" + dark;
		if (canvasContent.value[key]) continue;
		try {
			const r = await api.getCanvas(m.name, cv.name, dark);
			const payload = r && (r.content || r.data_url);
			if (payload) canvasContent.value = { ...canvasContent.value, [key]: payload };
		} catch (e) {
			/* leave it in the loading state; a reload retries */
		}
	}
	nextTick(scrollBottomIfPinned);
}
// The last scroll position seen, so a scroll event can tell the reader moving up
// (unpin) from text growing or a shrink clamping scrollTop (the app; ignored).
let _lastScroll = { top: 0, height: 0 };
function scrollBottom(smooth = false) {
	const el = threadEl.value;
	if (!el) return;
	if (smooth && "scrollTo" in el) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
	else el.scrollTop = el.scrollHeight;
	// The app's own scroll: record it, so the next scroll event never reads it as the
	// reader moving up (e.g. landing on a shorter chat after a longer one).
	if (!smooth) _lastScroll = { top: el.scrollTop, height: el.scrollHeight };
}
// Content-driven scroll (streamed text, late images/charts): follow the newest text
// while the reader is pinned, streaming or not, the way Claude.ai does. A long reply
// shows its last lines; a short one does not move. The reader escapes by scrolling up
// (wheel/touch/keys/scrollbar unpin at once, see onThreadWheel and readerScroll), and
// growing text never re-pins them. User moments (open, send, arrow) scroll unconditionally.
function scrollBottomIfPinned() {
	if (shouldFollowBottom({ pinned: pinnedToBottom.value })) {
		scrollBottom();
		// At the newest text by definition here, so clear any arrow a mid-growth
		// scroll event flipped on, or it lingers pointing nowhere.
		showScrollDown.value = false;
		return;
	}
	// Same rule as the ResizeObserver: streamed text arriving must never RE-PIN a
	// reader who scrolled up. Only their own scroll does that. Just keep the
	// jump-to-latest arrow's visibility honest as the thread grows.
	else showScrollDown.value = arrowNeeded();
}
// Distance in px from the very bottom of the thread. 0 == pinned to newest.
function distanceFromBottom() {
	const el = threadEl.value;
	if (!el) return 0;
	return el.scrollHeight - el.scrollTop - el.clientHeight;
}
function arrowNeeded() {
	return !!threadEl.value && needsJumpArrow(threadEl.value);
}
let _touchY = null;
// Wheel or touch upward unpins before the scroll event lands, so a streamed chunk in
// the same frame cannot pull the reader back down.
function onThreadWheel(e) {
	if (isUpwardWheel(e)) pinnedToBottom.value = false;
}
function onThreadTouchStart(e) {
	_touchY = e.touches?.[0]?.clientY ?? null;
}
function onThreadTouchMove(e) {
	const y = e.touches?.[0]?.clientY;
	if (y != null && isUpwardTouch(_touchY, y)) pinnedToBottom.value = false;
}
// Runs on every scroll: keep the pin honest (readerScroll) and decide whether to
// reveal the jump-to-latest arrow.
function onThreadScroll() {
	// A deliberate scroll always wins over a position being held across a
	// re-render: stop re-applying it the moment the reader moves themselves.
	_restoreTop = null;
	// The older-page hold sets scrollTop itself; any other scroll is the reader's.
	const el = threadEl.value;
	if (_holdFromBottom !== null && el && Math.abs(el.scrollTop - _heldTop) > 2)
		_holdFromBottom = null;
	const d = distanceFromBottom();
	if (el) {
		const pin = readerScroll(_lastScroll, {
			top: el.scrollTop,
			height: el.scrollHeight,
			distance: d,
		});
		_lastScroll = { top: el.scrollTop, height: el.scrollHeight };
		if (pin !== null) pinnedToBottom.value = pin;
	}
	showScrollDown.value = arrowNeeded();
	// Reading up toward the oldest loaded message: fetch the page above it. Not before
	// an open has landed on the newest message, or a prepend has been put in place:
	// the scrollTop of those in-between frames is not the reader's.
	if (_olderArmed && el && el.scrollTop < OLDER_PAGE_TRIGGER_PX) loadOlder({ auto: true });
}

// ── History paging (#715 F13) ──────────────────────────────────────────────
// The thread holds the newest page plus the older pages the reader scrolled up to;
// the next one loads when they come within this distance of the top (or press
// "Load earlier messages").
const OLDER_PAGE_TRIGGER_PX = 200;
// After an older page lands above the reader, hold the distance from the content's
// bottom to the viewport top, so the rows they were reading stay put while the new
// rows (charts, images, diagrams) finish laying out. Their own scroll ends it.
let _holdFromBottom = null;
let _holdUntil = 0;
let _heldTop = null;
// A failed fetch pauses the scroll trigger (the button still works), so scrolling
// at the top of a chat that cannot load does not repeat the request and its toast.
let _olderFailedAt = 0;
// Whether the scroll trigger may fire: off from a chat switch until the open has
// scrolled to the newest message, and from a prepend until its hold is applied.
let _olderArmed = false;
function armOlderNextFrame(view = captureChatView()) {
	requestAnimationFrame(() => {
		if (chatViewIsCurrent(view)) _olderArmed = true;
	});
}
function holdFromBottom(fromBottom) {
	const el = threadEl.value;
	if (!el) return;
	_holdFromBottom = fromBottom;
	_holdUntil = performance.now() + 1500;
	el.scrollTop = _heldTop = el.scrollHeight - fromBottom;
}
// Re-apply the hold on growth; true while one is active.
function applyHeldBottom() {
	const el = threadEl.value;
	if (_holdFromBottom === null || !el) return false;
	if (performance.now() > _holdUntil) {
		_holdFromBottom = null;
		return false;
	}
	const top = el.scrollHeight - _holdFromBottom;
	if (Math.abs(el.scrollTop - top) > 2) el.scrollTop = _heldTop = top;
	return true;
}
function promptsOf(rows) {
	// Strip the trailing "📎 name" attachment marker so recall yields the typed text.
	return rows
		.filter((m) => m.role === "user" && m.content)
		.map((m) => m.content.replace(/\n*📎[^\n]*$/, "").trim())
		.filter(Boolean);
}
async function loadOlder({ auto = false } = {}) {
	const view = captureChatView();
	const id = view.conversation;
	const paging = historyPaging.value;
	if (!id || paging.conv !== id || !paging.hasMore || loadingOlder.value) return;
	if (auto && Date.now() - _olderFailedAt < 10000) return;
	loadingOlder.value = true;
	try {
		const d = await api.getConversation(id, { before: paging.before });
		// A switch, or a resync that started the thread over, owns the rows now.
		if (!chatViewIsCurrent(view) || historyPaging.value.before !== paging.before) return;
		const el = threadEl.value;
		const fromBottom = el ? el.scrollHeight - el.scrollTop : null;
		_olderArmed = false;
		const page = prependOlderPage(messages.value, historyPaging.value, d);
		messages.value = page.messages;
		historyPaging.value = { ...page.paging, conv: id };
		// An old page can contain a terminal receipt for a card that was still
		// visible from a newer page. Observe the fetched rows as soon as they are
		// merged so its Done-only safety notice is not lost behind pagination.
		observePassiveSafetyUpdates(d?.messages || []);
		promptHistory.value = promptsOf(promptRows(recentPrompts, messages.value));
		for (const m of d?.messages || []) {
			if (Array.isArray(m.canvas) && m.canvas.length) ensureCanvas(m);
		}
		await nextTick();
		if (!chatViewIsCurrent(view)) return;
		if (fromBottom !== null) holdFromBottom(fromBottom);
		armOlderNextFrame();
		processMermaid(view);
	} catch (e) {
		if (chatViewIsCurrent(view)) {
			_olderFailedAt = Date.now();
			notifyActionError("Couldn't load earlier messages", e);
		}
	} finally {
		if (chatViewIsCurrent(view)) loadingOlder.value = false;
	}
}
// Arrow click: smooth-scroll to the newest message and re-pin.
function jumpToBottom() {
	pinnedToBottom.value = true;
	showScrollDown.value = false;
	scrollBottom(true);
}
// Keep the thread pinned to the newest message while its content is still
// settling — streaming text, plus images/charts/mermaid that finish loading
// *after* the initial scrollBottom() and would otherwise leave a freshly
// refreshed chat parked mid-thread (the "10 messages, opens at the top" bug).
// A ResizeObserver on the inner content re-pins on every growth, but only while
// the user hasn't deliberately scrolled up.
let threadRO = null;
watch(threadInnerEl, (el) => {
	if (threadRO) {
		threadRO.disconnect();
		threadRO = null;
	}
	if (el && typeof ResizeObserver !== "undefined") {
		threadRO = new ResizeObserver(() => {
			// An older page just landed above the reader: keep their rows in place.
			if (applyHeldBottom()) {
				showScrollDown.value = arrowNeeded();
				return;
			}
			// Re-apply a held position until the thread's real height has arrived, so
			// a re-render cannot strand the reader at the top by clamping.
			if (_restoreTop !== null && threadEl.value) {
				if (performance.now() > _restoreUntil) _restoreTop = null;
				else if (Math.abs(threadEl.value.scrollTop - _restoreTop) > 2) {
					threadEl.value.scrollTop = _restoreTop;
					showScrollDown.value = arrowNeeded();
					return;
				}
			}
			if (shouldFollowBottom({ pinned: pinnedToBottom.value })) {
				scrollBottom();
				showScrollDown.value = false;
				return;
			}
			// Growing content must never RE-PIN: only a real user scroll may do
			// that (onThreadScroll, on the @scroll listener). Calling it here let a
			// mid-render measurement — scrollHeight momentarily short — read as "at
			// the bottom" and silently re-attach a reader who had scrolled up.
			// Update only the arrow's visibility from geometry.
			else showScrollDown.value = arrowNeeded();
		});
		threadRO.observe(el);
		// Also reconcile on VIEWPORT size changes (composer growth, on-screen
		// keyboard, window resize), not just content growth: a shrinking viewport
		// pushes content below the fold, and a stale arrow could otherwise linger
		// showing after the geometry - not new content - changed. The callback
		// re-reads distanceFromBottom(), so observing the viewport self-heals it.
		if (threadEl.value) threadRO.observe(threadEl.value);
	}
});
onBeforeUnmount(() => {
	if (threadRO) {
		threadRO.disconnect();
		threadRO = null;
	}
});
// Auto-grow now lives in <Composer> (it watches modelValue), so every former
// autoGrow() call here is gone — only the caret work around them remains.
function onKey(e) {
	const mn = mention.value;
	if (mn.open && mn.items.length) {
		if (e.key === "ArrowDown") {
			e.preventDefault();
			mention.value = { ...mn, index: (mn.index + 1) % mn.items.length };
			return;
		}
		if (e.key === "ArrowUp") {
			e.preventDefault();
			mention.value = { ...mn, index: (mn.index - 1 + mn.items.length) % mn.items.length };
			return;
		}
		if (e.key === "Enter" || e.key === "Tab") {
			e.preventDefault();
			applyMention(mn.items[mn.index]);
			return;
		}
		if (e.key === "Escape") {
			e.preventDefault();
			mention.value = { ...mn, open: false };
			return;
		}
	}
	// Up/Down: recall sent prompts — only when the caret is at the very start
	// (Up) or end (Down) so it doesn't fight normal multi-line editing.
	const el = e.target;
	if (
		e.key === "ArrowUp" &&
		(input.value === "" || el.selectionStart === 0) &&
		promptHistory.value.length
	) {
		e.preventDefault();
		if (histIdx.value === null) {
			histDraft.value = input.value;
			histIdx.value = promptHistory.value.length;
		}
		if (histIdx.value > 0) {
			histIdx.value -= 1;
			input.value = promptHistory.value[histIdx.value];
			nextTick(() => {
				const p = input.value.length;
				el.setSelectionRange(p, p);
			});
		}
		return;
	}
	if (
		e.key === "ArrowDown" &&
		histIdx.value !== null &&
		el.selectionStart === input.value.length
	) {
		e.preventDefault();
		if (histIdx.value < promptHistory.value.length - 1) {
			histIdx.value += 1;
			input.value = promptHistory.value[histIdx.value];
		} else {
			histIdx.value = null;
			input.value = histDraft.value;
		}
		nextTick(() => {
			const p = input.value.length;
			el.setSelectionRange(p, p);
		});
		return;
	}
	if (e.key === "Enter" && !e.shiftKey) {
		e.preventDefault();
		send();
	}
}

// The conversation the thread is currently showing. loadConversation re-runs
// IN PLACE on the same conversation (after a turn settles, after applying or
// discarding a card), and those re-runs must not fling a reader who has scrolled
// up back down to the newest message. Comparing against this tells a genuine
// chat switch apart from an in-place resync.
let _shownConvId = null;
// A scroll position being held across a re-render, and the deadline after which
// we stop re-applying it. Set by loadConversation, honoured by the thread's
// ResizeObserver, cancelled by any deliberate scroll.
let _restoreTop = null;
let _restoreUntil = 0;
// One-shot guard for the business-pulse check, separate from _shownConvId
// (which loadConversation alone owns, for scroll-restore). THREE places can
// make a conversation id newly "current": loadConversation's genuine-switch
// branch, newChat(), and the send-from-home id-adoption in send() — a fresh
// chat's first reply reloads via loadConversation on the SAME id newChat()
// already checked, which _sameConv alone doesn't catch (loadConversation
// never ran for that id before, so _sameConv reads false again). Keying on
// the id itself instead makes the check idempotent across all three sites.
let _pulseCheckedConvId = null;
function _checkPulseOnce(id) {
	if (!id || _pulseCheckedConvId === id) return;
	_pulseCheckedConvId = id;
	maybeOpenPulseFeedback(_chatIsIdleForPulse);
}
// The pulse survey may open only over a chat that already has messages, with
// the composer unfocused and empty, so it never takes the first words typed.
function _chatIsIdleForPulse() {
	const el = composerRef.value?.el;
	return (
		messages.value.length > 0 &&
		!input.value &&
		!(el && document.activeElement === el) &&
		!sessionFeedbackOpen.value
	);
}

// A File Box file's chat shows what the file waits on, the same items the Approval
// Board lists: its questions are answered here as on the board. Re-read on every load
// (a run's end reloads the chat, which is when a new question appears).
const {
	items: fileboxWaits,
	visibleItems: visibleFileboxWaits,
	refresh: refreshFileboxWaits,
	onEvent: onFileboxWaitEvent,
	reviewSession: fileboxReviewSession,
	openReview: reviewFileboxSheet,
	reviewChanged: fileboxReviewChanged,
	closeReview: closeFileboxReview,
} = useFileBoxWaits({
	conversation: currentId,
	activeAsk,
	load: api.fileboxOpenWaits,
	onChanged: () => store.refreshApprovalsCount?.(),
});
// Each wait sits under the reply whose turn filed it (a wait is created between
// that reply row and the next message); the rest keep the bottom of the thread.
const fileboxWaitGroups = computed(() =>
	anchorFileboxWaits(visibleFileboxWaits.value, visibleMessages.value)
);
const fileboxWaitBusy = ref("");
const fileboxWaitInFlight = new Set();
function fileboxWaitIsCurrent(view) {
	return (
		chatViewIsCurrent(view) &&
		(fileboxWaitInFlight.has(view.token) ||
			fileboxWaits.value.some(
				(wait) => wait.name === view.token && wait.conversation === view.conversation
			))
	);
}
// Background reports this chat started: a card each until Jarvis shows the results.
// Re-read on every load, on Frappe's report_generated event, and every 15s while one
// is still preparing (an errored run sends no event).
const reportRuns = ref([]);
const REPORT_POLL_MS = 15000;
let _reportPoll = null;
async function refreshReportRuns(id) {
	const view = captureChatView();
	if (!id || id !== view.conversation) {
		if (chatViewIsCurrent(view)) reportRuns.value = [];
		return;
	}
	try {
		const r = await api.chatReportRuns(view.conversation);
		if (chatViewIsCurrent(view)) reportRuns.value = (r && r.items) || [];
	} catch (e) {
		// best-effort: asking Jarvis still finds the report
	}
}
watch(
	() => reportRuns.value.some((r) => r.status === "preparing"),
	(preparing) => {
		clearInterval(_reportPoll);
		_reportPoll = preparing
			? setInterval(
					() => document.hidden || refreshReportRuns(currentId.value),
					REPORT_POLL_MS
			  )
			: null;
	}
);
function onReportGenerated() {
	if (reportRuns.value.some((r) => r.status === "preparing")) refreshReportRuns(currentId.value);
}
function showReportResults(item) {
	if (busy.value || convStreaming.value) return;
	send(`Show me the ${item.report_name} results${item.filters ? ` (${item.filters})` : ""}.`);
}
async function decideFileboxWait(item, text, approve) {
	if (fileboxWaitBusy.value || !text || !item?.name) return;
	const view = captureChatView(item.name);
	if (item.conversation !== view.conversation || !fileboxWaitIsCurrent(view)) return;
	fileboxWaitBusy.value = view.token;
	fileboxWaitInFlight.add(view.token);
	try {
		const res = (await api.decideApproval(view.token, text, approve)) || {};
		if (!fileboxWaitIsCurrent(view)) return;
		if (res.reason === "source_unavailable") {
			notify(
				"Decision saved. The source file is unavailable. Select a source file, then send a new message to continue.",
				{ type: "warning" }
			);
		} else {
			notify(approve ? "Answer sent. Jarvis carries on with this file." : "Rejected.", {
				type: "success",
			});
		}
		store.refreshApprovalsCount?.();
	} catch (e) {
		if (!fileboxWaitIsCurrent(view)) return;
		notifyActionError("Couldn't send that answer", e);
	} finally {
		fileboxWaitInFlight.delete(view.token);
		if (chatViewIsCurrent(view) && fileboxWaitBusy.value === view.token)
			fileboxWaitBusy.value = "";
	}
	// the decision resumes the run in this chat: show it, and re-read what is left
	if (fileboxWaitIsCurrent(view)) loadConversation(view.conversation).catch(() => {});
}
// Whether the last loadConversation picked a live reply back up (read by checkSilentRun),
// and when the open chat last heard from its run. Declared before loadConversation: a
// watcher may load during setup.
let _lastLoadResumed = false;
let _lastRunSignalAt = Date.now();
let _conversationLoadId = 0;
function noteRunSignal() {
	_lastRunSignalAt = Date.now();
}
async function loadConversation(id, { staleRetry = true } = {}) {
	const view = captureChatView();
	if (id !== view.conversation) return false;
	const loadId = ++_conversationLoadId;
	_recoveryRefreshEpoch++;
	// Preserve the reader's position across an in-place resync. Captured BEFORE
	// the message array is swapped, restored after the re-render.
	const _sameConv = _shownConvId === id;
	// A new chat opens at the top before it lands on the newest message: no older
	// page loads off that until it has (armed again at the end of this load).
	if (!_sameConv) _olderArmed = false;
	if (!_sameConv) {
		// another chat's cards must not linger (or be acted on) while this one loads
		fileboxWaits.value = [];
		reportRuns.value = [];
		safetySettledTokens.value = new Set();
		safetyUpdateNotice.value = null;
		safetyUpdateQueue.value = [];
		prefCard.value = null;
		if (id) loadPrefCard(id);
	}
	const _keepScrollTop =
		_sameConv && !pinnedToBottom.value && threadEl.value ? threadEl.value.scrollTop : null;
	// One-shot wiki grounding is per-turn: never carry an armed pill into a
	// different conversation (matches how modelOverride/auto-apply reload here).
	groundNextTurn.value = false;
	// Same for a skill picked in the "+" menu.
	armedSkill.value = "";
	// Trigger-build mode is per-conversation too: switching chats clears it.
	triggerMode.value = false;
	// Default to no focus; the id branch below reloads THIS conversation's own
	// pick (unlike groundNextTurn/triggerMode, the pill persists — see
	// _loadConnectorFocusFor).
	connectorFocus.value = null;
	if (!id) {
		safetySettledTokens.value = new Set();
		safetyUpdateNotice.value = null;
		safetyUpdateQueue.value = [];
		resetAutoModeFor(true);
		messages.value = injectPendingBubbles([], _pendingSends.peek(_NEW_CHAT_SCOPE));
		fileboxWaits.value = [];
		reportRuns.value = [];
		originPage.value = "";
		originOf.value = "";
		modelOverride.value = "";
		thinkingOverride.value = "";
		promptHistory.value = [];
		histIdx.value = null;
		histDraft.value = "";
		loadedConvTitle.value = "";
		loadedUserAgentName.value = "";
		routineChat.setTask("", false);
		clearAgentThread(); // leaving any agent thread
		contextInfo.value = null;
		return;
	}
	// History paging (#715 F13): only the newest page is re-read. Older rows already
	// on screen stay, and their pending cards ride along to come back fresh.
	const holding = historyPaging.value.conv === id;
	const refresh = holding ? refreshNames(messages.value) : [];
	// The newest seq held, so the page reaches back to it and the older pages join.
	const after = holding ? heldNewestSeq(messages.value, historyPaging.value) : null;
	const d = await api.getConversation(id, { refresh, after }).catch(async (error) => {
		const failure = conversationLoadFailure(error, {
			requestedId: id,
			currentId: currentId.value,
			loadId,
			latestLoadId: _conversationLoadId,
			viewActive: _recoveryViewActive,
		});
		if (failure === "throw") throw error;
		if (failure === "unavailable") {
			// Keep the shared-link probe off the normal chat bundle/load path.
			let sharedTarget = null;
			try {
				const { sharedConversationRoute } = await import("@/lib/sharedConversationRoute");
				sharedTarget = await sharedConversationRoute(
					id,
					undefined,
					() =>
						_recoveryViewActive &&
						id === currentId.value &&
						chatViewIsCurrent(view) &&
						loadId === _conversationLoadId
				);
			} catch {
				/* Fall through to existing unavailable-chat recovery. */
			}
			if (!_recoveryViewActive || !chatViewIsCurrent(view) || loadId !== _conversationLoadId)
				return null;
			// Restore home's draft before changing the scope. Never create a chat
			// or stop a server turn just because this read was refused.
			swapDraft(null);
			currentId.value = null;
			resetRunState();
			loadConversation(null);
			if (sharedTarget) router.replace(sharedTarget);
			else {
				notify(__("That chat isn't available"), { type: "error" });
				router.replace({ name: "Chat" });
			}
		}
		return null;
	});
	// Stale-response guard: if the user navigated to a different conversation
	// while this request was in flight, drop the result. Without this, a slow
	// get_conversation response clobbers the conversation you actually switched
	// to with the wrong (or empty) messages — and only a page refresh, which
	// does a single clean load, would put it right. (Root cause of "open a
	// chat, switch away and back, it shows empty until I refresh".)
	if (!d || !chatViewIsCurrent(view) || loadId !== _conversationLoadId || !_recoveryViewActive)
		return false;
	// Reload THIS conversation's own connector-focus pick, if any (localStorage
	// is the source of truth - see _loadConnectorFocusFor).
	connectorFocus.value = _loadConnectorFocusFor(id);
	// Context meter: best-effort, off the critical path (never awaited) - a slow
	// or failed get_conversation_context must not delay messages rendering.
	// This is the conversation-open path, so this fetch is authoritative for
	// the lock too (applyCompacting) - unlike the mid-turn refreshes elsewhere.
	loadContext({ applyCompacting: true });
	// Flush any in-flight reveal BEFORE swapping in the freshly-loaded rows. On a
	// reconnect resync the socket may have missed a run's terminal (fire-and-forget
	// pub/sub, no replay), so flushReveal(message_id) never ran for it; a leftover
	// cursor would otherwise keep ticking and overwrite the DB-correct final text
	// with its stale, truncated target - a shortened answer with no spinner and no
	// error, fixable only by a hard refresh. flushReveal() cancels the loop and
	// clears all reveal state, so nothing survives to touch the new array.
	//
	// review C3: no snapCandidateInto needed — this is the "conversation
	// switch, row reloads from server" case. `messages.value` is replaced
	// with `d.messages` on the very next line, so whatever this flush snapped
	// (blank candidate or not) is discarded immediately in favour of the
	// server-authoritative row.
	flushReveal();
	const page = mergeNewestPage(
		messages.value,
		historyPaging.value.conv === id ? historyPaging.value : null,
		d,
		refresh
	);
	// A reload during THIS tab's own live turn must not swap the row it is streaming into:
	// the saved copy lags the stream (text and steps jump back, the box flicks).
	const liveId = currentRunId.value ? currentMsgId.value : null;
	const alreadyLive = !!liveId && messages.value.some((x) => x.name === liveId && x.streaming);
	messages.value = keepLiveRow(messages.value, page.messages, liveId);
	historyPaging.value = { ...page.paging, conv: id };
	recentPrompts = d?.recent_prompts || [];
	// VR4-2: re-inject any failed optimistic bubbles whose send was rejected while THIS conversation
	// was off-screen (their rendered copy was dropped when messages was replaced). They are kept
	// origin-scoped and carry the voice-release token, so the resend affordance survives a mid-send
	// switch. Dedupe by name (a rejection that lands while we're on-screen already holds one).
	_pendingSends.reconcile(id, messages.value);
	messages.value = injectPendingBubbles(messages.value, _pendingSends.peek(id));
	// A successful snapshot belongs to this exact view generation. This stamps
	// direct draft actions back in after a switch, including A → B → A where the
	// message key can equal the one in the old A array.
	directActionViewGeneration.value = view.generation;
	observePassiveSafetyUpdates(messages.value);
	// Auto mode: the server flag always wins. The local armed choice is reset only
	// on a real chat switch, never on an in-place resync of the chat on screen (a
	// tab-focus reload must not undo what the user just toggled).
	if (!_sameConv) resetAutoModeFor(!(d?.messages || []).length, d?.conversation?.auto_mode);
	else convAutoMode.value = d?.conversation?.auto_mode ? 1 : 0;
	// get_conversation returns {conversation: {...}, messages: [...]}. Reading
	// d.model_override (one level too high) silently yielded undefined, so a
	// saved pin always rendered as "Auto" after a reload.
	modelOverride.value = d?.conversation?.model_override || "";
	thinkingOverride.value = d?.conversation?.thinking_override || "";
	// Remember the fetched title so a titled-but-empty conversation (which the
	// recent list omits) is recognised as existing, not rendered as a new chat.
	loadedConvTitle.value = d?.conversation?.title || "";
	loadedUserAgentName.value = d?.conversation?.user_agent_name || "";
	routineChat.setTask(id, !!d?.conversation?.routine_task);
	// Agent thread flag + agent row for the Agents frame (also forgets it as the root "last chat").
	syncAgentThread(id, d?.conversation);
	// A fresh agent thread: the server started warming its session when the thread was
	// opened or started over (user_agents._warm). Show the agent loader while it warms;
	// start answers "ready" (no loader) when it is already warm. ?warmpreview=1 plays
	// the loader with fake state and no server call, for the design check.
	if (!_sameConv && d?.conversation?.agent_thread && !(d?.messages || []).length) {
		if (route.query.warmpreview === "1") warmup.preview(id);
		else warmup.begin(id);
	}
	// The origin and the conversation it was read for, written as a pair — the
	// gate compares the second against currentId, so neither is ever trusted
	// alone. Nothing above blanks them: a refresh of the conversation already on
	// screen (message:enriched fires one right after every canvas enrichment,
	// onResync on every tab focus) would otherwise pull "Open in Dashboards" out
	// of the DOM for a full RTT at exactly the moment it is most likely to be
	// clicked — and leave it gone for good when that refetch rejects.
	originPage.value = d?.conversation?.origin_page || "";
	originOf.value = id;
	// Per-conversation confirm-card slate (issue #186): drop any parked cards from
	// OTHER conversations, then re-surface this conversation's still-live parked
	// confirmations (R3 fix for #3 - survives reload / reconnect).
	pendingActions.value = pendingActions.value.filter((pa) => pa.conversation === id);
	// PR-1 reliability: seed the confirm-card queue from THIS conversation's durable
	// pending action-rows (get_conversation), so a reload shows a confirmable card even
	// when the best-effort action:pending push was missed — the card rides the same
	// reliable message pipeline as the reply text. resyncPendingConfirmations (the Redis
	// backstop) below reconciles; enqueuePending dedups by token.
	// Paged history: a card older than every loaded page rides in d.older_pending.
	seedPendingFromRows(pendingSeedRows(d, messages.value), id);
	resyncPendingConfirmations(id);
	// SUXI-1: rebuild the queued chip from server truth (reload / switch / second
	// tab / reconnect all lose the client-only chip otherwise).
	resyncQueuedTurn(id);
	fileboxConversation.value = !!d?.conversation?.file_box;
	refreshFileboxWaits(id, d?.conversation?.file_box);
	refreshReportRuns(id);
	// Seed Up/Down recall from THIS conversation's past prompts. Without this,
	// promptHistory only held prompts typed in the current page session, so
	// after a reload or when opening an existing chat the arrows did nothing.
	// Strip the trailing "📎 name" attachment marker so recall yields the
	// actual typed text.
	// Paged history: earlier prompts ride in d.recent_prompts (#715 F13).
	promptHistory.value = promptsOf(promptRows(recentPrompts, page.messages));
	histIdx.value = null;
	histDraft.value = "";
	for (const m of messages.value) {
		if (Array.isArray(m.canvas) && m.canvas.length) ensureCanvas(m);
	}
	// Resume the in-progress indicator if the last reply is still streaming, so a
	// refreshed or duplicated tab shows "Thinking…"/streaming (realtime deltas go
	// to every tab) instead of a frozen blank reply. Freshness-guarded so a stale
	// streaming=1 (crashed worker) can't lock the composer forever; live deltas +
	// run:end clear it normally.
	recovering.value = null;
	const _streaming = [...messages.value]
		.reverse()
		.find((m) => m.role === "assistant" && m.streaming);
	let _resumed = false;
	if (_streaming) {
		// Recently written, or its turn has not ended on the server (#591: a long tool
		// call writes nothing for minutes, and reopening the chat showed it stopped).
		const fresh = streamingRowIsLive(_streaming);
		if (fresh && _streaming.recovering) {
			// Parked for background recovery: show the recovering banner but fully
			// UNLOCK the composer (clear the whole in-flight state we may have
			// resumed into) so a socket-drop-during-recovery resync doesn't rebuild
			// the locked-spinner limbo. The answer lands via the recovery path.
			recovering.value = { message_id: _streaming.name, reason: "interrupted" };
			sending.value = false;
			waiting.value = false;
			statusPhase.value = null;
			activeTools.value = [];
			currentRunId.value = null;
			store.streamingConvId = null;
			_resumed = true;
		} else if (fresh) {
			sending.value = true;
			waiting.value = !(_streaming.content || "").trim();
			store.streamingConvId = id;
			_resumed = true;
			// T2's reload contract: for a still-streaming row get_conversation now
			// also returns the run identity (run_id, last_event_seq, pump_epoch)
			// and the server-recorded step sentences (live_steps — the row's
			// content already has them stripped). Seed the client's own
			// run/step/fence state from it so a fresh tab opened mid-turn attaches
			// to the SAME run instead of waiting for a run:start that will never
			// come (the run is already in progress). Tolerate the fields being
			// absent (old backend) — everything below is a no-op then.
			//
			// Why the seed matters: toolEventIsStale reads ONLY currentRunId
			// ("if (!currentRunId.value) return true"), and pumpFenceReject reads
			// ONLY the fence map (an absent entry accepts — see eventFence.js). So
			// with currentRunId left null, every run:step/tool:start/tool:end for
			// this run would be dropped as stale until the run's own terminal
			// (run:end/run:error) finally reloads the conversation — the step box
			// would sit frozen at whatever live_steps carried until then. Setting
			// currentRunId (and seeding the fence's watermark so an already-seen
			// event doesn't replay) is what makes those later events attach.
			if (_streaming.run_id && !(alreadyLive && _streaming.name === liveId)) {
				currentRunId.value = _streaming.run_id;
				currentMsgId.value = _streaming.name;
				// The run started before this tab loaded: start the elapsed clock
				// from the reply row's creation so the current step's sub-line and
				// the folded head still show real time (flow review F1). Ignored
				// when the clocks disagree (a browser in another timezone).
				const started = Date.parse(String(_streaming.creation || "").replace(" ", "T"));
				const age = Date.now() - started;
				if (Number.isFinite(started) && age >= 0 && age < 30 * 60 * 1000) {
					runStartMs.value = started;
					nowMs.value = Date.now();
				}
				liveSteps.value = {
					runId: _streaming.run_id,
					msgId: _streaming.name,
					steps: stepsFromTexts(_streaming.live_steps, _streaming.live_step_times),
				};
				// A reload mid-narration gets the stored text of a sentence the
				// relay has not moved into the step list yet. Split it exactly
				// like a live delta (flow review F6): it types into the box
				// instead of showing as the answer and folding the box.
				// A run that already ended (its row just has not settled yet) never
				// sends this tab another terminal to snap a candidate back, so its
				// text is the answer, however short (review E1).
				const ended = RUN_ENDED_STATES.has(_streaming.turn_state);
				const { candidate, answer } = splitNarration(_streaming.content || "", { ended });
				liveCandidate.value = {
					runId: _streaming.run_id,
					msgId: _streaming.name,
					text: candidate,
					full: _streaming.content || "",
				};
				_streaming.content = answer;
				if (_streaming.pump_epoch != null) {
					pumpFenceAccept(
						{
							run_id: _streaming.run_id,
							pump_epoch: _streaming.pump_epoch,
							event_seq: _streaming.last_event_seq,
						},
						false
					);
				}
			}
		}
	}
	// Reconcile the sidebar streaming dot with the fetched state: if the store
	// still marks THIS conversation as streaming but its messages say otherwise
	// (run ended while we were on another route, or a stale streaming=1 flag),
	// clear it — otherwise the dot pulses forever. A dot on a DIFFERENT
	// conversation is left alone: its live socket deltas keep it honest.
	_lastLoadResumed = _resumed;
	if (!_resumed && store.streamingConvId === id) store.streamingConvId = null;
	// F3 (defensive resync parity): if this (re)load shows the in-flight reply already
	// settled — no fresh streaming row — but a live run left the streaming-activity block
	// standing (a missed/late run:end, the CDX-12 symptom), collapse the orphan jv-mark +
	// tool-tally container so the live DOM matches exactly what the reload renders. Scoped
	// to the current run/message, so navigating away from a STILL-streaming chat never
	// clears its live state.
	if (!_resumed) tearDownActivityIfSettled();
	// A freshly opened chat should land on the newest message and stay pinned
	// there while late content settles; the ResizeObserver takes over. But an
	// in-place resync of the chat already on screen must NOT do that: reloading
	// after a turn settles (or after a card is applied/discarded) used to fling a
	// reader who had scrolled up back to the bottom, which is exactly what makes a
	// long reply unreadable. Restore where they were and let the arrow stand.
	// Business-pulse survey check: fire once per GENUINE chat open, not on an
	// in-place resync of the conversation already on screen (tab-focus onResync,
	// a turn settling, a card apply/discard — all re-run loadConversation on the
	// SAME id). `_sameConv` above already draws exactly this distinction for the
	// scroll-position logic; `_checkPulseOnce` additionally guards against a
	// fresh chat's first reload here re-firing what newChat()/send() already
	// checked for this same id. Cheap and self-gating server-side (pulse_context).
	if (!_sameConv) _checkPulseOnce(id);
	_shownConvId = id;
	await nextTick();
	if (!chatViewIsCurrent(view) || loadId !== _conversationLoadId) return false;
	if (_keepScrollTop !== null && threadEl.value) {
		// Hold the position while the thread finishes laying out. The message array
		// was just replaced, so on this tick the content is still short and a single
		// assignment CLAMPS against a small scrollHeight — which is what threw the
		// reader up to the top of the conversation. The ResizeObserver re-applies
		// this target as the real height arrives, and any deliberate scroll cancels
		// it (see onThreadScroll).
		_restoreTop = _keepScrollTop;
		_restoreUntil = performance.now() + 1500;
		threadEl.value.scrollTop = _keepScrollTop;
		// Deliberately NOT onThreadScroll() here: the thread is still re-rendering,
		// so scrollHeight is briefly too small and the derived distance reads as
		// "at the bottom", which flipped pinnedToBottom back to true — and the next
		// growth then flung the reader to the newest text. Their intent is already
		// known (they scrolled up), so state it instead of re-deriving it.
		pinnedToBottom.value = false;
		// Geometry, not a blanket true: a short chat that fits has nothing to jump to.
		showScrollDown.value = arrowNeeded();
	} else {
		// A genuinely fresh open: land on the newest message.
		pinnedToBottom.value = true;
		showScrollDown.value = false;
		scrollBottom();
	}
	armOlderNextFrame();
	processMermaid(view);
	// An older page loaded while this read was in flight brought pending cards it did
	// not ask about: refresh once more so none stays confirmable after it resolved.
	if (page.stale.length && staleRetry)
		loadConversation(id, { staleRetry: false }).catch(() => {});
	return true;
}

// Render any ```mermaid blocks (the agent's inline pie/flow charts) into SVG.
// Lazy-loads mermaid so it never bloats the initial bundle; only runs on
// finalized messages (mid-stream mermaid source is incomplete and would error).
let _mermaid = null;
// Vibrant, high-contrast categorical palette for pie/bar slices — distinct
// hues that stay legible with white section labels in both light and dark.
// (The app's own palette is near-monochrome, which is why the old "neutral"
// mermaid theme rendered charts as washed-out grays.)
const MERMAID_PALETTE = [
	"#6366f1",
	"#06b6d4",
	"#f59e0b",
	"#ec4899",
	"#10b981",
	"#8b5cf6",
	"#ef4444",
	"#14b8a6",
	"#f97316",
	"#3b82f6",
	"#65a30d",
	"#f43f5e",
];
// Guard against overlapping runs: mermaid's render mutates a shared temp DOM
// node, so two concurrent passes can clobber each other and leave a chart as
// raw source. _mmQueued re-runs once if a trigger fires mid-pass.
let _mmRunning = false;
let _mmQueued = false;
let _mmQueuedView = null;
function scheduleMermaid(view = captureChatView(), delay = 0) {
	setTimeout(() => {
		if (chatViewIsCurrent(view)) processMermaid(view);
	}, delay);
}
async function processMermaid(view = captureChatView()) {
	if (!chatViewIsCurrent(view)) return;
	if (_mmRunning) {
		_mmQueued = true;
		_mmQueuedView = view;
		return;
	}
	_mmRunning = true;
	try {
		await _renderMermaid(view);
	} finally {
		_mmRunning = false;
		if (_mmQueued) {
			const queuedView = _mmQueuedView;
			_mmQueued = false;
			_mmQueuedView = null;
			if (chatViewIsCurrent(queuedView)) scheduleMermaid(queuedView);
		}
	}
}
async function _renderMermaid(view) {
	if (!chatViewIsCurrent(view)) return;
	const nodes = rootEl.value?.querySelectorAll?.(".jv-mermaid:not([data-rendered])");
	if (!nodes || !nodes.length) return;
	try {
		if (!_mermaid) _mermaid = (await import("mermaid")).default;
	} catch (e) {
		return;
	}
	if (!chatViewIsCurrent(view)) return;
	// Re-initialize each run so the palette tracks the active light/dark theme —
	// mermaid snapshots its theme at init, so a one-time init would freeze it.
	const dark = effectiveDark.value;
	const pie = Object.fromEntries(MERMAID_PALETTE.map((c, i) => [`pie${i + 1}`, c]));
	_mermaid.initialize({
		startOnLoad: false,
		securityLevel: "strict",
		theme: "base",
		fontFamily: "inherit",
		themeVariables: {
			...pie,
			pieStrokeColor: dark ? "#16161a" : "#ffffff",
			pieStrokeWidth: "2px",
			pieOuterStrokeColor: dark ? "#16161a" : "#ffffff",
			pieOuterStrokeWidth: "2px",
			pieSectionTextColor: "#ffffff",
			pieSectionTextSize: "14px",
			pieTitleTextColor: dark ? "#ededf2" : "#171717",
			pieLegendTextColor: dark ? "#b6b6c0" : "#4a4a4f",
			// flow / sequence / line charts, if the agent emits those
			primaryColor: dark ? "#1d1d22" : "#f7f7f8",
			primaryBorderColor: dark ? "#3a3a45" : "#d6e2fb",
			primaryTextColor: dark ? "#ededf2" : "#171717",
			lineColor: dark ? "#5b7cfa" : "#3b82f6",
			textColor: dark ? "#b6b6c0" : "#4a4a4f",
			xyChart: {
				backgroundColor: dark ? "#16161a" : "#ffffff",
				titleColor: dark ? "#ededf2" : "#171717",
				xAxisLabelColor: dark ? "#b6b6c0" : "#4a4a4f",
				xAxisTitleColor: dark ? "#b6b6c0" : "#4a4a4f",
				xAxisTickColor: dark ? "#3a3a45" : "#d6e2fb",
				xAxisLineColor: dark ? "#3a3a45" : "#d6e2fb",
				yAxisLabelColor: dark ? "#b6b6c0" : "#4a4a4f",
				yAxisTitleColor: dark ? "#b6b6c0" : "#4a4a4f",
				yAxisTickColor: dark ? "#3a3a45" : "#d6e2fb",
				yAxisLineColor: dark ? "#3a3a45" : "#d6e2fb",
				plotColorPalette: MERMAID_PALETTE.join(","),
			},
		},
	});
	let n = 0;
	for (const el of nodes) {
		if (!chatViewIsCurrent(view)) return;
		const src = (el.textContent || "").trim();
		if (!src) {
			el.setAttribute("data-rendered", "1");
			continue;
		}
		try {
			const { svg } = await _mermaid.render(
				`jvmmd-${n++}-${Math.floor(performance.now())}`,
				src
			);
			if (!chatViewIsCurrent(view)) return;
			el.innerHTML = svg;
			el.setAttribute("data-rendered", "1"); // mark only AFTER a successful render
			_addChartDownload(el); // hover button to save the chart as PNG
		} catch (e) {
			// Retry transient failures on a later pass; give up (show source) after 3.
			const t = (parseInt(el.getAttribute("data-try") || "0", 10) || 0) + 1;
			if (t >= 3) el.setAttribute("data-rendered", "err");
			else el.setAttribute("data-try", String(t));
		}
	}
	nextTick(() => {
		if (chatViewIsCurrent(view)) scrollBottomIfPinned();
	});
}
// Drop a hover "download PNG" button onto a rendered chart. The chart is raw
// (markdown-rendered) HTML, not a Vue node, so we wire the button imperatively.
function _addChartDownload(el) {
	if (el.querySelector(".jv-chart-dl")) return;
	const btn = document.createElement("button");
	btn.className = "jv-chart-dl";
	btn.type = "button";
	btn.title = "Download chart as PNG";
	btn.setAttribute("aria-label", "Download chart as PNG");
	btn.innerHTML =
		'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/></svg>';
	btn.addEventListener("click", () => downloadSvgAsPng(el.querySelector("svg")));
	el.appendChild(btn);
}
// Rasterize an inline SVG (the chart) to a 2x PNG and trigger a download. The
// SVG is same-origin inline markup with no external refs, so the canvas isn't
// tainted and toBlob works.
function downloadSvgAsPng(svgEl) {
	if (!svgEl) return;
	const vb = svgEl.viewBox && svgEl.viewBox.baseVal;
	const w = (vb && vb.width) || svgEl.clientWidth || 640;
	const h = (vb && vb.height) || svgEl.clientHeight || 420;
	const xml = new XMLSerializer().serializeToString(svgEl);
	const img = new Image();
	img.onload = () => {
		const scale = 2;
		const canvas = document.createElement("canvas");
		canvas.width = Math.ceil(w * scale);
		canvas.height = Math.ceil(h * scale);
		const ctx = canvas.getContext("2d");
		ctx.fillStyle = effectiveDark.value ? "#16161a" : "#ffffff";
		ctx.fillRect(0, 0, canvas.width, canvas.height);
		ctx.setTransform(scale, 0, 0, scale, 0, 0);
		ctx.drawImage(img, 0, 0, w, h);
		canvas.toBlob((blob) => {
			if (!blob) return;
			const url = URL.createObjectURL(blob);
			const a = document.createElement("a");
			a.href = url;
			a.download = "chart.png";
			document.body.appendChild(a);
			a.click();
			a.remove();
			setTimeout(() => URL.revokeObjectURL(url), 1000);
		}, "image/png");
	};
	img.src = "data:image/svg+xml;base64," + btoa(unescape(encodeURIComponent(xml)));
}
// Clear all per-turn UI state that belongs to the conversation we are leaving,
// so a chat that was mid-stream does not strand the composer when we open
// another: without this, sending stays true (composer stuck in "Stop" mode and
// send() bails on sending) because the leaving run's run:end event is dropped
// by the conversation guard in onEvent.
function resetRunState() {
	// Recovery belongs to the conversation being left, never to the next draft.
	recovering.value = null;
	// Leaving the conversation: apply whatever is mid-reveal to the rows we are
	// about to drop, so a reload of this chat cannot find a truncated message.
	//
	// review C3: every caller (selectConversation, newChat, the vanished-
	// conversation watcher) either awaits loadConversation right after, which
	// replaces `messages.value` wholesale from the server, or has already
	// emptied `messages.value` itself — the row this might blank is either
	// about to be discarded or already gone, same as loadConversation's own
	// flush above.
	flushReveal();
	sending.value = false;
	waiting.value = false;
	activeTools.value = [];
	currentRunId.value = null;
	sessionPrepWaking.value = false;
	liveToolRows.value = { msgId: null, rows: [] };
	store.streamingConvId = null;
	pendingFiles.value = [];
	failedUploads.value = []; // a stale failure pill must not follow the user into a new chat
	mention.value = { ...mention.value, open: false };
	histIdx.value = null;
	histDraft.value = "";
	dropGotoMorph(); // the latch and any running hand-off countdown of the chat we are leaving must not follow us in
}
// Stash the leaving chat's draft and restore the target chat's own, so unsent
// text follows its conversation instead of bleeding into the next one. Both the
// leaving and target scope are canonicalised through _currentScope()/the sentinel,
// so a recovered or typed NEW-chat draft is stashed under (and restored from) the
// stable _NEW_CHAT_SCOPE sentinel instead of being stranded under an unreachable
// null key that swapDraft(null) could never restore (R2-2).
function swapDraft(toId) {
	drafts.value[_currentScope()] = input.value;
	input.value = drafts.value[toId == null ? _NEW_CHAT_SCOPE : toId] || "";
}
async function selectConversation(id) {
	if (id === currentId.value) return;
	noteLeftBusy(); // an agent thread left mid-turn (see reattachLeftRun)
	swapDraft(id);
	resetRunState();
	// Don't let the macro banner leak across conversations — clear it unless we're
	// navigating into the run's own conversation.
	if (macroRun.value && macroRun.value.conversation !== id) macroRun.value = null;
	currentId.value = id;
	const view = captureChatView();
	// Selection can also start INSIDE the component (proactive toast, run
	// history) — keep the URL coherent with the sidebar's /c/:id navigation.
	// No-op when the route watcher initiated this call (params already match).
	if (route.params.id !== id) router.replace("/c/" + id);
	const loaded = await loadConversation(view.conversation);
	if (loaded) reattachLeftRun(id);
	await nextTick();
	if (loaded && _recoveryViewActive && chatViewIsCurrent(view)) composerRef.value?.focusInput();
}
// Agent threads: a thread left while its turn was running is re-read every 3 s on return until
// the live reply attaches (the load resumes a streaming row) or the turn has ended. One read
// can land in a gap between two tool calls, where no streaming row exists: it then showed a
// frozen partial reply without Stop until a reload.
const _leftBusy = new Map();
function noteLeftBusy() {
	if (agentMode.value && busy.value) _leftBusy.set(currentId.value, Date.now());
}
const REATTACH_EVERY_MS = 3000;
const REATTACH_MAX_MS = 2 * 60 * 1000;
async function reattachLeftRun(id) {
	const leftAt = _leftBusy.get(id);
	_leftBusy.delete(id);
	if (!leftAt || _lastLoadResumed) return;
	const view = captureChatView();
	const sig = () =>
		messages.value
			.map((m) => m.name + (m.streaming ? "*" : "") + (m.content || "").length)
			.join("|");
	let last = sig();
	let same = 0;
	while (chatViewIsCurrent(view) && Date.now() - leftAt < REATTACH_MAX_MS) {
		await new Promise((r) => setTimeout(r, REATTACH_EVERY_MS));
		if (!chatViewIsCurrent(view)) return;
		try {
			await loadConversation(id);
		} catch (_e) {
			return;
		}
		if (!chatViewIsCurrent(view) || _lastLoadResumed) return; // the normal resume owns it now
		const now = sig();
		same = now === last ? same + 1 : 0;
		last = now;
		const tail = [...messages.value].reverse().find((m) => m.role !== "tool");
		if (same >= 5 && tail?.role === "assistant" && !tail.streaming) return;
	}
}
// Surface a failed action (new chat, send, …) as an error toast. String()-coerces
// the extracted reason so a non-string Frappe error payload can't throw inside the
// caller's catch and re-swallow the very failure we're trying to report.
function notifyActionError(prefix, e) {
	notify(actionErrorCopy(prefix, e), { type: "error" });
}
// Promote the unsaved new-chat composer to a real conversation id via the shared voiceSendGlue
// helper: migrate the sentinel draft, the active recording take scope (_micConvId), and every
// retained voice recording + its mirror from _NEW_CHAT_SCOPE to `toId` BEFORE any later send or
// navigation. ONE helper for BOTH newChat() and the send-path id adoption so a recording that
// commits late under the sentinel (e.g. a failed one the user retries after the send) is never
// stranded there — a real-scope send/ack would otherwise never match it → guard armed forever,
// recovery routed to the wrong draft (R3-2).
function _promoteNewChatScope(toId) {
	_micConvId = promoteNewChatScope({
		queue: voiceStore,
		drafts: drafts.value,
		fromScope: _NEW_CHAT_SCOPE,
		toId,
		takeScope: _micConvId,
	});
	// VR4-2: a failed bubble that was queued under the sentinel follows the promoted conversation,
	// so returning to the real id (not the transient sentinel) re-injects it with its token intact.
	_pendingSends.reassign(_NEW_CHAT_SCOPE, toId);
}
async function newChat() {
	// Create FIRST, mutate the UI only on success. If the backend 500s, we must
	// not leave the user on a half-reset screen (blank draft + wiped run state
	// but still the old conversation) with no feedback — surface why and bail,
	// keeping them exactly where they were.
	const view = captureChatView();
	let conv;
	try {
		conv = await api.createOrFocusEmpty();
	} catch (e) {
		if (chatViewIsCurrent(view)) notifyActionError("Couldn't start a new chat", e);
		return;
	}
	// A click in A can settle after the person has selected B, or selected A
	// again. The server may have made an empty chat, but it must not take over
	// the newer view or its route.
	if (!chatViewIsCurrent(view)) return;
	swapDraft(null);
	resetRunState();
	currentId.value = conv?.name || conv;
	const newView = captureChatView();
	// No pulse check here: a fresh chat is never the moment for the survey.
	// loadConversation does not run on this path (see below), so reload THIS
	// conversation's own connector-focus pick here instead of leaving the ref
	// on whatever the PREVIOUS chat had armed - createOrFocusEmpty can return
	// an already-existing empty conversation, so this is a real reload (its
	// own stored pick, if any), not just a reset to null.
	connectorFocus.value = _loadConnectorFocusFor(currentId.value);
	// The model and effort picks are per conversation too, and the server hands a
	// new chat out with none (a reused empty one is cleared), so the pill must not
	// keep showing the previous chat's pick.
	modelOverride.value = "";
	thinkingOverride.value = "";
	// This conversation IS the unsaved new-chat composer getting its id. The recovered/typed
	// new-chat draft (already restored into `input` by swapDraft above) and its still-retained
	// voice records lived under the _NEW_CHAT_SCOPE sentinel — migrate draft + records + mirror +
	// take scope to the real id via the shared promotion helper so the text follows the conversation
	// and a later send can release the records by the real scope instead of stranding them (R2-2/R3-2).
	if (currentId.value) _promoteNewChatScope(currentId.value);
	if (currentId.value) warmup.begin(currentId.value);
	resetAutoModeFor(true);
	messages.value = [];
	// A brand-new chat is not in the recent list and loadConversation does not
	// run here (the route watcher no-ops), so clear the last-loaded title;
	// otherwise isExistingTitledConv keeps the previous conversation's title and
	// suppresses the welcome screen on the fresh chat.
	loadedConvTitle.value = "";
	loadedUserAgentName.value = "";
	routineChat.setTask("", false);
	clearAgentThread(); // a new chat is never an agent thread
	// loadConversation is the only other writer and the route watcher no-ops here
	// (currentId already equals this id), so without this the previous chat's
	// origin survives onto a brand-new one — and the first html the agent draws
	// there would offer "Open in Dashboards" over an ordinary chat's artifact.
	originPage.value = "";
	originOf.value = "";
	// VR5-3: _promoteNewChatScope above moved any sentinel-scoped failed bubble (+ its voice-release
	// token) onto the real id, but the route watcher no-ops here (currentId already equals this id),
	// so loadConversation()'s pending-bubble peek never runs — re-inject them now, exactly as
	// loadConversation does, so the failed bubble stays visible + resendable in-session and its leave
	// guard is resolvable, instead of being hidden until some later away-and-back.
	if (currentId.value)
		messages.value = injectPendingBubbles(messages.value, _pendingSends.peek(currentId.value));
	// Reflect the new chat's own id in the URL (/c/:id) so it's refresh-persistent
	// and shareable, instead of dropping to the id-less home. currentId already
	// equals this id, so the route watcher no-ops (no redundant load), and it
	// replaces any /c/:old-id so the previous conversation isn't stranded.
	if (currentId.value) router.replace("/c/" + currentId.value);
	await store.loadConversations();
	if (!chatViewIsCurrent(newView)) return;
	// A genuinely-new chat may have just moved the server-side counter onto a
	// multiple of three - re-probe, but never await it (must never block chat).
	probeGreeting();
	await nextTick();
	if (chatViewIsCurrent(newView)) composerRef.value?.focusInput();
}
// Welcome cards drop the prompt into the input (don't send) so the user can
// tweak it first.
function fillInput(text) {
	input.value = text;
	nextTick(() => {
		composerRef.value?.focusInput();
	});
}
// The Agents panel hands a sentence to THIS agent thread's composer (New routine). It fills and
// focuses the composer; it never sends.
watch(agentComposerSend, (v) => {
	if (v && agentMode.value) send(v.text);
});
watch(agentComposerFill, (v) => {
	if (v && agentMode.value) fillInput(v.text);
});
function openErpDesk() {
	window.open("/app", "_blank");
}
async function selectModel(m) {
	const view = captureChatView();
	const prev = modelOverride.value;
	modelOverride.value = m;
	if (view.conversation) {
		try {
			const res = await api.setConversationModel(view.conversation, m);
			// The server rejects a model the customer has not configured. Roll the
			// pill back rather than showing a pin the next turn will not honour.
			if (chatViewIsCurrent(view) && res && res.ok === false) modelOverride.value = prev;
		} catch (e) {
			if (chatViewIsCurrent(view)) modelOverride.value = prev;
		}
	}
}

async function selectThinking(level) {
	const view = captureChatView();
	const prev = thinkingOverride.value;
	thinkingOverride.value = level;
	if (view.conversation) {
		try {
			const res = await api.setConversationThinking(view.conversation, level);
			if (chatViewIsCurrent(view) && res && res.ok === false) thinkingOverride.value = prev;
		} catch (e) {
			if (chatViewIsCurrent(view)) thinkingOverride.value = prev;
		}
	}
}
function onDocClick(e) {
	if (!e.target.closest(".jv-composer")) {
		mention.value = { ...mention.value, open: false };
	}
}
async function retry(messageId) {
	// Guard the WHOLE run, not just the enqueue: `retrying` clears in the finally
	// below as soon as retryMessage() returns, but the turn keeps running (busy =
	// sending || waiting) until the socket delivers the result. Without `busy`
	// here the error card's Retry re-enables mid-run and every click launches
	// another turn - the agent working "again and again". busy also blocks a
	// retry while any other turn is in flight (single-flight chat).
	const view = captureChatView(messageId);
	if (retrying.value || busy.value || !messageActionIsCurrent(view)) return;
	retrying.value = true;
	sending.value = true;
	waiting.value = true;
	runStartMs.value = 0;
	nowMs.value = 0;
	currentMsgId.value = null;
	try {
		const r = await api.retryMessage(messageId);
		if (!messageActionIsCurrent(view)) return;
		if (r && r.ok === false) {
			sending.value = false;
			waiting.value = false;
			// Lapsed sub: raise the persistent banner (as a blocked send does),
			// not a toast that vanishes before they can renew.
			if (r.reason === "subscription_suspended") {
				if (!suspendedNotice.value) suspendedNotice.value = SUSPENDED_FALLBACK;
			} else if (r.reason === "maintenance") {
				// Same as send(): raise the hold banner + self-heal, no toast.
				raiseHold(r.message);
				recheckMaintenance();
			} else {
				// e.g. the single-flight guard ("a reply is already in progress").
				notify(rejectionCopy(r, brand.agentName, "Couldn't retry that.").message, {
					type: "error",
				});
			}
		}
		if (r && r.ok !== false) {
			if (r.run_id) rememberOwnRun(r.run_id);
			workersWarnShown.value = false; // a retry got through: workers are back
			// A retry that got through also proves any maintenance hold lifted.
			clearHold();
		}
	} catch (e) {
		if (!messageActionIsCurrent(view)) return;
		sending.value = false;
		waiting.value = false;
		notifyActionError("Couldn't retry that", e);
	} finally {
		if (messageActionIsCurrent(view)) retrying.value = false;
	}
}

function resendFailed(m) {
	// The original request lives on the scope-owned failed bubble. send() checks
	// every guard before replacing it; a blocked Retry must never lose work.
	if (!messageActionIsCurrent(captureChatView(m?.name || ""))) return;
	if (m.deliveryState === "uncertain") return recoverSend(m);
	return send({ retryBubble: m }, m.voiceAck || null);
}

let _recoveryRefreshEpoch = 0;
let _recoveryViewActive = true;

function consumeRecoveredContext(request, scope) {
	if (!request) return;
	if (request.prefillRevision === _prefillSendRevision) _prefillSendContext = null;
	if (
		_currentScope() === scope &&
		request.groundWiki &&
		request.groundRevision === groundSelectionVersion.value
	)
		groundNextTurn.value = false;
}

async function refreshRecoveredSend(m, r, view) {
	const viewIsCurrent = () => !view || chatViewIsCurrent(view);
	const id = r.conversation_id;
	if (
		!_recoveryViewActive ||
		!viewIsCurrent() ||
		!id ||
		currentId.value !== id ||
		sending.value ||
		waiting.value
	)
		return;
	const epoch = ++_recoveryRefreshEpoch;
	const snapshot = () =>
		JSON.stringify([
			messages.value,
			currentRunId.value,
			currentMsgId.value,
			stoppedRunId.value,
			sending.value,
			waiting.value,
		]);
	const before = snapshot();
	try {
		// Paged history (#715 F13): re-read the newest page, keep older rows held.
		const holding = historyPaging.value?.conv === id;
		const refresh = holding ? refreshNames(messages.value) : [];
		const after = holding ? heldNewestSeq(messages.value, historyPaging.value) : null;
		const data = await api.getConversation(id, { refresh, after });
		if (
			!_recoveryViewActive ||
			!viewIsCurrent() ||
			currentId.value !== id ||
			epoch !== _recoveryRefreshEpoch ||
			before !== snapshot()
		)
			return;
		if (!Array.isArray(data?.messages)) return;
		const page = mergeNewestPage(
			messages.value,
			historyPaging.value?.conv === id ? historyPaging.value : null,
			data,
			refresh
		);
		historyPaging.value = { ...page.paging, conv: id };
		// Only a fresh read can restore run controls; a receipt's run/queue state
		// describes the past. No navigation or composer/preferences reload here.
		_pendingSends.reconcile(id, page.messages);
		messages.value = injectPendingBubbles(page.messages, _pendingSends.peek(id));
		convAutoMode.value = data.conversation?.auto_mode ? 1 : 0;
		const live = [...data.messages]
			.reverse()
			.find((row) => row.role === "assistant" && row.streaming);
		const age = live?.modified ? Date.now() - toLocalMs(live.modified) : Infinity;
		if (
			live?.run_id === r.run_id &&
			r.run_id &&
			stoppedRunId.value !== r.run_id &&
			(!currentRunId.value || currentRunId.value === r.run_id) &&
			!live.recovering &&
			!RUN_ENDED_STATES.has(live.turn_state) &&
			age >= 0 &&
			age < 5 * 60 * 1000
		) {
			currentRunId.value = live.run_id;
			currentMsgId.value = live.name;
			sending.value = true;
			waiting.value = !(live.content || "").trim();
			store.streamingConvId = id;
			const started = toLocalMs(live.creation);
			if (
				Number.isFinite(started) &&
				Date.now() - started >= 0 &&
				Date.now() - started < 30 * 60 * 1000
			) {
				runStartMs.value = started;
				nowMs.value = Date.now();
			}
			const { candidate, answer } = splitNarration(live.content || "", { ended: false });
			liveCandidate.value = {
				runId: live.run_id,
				msgId: live.name,
				text: candidate,
				full: live.content || "",
			};
			live.content = answer;
			liveSteps.value = {
				runId: live.run_id,
				msgId: live.name,
				steps: stepsFromTexts(live.live_steps, live.live_step_times),
			};
			if (live.pump_epoch != null)
				pumpFenceAccept(
					{
						run_id: live.run_id,
						pump_epoch: live.pump_epoch,
						event_seq: live.last_event_seq,
					},
					false
				);
		}
	} catch {
		// Delivery stays authoritative even when refreshing the transcript fails.
		m.deliveryNote +=
			" The conversation could not be refreshed. Reload it to see the latest result.";
	}
}

async function settleRecoveredSend(m, r, view) {
	const viewIsCurrent = () => !view || chatViewIsCurrent(view);
	if (m.deliveryDismissed || ["delivered", "rejected"].includes(m.deliveryState)) return;
	const scope = _pendingSends.scopeOf(m);
	if (scope == null) return;
	if (r.ok === false && !r.confirmed) {
		m.deliveryState = "rejected";
		m.failed = true;
		m.deliveryNote = rejectionCopy(r, brand.agentName).message;
		return;
	}
	if (r.ok !== false && r.run_id) rememberOwnRun(r.run_id);
	consumeRecoveredContext(m.sendRequest, scope);
	voiceStore?.acknowledge(m.voiceAck || []);
	for (const id of m.failedVoiceIds || []) voiceStore?.markSentWithout(id);
	m.deliveryState = "delivered";
	m.failed = false;
	m.deliveryConversation = r.conversation_id;
	m.deliveryMessageId = r.message_id;
	m.deliveryConfirmed = !!r.confirmed;
	// Only adopt this home send while the same empty surface still owns it.
	// A newer draft/request or another mounted route must never be moved.
	let refreshView = view;
	if (
		_recoveryViewActive &&
		viewIsCurrent() &&
		scope === _NEW_CHAT_SCOPE &&
		!currentId.value &&
		!input.value &&
		!pendingFiles.value.length &&
		!drafts.value[_NEW_CHAT_SCOPE] &&
		_pendingSends.peek(scope).at(-1) === m &&
		r.conversation_id
	) {
		_pendingSends.remove(scope, m.name);
		_pendingSends.add(r.conversation_id, m);
		currentId.value = r.conversation_id;
		refreshView = captureChatView();
		convAutoMode.value = r.auto_mode ? 1 : 0;
		originPage.value = "";
		originOf.value = "";
		router.replace("/c/" + r.conversation_id);
	}
	// The note names where the result is. The bubble sits in its own chat, so
	// that is "this chat" unless the receipt landed elsewhere: a home send whose
	// surface was not adopted above (newer draft) or a request promoted to
	// another scope. No link (jarvis-admin-v2#805): it opened the same chat in a
	// new tab. Receipt resolution never navigates; the sidebar list is reloaded
	// below, so the other chat is one click away in Recent chats.
	const elsewhere = !!r.conversation_id && _pendingSends.scopeOf(m) !== r.conversation_id;
	m.deliveryNote =
		r.confirmed && r.ok === false
			? r.error?.message ||
			  "One or more actions could not be completed. Check the action receipts."
			: elsewhere
			? "Delivery confirmed. The result is in another chat; open it from Recent chats."
			: "Delivery confirmed. The result is in this chat.";
	if (
		_recoveryViewActive &&
		viewIsCurrent() &&
		currentId.value === r.conversation_id &&
		r.message_id
	) {
		autoModeDecided.value = true;
		if ("auto_mode" in r) convAutoMode.value = r.auto_mode ? 1 : 0;
	}
	if (r.confirmed) {
		_pendingSends.remove(_pendingSends.scopeOf(m), m.name);
		if (_recoveryViewActive && viewIsCurrent() && r.ok === false)
			notify(m.deliveryNote, { type: "error" });
	}
	// A receipt is historical evidence. It must not move the current draft,
	// change run state or gates, restore old picks, or revive a queue chip.
	store.loadConversations();
	await refreshRecoveredSend(m, r, refreshView);
}

async function recoverSend(m, retrySame = false) {
	if (m.deliveryState !== "uncertain" || m.deliveryBusy) return;
	const view = captureChatView(m?.name || "");
	const recoveryViewIsCurrent = () => {
		const scope = _pendingSends.scopeOf(m);
		return messageActionIsCurrent(view) && scope === (view.conversation || _NEW_CHAT_SCOPE);
	};
	if (!recoveryViewIsCurrent()) return;
	if (
		retrySame &&
		(booting.value || holdActive.value || compacting.value || noAiConnected.value)
	) {
		m.deliveryNote = "Submission is currently unavailable. You can still check delivery.";
		return;
	}
	const id = m.sendRequest?.requestId;
	if (!id || _pendingSends.scopeOf(m) == null) return;
	const epoch = (m.deliveryReadEpoch || 0) + 1;
	m.deliveryReadEpoch = epoch;
	m.deliveryBusy = true;
	m.deliveryState = "checking";
	try {
		const operation = retrySame
			? api.sendMessage(...m.sendRequest.args)
			: api.checkMessageDelivery(id);
		const deadline = retrySame ? SEND_DEADLINE_MS : CHECK_DEADLINE_MS;
		const r = await observeDelivery(
			operation,
			() => {
				if (m.deliveryReadEpoch === epoch && m.deliveryState === "checking") {
					m.deliveryState = "uncertain";
					m.deliveryBusy = false;
					m.deliveryNote = deliveryFailureCopy(deliveryTimeoutError(deadline), id);
				}
			},
			deadline
		);
		if (m.sendRequest.requestId === id) await settleRecoveredSend(m, r, view);
	} catch (error) {
		if (
			!m.deliveryDismissed &&
			m.deliveryReadEpoch === epoch &&
			m.sendRequest.requestId === id &&
			m.deliveryState === "checking"
		) {
			m.deliveryState = "uncertain";
			m.deliveryNote = deliveryFailureCopy(error, id);
		}
	} finally {
		if (m.sendRequest.requestId === id && m.deliveryReadEpoch === epoch)
			m.deliveryBusy = false;
	}
}

async function dismissUncertain(m) {
	const view = captureChatView(m?.name || "");
	const scope = _pendingSends.scopeOf(m);
	if (
		!messageActionIsCurrent(view) ||
		scope == null ||
		!["uncertain", "delivered"].includes(m.deliveryState)
	)
		return;
	if (
		m.deliveryState === "uncertain" &&
		!(await confirm({
			title: "Dismiss delivery check?",
			message: `${brand.agentName} may already be working on this message. Dismissing it does not cancel that work. Check the conversation before sending it again.`,
			confirmLabel: "Dismiss",
		}))
	)
		return;
	if (!messageActionIsCurrent(view) || !["uncertain", "delivered"].includes(m.deliveryState))
		return;
	if (m.deliveryState === "uncertain") voiceStore?.orphanToken(m.voiceAck || []);
	m.deliveryDismissed = true;
	_pendingSends.remove(_pendingSends.scopeOf(m), m.name);
	if (_currentScope() === scope)
		messages.value = messages.value.filter((row) => row.name !== m.name);
}

// One-shot viewing context from a "Discuss in chat" hand-off (chatPrefill's
// optional `context`, e.g. a dashboard): consumed by the first send below.
let _prefillSendContext = null;
let _prefillSendRevision = 0;
// Hold the box's text while a reply runs (one held message; a second Send joins it). It goes out
// through the normal send when the reply ends.
function holdMessage() {
	const text = input.value.trim();
	if (!text) return;
	const held = heldMessage.value;
	heldMessage.value = {
		conversation: currentId.value,
		text: held && held.conversation === currentId.value ? `${held.text}\n${text}` : text,
	};
	input.value = "";
	// The held bubble sits at the end of the list: keep it in view above the composer.
	nextTick(() => scrollBottom(true));
}
function cancelHeld() {
	heldMessage.value = null;
}
// The reply ended (Stop included): send what was held, as if Send were pressed now.
function flushHeld() {
	const held = heldMessage.value;
	heldMessage.value = null;
	if (!held || held.conversation !== currentId.value) return;
	// Through the box when it is empty: a send that is then refused (a hold, a gate) leaves the
	// text in the box instead of losing it.
	if (!input.value.trim()) {
		input.value = held.text;
		return send();
	}
	return send(held.text);
}

async function send(textArg, resendAck) {
	// Restoration must choose the destination before a send captures its conversation scope.
	if (booting.value) return;
	// Any send attempt is a stay signal: cancel a running hand-off countdown synchronously,
	// before any await. This runs before every refusal below on purpose - a send that is then
	// refused (a warm-up, a held message, a dictation in flight) still means the user is here
	// and acting.
	gotoCd.cancel("send");
	// Covers Enter too: onKey calls send() directly, past canSend.
	if (warmupBlocksSend.value) return;
	// A reply is running and the person typed more: hold it until the reply ends.
	if (busy.value && typeof textArg !== "string" && !textArg?.retryBubble && canSteer.value) {
		return holdMessage();
	}
	_recoveryRefreshEpoch++;
	// Maintenance HARD block: once a hold is known, no send runs — this guards the paths that call
	// send() directly (AskCard/answer/resend/prefill), not just the disabled composer. On the FIRST
	// mid-session send holdActive is still false, so the detection branch below is preserved.
	if (holdActive.value) return;
	// Same for any banner that says the chat can't run (offline, no AI, container down...).
	if (chatBlocked.value || !online.value) return;
	// Don't race a dictation that hasn't landed: sending now would drop the spoken words (the
	// transcript would arrive AFTER the message left the composer). Block on the real busy
	// signal — recording, or a recording still being transcribed — NOT hasUnfinished(), which
	// would also trap the user behind a terminally-failed chip.
	if (micState.value === "recording" || voiceBusyCount.value > 0) {
		notify("Finishing dictation…", { type: "info" });
		return;
	}
	// Capture the composer scope NOW, before a brand-new chat adopts its server id below: on
	// a successful main-composer send its transcribed recordings become durable, so their
	// retained audio + leave guard can be released.
	const _sentScope = _currentScope();
	const retryBubble = textArg?.retryBubble;
	if (
		retryBubble &&
		(busy.value ||
			!retryBubble.sendRequest ||
			retryBubble.sendRequest.conversation !== (currentId.value || "") ||
			!_pendingSends.peek(_sentScope).some((bubble) => bubble.name === retryBubble.name))
	)
		return;
	const fromMain = !retryBubble && typeof textArg !== "string";
	let text = retryBubble
		? retryBubble.sendRequest.text
		: (fromMain ? input.value : textArg).trim();
	const compactCmd = parseCompactCommand(text);
	if (compactCmd && !retryBubble) {
		if (fromMain) input.value = "";
		if (compacting.value) {
			notify("Already compacting this chat", { type: "info" });
			return;
		}
		if (compactCmd.hint) await runCompact(compactCmd.hint);
		else openCompactDialog("");
		return;
	}
	// Layered re-check phase 2: a typed "show it" / "I can't see the card" re-surfaces a
	// parked card instantly (source="typed"), no model round-trip. Only when it ACTUALLY
	// surfaces one do we swallow the message; otherwise it falls through to a normal send,
	// so a false positive never eats a message and the persona "show it" backstop stays
	// reachable. Main-composer sends only (not resend/prefill).
	if (fromMain && currentId.value && !pendingFiles.value.length && isShowCardRequest(text)) {
		const _typedView = captureChatView();
		const _typedConv = _typedView.conversation;
		const before = visiblePendingActions.value.length;
		seedPendingFromRows(messages.value, _typedConv);
		await resyncPendingConfirmations(_typedConv, "typed");
		// Swallow ONLY if a card actually surfaced AND we're still on the same conversation
		// (a switch during the await must not clear the new composer).
		if (chatViewIsCurrent(_typedView) && visiblePendingActions.value.length > before) {
			input.value = "";
			notify("Found a pending confirmation.", { type: "success" });
			return;
		}
		// No pending card, but the card at the tail is a kept draft's (lib/tailCard): take
		// them to that card, once per draft, and say so. A card of the last message's own,
		// or a second "show it" for the same draft, goes to the agent as a normal message.
		const shownDraft = _tailCard.value === "draft" ? _liveDraft.value?.name : "";
		if (chatViewIsCurrent(_typedView) && shownDraft && !draftsShownOnRequest.has(shownDraft)) {
			draftsShownOnRequest.add(shownDraft);
			input.value = "";
			notify("Your draft is at the bottom.", { type: "info" });
			await nextTick();
			scrollDraftCardIntoView();
			return;
		}
	}
	// A compaction in flight must never race a turn writing the same context.
	// canSend already darkens Send while compacting, but Enter routes here
	// directly (same gap noAiConnected below closes for that reason) and a
	// programmatic send never sees the button at all.
	if (compacting.value) {
		notify("Compacting this chat, try again in a moment", { type: "info" });
		return;
	}
	// PAYLOAD-bound voice release: bind the release to the transcribed recordings whose text is
	// ACTUALLY PRESENT in THIS outgoing payload — captured NOW, before the POST. A recording the
	// user EDITED or DELETED out of the composer is absent from `text`, so captureSentInPayload
	// leaves it OUT of the token and its audio is RETAINED (never acknowledged → never lost). A
	// same-scope recording that commits AFTER this capture is likewise not in the token. A resend
	// reuses the ORIGINAL send's token (it rides on the failed bubble). A programmatic send that
	// leaves the composer intact (no resend token, not fromMain) releases nothing.
	const _voiceAck =
		resendAck ||
		(fromMain && voiceStore ? voiceStore.captureSentInPayload(_sentScope, text) : null);
	// The recordings this message is about to leave behind: terminally failed, in this scope, so
	// their words are not in the payload and never will be. Read BEFORE the POST; flagged only if
	// the server accepts it, so their chips can stop reading like leftover clutter next to an
	// already-answered message.
	const _failedAtSend = fromMain && voiceStore ? voiceStore.failedIdsForScope(_sentScope) : [];
	const attachments = retryBubble
		? retryBubble.sendRequest.attachments.map((file) => ({ ...file }))
		: fromMain
		? pendingFiles.value.slice()
		: [];
	// A skill picked in the "+" menu rides in front as its "/skill_name" token (the
	// server resolves and checks it), so the skill alone is a message too.
	if (fromMain && armedSkill.value) text = withSkillToken(text, armedSkill.value);
	if ((!text && !attachments.length) || sending.value) return;
	// aerele/jarvis#2191: a Reply's quote rides in front of the typed question (only a
	// main-composer message with words of its own; the history keeps just the question).
	const typedText = text;
	if (fromMain && text && replyQuote.value) text = quoteMarkdown(replyQuote.value) + text;
	// canSend already darkens the Send button, but Enter routes here directly (onKey
	// preventDefaults and calls send()), and a programmatic send never sees the button
	// at all. With no model connected the turn can only fail at the agent, so refuse it
	// here and keep the banner's own wording rather than surfacing a backend error.
	if (noAiConnected.value) {
		// Same role split as the banner above (noAiConnectedMessage): a member
		// cannot open the AI models pane, so telling them to "connect a model"
		// is a dead end.
		notify(
			canConnectModel
				? "No AI connected. Connect a model to start chatting again."
				: "No AI connected. Ask your administrator to reconnect a model.",
			{ type: "info" }
		);
		return;
	}
	if (typedText && promptHistory.value[promptHistory.value.length - 1] !== typedText) {
		promptHistory.value.push(typedText); // for Up/Down recall
	}
	histIdx.value = null;
	histDraft.value = "";
	let requestId;
	try {
		requestId = newSendRequestId();
	} catch {
		notify("Could not prepare the message. Your draft is preserved.", { type: "error" });
		return;
	}
	if (fromMain) {
		input.value = "";
		replyQuote.value = "";
		armedSkill.value = "";
		pendingFiles.value = [];
		failedUploads.value = [];
		mention.value = { ...mention.value, open: false };
	}
	// A fromMain send clears the composer, so any transcribed recording in this scope whose text
	// the user EDITED OUT (absent from the payload token above) can no longer be released by a
	// payload match — left alone it lingers as a silent record, arming the leave guard forever
	// with no chip. Mark those ACTIONABLE now (Restore/Download/Discard chips render from
	// voiceQ.retained); correct for every send outcome, since the edited-out text is gone from
	// the composer whether the POST then succeeds, is rejected, or throws.
	if (fromMain && voiceStore) voiceStore.markUnsentOrphans(_sentScope, _voiceAck);
	// No awaited pre-flight for a brand-new chat (latency plan, Phase 1.3):
	// the backend's send_message creates/focuses the empty conversation
	// itself and returns conversation_id — two fewer round-trips before the
	// first message even leaves the browser. The sidebar refresh happens
	// after the send resolves, off the critical path.
	sending.value = true;
	waiting.value = true;
	stoppedRunId.value = null;
	runStartMs.value = 0;
	nowMs.value = 0;
	currentMsgId.value = null;
	const isImgAtt = (a) =>
		/\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(a.file_name || a.file_url || "");
	const imgAtts = attachments.filter(isImgAtt);
	const otherAtts = attachments.filter((a) => !isImgAtt(a));
	const marker = otherAtts.length ? "📎 " + otherAtts.map((a) => a.file_name).join(", ") : "";
	const optimistic = [text, marker].filter(Boolean).join("\n\n");
	const optCanvas = imgAtts.map((a, i) => ({
		name: `tmpimg-${Date.now()}-${i}`,
		type: "image",
		file_url: a.file_url,
		title: a.file_name || "image",
	}));
	// creation_browser: local send time so the hover timestamp shows before
	// the server copy (with its site-tz creation) reconciles this tmp row
	const tmpName = `tmp-${Date.now()}`;
	// Auto mode is chosen with the chat's FIRST message only: decided here, before
	// the optimistic bubble below lands in messages (autoView ignores it either way).
	const _sendAutoMode = autoView.value.visible && !autoView.value.locked && autoView.value.on;
	// The conversation we're sending FROM. The user may switch to another chat
	// while this POST is in flight, so all post-send reconciliation gates on
	// "still on the chat we sent from" — never yank them back to this one.
	const sentFrom = retryBubble ? retryBubble.sendRequest.conversation : currentId.value || "";
	// A typed confirmation is a direct decision hidden inside this send. Keep the
	// full view identity from before its POST so its result cannot load or lock a
	// later B (or a later generation of A) after a conversation switch.
	const _sentView = captureChatView();
	const _sentViewIsCurrent = () => chatViewIsCurrent(_sentView);
	// One-shot wiki grounding: pass the armed flag but only CONSUME it on a
	// successful send, so a rejected send (and its Retry) keeps grounding armed.
	const groundWiki = groundNextTurn.value;
	let sendCtx = groundWiki ? { ground_wiki: 1 } : _prefillSendContext || undefined;
	// Create → Create a trigger: keep the triggers page marker on every send so
	// the agent stays in trigger-building mode through the whole Q&A. (The
	// one-shot _prefillSendContext is cleared after the send is accepted, below,
	// so a rejected send keeps it armed for retry.)
	if (triggerMode.value) sendCtx = { ...(sendCtx || {}), page: "triggers" };
	// Connector-focus pill: carries every turn while armed (not one-shot like
	// groundWiki/triggerMode above), so a rejection/resend needs no special
	// handling — connectorFocus.value itself is untouched by a failed send.
	// Captured now (not read again after the POST) so a clear mid-flight can't
	// change what this SPECIFIC turn asked for.
	const _sentFocus = retryBubble
		? retryBubble.sendRequest.context?.focus_connector
		: connectorFocus.value;
	if (_sentFocus)
		sendCtx = {
			...(sendCtx || {}),
			focus_connector: { key: _sentFocus.key, label: _sentFocus.label },
		};
	// Hand-off capability: tells the server this client can open the Payment Calendar
	// (the existing boot flag - no new one). Only ever ADDS a key; a client without it
	// sends none and gets today's behaviour.
	if (canViewCalendar())
		sendCtx = { ...(sendCtx || {}), handoff_pages: [PAYMENT_CALENDAR_PAGE] };
	// The confirmation cards currently on screen, in the order the numbers are
	// shown, so a typed "confirm 2" binds to the card the user actually sees.
	// Deliberately confirm-only (step-by-step): send_message forwards these
	// tokens to confirm_tool server-side, never approve_and_run - a typed
	// go-ahead can only ever resolve a card one confirm at a time. Approve & run
	// is reachable ONLY through the card's own button (approveAndRunPending),
	// by design (the typed shortcut pins to step-by-step, §3.5).
	const approvalTokens = visiblePendingActions.value.map((a) => a.token);
	// A chat started from the home screen has no conversation to save a model or
	// thinking pick on, so the first send carries it.
	const _picks = firstSendPicks(sentFrom, modelOverride.value, thinkingOverride.value);
	const sendRequest = retryBubble
		? JSON.parse(JSON.stringify(retryBubble.sendRequest))
		: JSON.parse(
				JSON.stringify({
					conversation: sentFrom,
					text,
					attachments,
					context: sendCtx,
					approvalTokens,
					model: _picks.model,
					thinking: _picks.thinking,
					autoMode: _sendAutoMode,
					// Local provenance: consume only the one-shot context this request owned.
					prefillContext: _prefillSendContext,
					prefillRevision: _prefillSendRevision,
					groundRevision: groundSelectionVersion.value,
					groundWiki,
				})
		  );
	// Only a definitive rejection starts a new attempt. Unknown delivery keeps its id.
	sendRequest.requestId = requestId;
	// Hold a stable REFERENCE to the optimistic bubble (VR4-2): a mid-send conversation switch
	// replaces messages.value, so on rejection we mutate/re-inject THIS object rather than a
	// messages.value.find() that returns nothing once the array was swapped by loadConversation().
	const _optBubble = reactive({
		name: tmpName,
		role: "user",
		content: optimistic,
		creation_browser: Date.now(),
		canvas: optCanvas.length ? optCanvas : undefined,
		// Ride the payload's voice-release token on the bubble so, if this POST fails, a
		// resend of this very bubble releases the SAME recordings this send would have (R2-1).
		// Omitted when there is no dictated audio to release.
		voiceAck: _voiceAck && _voiceAck.length ? _voiceAck : undefined,
		failedVoiceIds: [..._failedAtSend],
		sendRequest,
		deliveryState: undefined,
	});
	if (retryBubble) {
		messages.value = messages.value.filter((bubble) => bubble.name !== retryBubble.name);
		_pendingSends.remove(_sentScope, retryBubble.name);
	}
	messages.value = [...messages.value, _optBubble];
	await nextTick();
	// Land on the bottom: the question sits just above the composer and the reply
	// follows its newest lines while you stay pinned (chatScroll.js). Scrolling up
	// stops the following; the arrow or scrolling back down resumes it.
	if (_sentViewIsCurrent()) {
		pinnedToBottom.value = true;
		nextTick(() => scrollBottom());
		showScrollDown.value = false;
	}
	sendRequest.args = JSON.parse(
		JSON.stringify([
			sendRequest.conversation,
			sendRequest.text,
			sendRequest.model,
			sendRequest.attachments,
			sendRequest.context,
			sendRequest.approvalTokens,
			!!(_voiceAck && _voiceAck.length),
			sendRequest.autoMode,
			sendRequest.thinking,
			sendRequest.requestId,
		])
	);
	_pendingSends.add(_sentScope, _optBubble);
	const initialEpoch = _optBubble.deliveryReadEpoch || 0;
	let expired = false;
	const markUncertain = () => {
		if (
			_optBubble.deliveryDismissed ||
			(_optBubble.deliveryReadEpoch || 0) !== initialEpoch ||
			["delivered", "rejected"].includes(_optBubble.deliveryState)
		)
			return;
		_optBubble.failed = true;
		_optBubble.deliveryState = "uncertain";
		// The deadline is the one path here that is not an exception, so without
		// this the bubble showed the bare title and no reason. A later throw or
		// late answer still overwrites it.
		if (!_optBubble.deliveryNote)
			_optBubble.deliveryNote = deliveryFailureCopy(
				deliveryTimeoutError(SEND_DEADLINE_MS),
				sendRequest.requestId
			);
		const scope = _pendingSends.scopeOf(_optBubble) || _sentScope;
		_pendingSends.add(scope, _optBubble);
		if (_recoveryViewActive && _sentViewIsCurrent())
			messages.value = injectPendingBubbles(messages.value, [_optBubble]);
	};
	try {
		const r = await observeDelivery(
			api.sendMessage(...sendRequest.args),
			() => {
				expired = true;
				markUncertain();
				// Do not interrupt a reply which has already started or another chat.
				if (_sentViewIsCurrent() && !currentMsgId.value) {
					sending.value = false;
					waiting.value = false;
				}
			},
			SEND_DEADLINE_MS
		);
		if (
			expired ||
			!_recoveryViewActive ||
			(_sentScope === _NEW_CHAT_SCOPE &&
				(input.value || pendingFiles.value.length || drafts.value[_NEW_CHAT_SCOPE]))
		) {
			await settleRecoveredSend(_optBubble, r, _sentView);
			if (_recoveryViewActive && _sentViewIsCurrent() && !currentMsgId.value) {
				sending.value = false;
				waiting.value = false;
			}
			return;
		}
		// A typed go-ahead was consumed as an approval, not rejected as a send, so it
		// must not fall into the rejection branch below even when the confirmation
		// itself failed. It is handled further down, on the accepted path, where it
		// shares that path's one-shot context clear and voice release rather than
		// duplicating them (the lifecycle tests anchor on the FIRST occurrence of
		// those lines, and a second copy above the rejection block moves the anchor).
		if (r && r.ok === false && !r.confirmed) {
			_optBubble.deliveryState = "rejected";
			_optBubble.deliveryNote = rejectionCopy(r, brand.agentName).message;
			// Decide from the full request identity, not an id-only lookup: an
			// A → B → A return must not let A's rejected request remove B's cards
			// or unlock B's composer.
			const _originOnScreen = _sentViewIsCurrent();
			// A typed "no" whose send then lost the admission race still discarded its
			// cards (the server says which); they must not linger as live offers.
			if (_originOnScreen) for (const t of discardedTokens(r)) removePending(t);
			// The server rejected the send (e.g. the single-flight guard:
			// "a reply is already in progress", or the monthly usage cap).
			// Nothing was persisted — recover it (below) so no work and no voice audio
			// strands, then surface the reason — otherwise the spinner would hang forever
			// (no run:start / run:error is coming).
			// Decide from the STABLE bubble reference (its token), not a messages.value lookup that a
			// mid-send switch already invalidated (VR4-2). `_sentScope` is the ORIGIN conversation.
			const _plan = planRejectedSend({
				fromMain,
				bubbleVoiceAck: _optBubble.voiceAck,
				preserveRequest: !!retryBubble || attachments.length > 0,
			});
			// An agent that is no longer shared: its sentence stays in the thread on the kept
			// message (the inline error row), and the draft is also back in the composer.
			const _agentGone = refusalLocksThread(r.reason);
			if (_agentGone) markAgentUnavailable(); // the Agents panel goes; the thread stays readable
			if (_plan.keepBubble || _agentGone) {
				// Keep the complete request (including files and any voice token) retryable.
				// A text-only composer fallback cannot represent it. Store it in its
				// originating scope, even if another conversation is now on screen.
				_optBubble.failed = true;
				_pendingSends.add(_sentScope, _optBubble);
				if (_originOnScreen && !messages.value.some((x) => x.name === tmpName))
					messages.value = [...messages.value, _optBubble];
				if (_agentGone) {
					if (_originOnScreen && !input.value) input.value = text;
					else if (!_originOnScreen && !drafts.value[_sentScope])
						drafts.value[_sentScope] = text;
				}
			} else {
				_pendingSends.remove(_sentScope, _optBubble.name);
				// Drop the bubble (a main-composer send / a programmatic send). Restore its text to
				// the ORIGIN composer when it is on screen, else that scope's draft — never bleed it
				// into whatever chat the user switched to, nor lose it on a mid-send switch (VR4-2).
				if (_originOnScreen) {
					messages.value = messages.value.filter((x) => x.name !== tmpName);
					if (_plan.restoreText && !input.value) input.value = text;
				} else if (_plan.restoreText && !drafts.value[_sentScope]) {
					drafts.value[_sentScope] = text;
				}
			}
			if (!_originOnScreen) return;
			sending.value = false;
			waiting.value = false;
			// Lapsed sub: raise the persistent banner (admins get its Renew link,
			// members an "ask your admin" message) rather than a toast that
			// vanishes before they can act on it.
			if (r.reason === "subscription_suspended") {
				if (!suspendedNotice.value) suspendedNotice.value = SUSPENDED_FALLBACK;
				return;
			}
			// A rollout started under this tab: the full-page gate only latches at
			// boot. Keep recovery work in memory until the user chooses to reload.
			if (r.reason === "release_update_required") {
				notify(
					`${brand.agentName} needs an update. Keep a copy of preserved messages before reloading this tab.`,
					{ type: "error" }
				);
				return;
			}
			// Maintenance hold (Stream E): the operator/roll raised an upgrade hold
			// while this tab was open, so boot never carried it. Show the friendly
			// "back shortly" banner + self-heal by re-checking the CP; this HARD-blocks
			// the composer (disabled until the hold lifts, then re-enabled reactively).
			// No reload (unlike release_update_required) - an upgrade hold is transient.
			if (r.reason === "maintenance") {
				raiseHold(r.message);
				recheckMaintenance();
				return;
			}
			if (r.reason === "workspace_resetting") {
				notify(`${brand.agentName} is being reset. Chat will be back in a few minutes.`, {
					type: "warning",
				});
				return;
			}
			if (r.reason === "llm_not_configured") {
				notify("No AI model is connected. Connect one in Settings → AI models.", {
					type: "warning",
				});
				return;
			}
			notify(
				// "usage_limit" fires from BOTH the aggregate cap and the still-monthly
				// per-model cap; the envelope names the window (limit_period) only for
				// the former, so the copy stays period-neutral for the latter.
				rejectionCopy(r, brand.agentName).message,
				{ type: "error" }
			);
			return;
		}
		if (r && r.ok !== false) {
			if (r.run_id) rememberOwnRun(r.run_id);
			_pendingSends.remove(_pendingSends.scopeOf(_optBubble), _optBubble.name);
			_optBubble.deliveryState = undefined;
			// An accepted send proves the CP-side gate passed, i.e. any upgrade
			// maintenance hold has lifted - clear the banner + wake the avatar now
			// rather than stranding them until a reload (self-heal).
			if (_sentViewIsCurrent()) {
				workersWarnShown.value = false; // fresh send proves availability
				clearHold();
			}
		}
		// An accepted send consumes only its own one-shot context. A retry must
		// not consume a newer selection made in the current composer.
		// Cleared HERE, not before the await: a rejected send (r.ok === false, above)
		// returns before reaching this line, and a thrown send never reaches it either
		// (see the catch block below) — so a retry after either failure still carries
		// the same prefill context instead of silently sending without it.
		// Revision and scope guards inside consumeRecoveredContext make this safe
		// to settle off-screen: it clears only the one-shot context this accepted
		// request owned, never a newer B selection.
		consumeRecoveredContext(sendRequest, _sentScope);
		// The payload's voice-derived text is now durably in the conversation — release EXACTLY
		// the recordings this send captured (audio + leave guard). Payload-bound, so a same-scope
		// recording that committed while this POST was in flight is NOT released, and a
		// failed-bubble resend (carrying the original token) releases its delivered records here
		// too. A programmatic send with no token leaves input.value intact and releases none.
		if (_voiceAck) voiceStore?.acknowledge(_voiceAck);
		// This accepted message went out WITHOUT these recordings' words. Flag them so their
		// chips say so rather than reading like leftover clutter next to an already-answered
		// message, and so their Retry promises the current draft, not an edit of a sent message.
		if (voiceStore) for (const _fid of _failedAtSend) voiceStore.markSentWithout(_fid);
		// The server ran the parked confirmation instead of starting a turn. No run
		// events are coming, so the spinner comes down here or it hangs forever, and
		// nothing was persisted for the typed words (the button persists none either)
		// so the optimistic bubble goes too: the receipt chip and the continuation
		// reply are the record. Placed after the release above, which a confirmed
		// message has legitimately earned.
		if (r && r.confirmed) {
			_pendingSends.remove(_sentScope, _optBubble.name);
			if (!_sentViewIsCurrent()) return;
			messages.value = messages.value.filter((x) => x.name !== tmpName);
			sending.value = false;
			waiting.value = false;
			for (const t of r.tokens || []) removePending(t);
			try {
				await onTypedConfirmResolved(r, _sentView);
			} catch {
				if (!chatViewIsCurrent(_sentView)) return;
				// Transcript refresh failure cannot undo an authoritative confirmation.
				_pendingSends.add(_sentScope, _optBubble);
				await settleRecoveredSend(_optBubble, r, _sentView);
				if (
					_currentScope() === _sentScope &&
					!messages.value.some((m) => m.name === tmpName)
				)
					messages.value = [...messages.value, _optBubble];
			}
			return;
		}
		// A typed "no" discarded these before its turn started: drop them now, no
		// reload mid-send. The user just spoke, so every card still here is Earlier;
		// a yes/no that bound none raises the non-blocking note (decision 13).
		const _spokeIn = r?.conversation_id || sentFrom;
		if (_sentViewIsCurrent()) {
			for (const t of discardedTokens(r)) removePending(t);
			markCardsEarlier(pendingActions.value, _spokeIn);
			olderCardsNoteFor.value = r?.older_cards_waiting ? _spokeIn : "";
		}
		// Phase-0 admission: the send was accepted but QUEUED (all slots taken).
		// Show the "~N ahead" chip + Cancel instead of the streaming spinner; the
		// reply begins when a slot frees (run:start clears queuedTurn). Position
		// refreshes via the queue:position realtime event + poll-on-focus.
		if (r && r.queued && _sentViewIsCurrent()) {
			queuedTurn.value = {
				run_id: r.run_id,
				message_id: r.message_id,
				position: r.queued_position || null,
			};
			waiting.value = false; // not streaming yet — the chip carries the state
		}
		if (r?.conversation_id) {
			const _stillOnSentChat = _sentViewIsCurrent();
			// VR4-3: promoting the new-chat SENTINEL scope to the server's real id — migrating the
			// queued voice records + their mirror + the stashed draft + the take scope — is
			// VISIBILITY-INDEPENDENT: the server created a real conversation whether or not the user is
			// still looking at it. Run it WHENEVER we sent from the sentinel and got a real id back, so
			// a mid-send chat switch can't leave those clips stranded under the sentinel (where no
			// real-scope send/ack ever reaches them → guard armed forever, a later retry misrouted).
			// Same helper newChat() uses. Only currentId + the URL below stay gated on visibility.
			if (_sentScope === _NEW_CHAT_SCOPE && r.conversation_id !== _NEW_CHAT_SCOPE)
				_promoteNewChatScope(r.conversation_id);
			// Same visibility-independent reasoning as the promotion above: the pick
			// this turn actually carried belongs to the conversation the server just
			// created/used for it, whether or not that's still on screen.
			if (sendRequest.context?.focus_connector)
				_saveConnectorFocusFor(r.conversation_id, sendRequest.context.focus_connector);
			// Mirror the server's flag from the send response itself (no reload needed).
			// Only when the response carries it: a typed approval returns the confirmed
			// form without the key, and that must not unlock an auto-mode chat.
			// message_id marks an accepted send: from here the chat's choice is made.
			if (_stillOnSentChat) {
				if (r.message_id) autoModeDecided.value = true;
				if ("auto_mode" in r) convAutoMode.value = r.auto_mode ? 1 : 0;
			}
			if (_stillOnSentChat) {
				// Still on the chat we sent from — safe to reconcile it. Adopt the server's id when it
				// differs (a brand-new chat that just got its id, or a stale/reaped conversation
				// send_message fell back to a fresh one for), and keep the URL on it so a refresh
				// doesn't restore a dead /c/:id (route.params.id outranks localStorage on boot). NEVER
				// yank a user who switched away — that is the ONLY part gated on visibility.
				if (r.conversation_id !== currentId.value) {
					currentId.value = r.conversation_id;
					// A send into a conversation the server can no longer find falls back
					// to a FRESH one (chat/api.py), and nothing re-reads the conversation
					// here: loadConversation doesn't run, and the route watcher no-ops
					// because currentId already equals the new id. The origin binding
					// fails the gate closed on its own, but the pair is dropped together
					// on every other swap and this is one — a builder origin left behind
					// on an ordinary chat is the shape this fence exists for.
					originPage.value = "";
					originOf.value = "";
					if (route.params.id !== r.conversation_id)
						router.replace("/c/" + r.conversation_id);
				}
				// Empties are hidden from the sidebar; surface the row now it has a message.
				if (!store.conversations.some((c) => c.name === currentId.value))
					store.loadConversations();
			} else {
				// The user switched conversations mid-send: don't yank them back — just refresh the
				// sidebar so the chat we sent into (now non-empty) surfaces. The scope migration above
				// already ran, so the sentinel-scoped clips followed the conversation regardless.
				store.loadConversations();
			}
		}
	} catch (e) {
		if (expired || !_recoveryViewActive) {
			if (
				(_optBubble.deliveryReadEpoch || 0) === initialEpoch &&
				!["delivered", "rejected"].includes(_optBubble.deliveryState)
			)
				_optBubble.deliveryNote = deliveryFailureCopy(e, sendRequest.requestId);
			markUncertain();
			return;
		}
		// A thrown request may already have executed. Keep its id for receipt checks
		// and same-ID retry; failure is never proof that nothing ran. Keep it (a post-ack timeout may have
		// actually delivered it; a mid-send conversation switch shouldn't strand a draft). Store it
		// ORIGIN-scoped (VR4-2) so it — and its voice token — survive a switch made during the POST,
		// and show it now if the origin is still on screen.
		_optBubble.failed = true;
		_optBubble.deliveryState = "uncertain";
		_optBubble.deliveryNote = deliveryFailureCopy(e, sendRequest.requestId);
		_pendingSends.add(_sentScope, _optBubble);
		if (_sentViewIsCurrent() && !messages.value.some((x) => x.name === tmpName))
			messages.value = [...messages.value, _optBubble];
		if (!_sentViewIsCurrent()) return;
		sending.value = false;
		waiting.value = false;
		notify(DELIVERY_TOAST, { type: "info" });
	}
}

// Proactive (Jarvis-initiated) conversation toast.
const proactiveToast = ref(null);
function openProactive() {
	const t = proactiveToast.value;
	if (!t) return;
	swapDraft(t.id);
	resetRunState();
	currentId.value = t.id;
	loadConversation(t.id);
	proactiveToast.value = null;
}
function onEvent(p) {
	// Auto-generated title arrives async (worker titles the chat after the
	// first real turn). Handle it before the current-conversation guard so the
	// sidebar updates even if the user has since switched chats.
	if (p.kind === "conversation:renamed" && p.conversation_id) {
		store.applyRemoteRename(p.conversation_id, p.title);
		return;
	}
	// Jarvis started a conversation with us (proactive). Refresh the sidebar and
	// surface a toast; handled before the current-conversation guard.
	if (p.kind === "conversation:new" && p.conversation_id) {
		store.applyRemoteNew();
		proactiveToast.value = {
			id: p.conversation_id,
			title: p.title || `Message from ${brand.agentName}`,
			preview: p.preview || "",
		};
		return;
	}
	// Macro-run events use `conversation` (not conversation_id) and are handled
	// before the current-conversation guard so the banner tracks the run.
	if (p.kind === "macro:progress") {
		if (p.conversation === currentId.value) {
			if (_macroDoneTimer) {
				clearTimeout(_macroDoneTimer);
				_macroDoneTimer = null;
			}
			macroRun.value = {
				run: p.macro_run,
				conversation: p.conversation,
				step: p.step || 0,
				total: p.total || (macroRun.value && macroRun.value.total) || 0,
				label: p.label || "",
				status: progressStatus(p),
			};
		}
		patchMacroRunRow(p, false); // live-advance the open run-history dashboard
		return;
	}
	// An Approve all run's step (a covered write started, finished or failed): handled before the
	// conversation guard, like the macro events, so a record kept off-screen still advances.
	if (p.kind === "approve_all:step") {
		onApproveStep(p);
		return;
	}
	if (p.kind === "macro:done") {
		if (p.conversation === currentId.value && macroRun.value) {
			macroRun.value = { ...macroRun.value, status: p.status || "completed" };
			if (_macroDoneTimer) clearTimeout(_macroDoneTimer);
			_macroDoneTimer = setTimeout(() => {
				if (macroRun.value && macroRun.value.conversation === p.conversation)
					macroRun.value = null;
				_macroDoneTimer = null;
			}, 4000);
		}
		patchMacroRunRow(p, true);
		return;
	}
	// A gated ERP write was parked awaiting the owner's Confirm click (issue
	// #186). Keyed by `conversation` (like macro events), so handle it before the
	// conversation_id guard. Only surface it in the conversation on screen; an
	// off-conversation pending write is ignored here (the card is realtime-only).
	if (p.kind === "action:settled") routineChat.refresh();
	if (p.kind === "action:pending") {
		// #10: a write parked by a run the user already Stopped gets no card. This
		// branch returns above the shared stoppedRunId guard below, so it must make
		// the same check itself.
		if (p.run_id && p.run_id === stoppedRunId.value) return;
		// #2: the server can publish conversation="" when it cannot resolve one.
		// The event still reached THIS user's socket about THIS active turn, so
		// attach it to the current conversation rather than dropping the card.
		const conv = p.conversation || currentId.value;
		if (conv === currentId.value) {
			// #4: append (deduped by token) so a second parked write in the same turn
			// gets its OWN card instead of overwriting the first still-valid one.
			enqueuePending({
				conversation: conv,
				token: p.token,
				tool: p.tool,
				summary: p.summary || "",
				preview: p.preview || null,
				run_id: p.run_id || null,
				created_at: p.created_at || null,
				expires_at: p.expires_at || null,
				seq: p.seq ?? null,
				recent: p.recent,
				pending_card_safe: p.pending_card_safe,
			});
			// Keep pulling server truth for the rest of the turn: if THIS push
			// arrived but a sibling's was dropped, the poll fills the gap.
			if (p.pending_card_safe === true) startPendingPoll();
		}
		return;
	}
	if (p.conversation_id !== currentId.value) return;
	// Socket frames are synchronous, but their post-render callbacks are not.
	// Keep the generation that accepted this frame so an A frame cannot scroll or
	// clear controls in B, or in a later generation of A.
	const eventView = captureChatView(p.message_id || p.run_id || p.kind);
	if (p.run_id && p.run_id === stoppedRunId.value) return; // user stopped this run
	if (p.message_id && stoppedMsgIds.value.has(p.message_id)) return; // …incl. a later "recovered" run for a stopped reply
	noteRunSignal();
	switch (p.kind) {
		case "run:recovering":
			// A managed turn was parked for background recovery (a connection
			// hiccup, or agent auto-compacting on context overflow). Don't trap
			// the user behind a locked spinner: unlock the composer and show a
			// distinct "still working" banner. The answer lands later via the
			// recovery path (assistant:delta + run:end, run_id "recovered").
			// CDX-3: a stale-epoch (or post-terminal) recovering banner is ignored.
			if (pumpFenceReject(p)) break;
			pumpFenceAccept(p, false);
			// raw-ok: an internal key ("compacting" | "interrupted") recoveringLabel maps to copy.
			recovering.value = { message_id: p.message_id, reason: p.reason || "interrupted" };
			waiting.value = false;
			sending.value = false;
			statusPhase.value = null;
			// run:status "compacting" is lossy on the transport and its "compacted"
			// counterpart can be dropped — never leave the composer locked waiting
			// for an event that may never arrive. A parked/recovering turn is, by
			// definition, no longer mid-compaction from this tab's point of view.
			compacting.value = false;
			activeTools.value = [];
			currentRunId.value = null;
			store.streamingConvId = null;
			break;
		case "run:status":
			// Lightweight progress signal between send and the first token.
			// "waking" means this run creates the chat's agent session: the box
			// shows "Preparing your session" until anything of the turn shows
			// (sessionTurnFor), past the run:start that resets statusPhase.
			if (p.status === "waking") {
				statusPhase.value = "waking";
				sessionPrepWaking.value = true;
			}
			// One-time device (re)pair (agent 9.3 connect-first): shown as
			// "Setting up your assistant…" while the bench pairs with the gateway.
			if (p.status === "pairing") statusPhase.value = "pairing";
			if (p.status === "compacting") {
				statusPhase.value = "compacting";
				compacting.value = true;
			}
			if (p.status === "compacted") {
				statusPhase.value = null;
				compacting.value = false;
				compactedChip.value = true;
			}
			break;
		case "context:compacted":
			compacting.value = false;
			compactedChip.value = true;
			compactHintSeed.value = "";
			loadContext();
			break;
		case "context:compact_failed":
			compacting.value = false;
			compactHintSeed.value = "";
			{
				const o = compactOutcome(p.reason);
				notify(o.text, { type: o.type });
			}
			break;
		case "run:start":
			// CDX-3: a stale-epoch run:start (a pump that lost the lease, or one that
			// arrives after a higher-epoch terminal) must not re-lock a completed reply.
			if (pumpFenceReject(p)) break;
			pumpFenceAccept(p, false);
			currentRunId.value = p.run_id;
			currentMsgId.value = p.message_id;
			// The placeholder's key becomes the real row's: same component, patched.
			if (p.message_id && !rowKeys[p.message_id] && inFlightRowVisible.value)
				rowKeys[p.message_id] = inflightKey.value;
			recovering.value = null;
			liveToolRows.value = { msgId: p.message_id || null, rows: [] };
			// T5a: there is no assistant row yet at this point (the message is
			// created at pump promote, before the first token) — upsert a blank
			// streaming one now instead of waiting for the first assistant:delta,
			// so the synthetic in-flight row (inFlightView) can hand off to the
			// real row the instant it exists. Dedupe by name: a duplicate/replayed
			// run:start (or one racing a delta that already upserted) must never
			// add a second row for the same message.
			if (p.message_id && !messages.value.some((x) => x.name === p.message_id)) {
				messages.value = [
					...messages.value,
					{ name: p.message_id, role: "assistant", content: "", streaming: true },
				];
			}
			// A live turn can park a confirmation card mid-run; pull the parked
			// list on a short interval so a dropped action:pending push self-heals.
			startPendingPoll();
			// Phase-0 admission: a queued turn just got promoted and is now
			// streaming — retire the "~N ahead" chip.
			if (queuedTurn.value && queuedTurn.value.run_id === p.run_id) queuedTurn.value = null;
			runStartMs.value = Date.now();
			nowMs.value = Date.now();
			activeTools.value = [];
			sending.value = true;
			waiting.value = true;
			statusPhase.value = "model";
			store.streamingConvId = p.conversation_id || currentId.value;
			// A new turn starting must not inherit the previous turn's morph
			// latch or a running hand-off countdown (jarvis#884) — only THIS
			// turn's own complete goto block may light it again.
			dropGotoMorph();
			break;
		case "queue:position":
			// Phase-0 admission: this queued turn's approximate position shifted
			// (someone ahead settled / cancelled). Update the chip.
			if (queuedTurn.value && queuedTurn.value.run_id === p.run_id)
				queuedTurn.value = { ...queuedTurn.value, position: p.position };
			break;
		case "turn:cancelled":
			// A queued turn was cancelled (by this user, or system age-out).
			if (queuedTurn.value && queuedTurn.value.run_id === p.run_id) {
				queuedTurn.value = null;
				sending.value = false;
				waiting.value = false;
				// SUXI-3: surface WHY the message disappeared (system age-out reason,
				// or the cancel reason) instead of a silently emptied composer. Routed
				// through the state->copy table (SUXI-7). Guarded by the chip check so
				// the tab that itself clicked Cancel (chip already cleared) doesn't
				// double-toast on top of its own optimistic "Cancelled.".
				// raw-ok: the server's fixed cancel sentence (admission USER_CANCEL_REASON / AGE_OUT_REASON).
				notify(p.reason || TURN_STATE_COPY.cancelled(), { type: "info" });
			}
			break;
		case "action:confirmed":
			// SUX-3: a confirm write was saved. Acknowledge immediately so the
			// card doesn't vanish into silence while the continuation turn queues.
			confirmedAck.value = true;
			if (_confirmedAckTimer) clearTimeout(_confirmedAckTimer);
			_confirmedAckTimer = setTimeout(() => {
				if (chatViewIsCurrent(eventView)) confirmedAck.value = false;
			}, 3500);
			break;
		case "assistant:delta": {
			// CDX-3 end-to-end fence: skip a superseded writer's frame (lower epoch),
			// a replayed/out-of-order frame (equal epoch, seq <= the last applied), or
			// a straggler after a higher-epoch terminal. Legacy deltas (no pump_epoch)
			// bypass and are always applied, unchanged.
			if (pumpFenceReject(p)) break;
			pumpFenceAccept(p, false);
			currentRunId.value = p.run_id || currentRunId.value;
			currentMsgId.value = p.message_id || currentMsgId.value;
			store.streamingConvId = currentId.value;
			sending.value = true;
			// The "compacted" run:status frame is lossy (see the run:status case
			// below); if it never arrived, real progress after a "compacting"
			// marker means the compaction already ended, so clear the stuck lock
			// here rather than leave the activity row hidden for the rest of the
			// turn.
			if (compacting.value && statusPhase.value === "compacting") {
				compacting.value = false;
				statusPhase.value = null;
			}
			waiting.value = false;
			statusPhase.value = null;
			recovering.value = null;
			// p.text is the reply so far with step text already removed
			// server-side (T1). splitNarration (@/lib/liveTurn) splits what's left:
			// a short one-line sentence still types into the current step
			// (liveCandidate) instead of the answer, so narration the relay
			// hasn't classified as a step yet doesn't flash into the reply and
			// back out. Steps themselves now persist for the whole turn (run:step
			// above) — they are no longer cleared here.
			const { candidate, answer } = splitNarration(p.text || "");
			// A hide delta (narration about to arrive as a run:step) keeps the
			// sentence typing until the step replaces it (candidateAfterDelta).
			liveCandidate.value = candidateAfterDelta(liveCandidate.value, {
				runId: currentRunId.value,
				msgId: currentMsgId.value,
				text: candidate,
				answer,
				full: p.text || "",
			});
			// Upsert: run:start (above) usually beats this to it now, but this
			// stays as the fallback for a delta that somehow arrives first —
			// streaming text must show immediately either way (the bug fix).
			let m = messages.value.find((x) => x.name === p.message_id);
			if (!m) {
				m = { name: p.message_id, role: "assistant", content: "", streaming: true };
				messages.value = [...messages.value, m];
			}
			// Reveal paced rather than assigned, and only the ANSWER portion: while
			// the text is still a step candidate, `answer` is "" and the row's
			// content stays empty — the box types it, not the reply. The
			// revealer's own rules (lib/streamReveal.js) still hold: the first
			// call for an id always returns its argument whole (never a
			// half-revealed empty row), and "" -> real text a call later is an
			// EXTENSION (everything startsWith("")), not a rewrite, so it paces in
			// normally once text outgrows a step. The row no longer needs hiding
			// while blank either way: visibleMessages (below) always shows the
			// live turn's own row now, blank or not, because it IS the box.
			m.content = revealer.receive(p.message_id, answer);
			m.streaming = true;
			// Client time of the latest delta: the reply's time shows from its first
			// words and, at the end, equals when the text finished.
			stampDeltaTime(m);
			pumpReveal();
			nextTick(() => {
				if (chatViewIsCurrent(eventView)) scrollBottomIfPinned();
			});
			break;
		}
		case "tool:result":
			// A bench tool returned and its row is saved (jarvis/api.py). No run
			// id or epoch rides this event, so it only attaches while this chat's
			// run is live (a chat runs one turn at a time); the enrichment reload
			// later brings the same rows by name (@/lib/liveToolRows).
			if (!currentRunId.value || !currentMsgId.value || !p.tool_message_id) break;
			// A confirm/discard receipt belongs to the card's own turn, not this run
			// (a card from an earlier reply can be confirmed while one is live); it
			// renders as a chip from the transcript, as before this merged live rows.
			if (p.action_outcome) break;
			// A late result of the run that just ended or was stopped (its call
			// was seen there) stays with that run; the reload files it there.
			if (
				p.tool_call_id &&
				finishedRun.value.msgId !== currentMsgId.value &&
				(finishedRun.value.tools || []).some((t) => t.id === p.tool_call_id)
			)
				break;
			liveToolRows.value = {
				msgId: currentMsgId.value,
				rows: upsertToolRow(
					liveToolRows.value.msgId === currentMsgId.value ? liveToolRows.value.rows : [],
					toolRowFromResult(p, nextActivityOrd())
				),
			};
			break;
		case "run:step": {
			// The model's own "what I'm doing" sentences, recorded for the whole
			// turn (addStep dedupes/grows the last one — @/lib/liveTurn). Fenced
			// like tool events so a stale run can't add to it.
			if (pumpFenceReject(p)) break;
			if (toolEventIsStale(p)) break;
			pumpFenceAccept(p, false);
			const rid = p.run_id || currentRunId.value;
			const sameRun = liveSteps.value.runId === rid;
			// A file/dashboard turn's narration takes the place of whichever
			// artifact phase is current when the sentence arrives (the same
			// phaseTickIndex(artifactBuildPhase(...), artifactPhaseList(...)) the
			// StepsBox header ticks off, T5a); plain turns pass null.
			const slot = artifactKind.value ? artifactTickIndex.value : null;
			liveSteps.value = {
				runId: rid,
				msgId: currentMsgId.value,
				steps: addStep(
					sameRun ? liveSteps.value.steps : [],
					p.text,
					slot,
					nextActivityOrd()
				),
			};
			// The step takes over the sentence a hide delta held on screen.
			if (liveCandidate.value.held)
				liveCandidate.value = { ...liveCandidate.value, text: "", held: false };
			waiting.value = false;
			nextTick(() => {
				if (chatViewIsCurrent(eventView)) scrollBottomIfPinned();
			});
			break;
		}
		case "tool:start": {
			if (pumpFenceReject(p)) break; // CDX-3 (epoch-less legacy tool events bypass)
			if (toolEventIsStale(p)) break;
			pumpFenceAccept(p, false);
			// A sentence held through the relay's hide whose step never came
			// (filtered on the pump thread) stops typing once the tool starts.
			if (liveCandidate.value.held)
				liveCandidate.value = { ...liveCandidate.value, text: "", held: false };
			// See the matching guard in assistant:delta: a dropped "compacted"
			// run:status frame must not leave compacting stuck true once the turn
			// has visibly moved on.
			if (compacting.value && statusPhase.value === "compacting") {
				compacting.value = false;
				statusPhase.value = null;
			}
			const id = p.tool_call_id || `${p.tool_name}-${activeTools.value.length}`;
			activeTools.value = [
				...activeTools.value,
				{ id, name: p.tool_name, title: p.tool_title || "", status: "running" },
			];
			waiting.value = false;
			statusPhase.value = null;
			nextTick(() => {
				if (chatViewIsCurrent(eventView)) scrollBottomIfPinned();
			});
			break;
		}
		case "tool:args": {
			// The few safe args of a computer step (action, key word, host), so the
			// status line can say "Pressing Enter" instead of "Using the page".
			if (toolEventIsStale(p)) break;
			activeTools.value = applyToolArgs(activeTools.value, p);
			break;
		}
		case "tool:end": {
			if (pumpFenceReject(p)) break; // CDX-3 (epoch-less legacy tool events bypass)
			if (toolEventIsStale(p)) break;
			pumpFenceAccept(p, false);
			const t = activeTools.value.find((x) => x.id === p.tool_call_id);
			if (t) t.status = p.status || "completed";
			// No tool running anymore and no text yet → the model is reading
			// the results; say so instead of a generic "Thinking…".
			if (!activeTools.value.some((x) => x.status === "running"))
				statusPhase.value = "analyzing";
			break;
		}
		case "canvas": {
			// Agent produced a chart/canvas this turn — attach + render inline.
			// T5c: three backend producers (chart/dashboard/file) each publish
			// their OWN partial item list, so a straight assignment let a late
			// push wipe out an earlier one's item. mergeCanvasItems (pure,
			// @/lib/canvasMerge) merges by name instead — see its own header.
			const cm = messages.value.find((x) => x.name === p.message_id);
			if (cm) {
				cm.canvas = mergeCanvasItems(cm.canvas, p.items);
				ensureCanvas(cm);
			}
			break;
		}
		case "run:end": {
			routineChat.refresh();
			// CDX-3/CDX-12: fence a stale terminal (a superseded writer's late run:end) —
			// it must not clear a fresher run's spinner — AND dedupe a repeat equal-epoch
			// terminal (the finalize backstop re-publish) one-shot so the announcement +
			// reload below fire exactly once per run/epoch. Accept marks this run terminated
			// at pump_epoch E so ANY later lower-epoch straggler is blocked PERMANENTLY.
			if (pumpFenceReject(p, true)) break;
			pumpFenceAccept(p, true);
			finishApproveRuns(p.conversation_id);
			if (p.message_id)
				finishedRun.value = {
					msgId: p.message_id,
					seconds: shownRunSeconds(),
					tools: visibleActiveTools.value.map((t) => ({ id: t.id, name: t.name })),
				};
			// C2 self-heal: a parked confirmation card whose best-effort action:pending
			// push was missed rides the terminal here (settlement/finalize), so it appears
			// at turn-end WITHOUT a manual reload. Deduped by token (enqueuePending), so the
			// finalize backstop re-publish can't double-render; a conv-less token ("") binds
			// to this conversation, mirroring the action:pending handler's rescue.
			if (Array.isArray(p.pending)) {
				for (const card of p.pending) {
					if (card?.pending_card_safe !== true) continue;
					enqueuePending({
						...card,
						conversation: card.conversation || p.conversation_id,
					});
				}
			}
			// UNCONDITIONAL backstop: re-read the parked list from durable server
			// state at every terminal, whether or not this payload carried `pending`.
			//
			// Why the C2 self-heal above is not enough. A card reached the screen by
			// one of three best-effort routes, and EVERY one can miss:
			//   1. the live action:pending push (best-effort; a socket blip loses it,
			//      and socketio has no replay);
			//   2. this `p.pending` payload, which only exists on terminals published
			//      through settlement/finalize (_extra_with_pending). turn_handler's
			//      own run:end carries no `pending` key at all;
			//   3. the loadConversation reload below, which on the ORDINARY success
			//      path (enrichment_pending, not recovered) is deliberately skipped to
			//      avoid a visible flash — so the resync inside it never runs, and the
			//      card then waits on message:enriched, itself just another event.
			// Three independent maybes multiply into the rare miss that shows up as
			// "about one confirmation in ten never appeared". This makes the card
			// depend on durable state instead: one cheap read per turn end, deduped by
			// token in enqueuePending, freshness-guarded against a conversation switch,
			// and silent on failure.
			resyncPendingConfirmations(currentId.value);
			// Defensive: if a promoted turn's run:start was missed, retire the chip.
			if (queuedTurn.value && queuedTurn.value.run_id === p.run_id) queuedTurn.value = null;
			// A short final answer that never grew past a step candidate must
			// still land in the reply, not stay typed into the step box (review
			// C3) — snapCandidateInto feeds it back into the revealer so the
			// flush below snaps the ANSWER in, not "".
			snapCandidateInto(p.message_id);
			// Snap BEFORE clearing `streaming`: the SUX-6 identical-skip below assumes
			// the streamed text already equals the final text, which is only true once
			// the reveal cursor has caught up.
			flushReveal(p.message_id);
			sessionPrepWaking.value = false;
			const m = messages.value.find((x) => x.name === p.message_id);
			if (m) m.streaming = false;
			// One-off smile on the brand avatar the moment the answer lands. Success
			// terminal only: the stop/abort path (stopRun) and the error case never
			// reach here, and we still skip a row that resolved to an error or stopped
			// state so a failed reply never grins.
			if (m && !m.error && !m.stopped) markAnswerLanded(m.name);
			// SUX-6: the terminal final text is the last cumulative mirror in the normal
			// case, so a re-render would be identical — skip the visible churn. A VISIBLE
			// replacement is legitimate only when the answer actually changed via snapshot
			// recovery (was_recovered), which the reload below applies.
			if (p.was_recovered) announceSR("Your answer is ready.");
			// SUX-7: enrichment (canvas/attachments/title) may still be running after the
			// authoritative terminal. Keep a subtle "finishing…" affordance until the
			// message:enriched event clears it (a late pop-in is signalled, not silent),
			// or until its deadline expires (jarvis#681: an enrichment that never lands
			// must not leave a finished answer looking unfinished forever).
			if (p.message_id) {
				// The enrichment itself attaches a media tool's file (image, video,
				// music) and fills record cards' fields, so those replies show
				// "finishing" at once; any other one only if it is slow.
				const visibleEnrichment =
					activeTools.value.some((t) => MEDIA_YIELD_TOOLS.has(toolBaseName(t.name))) ||
					(!!m && (m.content || "").includes("```jarvis-cards"));
				if (p.enrichment_pending)
					enrichmentTracker.mark(p.message_id, { immediate: visibleEnrichment });
				// NB: the CDX-3 fence entry is deliberately NOT cleared here — the
				// terminated-epoch marker must persist to permanently block a later
				// lower-epoch straggler (clearing it re-opened the stale-delta window).
			}
			// Stamp metrics keyed by message_id so they survive the reload below.
			if (p.message_id) {
				runMeta.value = {
					...runMeta.value,
					[p.message_id]: {
						ms: runStartMs.value ? Date.now() - runStartMs.value : 0,
						tools: activeTools.value.length,
						names: activeTools.value.map((t) => t.name),
					},
				};
			}
			// Once-per-session feedback popup, only here - never on history load.
			if (m) maybeCheckSessionFeedback(m);
			// The compacted after-chip and the compacting lock are both scoped to a
			// single turn: the NEXT run:end always clears them and refetches the
			// meter, whether or not this particular turn itself compacted.
			compactedChip.value = false;
			compacting.value = false;
			loadContext();
			waiting.value = false;
			sending.value = false;
			statusPhase.value = null;
			// jarvis#808: deferred one tick past the mood->happy flip above
			// (markAnswerLanded). Clearing activeTools synchronously here unmounts
			// the sibling "thinking" JarvisMark (v-if on activeTools.length) in the
			// SAME tick the landed message's own JarvisMark starts its one-shot
			// cheer animation, so two overflow:hidden avatars mid-transition
			// collide and paint a clipped frame. nextTick lets the cheer's mood
			// change commit first, so the sibling's teardown lands a frame later
			// instead of colliding with it. Guarded on currentRunId so a new run
			// that starts (and pushes its own tool) before this callback fires is
			// never clobbered by a stale clear from the run that just ended.
			nextTick(() => {
				if (chatViewIsCurrent(eventView) && !currentRunId.value) activeTools.value = [];
			});
			currentRunId.value = null;
			store.streamingConvId = null;
			// (browser notification moved to the app-scoped global notifier —
			// AppShell attaches it, so it fires on every route, not just here)
			recovering.value = null;
			// jarvis#884: a ```jarvis-goto block on the turn that just ENDED, live, in THIS
			// mounted view, auto-opens its page as gotoDecision (see lib/chatGoto.js)
			// decides: the Dashboards builder, or - only for a turn this tab sent, with an
			// empty composer and no queued turn, by a user who can open it - the Payment
			// Calendar. It is a visible, cancellable countdown on the card now (see
			// startGotoCountdown), not an immediate jump. Gated like markAnswerLanded above
			// (never a stopped or errored row), plus the durable Dashboards stamp so a later
			// revisit of the same transcript never re-fires it. Only the live socket
			// terminal ever reaches this branch.
			//
			// jarvis#912 round 2: this check is READ-ONLY. The stamp itself is claimed
			// inside gotoDashboards (via claimGotoFire - see lib/chatGoto.js) when the
			// page opens, the one place a manual card click races through too.
			//
			// A repeat run:end (a legacy terminal with no pump_epoch, a higher epoch) for a
			// message the countdown already holds or has handled does nothing in the goto branch:
			// no second countdown, no ownership or latch change.
			const goto = m ? gotoOf(m) : null;
			const gotoRepeat = !!goto && gotoCd.isHandled(m.name);
			const replayDuringCountdown = gotoRepeat && gotoCd.state()?.messageId === m.name;
			const decision =
				goto && !gotoRepeat ? gotoDecision(goto, gotoInputs(m, p.run_id)) : null;
			const countdown =
				decision && decision.autoOpen
					? startGotoCountdown(m, goto, decision, p.run_id)
					: null;
			// The countdown's own announcement replaces "… replied." (one live message); a
			// replay while it runs must not talk over it.
			if (!countdown && !replayDuringCountdown) announceSR(`${brand.agentName} replied.`);
			store.loadConversations();
			// SUX-6 identical-skip (OARF-7): the streamed deltas already painted the
			// final cumulative text, so on the normal path a full reload would just
			// re-render an IDENTICAL message (a visible flash). Do the disruptive
			// reload ONLY when the answer actually changed via snapshot recovery
			// (was_recovered — a legitimate visible replacement), OR when there is no
			// enrichment follow-up to reconcile a non-streamed terminal (e.g. a
			// stopped turn: !enrichment_pending). On the ordinary success path the
			// message:enriched event reloads once enrichment lands — no churn here.
			if (!p.was_recovered && p.enrichment_pending && p.message_id)
				settleFinalText(currentId.value, p.message_id);
			if (p.was_recovered || !p.enrichment_pending) {
				loadConversation(currentId.value);
				// Re-render charts after the reload settles — late re-renders can swap a
				// freshly-rendered mermaid node back to raw source; these idle passes
				// (mutex-guarded, no-op when nothing's pending) catch that race.
				scheduleMermaid(captureChatView(), 300);
				scheduleMermaid(captureChatView(), 900);
			}
			// No countdown for this run:end (refused for any reason, a tab nobody sees, a draft
			// in the composer): see giveUpGotoAtRunEnd. A repeat does nothing here.
			const nothingStarted = !countdown && !gotoRepeat;
			if (nothingStarted) giveUpGotoAtRunEnd(p, goto);
			break;
		}
		case "message:replies": {
			// The suggested replies landed for a reply in this chat (a short-queue job,
			// seconds after run:end). Set them on the row in place: no reload.
			const m = messages.value.find((x) => x.name === p.message_id);
			if (m && Array.isArray(p.replies)) m.suggested_replies = { replies: p.replies };
			break;
		}
		case "message:enriched": {
			// SUX-7: the Relay-Pump finalize job finished the owed enrichment for a
			// settled reply — clear the "finishing…" affordance and pull the late
			// attachments/canvas/title in with one reload.
			// jarvis#681: the server re-delivers this event for a turn that is already
			// done, so a client whose original push was lost still gets un-stuck. The
			// tracker no-ops on a message it is not holding, which makes a repeat inert.
			enrichmentTracker.clear(p.message_id);
			loadConversation(currentId.value);
			scheduleMermaid(captureChatView(), 300);
			break;
		}
		case "macro:closed": {
			// A macro run ended with something to say and the bench posted it as the
			// last message of this conversation (macros._post_closing_message). Same
			// as import:finished below: re-read rather than splice it in by hand.
			loadConversation(currentId.value);
			break;
		}
		case "export:changed":
		case "import:finished": {
			// Slice B: a background CSV import finished and the bench already
			// posted the "✓ ..." completion message into this conversation
			// (durably committed, published only to the conversation owner).
			// The conversation-id guard above already confirmed this is the
			// conversation on screen, so mirror message:enriched's re-read
			// rather than trying to splice the message in by hand — an
			// off-screen import instead reaches the sidebar unread dot via
			// globalNotifier.js's own listener on this same socket.
			loadConversation(currentId.value);
			break;
		}
		case "preference:suggest": {
			// In-chat preference suggestion for a reply in the chat on screen. An
			// off-screen chat picks it up from get_pending_suggestion when opened.
			if (p.suggestion && p.conversation_id === currentId.value) {
				prefCard.value = { ...p.suggestion, conversation: p.conversation_id };
			}
			break;
		}
		case "wiki:nudge": {
			// Post-turn "remember this?" prompt. Don't clobber a card the user is
			// already recording into / editing — only replace an idle (or absent)
			// one, or a card stranded on ANOTHER conversation than the one on
			// screen (invisible, so its stuck recorder would otherwise block every
			// future nudge; cancel it before taking the slot).
			const stale =
				nudge.value &&
				nudge.value.conversationId !== p.conversation_id &&
				nudge.value.conversationId !== currentId.value;
			if (stale && (nudge.value.mode === "recording" || nudge.value.mode === "transcribing"))
				nudgeRec.cancel();
			if (!nudge.value || nudge.value.mode === "idle" || stale) {
				nudge.value = {
					conversationId: p.conversation_id,
					entities: Array.isArray(p.entities) ? p.entities : [],
					mode: "idle",
					text: "",
					saving: false,
				};
			}
			break;
		}
		case "run:error":
			// CDX-3/CDX-12: a terminal — fence a superseded writer's late error, dedupe a
			// repeat equal-epoch terminal one-shot, and mark this run terminated at
			// pump_epoch E (blocks later lower-epoch stragglers).
			if (pumpFenceReject(p, true)) break;
			pumpFenceAccept(p, true);
			finishApproveRuns(p.conversation_id);
			// C2 self-heal (mirror run:end): a parked confirmation card rides an ERRORED
			// terminal too (settlement/finalize enrich both), so drain it here as well —
			// otherwise a card parked in a turn that then errors never auto-recovers
			// (run:error reloads the conversation, not the pending list). Deduped by token;
			// a conv-less token ("") binds to this conversation.
			if (Array.isArray(p.pending)) {
				for (const card of p.pending) {
					if (card?.pending_card_safe !== true) continue;
					enqueuePending({
						...card,
						conversation: card.conversation || p.conversation_id,
					});
				}
			}
			// …and the unconditional backstop, for the same reason as run:end below.
			resyncPendingConfirmations(currentId.value);
			if (queuedTurn.value && queuedTurn.value.run_id === p.run_id) queuedTurn.value = null;
			if (p.message_id) {
				errorMeta.value = {
					...errorMeta.value,
					[p.message_id]: { code: p.code || "", changed_data: p.changed_data },
				};
			}
			// Review C3: re-feed a still-typing step candidate before the flush,
			// or "whatever streamed before the error stays whole" below is false
			// for the common case (the model's first sentence, still typing into
			// the step box, at the moment the run errors).
			snapCandidateInto(p.message_id);
			flushReveal(p.message_id); // whatever streamed before the error stays whole
			sessionPrepWaking.value = false;
			recovering.value = null;
			waiting.value = false;
			sending.value = false;
			statusPhase.value = null;
			// run:status "compacting" is lossy on the transport and its "compacted"
			// counterpart can be dropped — an errored turn must not leave the
			// composer locked waiting for an event that may never arrive.
			compacting.value = false;
			activeTools.value = [];
			currentRunId.value = null;
			store.streamingConvId = null;
			dropGotoMorph(); // an errored turn never redirects — drop the latch and cancel any countdown
			announceSR("That didn't go through. See the error in the chat.");
			loadConversation(currentId.value);
			break;
	}
}

// The reply as saved lands the moment run:end does, not at message:enriched seconds later.
// A lost or throttled last delta leaves the streamed text short of the saved answer, and
// the full text then only showed at the enrichment reload ("comes partially, then fully").
// One read at the terminal; ONLY this row's text is patched (no array swap, no flash).
async function settleFinalText(convId, messageId) {
	if (!convId) return;
	let d = null;
	try {
		d = await api.getConversation(convId, { refresh: [], after: null });
	} catch {
		return; // best-effort: message:enriched still reloads
	}
	if (currentId.value !== convId || !d) return;
	const saved = (d.messages || []).find((x) => x.name === messageId);
	const row = messages.value.find((x) => x.name === messageId);
	if (!saved || !row || saved.streaming || row.streaming || row.error) return;
	const next = saved.content || "";
	if (next.trim() && next !== row.content) row.content = next;
}

// A brief "answer landed" smile on the assistant avatar, success path only.
// Keyed by message id and self-clearing (~1.5s) so a historical message never
// smiles on load and a lingering flag can't leave the mark grinning.
// One play of JarvisMark's jvm-cheer smile (1.5s); keep in sync with that
// animation's duration in JarvisMark.vue.
const HAPPY_HOLD_MS = 1500;
const justCompletedId = ref(null);
let happyTimer = null;
function markAnswerLanded(id) {
	if (!id) return;
	justCompletedId.value = id;
	if (happyTimer) clearTimeout(happyTimer);
	happyTimer = setTimeout(() => {
		if (justCompletedId.value === id) justCompletedId.value = null;
	}, HAPPY_HOLD_MS);
}

function stopRun() {
	// Actually abort the run (agent chat.abort via stop_run) - best-effort:
	// if the abort can't be delivered, the turn finishes server-side and the UI
	// stop still stands. We also mute this run's events + pin the reply so a
	// later recovery can't overwrite the stopped state.
	const cid = currentId.value;
	const rid = currentRunId.value;
	if (currentRunId.value) stoppedRunId.value = currentRunId.value;
	if (currentMsgId.value) stoppedMsgIds.value.add(currentMsgId.value);
	const m = [...messages.value].reverse().find((x) => x.role === "assistant" && x.streaming);
	if (m) {
		// Stop keeps whatever streamed. Re-feed a still-typing step candidate
		// (review C3) before the flush, so "whatever streamed" is true even
		// when the click lands while the model's first sentence is still
		// typing into the step box, not the reply. Snap first so the marker
		// lands on the text the run actually produced, not on wherever the
		// cursor happened to be.
		snapCandidateInto(m.name);
		flushReveal(m.name);
		// "Stopped after 21s · 2 tools": keep the run's time and tools for the
		// head, as run:end does, since a stop never gets a run:end of its own.
		finishedRun.value = {
			msgId: m.name,
			seconds: shownRunSeconds(),
			tools: visibleActiveTools.value.map((t) => ({ id: t.id, name: t.name })),
		};
		m.streaming = false;
		if (m.name) stoppedMsgIds.value.add(m.name);
		// A stop is a state of the turn, not prose: leave whatever streamed
		// alone and flag the row. The marker renders from `stopped`, so a
		// mid-sentence stop no longer reads as a complete answer. The server
		// sets the same flag, so the marker survives a reload.
		m.stopped = true;
	}
	waiting.value = false;
	sending.value = false;
	activeTools.value = [];
	store.streamingConvId = null;
	recovering.value = null;
	dropGotoMorph(); // a stopped turn never redirects — drop the latch and cancel any countdown
	if (cid) api.stopRun(cid, rid).catch(() => {});
	notify("Stopped.");
}

// Cancel a pre-dispatch turn (queued OR the pump's preparing/ready window). CDX-8:
// the server ROUTES BY STATE (queued -> cancel_queued clearing the reserved credit;
// preparing/ready -> cancel_preparing_or_ready + placeholder cleanup) and returns
// which path won. The UI KEEPS the chip + composer lock until the server CONFIRMS —
// NO optimistic clear, so a failed/errored cancel never removes the chip while work
// continues invisibly (the reserved-credit leak the old optimistic clear masked).
async function cancelQueued() {
	const q = queuedTurn.value;
	const view = captureChatView(q?.run_id || "");
	const queuedIsCurrent = () =>
		chatViewIsCurrent(view) && queuedTurn.value?.run_id === view.token;
	if (!q || !view.token || !queuedIsCurrent()) return;
	try {
		const r = await api.cancelQueuedTurn(view.token);
		if (!queuedIsCurrent()) return;
		if (r && r.ok) {
			// Confirmed cancelled (queued or preparing/ready path). Retire the chip +
			// unlock the composer, and let turn:cancelled reconcile other tabs.
			if (queuedTurn.value && queuedTurn.value.run_id === q.run_id) queuedTurn.value = null;
			sending.value = false;
			waiting.value = false;
			// SUXI-7: route the toast through the state->copy table.
			notify(`${TURN_STATE_COPY.cancelled()}.`);
		} else {
			// It already started (a slot freed the instant we clicked). Drop the stale
			// chip but KEEP the composer locked for the now-streaming reply (run:end
			// resets it) — otherwise the composer would enable during a live turn.
			if (queuedTurn.value && queuedTurn.value.run_id === q.run_id) queuedTurn.value = null;
			sending.value = true;
			waiting.value = true;
			notify(rejectionCopy(r, brand.agentName, "That reply already started.").message, {
				type: "info",
			});
		}
	} catch (e) {
		if (!queuedIsCurrent()) return;
		// Server state UNKNOWN (network/500): KEEP the chip + lock so the user can retry
		// the cancel. No optimistic clear on failure (CDX-8).
		notifyActionError("Couldn't cancel the queued message", e);
	}
}

// Poll-on-focus fallback (SUX-2): when the tab regains focus, refresh the queued
// chip's position in case a realtime queue:position push was missed.
async function refreshQueuePositionOnFocus() {
	const q = queuedTurn.value;
	const view = captureChatView(q?.run_id || "");
	const queuedIsCurrent = () =>
		chatViewIsCurrent(view) && queuedTurn.value?.run_id === view.token;
	if (!q || !view.token || !queuedIsCurrent()) return;
	try {
		const r = await api.getQueuePosition(view.token);
		if (!queuedIsCurrent()) return;
		if (!r || r.ok === false) return;
		if (r.state !== "queued") {
			// Promoted or settled while we were away — the stream/end events will
			// reconcile; drop the stale chip.
			if (queuedTurn.value && queuedTurn.value.run_id === q.run_id) queuedTurn.value = null;
		} else if (queuedTurn.value && queuedTurn.value.run_id === q.run_id) {
			queuedTurn.value = { ...queuedTurn.value, position: r.position };
		}
	} catch {
		/* best-effort */
	}
}

// ---- voice dictation (composer mic) — ONE RECORDING, ONE TRANSCRIPTION ----
// Hidden unless get_chat_ui_settings reports stt_enabled AND the browser has MediaRecorder.
// A dictation is ONE MediaRecorder session in timeslice mode (useDictationRecorder): ~15 s
// fragments are mirrored to IndexedDB as they arrive so a crash costs at most the last one,
// and at Stop the fragments are concatenated — that IS the recording, no re-encode — and
// transcribed in a SINGLE call with its full context.
//
// The per-clip design this replaces transcribed each ~15 s slice on its own, which is what
// let the model invent words: a fragment with no beginning and no end gets bridged with
// plausible text, and a pause came back as a phrase nobody said. There are no clips, no gap
// placeholders and no per-clip chips any more — a recording either transcribes or it stays
// here, whole, as ONE actionable chip.
//
// AUDIO IS NEVER LOST: fragments are mirrored before transcription, a transcribed recording's
// audio is retained until its words ride out in an ACCEPTED send, a failed recording keeps its
// Retry/Download/Discard chip, and anything left by a crashed session is re-offered by the
// recovery banner on the next visit.
// SECURITY: transcript text is only ever written into the composer — it is never fed back into
// a transcribe call or prompt (no rolling-context path, by design).
const micState = ref("idle"); // 'idle' | 'recording' (transcription runs in the background)
const _emptyVoiceSnap = {
	capturing: 0,
	transcribing: [],
	failed: [],
	retained: [],
	unpersisted: [],
	total: 0,
	hasUnfinished: false,
};
const voiceQ = ref({ ..._emptyVoiceSnap });
const recoveryTakes = ref([]); // recordings a prior session left un-transcribed, offered on mount
// A STABLE draft-scope id for the unsaved "new chat" composer (which has no server id yet).
// Recordings made there are tagged with THIS instead of a bare null, so recovery routes them
// back to the new-chat draft — never dumped into whatever real conversation happens to be open.
// A missing conversationId must NEVER be read as "the current conversation" during recovery.
const _NEW_CHAT_SCOPE = "__jarvis_new_chat__";
// The scope of the composer currently on screen: a real conversation id, or the new-chat draft
// scope when nothing is saved yet.
const _currentScope = () => currentId.value || _NEW_CHAT_SCOPE;
// Failed optimistic bubbles whose send was rejected, kept ORIGIN-scoped and DECOUPLED from the
// rendered `messages` array so they (and the voice-release token they carry) survive a mid-send
// conversation switch — loadConversation() re-injects a scope's entries when the user returns.
const _pendingSends = pendingSends;
let _micConvId = null; // scope the take was started in — its transcript belongs to that scope
let voiceStore = null; // createVoiceDictationStore — one per browser session
let voiceMirror = null; // createVoiceAudioMirror — IndexedDB, one per session
let _voiceSessionId = null;
let _activeRecordingId = null; // the take currently being captured, if any

function _fmtClock(s) {
	return Math.floor(s / 60) + ":" + String(Math.max(0, s) % 60).padStart(2, "0");
}
const micClock = computed(() => _fmtClock(micRec.durationS || 0));
// Template-facing M:SS for a recording's length (chips, pills, the recovery banner).
// Deliberately M:SS, not fmtDuration's "2m 14s": it reads as a clock, matching the live mic clock.
const recLength = (s) => _fmtClock(s || 0);
// A recording hasn't landed in the composer yet — still being captured (the stop→assemble window,
// where micState has already flipped to idle) or still being transcribed. Drives the send-time
// block, so a message can never leave the composer before the words it is waiting for land in it.
const voiceBusyCount = computed(
	() => voiceQ.value.transcribing.length + (voiceQ.value.capturing || 0)
);
// WHY the composer is holding a send, in the user's words — surfaced on the Send button itself
// (see canSend) instead of only as a toast that fades in 3.2 s. A control whose enabled state
// lies about what it will do reads as broken, which is the one thing this feature's copy is
// careful about everywhere else.
const voiceSendBlockReason = computed(() => {
	if (warmupBlocksSend.value) return "Getting ready. Send unlocks in a few seconds.";
	if (micState.value === "recording")
		return "Stop the dictation first. Its words are still coming.";
	if (voiceBusyCount.value > 0)
		return "Waiting for the dictation to land in the box (or cancel it below).";
	return "";
});
// A slow transcription and a stalled one look identical while the pill states only the
// RECORDING's length, which never changes. Past this many seconds it also reports how long it
// has actually been waiting — a number it genuinely knows, unlike a percentage.
const VOICE_WAIT_VISIBLE_AFTER_S = 10;
const _voiceNowMs = ref(0);
let _voiceWaitTimer = null;
watch(
	() => voiceQ.value.transcribing.length,
	(n) => {
		if (n > 0 && !_voiceWaitTimer) {
			_voiceNowMs.value = Date.now();
			_voiceWaitTimer = setInterval(() => (_voiceNowMs.value = Date.now()), 1000);
		} else if (!n && _voiceWaitTimer) {
			clearInterval(_voiceWaitTimer);
			_voiceWaitTimer = null;
		}
	}
);
const transcribingWait = (t) => {
	if (!t.since || !_voiceNowMs.value) return "";
	const s = Math.floor((_voiceNowMs.value - t.since) / 1000);
	return s >= VOICE_WAIT_VISIBLE_AFTER_S ? ` · waiting ${s}s` : "";
};

function _voiceSnap() {
	voiceQ.value = voiceStore ? voiceStore.snapshot() : { ..._emptyVoiceSnap };
}

function _joinAppend(prev, t) {
	return prev.trim() ? prev.replace(/\s+$/, "") + " " + t : t;
}

// Apply `mutate(oldText) -> newText` to the composer target for `forId` (the conversation the
// recording was SPOKEN in): the live input when that chat is on screen, else its stashed draft
// (restored by swapDraft on return) — never whatever chat merely happens to be open. On the
// on-screen composer NEVER steal focus back in from elsewhere, and preserve the user's caret —
// follow the growing end only if the caret was already there (and unchanged), otherwise keep an
// in-progress mid-string edit put.
function _mutateComposerFor(forId, mutate) {
	// A missing scope resolves to the new-chat draft, NEVER "the current conversation" — that
	// fallback was the null-conv misroute. Write to the live input only when the recording's
	// scope IS the on-screen composer's scope; otherwise stash into that scope's draft.
	const scope = forId == null ? _NEW_CHAT_SCOPE : forId;
	if (scope === _currentScope()) {
		const el = composerRef.value?.el;
		const focused = !!el && document.activeElement === el;
		const atEnd = el
			? el.selectionStart === el.value.length && el.selectionEnd === el.value.length
			: true;
		const selStart = el ? el.selectionStart : 0;
		const selEnd = el ? el.selectionEnd : 0;
		const next = mutate(input.value);
		if (next === input.value) return;
		input.value = next;
		nextTick(() => {
			// auto-grow now lives in <Composer> (it watches modelValue); only the caret work remains
			if (!focused || !el) return; // do NOT pull focus in when the user is elsewhere
			try {
				if (atEnd) el.selectionStart = el.selectionEnd = el.value.length;
				else {
					el.selectionStart = selStart;
					el.selectionEnd = selEnd;
				}
			} catch (e) {
				/* selection not settable — ignore */
			}
		});
	} else {
		drafts.value[scope] = mutate(drafts.value[scope] || "");
	}
}
const _recScope = (rec) =>
	rec && rec.conversationId != null ? rec.conversationId : _NEW_CHAT_SCOPE;

// A transcript, appended to the draft of the chat it was spoken in.
function _appendTranscript(text, rec) {
	const t = (text || "").trim();
	if (!t) return;
	_mutateComposerFor(_recScope(rec), (prev) => _joinAppend(prev, t));
}

function _ensureVoiceSession() {
	if (voiceStore) return;
	_voiceSessionId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
	// Stamp the current Frappe user so reload recovery is scoped to THIS user only
	// (IndexedDB is per-origin, not per-login — no cross-account audio exposure).
	voiceMirror = createVoiceAudioMirror(_voiceSessionId, session.user);
	voiceStore = createVoiceDictationStore({
		// `signal` (from the store's own AbortController) aborts an in-flight upload on
		// dispose() — no wasted fetch after unmount.
		//
		// transcribeAudio resolves the RESPONSE OBJECT {ok,text,stt_ms,model} — NOT a bare
		// string. The store's `transcribe` contract is Promise<string>; returning the object
		// would let it be String()-coerced to "[object Object]" and committed behind deleted
		// audio. Await it, validate the shape, and hand back ONLY res.text; any malformed or
		// failed payload THROWS so the recording is retried, then RETAINED (never-lose-audio).
		//
		// BUDGET ARITHMETIC (re-derived; the previous version of this comment did not survive
		// review). The client budget has to cover the UPLOAD as well as the server, because
		// `requests`' timeout bounds connect+read only — sending the body is outside it:
		//   * upload — the recorder now encodes at 32 kbps (useDictationRecorder's
		//     AUDIO_BITS_PER_SECOND), so the 300 s worst-case take is ~1.2 MB, ~10 s on a
		//     1 Mbps uplink (it was ~4.6 MB / ~37 s at Chrome's measured 129 kbps default).
		//   * server - ONE transcription attempt (voice.py `_TRANSCRIBE_ATTEMPTS`), with
		//     10 s to connect and 90 s to read the Gemini Flash result.
		//   * 10 + 100 = ~110 s worst case, against a 150 s client budget - enough margin
		//     for the browser upload without aborting a provider call that is about to finish.
		// Aborting early is the expensive mistake: it turns a slow-but-fine transcription into a
		// failure and pays OpenRouter for work the user never sees.
		transcribe: async (rec, signal) => {
			const res = await voice.transcribeAudio(rec.blob, {
				durationS: rec.durationS,
				signal,
			});
			if (res && res.ok === true && typeof res.text === "string") return res.text;
			throw new Error((res && res.error) || "Transcription returned no usable text.");
		},
		mirror: voiceMirror,
		maxAttempts: 2, // the client abort lives in transcribeAudio; the store retries once
		// …and pauses first. An instant re-upload into a 429 or a 5xx is two back-to-back
		// multi-megabyte POSTs for the same answer, and the failing attempt has usually just
		// burned its own timeout — 3 s costs the user nothing they can perceive.
		retryBackoffMs: 3000,
		// A transcript lives only in a volatile composer draft until the message is SENT —
		// retain the audio (and the leave guard) until acknowledge()/discard so a reload can
		// still recover it.
		retainUntilSent: true,
		onCommit: (id, text, rec, resurrected) => _onVoiceCommit(id, text, rec, resurrected),
		// The audio could NOT be confirmed durably mirrored (quota / private mode / tx failure /
		// unavailable IndexedDB). STOP recording rather than keep capturing audio we can't
		// crash-protect, and surface the recording's Download/Retry chip.
		onPersistFail: () => _onVoicePersistFail(),
		onChange: _voiceSnap,
	});
}

// A recording's transcript is ready. `resurrected` means the draft has moved on since this
// recording failed (a later take's words are already in it, or the message went out without
// this one), so the text lands at the END rather than where it was spoken — say so, instead of
// dropping words the user can't place into the box.
function _onVoiceCommit(id, text, rec, resurrected) {
	_appendTranscript(text, rec);
	if (resurrected && (text || "").trim()) {
		notify(
			`Your ${_fmtClock(rec.durationS || 0)} recording was added to the end of your draft.`,
			{
				type: "info",
			}
		);
	}
}

// Recording must not silently continue once the audio can't be durably saved — a crash or reload
// would lose it with no warning. Stop the recorder (what is already captured stays in memory and
// Download-able) and say why.
function _onVoicePersistFail() {
	if (micState.value !== "recording") return;
	void stopMic();
	notify(
		"Couldn't safely save your voice audio on this device (storage may be full or private mode). Recording stopped. Download the recording to keep it, or retry once you've freed space.",
		{ type: "error" }
	);
}

const micRec = useDictationRecorder({
	// A ~15 s timeslice fragment arrived mid-take: mirror it NOW so a crash costs at most this
	// much. Fragments are crash-safety only — they are never transcribed on their own.
	onFragment: (frag) => {
		if (voiceStore && _activeRecordingId != null)
			voiceStore.addFragment(_activeRecordingId, frag);
	},
	// Stop: the assembled take goes for ONE transcription with its full context.
	onDone: (take) => {
		const id = _activeRecordingId;
		_activeRecordingId = null;
		if (!voiceStore || id == null) return;
		// WHOLE-TAKE SILENCE GATE (voiceSilenceGate.js). Audio models can hallucinate phrases
		// ("Thank you.") onto silent audio and the provider exposes no no_speech_prob to filter
		// on, so a take the recorder MEASURED as inaudible from end to end is never uploaded. It
		// is NOT deleted: finishSilent() routes it to the same terminal `failed` state an empty
		// transcript produces, so the audio survives behind the chip's Transcribe anyway /
		// Download / Discard. A false positive here is plausible — a muted-then-forgotten mic, a
		// Bluetooth gain quirk, an analyser the OS starves — and it would otherwise destroy up to
		// five minutes of real speech behind a 3-second toast, against this feature's own first
		// invariant. A take with NO measurement (no WebAudio / suspended context) is always
		// transcribed, and one audible word anywhere in the take clears the gate.
		if (isNearSilent(take.peakRms)) {
			voiceStore.finishSilent(id, take);
			notify("Nothing was heard. Try closer to the microphone.", { type: "info" });
			return;
		}
		voiceStore.finish(id, take);
	},
	// The take was abandoned (Cancel, or nothing was captured): drop it and its mirrored fragments.
	onCancel: () => {
		const id = _activeRecordingId;
		_activeRecordingId = null;
		if (voiceStore && id != null) voiceStore.discard(id);
	},
	// The 5-minute cap is the SERVER's limit, enforced at capture time so the audio is kept and
	// transcribed rather than refused after the fact.
	onAutoStop: () => {
		micState.value = "idle";
		notify("Recording stopped at the 5-minute limit. Transcribing what you said.", {
			type: "info",
		});
	},
	// One heads-up before the cap, so the cut is something the user steers into instead of a
	// mid-sentence surprise explained only afterwards.
	onNearCap: (secondsLeft) => {
		notify(
			`${secondsLeft} seconds left before the 5-minute limit. Finish your sentence and stop when you're ready.`,
			{ type: "info" }
		);
	},
	// The recorder died mid-take (device removed, tab starved, MediaRecorder error). It has
	// already salvaged the fragments through onDone; without this the mic UI would keep claiming
	// to record — frozen clock, live dot, "Stop dictation" tooltip — with no microphone behind
	// it, and the user would only find out on their next click. A start() failure is handled by
	// startMic's own notify, and micState is still 'idle' there, so this stays out of its way.
	onError: (msg) => {
		if (micState.value !== "recording") return;
		micState.value = "idle";
		notify(micErrorCopy(msg), { type: "error" });
	},
});

async function startMic() {
	// RE-ENTRY GUARD — the composer's lockout bug lived here. stopMic() flips micState to 'idle'
	// SYNCHRONOUSLY and then awaits the browser's async onstop, so during that window the button
	// reads "Dictate" and a second click (a double-click, or the very natural click straight
	// after the 5-minute auto-stop toast, or the persist-fail stop) lands right back in here
	// while the previous take is still finishing. All four conditions matter: micState covers the
	// UI, `starting` covers the permission-prompt window, the recorder's own state covers the
	// stop→onstop window, and _activeRecordingId covers the take whose unit is still open.
	if (
		micState.value === "recording" ||
		micRec.starting ||
		micRec.state === "recording" ||
		_activeRecordingId != null
	)
		return;
	// Tag the take with the on-screen scope — a real conversation id, or the stable new-chat
	// draft scope when nothing is saved yet (so recovery can't misroute it).
	_micConvId = _currentScope();
	_ensureVoiceSession();
	// start() answers whether THIS call put a recorder live. Never infer it from micRec.state:
	// during the stop→onstop window that still reads "recording" from the PREVIOUS take, which
	// is what let a second unit be minted and the first one stranded in `recording` forever —
	// voiceBusyCount then never returns to 0 and every send, voice or not, is refused.
	const started = await micRec.start();
	if (micRec.state === "error") {
		notify(micErrorCopy(micRec.error, "Couldn't start the microphone."), { type: "error" });
		return;
	}
	if (!started || micRec.state !== "recording") return;
	// Open the recording's unit only once the mic is actually live: a denied prompt must not
	// leave an empty take arming the leave guard. The first fragment is ~15 s away, so the id is
	// always in place before anything needs it.
	_activeRecordingId = voiceStore.begin({ conversationId: _micConvId });
	micState.value = "recording";
}
async function stopMic() {
	if (micState.value !== "recording") return;
	micState.value = "idle";
	// Finalise: the recorder flushes its tail, assembles the take, and hands it to onDone for
	// ONE transcription. The composer stays usable while that runs.
	await micRec.stop();
	if (micRec.state === "error") notify(micErrorCopy(micRec.error), { type: "error" });
}
async function cancelMic() {
	await micRec.cancel();
	micState.value = "idle";
}

// ---- failed-recording chip actions ----
// The chip means three different things and must not read the same for any two of them. Before a
// send it is a recording the user can still fix and include; after a send that went out without
// it, it is audio a message has already left behind, and Retry can only ever add to the CURRENT
// draft (the sent message is immutable); and `noSpeech` is the take nothing was heard in —
// measured silent here, or transcribed to nothing by the server — where "didn't transcribe"
// would be a riddle and the honest verb is "transcribe it anyway".
const failedChipLabel = (f) => {
	const len = _fmtClock(f.durationS);
	if (f.noSpeech) return `Recording ${len}, nothing was heard`;
	// WHY it failed, from the server's own (secret-scrubbed) message: a permanent fault
	// ("Speech-to-text is not enabled on this site.") and a transient blip are otherwise
	// indistinguishable, so users Retry-loop the same upload forever and report nothing useful.
	const why = f.error ? ` · ${f.error}` : "";
	return f.sentWithout
		? `Recording ${len} didn't transcribe, your last message went without it${why}`
		: `Recording ${len} didn't transcribe${why}`;
};
const failedChipTitle = (f) => (f.error ? `Reason: ${f.error}` : "");
const failedChipRetryLabel = (f) => (f.noSpeech ? "Transcribe anyway" : "Retry");
const failedChipRetryTitle = (f) =>
	f.sentWithout
		? "Transcribe again. The words go into your current draft, not the message that already went"
		: f.noSpeech
		? "Send it for transcription anyway. Nothing audible was measured, but the measurement can be wrong"
		: "Transcribe this recording again";
function retryRecording(id) {
	if (voiceStore) voiceStore.retry(id);
}
// Stop waiting on a transcription. The recording moves to the failed chip with its audio intact
// (never a discard), which is also what releases the send block — a slow or misconfigured STT
// used to hold every send, typed ones included, for the whole client budget with no way out but
// a tab reload.
function cancelTranscribing(id) {
	if (voiceStore) voiceStore.cancelTranscription(id);
}
// Retry on an "audio not saved" chip — re-attempt the durable write. The chip clears once the
// store accepts it (e.g. after the user frees space / leaves private mode).
function retryPersistRecording(id) {
	if (voiceStore) voiceStore.retryPersist(id);
}
// ✕ on an "audio not saved" chip. This audio exists ONLY in this tab's memory — there is no
// durable copy to recover it from — so the confirm names that plainly instead of the usual
// "download it first if you want to keep it" hint, which would understate it.
async function discardUnpersistedRecording(id) {
	if (!voiceStore) return;
	const ok = await confirm({
		title: "Discard this recording?",
		message:
			"This audio could not be saved to disk, discarding loses it. It exists only in this tab, so a reload would lose it too. Download it first if you want to keep it.",
		danger: true,
		confirmLabel: "Discard",
		cancelLabel: "Keep",
	});
	if (!ok) return;
	voiceStore.discard(id);
}
function _recordingBlob(rec) {
	if (!rec) return null;
	if (rec.blob) return rec.blob;
	// Still mid-take: join what has been captured so far. Timeslice fragments concatenate into a
	// valid (truncated) webm, so a download during recording is playable, not junk.
	const parts = (rec.fragments || []).map((f) => f.blob).filter(Boolean);
	return parts.length ? new Blob(parts, { type: rec.mimeType || "audio/webm" }) : null;
}
function downloadRecording(id) {
	const rec = voiceStore && voiceStore.get(id);
	const blob = _recordingBlob(rec);
	if (blob)
		_downloadBlob(blob, `dictation-${_fmtClock(rec.durationS || 0).replace(":", "m")}s.webm`);
	else notify("There is no audio to download for that recording.", { type: "error" });
}
// Drop a permanently-failed recording — confirmed, so recoverable audio is never one-click-deleted,
// and it clears the unload-guard nag after a Download.
async function discardRecording(id) {
	if (!voiceStore) return;
	const ok = await confirm({
		title: "Discard this recording?",
		message:
			"This recording couldn't be transcribed. Discard it? Download it first if you want to keep the audio.",
		danger: true,
		confirmLabel: "Discard",
		cancelLabel: "Keep",
	});
	if (!ok) return;
	voiceStore.discard(id);
}

// ---- retained-recording chip actions ----
// A transcribed recording whose words the user edited OUT before sending. Its audio is retained
// (never lost) but would otherwise be actionless — these resolve it so the leave guard is never
// armed forever. Restore drops its transcript back into the composer for the scope it was spoken
// in, so the next send's payload match releases it.
function restoreRecording(id) {
	if (!voiceStore) return;
	const r = (voiceQ.value.retained || []).find((x) => x.id === id);
	const rec = voiceStore.get(id);
	if (!r || !rec) return;
	const t = (r.text || "").trim();
	if (t) _mutateComposerFor(_recScope(rec), (prev) => _joinAppend(prev, t));
	voiceStore.unorphan(id);
}
// Discard a retained recording: it DID transcribe (different copy from the failed-recording
// discard), so the user is choosing to drop the audio AND the words they removed.
async function discardRetainedRecording(id) {
	if (!voiceStore) return;
	const ok = await confirm({
		title: "Discard this recording?",
		message:
			"Its transcript was edited out of your message. Discard the audio too? Download it first if you want to keep it.",
		danger: true,
		confirmLabel: "Discard",
		cancelLabel: "Keep",
	});
	if (!ok) return;
	voiceStore.discard(id);
}
function _downloadBlob(blob, filename) {
	try {
		const url = URL.createObjectURL(blob);
		const a = document.createElement("a");
		a.href = url;
		a.download = filename;
		document.body.appendChild(a);
		a.click();
		a.remove();
		setTimeout(() => URL.revokeObjectURL(url), 4000);
	} catch (e) {
		notify("Couldn't download the recording.", { type: "error" });
	}
}

// ---- reload recovery (recordings left by a crashed/closed prior session) ----
// A recording's fragments are continuations of one stream, so a PREFIX of them is still a
// decodable webm: whatever survived a crash is rebuilt and offered. The ONE unrecoverable case is
// a missing FIRST fragment (it carries the container's initialisation segment) — that take can
// only be downloaded as raw bytes or discarded, never silently dropped.
function _assembleTake(t) {
	const parts = (t.fragments || []).map((f) => f.blob).filter(Boolean);
	return parts.length ? new Blob(parts, { type: t.mimeType || "audio/webm" }) : null;
}
// Recordings the user chose to deal with LATER: hidden for this tab session only, audio
// untouched. Reset on reload, exactly like the per-clip release's laterOrphans.
const _laterTakes = new Set();
// A recording whose newest fragment is still warm is held back as another tab's LIVE take
// (voiceAudioMirror's LIVE_FRAGMENT_GRACE_MS). That is also true of a tab that crashed seconds
// ago and was reloaded straight away, so re-read ONCE after the window — otherwise genuinely
// crashed audio would be silently absent from the banner until the next visit.
let _recoveryRecheck = null;
async function _loadRecovery(isRecheck) {
	try {
		const takes = await listOrphanRecordings(_voiceSessionId, session.user);
		recoveryTakes.value = (takes || []).filter(
			(t) => t.fragments && t.fragments.length && !_laterTakes.has(t.recordingId)
		);
	} catch (e) {
		recoveryTakes.value = [];
	}
	if (!isRecheck && !recoveryTakes.value.length && !_recoveryRecheck) {
		_recoveryRecheck = setTimeout(() => {
			_recoveryRecheck = null;
			void _loadRecovery(true);
		}, LIVE_FRAGMENT_GRACE_MS + 1000);
	}
}
const recoveryLabel = (t) => {
	const len = _fmtClock(t.durationS || 0);
	return t.complete
		? `A recording from your last session wasn't transcribed (${len})`
		: `A recording from your last session can't be rebuilt (${len}), its first fragment is missing`;
};
function recoverTake(t) {
	// Never recover while recording: the composer is already filling from a live take, and the
	// banner is hidden then anyway — this is the belt-and-suspenders gate.
	if (micState.value === "recording") {
		notify("Finish the current dictation first.", { type: "info" });
		return;
	}
	if (!t || !t.complete) return;
	const blob = _assembleTake(t);
	if (!blob) return;
	_ensureVoiceSession();
	// The transcript routes to the scope it was spoken in; warn once if that isn't the composer
	// on screen. A missing conversationId maps to the new-chat scope, never "current".
	const scope = t.conversationId != null ? t.conversationId : _NEW_CHAT_SCOPE;
	voiceStore.recover([
		{
			blob,
			durationS: t.durationS,
			mimeType: t.mimeType,
			// Canonicalise a missing scope to the ONE new-chat representation BEFORE admission
			// (never a bare null): the recovered take routes to, is stored under, and is released
			// by the SAME sentinel the live new-chat composer uses.
			conversationId: scope,
			// Adopt the prior-session fragments ATOMICALLY: the mirror deletes these keys in the
			// SAME transaction as the new put, so a failed transfer can never delete the only
			// durable copy of the audio.
			_adoptKeys: t.keys,
		},
	]);
	recoveryTakes.value = recoveryTakes.value.filter((x) => x.recordingId !== t.recordingId);
	if (scope !== _currentScope()) {
		notify("Recovered dictation was added to the draft of the chat it was spoken in.", {
			type: "info",
		});
	}
}
// "Later": stop offering this one for now, keep every byte. The audio stays in the mirror and the
// banner comes back on the next reload.
function laterTake(t) {
	_laterTakes.add(t.recordingId);
	recoveryTakes.value = recoveryTakes.value.filter((x) => x.recordingId !== t.recordingId);
}
function downloadTake(t) {
	const blob = _assembleTake(t);
	if (blob)
		_downloadBlob(
			blob,
			`dictation-recovered-${_fmtClock(t.durationS || 0).replace(":", "m")}s.webm`
		);
	else notify("There is no audio to download for that recording.", { type: "error" });
}
// Destructive: permanently delete the saved audio — confirmed. The whole feature exists to
// prevent exactly a silent one-click loss.
async function discardTake(t) {
	if (micState.value === "recording") {
		notify("Finish the current dictation first.", { type: "info" });
		return;
	}
	const ok = await confirm({
		title: "Discard this recording?",
		message:
			"This permanently deletes the saved audio and can't be undone. Download it first if you want to keep it.",
		danger: true,
		confirmLabel: "Discard",
		cancelLabel: "Keep",
	});
	if (!ok) return;
	deleteOrphanRecording(t.keys);
	recoveryTakes.value = recoveryTakes.value.filter((x) => x.recordingId !== t.recordingId);
}

// ---- never-lost navigation guard ----
// Fire ONLY for genuinely-volatile work: a live take, a take starting (the permission prompt is
// open, so micState hasn't flipped yet), or a recording the store calls "live" — still
// transcribing, un-persistable, or transcribed into this volatile un-sent draft. The guard arms
// on the store's REASON, not on "anything outstanding": a terminally-failed or already-sent-
// without recording is durably mirrored and re-offered by the recovery banner, so the same
// loss-framed copy would be false for it — and a warning that cries wolf is one users learn to
// click through, weakening it for the live case that matters. "unresolved" therefore does not
// block navigation at all: its chip and the recovery banner already carry it.
function _voiceGuardReason() {
	if (micState.value === "recording" || micRec.starting) return "live";
	return (voiceStore && voiceStore.hasUnfinishedReason()) || null;
}
function _beforeUnloadVoice(e) {
	if (_voiceGuardReason() === "live") {
		e.preventDefault();
		e.returnValue = "";
		return "";
	}
}
onBeforeRouteLeave(async () => {
	if (_voiceGuardReason() !== "live") return true;
	return await confirm({
		title: "Leave with un-transcribed audio?",
		message:
			"A recording here is still being captured or transcribed, or its words are only in this unsent draft. Leaving now can lose them. Leave anyway?",
		danger: true,
		confirmLabel: "Leave",
		cancelLabel: "Stay",
	});
});

// ---- wiki nudge ("anything worth remembering?") ----
// Set by the realtime `wiki:nudge` event for the on-screen conversation; the
// card renders above the composer only while that conversation stays current.
// ref(object) is deeply reactive, so per-field writes (mode/text/saving) stick.
// In-chat preference suggestion card (preference:suggest realtime event, or
// get_pending_suggestion when a chat opens): { name, text, anchor_message,
// conversation, ... } or null. Rendered in the chat column, above the composer.
// "Use it" on a Behavioural Learning suggestion (PatternFillsNote, inside the
// confirm / draft cards) sends its request to Jarvis as the user. The card it
// came from (`token`, when it was a parked confirm card: the live draft has
// no token and no other card to clear) is dismissed first, so the single-flight
// guard does not reject the message; any OTHER parked card in this chat is left
// alone (one plan can hold several). Nothing is dismissed unless the message can
// be sent right now (no turn running, nothing blocking the composer): dismissing
// and then failing to send would lose the draft and never ask for the
// replacement. A failed dismiss leaves its own error on that card instead.
function canSendPatternSuggestion(view) {
	return (
		chatViewIsCurrent(view) &&
		!booting.value &&
		!busy.value &&
		!convStreaming.value &&
		!compacting.value &&
		!holdActive.value &&
		!suspendedNotice.value &&
		!noAiConnected.value &&
		!voiceSendBlockReason.value
	);
}
async function sendPatternSuggestion(text, token) {
	if (!text) return;
	const view = captureChatView();
	if (!canSendPatternSuggestion(view)) {
		notify("Wait for the current reply to finish, then try again.", { type: "info" });
		return;
	}
	if (token) {
		const pa = visiblePendingActions.value.find((p) => p.token === token);
		if (pa) {
			if (pa.busy) return;
			await discardPending(pa);
			const failed = visiblePendingActions.value.find((p) => p.token === token && p.error);
			if (failed) return; // dismiss failed: its own error already shows on the card
		}
	}
	if (!chatViewIsCurrent(view)) return;
	await send(text);
}
provide("jvSendToJarvis", sendPatternSuggestion);
const prefCard = ref(null);
// A card that already showed (answered or closed) never pops up again
// in this browser session. The server waits longer before offering an ignored
// card again; it never declines it.
const _PREF_SEEN_KEY = "jarvis-pref-cards-shown";
function _prefShown() {
	try {
		return new Set(JSON.parse(sessionStorage.getItem(_PREF_SEEN_KEY) || "[]"));
	} catch {
		return new Set();
	}
}
function _rememberPrefShown(name) {
	try {
		const seen = _prefShown();
		seen.add(name);
		sessionStorage.setItem(_PREF_SEEN_KEY, JSON.stringify([...seen].slice(-50)));
	} catch {
		/* storage unavailable: the card may show again after a reload */
	}
}
function onPrefCardDone() {
	if (prefCard.value) _rememberPrefShown(prefCard.value.name);
	prefCard.value = null;
}
async function loadPrefCard(id) {
	try {
		const out = await getPendingSuggestion(id);
		if (out && out.suggestion && _prefShown().has(out.suggestion.name)) return;
		if (currentId.value === id && out && out.suggestion) {
			prefCard.value = { ...out.suggestion, conversation: id };
		}
	} catch (e) {
		// Best-effort: no card is a fine fallback. Keep a trace for debugging.
		console.warn("preference card: load failed", e);
	}
}
const nudge = ref(null); // { conversationId, entities: [{doctype,name,label,has_page}], mode: 'idle'|'recording'|'transcribing'|'edit', text, saving }
const nudgeTaEl = ref(null);
const nudgeLabels = computed(() =>
	((nudge.value && nudge.value.entities) || [])
		.map((e) => e.label || e.name)
		.filter(Boolean)
		.join(", ")
);
const nudgeRec = useAudioRecorder({
	onAutoStop: (r) => {
		notify("Recording stopped at the 5-minute limit. Transcribing.", { type: "info" });
		_nudgeTranscribe(r);
	},
});
const nudgeClock = computed(() => _fmtClock(nudgeRec.durationS || 0));
async function startNudgeMic() {
	if (!nudge.value) return;
	await nudgeRec.start();
	if (nudgeRec.state === "error") {
		notify(micErrorCopy(nudgeRec.error, "Couldn't start the microphone."), {
			type: "error",
		});
		return;
	}
	if (nudgeRec.state === "recording" && nudge.value) nudge.value.mode = "recording";
}
async function stopNudgeMic() {
	if (!nudge.value || nudge.value.mode !== "recording") return;
	nudge.value.mode = "transcribing";
	const r = await nudgeRec.stop();
	if (!r || !r.blob || !r.blob.size) {
		if (nudge.value) nudge.value.mode = "idle";
		if (nudgeRec.state === "error") notify(micErrorCopy(nudgeRec.error), { type: "error" });
		return;
	}
	await _nudgeTranscribe(r);
}
async function _nudgeTranscribe(r) {
	if (!nudge.value) return;
	nudge.value.mode = "transcribing";
	try {
		const res = await voice.transcribeAudio(r.blob, { durationS: r.durationS });
		const text = ((res && res.text) || "").trim();
		if (!text) {
			notify("Nothing was transcribed. Try again closer to the microphone.", {
				type: "info",
			});
			if (nudge.value) nudge.value.mode = "idle";
			return;
		}
		if (nudge.value) {
			nudge.value.text = text;
			nudge.value.mode = "edit";
			nextTick(() => {
				nudgeTaEl.value?.focus();
				autoGrowNudge();
			});
		}
	} catch (e) {
		notifyActionError("Couldn't transcribe audio", e);
		if (nudge.value) nudge.value.mode = "idle";
	}
}
function cancelNudgeMic() {
	nudgeRec.cancel();
	if (nudge.value) nudge.value.mode = "idle";
}
// Enter saves the note; Shift+Enter is a newline. Guarded against IME
// composition-confirm (isComposing / keyCode 229) the same way Composer.vue and
// DashboardChatPane.vue are — otherwise committing a CJK candidate with Enter
// would save a half-composed note.
function onNudgeEnter(e) {
	if (e.isComposing || e.keyCode === 229 || e.shiftKey) return;
	e.preventDefault();
	saveNudgeNote();
}
// Keep the note field growing with a dictated/typed paragraph. It starts at one
// row (so the idle prompt is a slim strip) and grows up to a few lines, restoring
// the review surface a voice transcript needs before it is saved to memory.
function autoGrowNudge(e) {
	const el = (e && e.target) || nudgeTaEl.value;
	if (!el) return;
	el.style.height = "auto";
	el.style.height = Math.min(el.scrollHeight, 132) + "px";
}
async function saveNudgeNote() {
	const n = nudge.value;
	if (!n || n.saving) return;
	const transcript = (n.text || "").trim();
	if (!transcript) return;
	n.saving = true;
	try {
		await voice.saveVoiceNote({
			transcript,
			context_type: "Conversation",
			conversation: n.conversationId,
			entities: JSON.stringify(n.entities || []),
			source: "Chat Nudge",
		});
		notify(`Noted, ${brand.agentName} will remember this`, { type: "success" });
		nudge.value = null;
	} catch (e) {
		n.saving = false;
		notifyActionError("Couldn't save your note", e);
	}
}
function dismissNudge() {
	const n = nudge.value;
	if (n && (n.mode === "recording" || n.mode === "transcribing")) nudgeRec.cancel();
	nudge.value = null;
	// Best-effort: the 7-day server-side snooze shouldn't block hiding the card.
	if (n) voice.dismissWikiNudge(n.conversationId).catch(() => {});
	// the dismissal mutes a week of nudges here — say so, once, or users
	// won't know they opted out
	notify("Okay, won't ask again in this chat for a week.");
}

// ---- attachments ----
// Chat uploads EAGERLY, the moment a file is attached: send() posts the
// uploaded `{file_url, file_name}` records straight through to the backend, so
// `pendingFiles` must keep exactly that wire shape. <Composer> renders from
// display-objects instead, so adapt here rather than reshaping the payload.
// The in-flight "Uploading…" pill is just one more entry.
const composerAttachments = computed(() => {
	const chips = pendingFiles.value.map((f, i) => ({
		key: i,
		file_name: f.file_name,
		// Only images get a thumbnail; everything else renders as a 📎 chip.
		preview_url: isImageFile(f) ? f.file_url : "",
		// Every uploaded file carries its url so a click opens the preview
		// dialog (images enlarge, PDFs/others render in-app). In-flight and
		// failed entries below deliberately omit it - they are not previewable.
		file_url: f.file_url,
		removable: true,
	}));
	// One in-flight pill PER file being uploaded, named, so a slow attach shows
	// which file the wait belongs to instead of one anonymous "Uploading…" for a
	// whole multi-file pick.
	// Scoped to this conversation for the same reason the upload result is: an
	// upload still running in the chat the user just left must not show its
	// spinner in the one they opened.
	for (const u of uploadingFiles.value)
		if (u.conv === currentId.value)
			chips.push({ key: `up:${u.id}`, uploading: true, file_name: u.name });
	// Failures are shown, never swallowed. Indexed AFTER pendingFiles so the
	// remove-attachment index the composer emits still addresses the right list
	// (see removeAttachment).
	for (const f of failedUploads.value)
		chips.push({
			key: `fail:${f.id}`,
			failed: true,
			file_name: f.name,
			error: f.error,
			removable: true,
		});
	return chips;
});
// Shared upload path for the file picker, clipboard paste, and drag-and-drop.
// The picker and drag-drop now live inside <Composer>, which hands us the raw
// File[] via @files-added and never uploads anything itself.
async function uploadFiles(list) {
	const files = Array.from(list || []);
	if (!files.length) return;
	if (busy.value) {
		notify("Files cannot be added while a reply is running.", { type: "info" });
		return;
	}
	// Uploads run CONCURRENTLY now. The old loop awaited each file in turn, so
	// picking five made the fifth wait on the four before it with a single
	// anonymous pill for the whole batch.
	await Promise.all(files.map((f) => uploadOne(f)));
	composerRef.value?.focusInput();
}
// The ONE upload path: file picker, drag-drop and clipboard paste all land here,
// so a fix (the spinner, the failure pill, the size pre-check) applies to every
// attach type rather than only the one that was reported. Never throws.
async function uploadOne(file) {
	const name = (file && file.name) || "file";
	// Identity of the actual bytes, not just the name: re-picking the SAME file
	// while its first upload is still running must not start a second one. A
	// 3-minute voice memo takes long enough that an impatient re-click is the
	// normal reaction, and each click used to queue another full upload - which
	// is how one recording ended up attached five times.
	const key = `${name}|${file && file.size}|${file && file.lastModified}`;
	if (_inflightKeys.has(key)) {
		notify(`${name} is already uploading`, { type: "info" });
		return;
	}
	_inflightKeys.add(key);
	const id = ++_uploadSeq;
	// The conversation this attachment BELONGS to, captured before the await.
	const forConv = currentId.value;
	uploadingFiles.value = [...uploadingFiles.value, { id, name, conv: forConv }];
	try {
		// Pre-flight the size so an oversize file fails with a sentence the user
		// can act on, rather than a bare HTTP 413 from the server.
		if (MAX_UPLOAD_BYTES && file && file.size > MAX_UPLOAD_BYTES) {
			throw new Error(`larger than the ${Math.floor(MAX_UPLOAD_BYTES / 1048576)} MB limit`);
		}
		const rec = await api.uploadFile(file);
		// Freshness guard. Without it a slow upload started in one chat resolves
		// AFTER the user has opened another and pushes itself into that chat's
		// tray - so a brand-new chat opened mid-upload silently inherited the
		// previous conversation's attachment. resetRunState() clears the tray on
		// leave; an in-flight upload has to respect the same boundary.
		if (currentId.value !== forConv) return;
		pendingFiles.value = [...pendingFiles.value, rec];
	} catch (err) {
		// Previously an empty catch: the file silently never appeared, which read
		// as "the picker is broken" for anything the server refused (an oversize
		// recording, a blocked extension, an expired session). Show it instead.
		const why = uploadErrorCopy(err);
		if (currentId.value === forConv) {
			failedUploads.value = [...failedUploads.value, { id, name, error: why }];
			notify(`Couldn't attach ${name}. ${why}`, { type: "error" });
		}
	} finally {
		_inflightKeys.delete(key);
		uploadingFiles.value = uploadingFiles.value.filter((u) => u.id !== id);
	}
}
// Transient hint shown when the clipboard holds only a file PATH, not the image
// bytes (e.g. copying an image FILE from a file manager - the OS exposes only
// the path and browsers can't read the bytes from it).
const pasteHint = ref("");
let _pasteHintTimer = null;
function flashPasteHint() {
	pasteHint.value =
		"That copied the file's path, not the image. Use the 📎 button, or copy the image itself (e.g. a screenshot) and paste again.";
	if (_pasteHintTimer) clearTimeout(_pasteHintTimer);
	_pasteHintTimer = setTimeout(() => {
		pasteHint.value = "";
	}, 6000);
}
// Paste an image straight from the clipboard (screenshot / copied image) →
// upload it as an attachment, the same path as the file picker. Plain-text
// pastes are left untouched (we only preventDefault when an image is present).
async function onPaste(e) {
	const cd = e.clipboardData;
	if (!cd) return;
	const imgs = [];
	// Some browsers populate .files for a copied file; screenshots / "Copy image"
	// land in .items. Check both, .files first.
	for (const f of cd.files || []) {
		if ((f.type || "").startsWith("image/")) imgs.push(f);
	}
	if (!imgs.length) {
		for (const it of cd.items || []) {
			if (it.kind === "file" && (it.type || "").startsWith("image/")) {
				const f = it.getAsFile();
				if (f) imgs.push(f);
			}
		}
	}
	if (!imgs.length) {
		// No image bytes. If the clipboard is just a local image-file PATH/URI
		// (file-manager copy), don't dump the raw path into the box - hint the
		// user to the right method instead. Otherwise let normal text paste run.
		const text =
			(cd.getData && (cd.getData("text/uri-list") || cd.getData("text/plain"))) || "";
		if (/^\s*(file:\/\/|\/|[a-z]:\\).*\.(png|jpe?g|gif|webp|bmp|svg)\s*$/i.test(text)) {
			e.preventDefault();
			flashPasteHint();
		}
		return;
	}
	e.preventDefault();
	// Same uploader as the picker and drag-drop, so pasted images get the named
	// spinner and the failure pill too.
	await uploadFiles(
		imgs.map((f, i) => {
			const ext = ((f.type || "image/png").split("/")[1] || "png").split("+")[0];
			// Clipboard images come in unnamed (or all "image.png"); give each a
			// unique, descriptive name so the upload + dedup behave.
			return new File([f], `pasted-${Date.now()}-${i}.${ext}`, {
				type: f.type || "image/png",
			});
		})
	);
}
// The composer emits ONE index across the whole chip list, which is
// pendingFiles, then the in-flight pills, then the failures. Only real
// attachments and failures are removable, so map the index onto whichever list
// owns it. Getting this wrong silently removed the wrong attachment.
function removeAttachment(i) {
	if (i < pendingFiles.value.length) return removeFile(i);
	// Count the pills actually RENDERED, not every in-flight upload: the tray
	// hides uploads belonging to another conversation, so using the full length
	// here would shift the failure index and remove the wrong chip.
	const visibleUploading = uploadingFiles.value.filter((u) => u.conv === currentId.value).length;
	const failedAt = i - pendingFiles.value.length - visibleUploading;
	if (failedAt >= 0 && failedAt < failedUploads.value.length)
		failedUploads.value = failedUploads.value.filter((_, idx) => idx !== failedAt);
}
function removeFile(i) {
	pendingFiles.value = pendingFiles.value.filter((_, idx) => idx !== i);
}
function isImageFile(f) {
	return /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test((f && (f.file_name || f.file_url)) || "");
}

// Composer file preview: a pending (not-yet-sent) attachment the user clicks to
// view. Reuses the shared FilePreview dialog (image/pdf/sheet/text/download); it
// fetches over the session cookie so the private File just works. Sent-message
// attachments open the artifact panel instead (openArtifact), by design.
const userFilePreviewOpen = ref(false);
const userFilePreview = ref({ file_url: "", file_name: "" });
function openUserFile(a) {
	if (!a || !a.file_url) return;
	userFilePreview.value = { file_url: a.file_url, file_name: a.file_name || "" };
	userFilePreviewOpen.value = true;
}

// ---- connector focus pill (composer control) ----
// Persistence is a lightweight per-conversation localStorage entry (soft
// version — MCP_CONNECTORS_PLAN.md's hard-scoping follow-up can move this
// server-side later). Storage is the source of truth; `connectorFocus` is
// just today's on-screen reflection of it, reloaded by loadConversation()
// exactly like modelOverride/thinkingOverride reload from the server.
function _connectorFocusStorageKey(id) {
	return `jarvis-connector-focus:${id}`;
}
function _loadConnectorFocusFor(id) {
	if (!id) return null;
	try {
		const raw = localStorage.getItem(_connectorFocusStorageKey(id));
		return raw ? JSON.parse(raw) : null;
	} catch (e) {
		return null;
	}
}
function _saveConnectorFocusFor(id, row) {
	if (!id) return;
	try {
		if (row) localStorage.setItem(_connectorFocusStorageKey(id), JSON.stringify(row));
		else localStorage.removeItem(_connectorFocusStorageKey(id));
	} catch (e) {}
}
// Called from the "+" menu's connector list (a row) and from the focus pill's × (null).
function setConnectorFocus(row) {
	connectorFocus.value = row
		? { key: row.key, label: row.label, preset: row.preset || "" }
		: null;
	_saveConnectorFocusFor(currentId.value, connectorFocus.value);
}
// Enabled connectors (shared + mine) usable by THIS user right now - an OAuth
// row they haven't signed in to isn't usable yet even though it's `enabled`
// for the workspace - fetched once per component lifetime (onMounted below,
// so the toolbar button's own visibility is known before the composer first
// paints); the picker re-invokes this too but the `connectorFocusLoaded`
// guard makes every call after the first a no-op.
async function loadConnectorFocusOptions() {
	if (connectorFocusLoaded.value) return;
	try {
		const res = await api.listConnectors();
		connectorFocusLoaded.value = true;
		connectorFocusOptions.value = [...(res?.shared || []), ...(res?.mine || [])].filter(
			(r) => r.enabled && (r.auth_method !== "OAuth" || r.oauth_connected)
		);
	} catch (e) {
		// Best-effort: the picker just shows its empty state.
		connectorFocusOptions.value = [];
	}
}
// The "+" menu opened: fresh skills and connected apps on every open, so one added a
// moment ago in Settings shows without a reload (the mount-time prefetch only decides
// the first paint).
function onPlusMenuOpen() {
	mention.value = { ...mention.value, open: false };
	loadCustomSkills();
	connectorFocusLoaded.value = false;
	loadConnectorFocusOptions();
}
// The connector list's "Browse connectors" row (both the populated and empty states). Uses
// store.openSettings, not the local settingsTab ref: settingsTab only
// drives ChatView's own macroruns-poll gate, it is not wired to the
// hoisted SettingsDialog (which reads store.settingsSection, written by
// this same call other ChatView buttons already use - see the AI models
// button above). The second openSettings arg is a one-shot intent
// (stores/shell.js) that ConnectorsPane reads on mount to jump straight
// into adding one.
function browseConnectors() {
	store.openSettings("connectors", { browse: true });
}

// ---- mentions (@ agent·user, / doctype·tool) ----
let _mentionSeq = 0;
// The agents this agent may ask, read once per agent, not per keystroke.
let _teammates = { agent: "", list: null };
function teammatesOf(agent) {
	if (!agent) return [];
	if (_teammates.agent !== agent) {
		const list = listTeammates(agent)
			.then((r) => r?.agents || [])
			.catch(() => {
				_teammates = { agent: "", list: null }; // the next "@" tries again
				return [];
			});
		_teammates = { agent, list };
	}
	return _teammates.list;
}
function onInput() {
	gotoCd.cancel("typing"); // the user is writing: the hand-off must not take the page away
	histIdx.value = null; // typing exits prompt-history navigation
	const el = composerRef.value?.el;
	if (!el) return;
	const caret = el.selectionStart;
	const m = input.value.slice(0, caret).match(/(?:^|\s)([@/])([\w-]*)$/);
	if (!m) {
		mention.value = { ...mention.value, open: false };
		return;
	}
	const type = m[1];
	const query = m[2];
	mention.value = {
		open: true,
		type,
		query,
		start: caret - query.length - 1,
		items: mention.value.items,
		index: 0,
	};
	queryMentions(type, query);
}
async function queryMentions(type, query) {
	const seq = ++_mentionSeq;
	let items = [];
	try {
		if (type === "@") {
			const [teammates, users] = await Promise.all([
				teammatesOf(agentMode.value ? agentThread.agentRow : ""),
				api.searchLink("User", query).catch(() => []),
			]);
			items = atItems(teammates, users, query);
		} else {
			const q = query.toLowerCase();
			// Customer's own skills first (the "/" command, Claude-style).
			const skills = customSkills.value
				.filter((s) => s.enabled && (s.skill_name || "").includes(q))
				.map(skillItem);
			const tools = jarvisTools.value
				.filter((t) => (typeof t === "string" ? t : t.name).includes(q))
				.map(toolItem);
			const r = await api.searchLink("DocType", query);
			const dts = (r || []).map(doctypeItem);
			items = [...skills, ...tools, ...dts].slice(0, 8);
		}
	} catch (e) {
		items = [];
	}
	if (seq !== _mentionSeq) return;
	mention.value = { ...mention.value, items, index: 0 };
}
function applyMention(item) {
	if (!item) return;
	const el = composerRef.value?.el;
	const caret = el ? el.selectionStart : input.value.length;
	const before = input.value.slice(0, mention.value.start);
	const token = mention.value.type + item.value + " ";
	input.value = before + token + input.value.slice(caret);
	mention.value = { ...mention.value, open: false };
	nextTick(() => {
		if (el) {
			const pos = (before + token).length;
			el.focus();
			el.setSelectionRange(pos, pos);
		}
	});
}

// Resync from durable state after any gap in the socket stream. Socketio
// has no replay: events published while disconnected or hidden are gone,
// so on every (re)connect and on tab-wake we refetch instead of trusting
// the stream. loadConversation already reconciles messages, restores the
// spinner from streaming flags (freshness-guarded), and drops stale
// responses.
let _lastResync = 0;
function onResync() {
	if (booting.value || !currentId.value) return;
	const now = Date.now();
	if (now - _lastResync < 2000) return; // connect + visibility often co-fire
	_lastResync = now;
	store.loadConversations();
	// Swallow a load failure for a conversation deleted mid-session: the
	// store.conversations watcher above handles resetting a vanished persisted
	// chat; here we just avoid an unhandled rejection on the dead id.
	loadConversation(currentId.value).catch(() => {});
}
// A busy chat that heard nothing from its run for SILENT_RUN_RESYNC_MS (#590): a dropped
// socket or a workspace that stopped responding leaves no terminal event, and the
// spinner and Stop button used to stay up until a reload. Re-read the chat (which
// resumes a live reply) and the workspace's availability; stop spinning only when the
// server has nothing running or queued for this chat. Once per silent stretch.
watch(busy, (b) => {
	if (b) noteRunSignal();
	else if (heldMessage.value) nextTick(flushHeld);
});
watch(currentId, () => (heldMessage.value = null));
let _silentCheck = false;
async function checkSilentRun() {
	const view = captureChatView();
	const id = view.conversation;
	if (!id || booting.value || _silentCheck || !isSilentRun(busy.value, _lastRunSignalAt)) return;
	_silentCheck = true;
	noteRunSignal();
	try {
		forgetReady();
		isContainerUnavailable()
			.then((v) => {
				if (chatViewIsCurrent(view)) containerUnavailable.value = v;
			})
			.catch(() => {});
		await loadConversation(id);
		if (!chatViewIsCurrent(view)) return;
		const r = await api.getActiveTurn(id);
		if (!chatViewIsCurrent(view)) return;
		const preStream = (r && r.ok && r.active) || null;
		if (shouldStopSpinning({ busy: busy.value, resumed: _lastLoadResumed, preStream }))
			clearStreamingActivity();
	} catch (e) {
		// best-effort: the next silent stretch tries again
	} finally {
		_silentCheck = false;
	}
}
function onVisibility() {
	// A hand-off countdown only runs while the tab can be seen.
	if (document.visibilityState === "visible") gotoCd.resume(PAUSE.HIDDEN);
	else gotoCd.pause(PAUSE.HIDDEN);
	if (document.visibilityState === "visible") onResync();
	// Going to the background stops requestAnimationFrame, so anything mid-reveal
	// would sit frozen until the user came back. Snap it instead.
	//
	// review C3: not a terminal — the turn (and its candidate) is still live,
	// nothing here clears liveCandidate or currentRunId. A candidate whose
	// target is still "" just shows blank for the tab-hidden duration; the
	// run's own events keep arriving and its eventual real terminal (already
	// fixed above) snaps the candidate in properly. onResync above also
	// re-fetches on return-to-visible, which self-heals sooner in practice.
	else flushReveal();
}

// ---- shell contract (§3.7): New Chat requests, external navigation and
// external deletes now arrive from outside the component. ----
// D10 — the shell sets pendingNewChat; consume + clear it here. During boot
// the flag is only marked (onMounted starts on the empty state instead of
// restoring the last conversation).
let _consumedNewChat = false;
watch(
	() => store.pendingNewChat,
	(v) => {
		if (!v) return;
		store.pendingNewChat = false;
		_consumedNewChat = true;
		if (!booting.value) newChat();
	},
	{ immediate: true }
);
// Sidebar rows navigate via /c/:id — selection now happens outside the
// component, so follow the route param.
watch(
	() => route.params.id,
	(id) => {
		if (id && id !== currentId.value) selectConversation(id);
	}
);
// An agent thread's New agent hands off to the root chat ("/") with a prefilled setup message.
// "/" and "/c/:id" share this component, so no mount runs: start the fresh chat here, which also
// clears the agent state, and send the message the way the mount path does.
watch(
	() => [route.name, route.params.id, pendingChatPrefill.value],
	async ([name, id, prefill]) => {
		if (name !== "Chat" || id || !prefill?.text || booting.value) return;
		takeChatPrefill();
		await newChat();
		input.value = prefill.text;
		_prefillSendRevision++;
		_prefillSendContext = prefill.context || null;
		await nextTick();
		if (prefill.autoSend) await send();
	}
);
// External archive (deleted from the sidebar): fall back to the empty
// new-chat state when the open conversation disappears from the list. Only one
// the list HAD: a chat it never lists (a macro run's, opened from the Runs page)
// is not one that vanished.
watch(
	() => store.conversations,
	(list, previous) => {
		if (booting.value || !currentId.value) return;
		if (!(previous || []).some((c) => c.name === currentId.value)) return;
		// A fresh/unsent chat is intentionally hidden from the list — "hidden" is
		// not "deleted", so don't reset it out from under the user. This covers an
		// empty draft (no messages) AND the first send in flight (only optimistic
		// `tmp-` rows exist, no persisted row in the list yet). Only fall back when
		// a conversation that HAS persisted content vanished (archived/reaped).
		if (sending.value || messages.value.every((m) => String(m.name).startsWith("tmp-")))
			return;
		if (!list.some((c) => c.name === currentId.value)) {
			currentId.value = null;
			resetAutoModeFor(true);
			messages.value = [];
			// loadConversation never runs on this path — the next send adopts the
			// server id directly and the route watcher no-ops because currentId
			// already equals it — so a builder origin left here would follow the
			// user onto the next, ordinary chat.
			originPage.value = "";
			originOf.value = "";
			resetRunState();
			if (route.params.id) router.replace({ name: "Chat" });
		}
	}
);

useConversationActivity({
	store,
	currentId,
	recovering,
	queuedTurn,
	sending,
	waiting,
	stoppedRunId,
	stoppedMsgIds,
	currentMsgId,
});

onMounted(async () => {
	// Latency plan, Phase 1.3: bootstrap calls run concurrently and are
	// awaited in order below. (The onboarding gate moved to AppShell, D11;
	// legacy #hash deep-links moved to the router, §9.)
	const uiP = api.getChatUiSettings().catch(() => null);
	const convsP = store.loadConversations().catch(() => {});
	// Billing banner rides the memoized readiness verdict already fetched for
	// this page load - no extra round-trip. Never blocks the mount.
	replacedNoticeOf()
		.then((n) => (replacedNotice.value = n || {}))
		.catch(() => {});
	copyNoticeOf()
		.then((n) => (copyNotice.value = n || null))
		.catch(() => {});
	billingNoticeOf()
		.then((n) => {
			billingNotice.value = n || {};
		})
		.catch(() => {});
	socket?.on("jarvis:event", onEvent);
	socket?.on("jarvis:event", onFileboxWaitEvent);
	socket?.on("jarvis:llm_switch", onLlmSwitch);
	socket?.on("connect", onResync);
	socket?.on("report_generated", onReportGenerated);
	// A new agent finished syncing: the chat's loader asks for its warm-up now, not at its next tick.
	socket?.on("jarvis_user_agent_synced", warmup.nudge);
	document.addEventListener("visibilitychange", onVisibility);
	// Auto-heal (layered design, phase 1): window `focus` closes the gap visibility
	// misses (OS focus returning to an already-visible tab, e.g. multi-monitor). Routes
	// through the same 2s-debounced onResync wake, so a focus+visibility co-fire = one
	// resync. Card-agnostic (never gated on a known pending card) so it recovers a card
	// the client doesn't yet know about.
	window.addEventListener("focus", onResync);
	// Live tool list for the "Tools available" count + /tool autocomplete
	// (best-effort; falls back to the seeded core set on failure).
	// Menu rows ({name, label, help}) first; if that endpoint fails, plain names.
	api.listToolMenu()
		.then((t) => {
			if (!Array.isArray(t) || !t.length) throw new Error("empty tool menu");
			jarvisTools.value = t;
		})
		.catch(() =>
			api
				.listTools()
				.then((t) => {
					if (Array.isArray(t) && t.length) jarvisTools.value = t;
				})
				.catch(() => {})
		);
	// Connector-focus pill's own options, fetched eagerly (not only on first
	// picker open) so the picker already has a row list ready the first time
	// it's opened rather than a flash of "No connected apps yet." while the
	// request is in flight - the pill itself is always shown regardless of
	// this fetch (see the template), same fail-open posture as the flags
	// above: an unreachable backend just leaves the picker's empty state.
	loadConnectorFocusOptions();
	// Billing banner off the boot readiness promise (memoized, already awaited by
	// AppShell). Not awaited here: it must never delay painting the chat.
	checkReady()
		.then((r) => {
			// suspensionNotice (steps.js) now ALSO surfaces container_provisioning's
			// detail (the same drop-the-real-reason bug applied there), but this
			// banner's "Chat is paused" title + Renew CTA is billing-specific - a
			// provisioning stall or an out-of-quota LLM account has nothing to renew
			// via US. Keep it scoped to an actual lapsed subscription; the other
			// reason gets its own honest, CTA-less banner below.
			suspendedNotice.value =
				r && r.reason === "subscription_suspended" ? suspensionNotice(r) : null;
			// Seed the soft workers banner from the same boot verdict. checkReady() is
			// memoized and never re-polls, so this is a ONE-TIME seed only - the banner
			// then self-heals through send()/retry() success, never through a re-check.
			workersWarnShown.value = !!(r && r.worker_warning);
		})
		.catch(() => {});
	// Same boot promise, the container_provisioning half: readinessDetailOf reads the
	// admin's own explanation straight off account.py's is_ready_for_chat. Never
	// awaited, never blocks the mount - a slow or unreachable admin just leaves this
	// blank, same fail-open posture as the rest of readiness.js.
	readinessDetailOf()
		.then((detail) => {
			notReadyNotice.value = detail;
		})
		.catch(() => {});
	// ...and the container_unavailable half (jarvis#885): same fail-open posture,
	// an unreachable backend just leaves the outage banner off. Rides the same
	// memoized verdict as notReadyNotice above, so still no extra round trip -
	// only WHICH banner title wins depends on this flag.
	isContainerUnavailable()
		.then((v) => {
			containerUnavailable.value = v;
		})
		.catch(() => {});
	// ...and the network_check_required half: same fail-open posture.
	needsNetworkCheck()
		.then((v) => {
			networkCheckRequired.value = v;
		})
		.catch(() => {});
	// ...and the llm_credentials half of the same boot promise. Same fail-open
	// posture: an unreachable backend leaves this false and chat behaves as before,
	// because wrongly disabling a working composer is worse than a failed send.
	needsLlmConnection()
		.then((v) => {
			noAiConnected.value = v;
		})
		.catch(() => {});
	// ...and the llm_applying half (jarvis C2): same fail-open posture, an
	// unreachable backend just leaves the quiet banner off.
	isLlmApplying()
		.then((v) => {
			llmApplying.value = v;
		})
		.catch(() => {});
	// ...and the llm_apply_stuck half (jarvis#825): same fail-open posture, an
	// unreachable backend just leaves the stuck banner off. Rides the same memoized
	// verdict as the two flags above, so still no extra round trip.
	isLlmApplyStuck()
		.then((v) => {
			llmApplyStuck.value = v;
		})
		.catch(() => {});
	// ...and the expired chat sign-in (jarvis.subscription_health): one shared, realtime-refreshed
	// reading. Same fail-open posture: an unreachable backend just leaves the banner off.
	loadSubscriptionNotice();
	unwatchSubscriptionNotice = watchSubscriptionNotice(socket);
	document.addEventListener("pointerdown", onDocClick);
	window.addEventListener("keydown", onGlobalKey);
	// Never-lost guard: warn on tab close/reload while any dictated clip is
	// un-transcribed (armed/disarmed dynamically by _voiceHasUnfinished()).
	window.addEventListener("beforeunload", _beforeUnloadVoice);
	_thinkTimer = setInterval(() => {
		// A queued turn is not busy (waiting is false) but its loader row still turns words.
		thinkTick.value = busy.value || queuedTurn.value ? thinkTick.value + 1 : 0;
		if (busy.value) nowMs.value = Date.now();
		checkSilentRun();
	}, 1000);
	// "Discuss in chat" hand-off (Review tab → chatPrefill stash). Take the
	// stash on EVERY mount — a stale prompt must never survive to pop into the
	// composer on a later, unrelated visit — but only act on it when landing
	// on the chat home (no /c/:id param).
	const prefill = takeChatPrefill();
	const applyPrefill = !route.params.id && !!(prefill && prefill.text);
	// ONE try/finally spans the whole boot so nothing can leave `booting` (and the composer) stuck.
	try {
		ui.value = (await bootStep(uiP)) || {};
		// Reconcile the persona pill with the server's current value, so a persona
		// switched on another device shows up here too. Adopt only, never a write
		// (persist:false), since this is us catching up to the server, not a change.
		if (ui.value.preferred_persona !== undefined) {
			store.setPreferredPersona(ui.value.preferred_persona, { persist: false });
		}
		// Offer recovery of any recording a prior session left un-transcribed (a tab
		// crash / accidental reload) — only when dictation is actually enabled.
		// _ensureVoiceSession FIRST: it mints _voiceSessionId, which is what excludes
		// THIS tab's own fragments from the offer. Deferring it to the first startMic
		// left the id null at load, so the exclusion never applied and the banner
		// could offer — then adopt or discard — this tab's own live take.
		if (ui.value && ui.value.stt_enabled && micRec.supported) {
			_ensureVoiceSession();
			_loadRecovery();
		}
		// Load custom skills so the "/" composer menu can offer them.
		loadCustomSkills();
		await bootStep(convsP);
		if (applyPrefill) {
			// The prompt must land as the FIRST message of a FRESH conversation.
			// Restoring the last conversation here would both wipe the composer
			// (the async restore races the prefill) and risk sending a drafted
			// governance prompt into an unrelated thread's context.
			_consumedNewChat = false; // newChat() below satisfies a pending request too
			await bootStep(newChat());
		} else if (route.query.new) {
			// Desk FAB deep-link (jarvis_widget.bundle.js -> config.mjs NEW_CHAT_URL):
			// ?new=1 means start a fresh conversation instead of restoring the last
			// one. Strip the query so a refresh doesn't force ANOTHER new chat.
			router.replace({ name: "Chat" });
			_consumedNewChat = false; // newChat() below satisfies a pending request too
			await bootStep(newChat());
		} else if (_consumedNewChat) {
			// New Chat was requested from another route while we booted —
			// start on a fresh empty conversation instead of restoring.
			_consumedNewChat = false;
			await bootStep(newChat());
		} else {
			// Restore the chat the user was last on (survives refresh + duplicated
			// tab) before falling back to the first sidebar entry, so a starred
			// chat sorting to the top never hijacks navigation away from your
			// current chat.
			let _stored = null;
			try {
				_stored = localStorage.getItem("jarvis-last-conv");
			} catch (e) {}
			const _storedValid = _stored && store.conversations.some((c) => c.name === _stored);
			const first =
				route.params.id || (_storedValid ? _stored : null) || store.conversations[0]?.name;
			if (first) {
				currentId.value = first;
				try {
					await bootStep(loadConversation(first));
					// The root chat never lands in an agent thread (a stored id from an
					// earlier visit): drop it and fall back to a normal chat or a new one.
					if (isRootAgentThread(route.name, first)) {
						try {
							localStorage.removeItem("jarvis-last-conv");
						} catch (_e) {}
						const alt = store.conversations.find((c) => c.name !== first)?.name;
						if (alt) {
							currentId.value = alt;
							await bootStep(loadConversation(alt));
						} else {
							await bootStep(newChat());
						}
					}
				} catch (e) {
					// The URL/stored conversation is gone (a reaped empty, a cleared or
					// externally-deleted chat) — don't let the unhandled rejection abort
					// the rest of boot. Drop cleanly to the welcome state and forget the
					// dead id. newChat() now mints /c/:id URLs whose empty targets are
					// hard-deleted after EMPTY_GRACE_DAYS, so a stale bookmark is routine.
					resetAutoModeFor(true);
					currentId.value = null;
					messages.value = [];
					originPage.value = "";
					originOf.value = "";
					try {
						localStorage.removeItem("jarvis-last-conv");
					} catch (_e) {}
					if (route.params.id) router.replace({ name: "Chat" });
				}
			}
		}
	} finally {
		booting.value = false; // reveal welcome/thread only after the first load
	}
	if (_bootTimedOut) {
		// Recoverable, not a dead end: the composer is live again and whatever was still loading
		// fills in when (if) it arrives; a reload retries the whole boot.
		notify(
			"Chat is taking longer than usual to load. You can keep typing, or reload to try again.",
			{
				type: "error",
				duration: 10000,
			}
		);
	}
	// The thread (and its chart skeletons) only enter the DOM now that booting is
	// false — loadConversation's earlier processMermaid pass ran against an empty
	// thread, so render the charts here once they're actually mounted.
	await nextTick();
	processMermaid();
	// After boot, never during it: probeGreeting only reads state (it never
	// creates anything), but the banner should draw only once the restored
	// conversation/welcome screen above has settled.
	probeGreeting();
	// Apply the "Discuss in chat" prefill now that booting is false and the
	// composer is mounted: drop the drafted prompt into the fresh conversation
	// started above and, per the hand-off contract, send it as the user's
	// first message (send() with no arg reads input.value — the main-composer
	// path).
	if (applyPrefill) {
		input.value = prefill.text;
		_prefillSendRevision++;
		_prefillSendContext = prefill.context || null; // rides send()'s context arg
		await nextTick();
		if (prefill.autoSend) await send();
	}
	composerRef.value?.focusInput();
});
onBeforeUnmount(() => {
	_recoveryViewActive = false;
	_recoveryRefreshEpoch++;
	// review C3: the component itself is being torn down (route navigation
	// away, app close) — nothing here is visible to blank.
	flushReveal(); // cancels the frame loop and leaves every row whole
	socket?.off("jarvis:event", onEvent);
	socket?.off("jarvis:event", onFileboxWaitEvent);
	socket?.off("jarvis:llm_switch", onLlmSwitch);
	socket?.off("connect", onResync);
	socket?.off("report_generated", onReportGenerated);
	socket?.off("jarvis_user_agent_synced", warmup.nudge);
	clearInterval(_reportPoll);
	unwatchSubscriptionNotice();
	document.removeEventListener("visibilitychange", onVisibility);
	window.removeEventListener("focus", onResync);
	document.removeEventListener("pointerdown", onDocClick);
	window.removeEventListener("keydown", onGlobalKey);
	clearInterval(_thinkTimer);
	// Release the mic — navigating to another route mid-take must not leave the
	// track hot (and its duration interval ticking) behind the dead view. dispose() is
	// synchronous and also disowns a getUserMedia still awaiting the permission grant, so
	// a grant that resolves after unmount stops its tracks instead of leaking (finding 2).
	micRec?.dispose();
	// Stop the store from poking a dead composer with a late transcription; drop the
	// unload guard. The IndexedDB mirror is left intact so a reload can still recover
	// anything un-transcribed (the route guard already warned the user).
	window.removeEventListener("beforeunload", _beforeUnloadVoice);
	voiceStore?.dispose();
	if (_voiceWaitTimer) clearInterval(_voiceWaitTimer);
	if (_recoveryRecheck) clearTimeout(_recoveryRecheck);
	if (nudge.value && (nudge.value.mode === "recording" || nudge.value.mode === "transcribing"))
		nudgeRec?.cancel();
	// ChatView is the sole writer of streamingConvId (§4 contract) and its
	// socket handlers detach above — nothing can clear the flag once we're
	// gone, so navigating off mid-stream would leave the sidebar dot pulsing
	// forever. Remount reconciles from fetched state in loadConversation.
	store.streamingConvId = null;
});
// Chat-surface keyboard handling (Esc closes overlays). Ctrl+Shift+O and
// Ctrl+B are owned by the shell now (AppShell → useShortcuts, §3.1).
function onGlobalKey(e) {
	// Esc cancels a running hand-off countdown, when nothing else consumed it (the machine is
	// asked too: a stale mirror must never swallow Esc): a dialog's
	// own Esc closes the dialog and the countdown keeps running. No preventDefault, and the
	// return keeps the mic / artifact branches below untouched.
	if (
		e.key === "Escape" &&
		gotoCdState.value &&
		gotoCd.state() &&
		!e.defaultPrevented &&
		!e.isComposing &&
		!store.settingsOpen &&
		!modalIsOpen(document)
	) {
		stayInChat(gotoCardHasFocus(), "esc");
		return;
	}
	if (e.defaultPrevented) return;
	// The shell SettingsDialog is a foreground modal with its OWN Escape handler
	// on the same window target; stopPropagation can't suppress a sibling
	// listener here, so bail out entirely while it's open — otherwise this chain
	// would ALSO close an artifact panel behind it on a single Escape.
	if (store.settingsOpen) return;
	// A confirm dialog, when open, swallows Escape itself (ConfirmDialog listens in
	// capture phase and stops propagation), so this chain never sees Escape while
	// one is up — no branch for it here.
	if (e.key === "Escape" && micState.value === "recording") {
		cancelMic();
	} else if (e.key === "Escape" && nudge.value && nudge.value.mode === "recording") {
		cancelNudgeMic();
	} else if (e.key === "Escape" && artifact.value) {
		closeArtifact();
	}
}

// ---- Publish chat context to the shell settings dialog ---------------------
// The settings dialog now lives at the shell (components/shell/SettingsDialog.vue)
// and its panes read the current conversation's live stats from the store WHILE
// ChatView is mounted; on non-chat routes ChatView is gone and chatContext is
// null, so those panes degrade to —/empty exactly as before.
watchEffect(() => {
	store.setChatContext({
		conversationId: currentId.value,
		sessionStats: {
			msgCount: msgCount.value,
			userMsgCount: userMsgCount.value,
			assistantMsgCount: assistantMsgCount.value,
			avgTokensPerMsg: avgTokensPerMsg.value,
			convCount: convCount.value,
			starredCount: starredCount.value,
			toolCount: toolCount.value,
		},
	});
});
onMounted(() => {
	// Actions with chat side-effects the panes invoke when a chat is active.
	store.registerSettingsActions({ clearAllHistory });
});
onUnmounted(() => {
	store.setChatContext(null);
	store.clearSettingsActions();
});
</script>

<style scoped>
/* The brand mark is now <JarvisMark> everywhere on this surface (hero, assistant
   avatars, proactive toast; the hero and avatars through <HolidayMark>, which draws
   a JarvisMark and adds the holiday item on top), so it carries its own gradient in
   BOTH themes.
   Deleted with this comment: a `.jv-dark .jv-logo, .jv-dark .jv-toast-ic` rule
   that force-painted the gradient with !important in dark only. It existed
   because those chips were `background: var(--cta)` — near-black in light, and
   near-WHITE in dark, which would have put a white star on a white chip. So the
   mark was near-black in light and gradient in dark: the same logo in two
   colours, and a third (flat bg-blue-500) in NotifyToaster. One mark, one
   gradient, no !important. */
/* The Send button's rules (.jv-sendbtn + the jv-send-pop keyframe) moved to
   components/chat/Composer.vue with the button itself. `.jv-iconbtn` below did
   NOT move — it is still worn by this view's header buttons and by the
   mic/attach/wiki/nudge buttons it slots back into the Composer, which carry
   THIS component's scope id. Composer keeps its own copy for its default
   attach button. */
.jv-menuitem-danger {
	color: var(--red);
}
.jv-menuitem-danger svg {
	color: var(--red);
}
.jv-menuitem-danger:hover {
	background: var(--red-bg);
}
/* buttons invert to black/white on hover (theme-adaptive: black on light,
   white on dark) — var(--text)/var(--surface) flip, with an svg-stroke
   override so the icon stays visible on the inverted background.

   MUST STAY IN SYNC with the identical copy in
   `components/chat/Composer.vue` (which styles that component's own default
   attach button; slot content sent back into it carries THIS scope id, so
   Composer's copy can't reach chat's mic/attach/wiki buttons). A third,
   DELIBERATELY DIFFERENT `.jv-iconbtn` lives globally in
   `assets/settings.css` — a quiet ghost hover for the settings dialog; do not
   unify it with these. Hoisting these two into a shared sheet was evaluated
   and rejected: unscoped, their `!important` would beat settings.css's
   un-!important hover and restyle SettingsDialog's close button. Same applies
   to the `:focus-visible` and `.jv-dark` copies further down this file. */
.jv-iconbtn:hover {
	background: var(--text) !important;
	color: var(--surface) !important;
}
.jv-iconbtn:hover svg {
	stroke: var(--surface) !important;
}
.jv-ctxbtn:hover {
	background: var(--surface-2);
}
.jv-retry {
	margin-top: 10px;
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 6px 12px;
	background: var(--red);
	color: #fff;
	border: none;
	border-radius: 7px;
	font-family: inherit;
	font-size: 12px;
	font-weight: 550;
	cursor: pointer;
}
.jv-retry + .jv-retry {
	margin-left: 8px;
}
.jv-retry:hover {
	filter: brightness(0.94);
}
.jv-modelpill:hover {
	background: var(--text) !important;
	border-color: var(--text) !important;
}
.jv-modelpill:hover svg {
	stroke: var(--surface) !important;
}
.jv-modelpill:hover span {
	color: var(--surface) !important;
}
.jv-mn-head {
	padding: 6px 9px 2px;
	font-size: 11.5px;
	color: var(--text-3);
}
.jv-menuitem.jv-mn-item {
	flex-direction: column;
	align-items: flex-start;
	justify-content: flex-start;
	text-align: left;
	gap: 1px;
}
.jv-mn-label {
	max-width: 100%;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-mn-help {
	max-width: 100%;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
	font-size: 11.5px;
	color: var(--text-3);
}
.jv-menuitem {
	display: flex;
	align-items: center;
	gap: 9px;
	width: 100%;
	padding: 7px 9px;
	border: none;
	background: transparent;
	border-radius: 7px;
	font-family: inherit;
	font-size: 12.5px;
	color: var(--text);
	cursor: pointer;
	text-align: left;
}
.jv-menuitem:hover,
.jv-menuitem.on {
	background: var(--surface-1);
}
/* "Trigger" marker above the composer while building a trigger (Action menu). */
.jv-trigtag {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	margin-bottom: 8px;
	padding: 4px 6px 4px 9px;
	border: 1px solid var(--cta-bd, var(--border));
	background: var(--cta-bg, var(--surface-1));
	border-radius: 999px;
}
.jv-trigtag svg {
	flex: none;
}
.jv-trigtag-t {
	font-size: 12px;
	font-weight: 600;
	color: var(--cta);
	letter-spacing: 0.01em;
}
.jv-trigtag-x {
	display: flex;
	align-items: center;
	justify-content: center;
	width: 18px;
	height: 18px;
	border: none;
	background: transparent;
	color: var(--text-3);
	border-radius: 50%;
	cursor: pointer;
}
.jv-trigtag-x:hover {
	background: var(--surface-2);
	color: var(--text);
}
/* jump-to-latest arrow: a strip that takes real layout space between the thread
   scroller and .jv-composer-wrap (both flex items of <main>; the scroller is flex: 1,
   so it gets 48px shorter while the strip shows and the composer does not move).
   It used to be an absolute overlay on the composer's top edge, which put it over
   whatever thread row was at the bottom: at 375/320 px it covered an export card's
   Cancel and swallowed the click. Keep it out of the scroller's box: no position,
   no negative margin, no z-index. It lives in this view, NOT inside <Composer>, so
   it and its .jv-sd-* transition stay here. The fade is opacity only: animating
   height would resize the scroller on every frame. */
.jv-jump-strip {
	flex: none;
	height: 48px;
	display: flex;
	align-items: center;
	justify-content: center;
}
.jv-scrolldown {
	width: 38px;
	height: 38px;
	display: flex;
	align-items: center;
	justify-content: center;
	padding: 0;
	border-radius: 50%;
	background: var(--surface);
	color: var(--text-2);
	border: 1px solid var(--border-2);
	box-shadow: 0 6px 20px rgba(20, 20, 30, 0.18);
	cursor: pointer;
	transition: color 0.12s, border-color 0.12s, background 0.12s, transform 0.12s,
		box-shadow 0.12s;
}
.jv-scrolldown:hover {
	color: var(--text);
	border-color: var(--text-3);
	transform: translateY(-2px);
	box-shadow: 0 9px 24px rgba(20, 20, 30, 0.22);
}
.jv-scrolldown:active {
	transform: scale(0.92);
}
.jv-sd-enter-active,
.jv-sd-leave-active {
	transition: opacity 0.18s ease;
}
.jv-sd-enter-from,
.jv-sd-leave-to {
	opacity: 0;
}
/* response metrics (tools · time) */
.jv-skillused {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
	margin-top: 9px;
}
.jv-skillused-chip {
	display: inline-flex;
	align-items: center;
	gap: 5px;
	padding: 2px 9px 2px 7px;
	background: var(--cta-bg);
	border: 1px solid var(--cta);
	border-radius: 20px;
	font-size: 11px;
	font-weight: 600;
	color: var(--cta);
}
.jv-meta {
	display: flex;
	align-items: center;
	gap: 14px;
	margin-top: 0;
	font-size: 11px;
	color: var(--text-3);
}
/* aerele/jarvis#2191: the reply being read keeps its bar (and Stop) in view. */
.jv-msgbtn-on {
	color: var(--cta) !important;
}
:deep(.jv-msgbar:has(.jv-msgbtn-on)) {
	opacity: 1 !important;
}
.jv-readstop {
	position: fixed;
	left: 50%;
	bottom: 132px;
	transform: translateX(-50%);
	z-index: 60;
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 6px 12px;
	font-size: 13px;
	color: var(--text);
	background: var(--surface);
	border: 1px solid var(--border);
	border-radius: 999px;
	box-shadow: 0 4px 16px rgba(0, 0, 0, 0.18);
	cursor: pointer;
}
.jv-metabar {
	display: flex;
	align-items: center;
	flex-wrap: wrap;
	gap: 14px;
}
.jv-metabar:empty {
	display: none;
}
/* Tool activity (agent-style): the per-tool I/O list, mounted in StepsBox's
   #details slot now (T5b); the collapsible strip itself is StepsBox's own
   .jv-steps-* styles (components/chat/StepsBox.vue). */
.jv-tool {
	border: 1px solid var(--border);
	border-radius: 8px;
	background: var(--surface);
	overflow: hidden;
}
/* A saved step in the expanded head, above the tool it led to: the live box's
   done-row look (muted text, tick), not a card. */
.jv-tool-step {
	display: flex;
	align-items: flex-start;
	gap: 8px;
	padding: 3px 10px;
	font-size: 12.5px;
	line-height: 1.5;
	color: var(--text-2);
}
.jv-tool-step svg {
	flex: none;
	margin-top: 3px;
	color: var(--text-3);
}
.jv-tool-head {
	display: flex;
	align-items: center;
	gap: 8px;
	width: 100%;
	padding: 7px 10px;
	background: transparent;
	border: none;
	cursor: pointer;
	font-family: inherit;
	font-size: 12.5px;
	color: var(--text);
	text-align: left;
}
.jv-tool-head:hover {
	background: var(--surface-1);
}
.jv-tool-dot {
	width: 7px;
	height: 7px;
	border-radius: 50%;
	flex: none;
}
.jv-tool-dot.ok {
	background: var(--green);
}
.jv-tool-dot.err {
	background: var(--red);
}
.jv-tool-dot.run {
	background: var(--amber);
	animation: jv-pulse 1s ease-in-out infinite;
}
@keyframes jv-pulse {
	0%,
	100% {
		opacity: 1;
	}
	50% {
		opacity: 0.35;
	}
}
/* dictation mic (composer + nudge card) — red while a take is live */
.jv-micbtn.rec {
	color: var(--red) !important;
}
.jv-micbtn:disabled {
	cursor: default;
}
.jv-mic-live {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	font-size: 11.5px;
	font-weight: 600;
	color: var(--red);
	font-variant-numeric: tabular-nums;
}
.jv-mic-dot {
	width: 8px;
	height: 8px;
	border-radius: 50%;
	background: var(--red);
	animation: jv-pulse 1s ease-in-out infinite;
	flex: none;
}
.jv-mic-cancel {
	display: flex;
	align-items: center;
	justify-content: center;
	width: 22px;
	height: 22px;
	border: none;
	background: transparent;
	border-radius: 6px;
	cursor: pointer;
	color: var(--text-3);
}
.jv-mic-cancel:hover {
	background: var(--surface-2);
	color: var(--text);
}
/* small text action buttons inside voice recovery banner + failed-clip chips */
.jv-voicechip-act {
	border: none;
	background: transparent;
	padding: 1px 4px;
	border-radius: 5px;
	cursor: pointer;
	font-size: 12px;
	font-weight: 600;
	color: var(--cta);
}
.jv-voicechip-act:hover {
	background: rgba(127, 127, 127, 0.16);
}
/* the ONE destructive voice action (Discard) — deliberately quieter than the safe
   Transcribe/Download/Retry beside it, so it never sits at equal visual weight. */
.jv-voicechip-quiet {
	border: none;
	background: transparent;
	padding: 1px 4px;
	border-radius: 5px;
	cursor: pointer;
	font-size: 11px;
	font-weight: 500;
	color: var(--text-3);
}
.jv-voicechip-quiet:hover {
	background: rgba(127, 127, 127, 0.16);
	color: var(--text);
}
/* the nudge card base — shared by the wiki "remember this?" prompt (compact
   variant below) and the business-note greeting banner. */
.jv-nudge {
	display: flex;
	flex-direction: column;
	gap: 8px;
	margin: 0 0 8px;
	padding: 10px 12px;
	background: var(--surface-2);
	border: 1px solid var(--border);
	border-radius: 8px;
	font-size: 13px;
	color: var(--text);
}
/* compact wiki-nudge: one slim row above the composer instead of a stacked card,
   so the "remember this?" prompt barely takes any height. The sub-classes below
   are used only by this variant; the shared head/q/actions/type/x stay for the
   greeting banner. The question rides the input placeholder. */
.jv-nudge.jv-nudge--compact {
	flex-direction: row;
	align-items: center;
	gap: 8px;
	padding: 5px 6px 5px 12px;
	border-radius: 13px;
	outline: none;
	/* Match the composer (Composer.vue root): same soft lift, so the nudge reads as
	   a sibling of the chat input, not a hard-bordered box. */
	box-shadow: 0 2px 12px rgba(0, 0, 0, 0.07);
	transition: border-color 0.12s, box-shadow 0.12s;
	animation: jv-nudge-in 0.32s cubic-bezier(0.22, 0.61, 0.36, 1) both;
}
.jv-nudge.jv-nudge--compact:focus-within {
	/* Keep the border LIGHT on focus (no dark outline on the active field) — the
	   soft lift alone signals focus; the textarea itself has outline: none. */
	border-color: var(--border);
	box-shadow: 0 2px 12px rgba(0, 0, 0, 0.07);
}
@keyframes jv-nudge-in {
	from {
		opacity: 0;
		transform: translateY(6px);
	}
	to {
		opacity: 1;
		transform: none;
	}
}
@media (prefers-reduced-motion: reduce) {
	.jv-nudge.jv-nudge--compact {
		animation: none;
	}
}
.jv-nudge-ico {
	flex: none;
	display: inline-flex;
	color: var(--cta);
	opacity: 0.9;
}
.jv-nudge-input {
	flex: 1;
	min-width: 0;
	min-height: 34px;
	max-height: 132px;
	border: none;
	background: transparent;
	color: var(--text);
	font-family: inherit;
	font-size: 13.5px;
	line-height: 1.45;
	padding: 6px 2px;
	resize: none;
	overflow-y: auto;
	/* !important: a nested frappe-ui/Tailwind focus-visible rule outlines textareas
	   and beats a plain class selector (the composer escapes it with an inline
	   outline:none). Match that immunity. */
	outline: none !important;
}
.jv-nudge-input::placeholder {
	color: var(--text-3);
}
.jv-nudge-grow {
	flex: 1;
	min-width: 0;
	display: inline-flex;
	align-items: center;
	gap: 7px;
	font-variant-numeric: tabular-nums;
}
.jv-nudge-working {
	font-size: 12.5px;
	color: var(--text-2);
}
.jv-nudge-mic {
	flex: none;
	width: 32px;
	height: 32px;
}
/* the feature exists but isn't set up on this workspace — faded, still focusable,
   and it explains itself on click (see the template note) */
.jv-nudge-mic.is-unset {
	opacity: 0.45;
	cursor: default;
}
.jv-nudge-mic.is-unset:hover {
	opacity: 0.6;
}
.jv-nudge--compact .jv-nudge-go {
	height: 32px;
	padding: 0 14px;
	border-radius: 8px;
}
/* business-note greeting banner — top of the chat area, never over the composer */
.jv-greeting-banner {
	max-width: 1280px;
	margin: 0 auto;
	width: 100%;
	padding: 12px 40px 0;
}
.jv-nudge-head {
	display: flex;
	align-items: flex-start;
	gap: 8px;
}
.jv-nudge-q {
	flex: 1;
	min-width: 0;
	line-height: 1.45;
}
.jv-nudge-x {
	flex: none;
	display: flex;
	align-items: center;
	justify-content: center;
	width: 24px;
	height: 24px;
	border: none;
	background: transparent;
	border-radius: 6px;
	cursor: pointer;
	color: var(--text-3);
}
.jv-nudge-x:hover {
	background: var(--surface-1);
	color: var(--text);
}
/* A control for a feature that exists but is not set up on this workspace: faded, and
   it EXPLAINS itself on click rather than being inert. Deliberately not the `disabled`
   attribute — a disabled button is not focusable and its title often will not show, so
   the user gets a dead grey icon with no reason. aria-disabled + a real click handler
   keeps it reachable and answerable. */
.jv-unavailable {
	/* 0.45 measured ~1.8:1 against --surface-2 — under WCAG 1.4.11's 3:1 and, worse for
	   the point of this pattern, close to invisible. These controls are deliberately
	   OPERABLE (aria-disabled, not disabled), so the inactive-component exemption does
	   not really apply: keep them clearly perceptible, just plainly subdued. */
	opacity: 0.55;
	cursor: default;
}
.jv-unavailable:hover {
	opacity: 0.8;
}
/* .jv-iconbtn:hover inverts to a solid fill with !important — the boldest hover in the
   UI. On an unavailable control that reads as MORE active than a working button, so
   opt out and let opacity alone carry the hover. */
.jv-iconbtn.jv-unavailable:hover,
.jv-iconbtn.jv-unavailable:hover svg {
	background: transparent !important;
	color: var(--text-3) !important;
	stroke: currentColor !important;
}
/* Waiting-reply count pill on the header's support button (jv-support-btn).
   The bg-surface-red-5 Tailwind class (not var(--red), THIS view's own
   red for inline error states - a different, unrelated token) is the same
   class Sidebar.vue's approvals badge/dot paint with, kept as a literal
   utility class rather than a hand-copied hex so it keeps tracking that
   token if it's ever retuned. It already flips with data-theme (theme.js's
   applyTheme sets that on <html> for every frappe-ui consumer), independent
   of this view's own jv-dark/paletteVars system. The 2px ring is
   var(--surface): this header paints no background of its own, so
   var(--surface) IS what actually shows behind the button, and using it
   (rather than a literal white) keeps the ring correct if the header ever
   grows a background. */
.jv-support-pill {
	position: absolute;
	top: -5px;
	right: -5px;
	min-width: 17px;
	height: 17px;
	padding: 0 4px;
	display: flex;
	align-items: center;
	justify-content: center;
	border-radius: 999px;
	color: #fff;
	font-size: 11px;
	font-weight: 600;
	font-variant-numeric: tabular-nums;
	box-shadow: 0 0 0 2px var(--surface);
	pointer-events: none;
}
.jv-nudge-actions {
	display: flex;
	align-items: center;
	gap: 6px;
}
.jv-nudge-type {
	border: none;
	background: transparent;
	padding: 4px 6px;
	font-family: inherit;
	font-size: 12px;
	color: var(--text-2);
	text-decoration: underline;
	cursor: pointer;
	border-radius: 6px;
}
.jv-nudge-type:hover {
	color: var(--text);
	background: var(--surface-1);
}
.jv-tool-name {
	font-weight: 550;
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 12px;
}
.jv-tool-status {
	margin-left: auto;
	font-size: 11px;
	color: var(--text-3);
}
.jv-tool-chev {
	flex: none;
	color: var(--text-3);
	transition: transform 0.15s ease;
}
.jv-tool-chev.open {
	transform: rotate(90deg);
}
.jv-tool-detail {
	padding: 4px 11px 11px;
	border-top: 1px solid var(--border);
}
.jv-tool-io-k {
	font-size: 10.5px;
	font-weight: 700;
	letter-spacing: 0.04em;
	text-transform: uppercase;
	color: var(--text-3);
	margin: 9px 0 4px;
}
.jv-tool-io {
	margin: 0;
	padding: 9px 11px;
	background: var(--surface-2);
	border: 1px solid var(--border);
	border-radius: 7px;
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 11.5px;
	line-height: 1.5;
	color: var(--text);
	white-space: pre-wrap;
	word-break: break-word;
	overflow-x: auto;
	max-height: 320px;
	overflow-y: auto;
}
/* an orphaned tool failure surfaced inline (no assistant turn to hang it off) */
.jv-toolfail {
	display: flex;
	align-items: flex-start;
	gap: 9px;
	margin: 4px 0;
	padding: 9px 13px;
	border: 1px solid var(--red-bd, color-mix(in srgb, var(--red) 32%, var(--border)));
	border-radius: 14px;
	background: var(--red-bg, var(--surface-2));
	font-size: 13px;
	line-height: 1.45;
	color: var(--text);
}
.jv-toolfail-ico {
	flex: none;
	margin-top: 1px;
	color: var(--red);
}
.jv-toolfail-main {
	min-width: 0;
}
.jv-toolfail-title {
	font-weight: 550;
	overflow-wrap: anywhere;
}
.jv-toolfail-msg {
	margin-top: 2px;
	color: var(--text-2);
	overflow-wrap: anywhere;
}
.jv-toolfail-hint {
	margin-top: 3px;
	font-size: 12.5px;
	color: var(--text-3);
	overflow-wrap: anywhere;
}
.jv-meta span {
	display: inline-flex;
	align-items: center;
	gap: 4px;
}
/* jarvis#560: per-reply model attribution. Outlined rather than plain text so a
   reply written by a different model than the chat is set to now reads as a
   deviation, not as one more timing metric. Both palettes come from the inline
   paletteVars binding on the view root (the jv-* vars are NOT on :root). */
.jv-modelchip {
	padding: 1px 8px 1px 6px;
	border: 1px solid var(--border-2);
	border-radius: 20px;
	color: var(--text-2);
	font-weight: 600;
	max-width: 220px;
	overflow: hidden;
	white-space: nowrap;
}
.jv-spin {
	animation: jv-spin 0.8s linear infinite;
}
@keyframes jv-spin {
	to {
		transform: rotate(360deg);
	}
}
/* Compacting banner: folding lines settle into one summary line, on loop. */
.jv-fold {
	display: flex;
	flex-direction: column;
	gap: 5px;
	width: 150px;
	margin-top: 8px;
}
.jv-fold i {
	display: block;
	height: 6px;
	border-radius: 99px;
	background: var(--surface-3);
	transform-origin: top;
	animation: jv-foldline 3.2s ease-in-out infinite;
}
.jv-fold i:nth-child(2) {
	width: 88%;
	animation-delay: 0.12s;
}
.jv-fold i:nth-child(3) {
	width: 70%;
	animation-delay: 0.24s;
}
.jv-fold i:nth-child(4) {
	width: 92%;
	animation-delay: 0.36s;
}
.jv-fold i:nth-child(5) {
	width: 60%;
	animation-delay: 0.48s;
}
.jv-fold i:last-child {
	width: 44%;
	background: var(--brand-grad, linear-gradient(135deg, #6e8bff, #8b5cf6));
	animation: jv-summary 3.2s ease-in-out infinite;
}
@keyframes jv-foldline {
	0%,
	25% {
		opacity: 1;
		transform: scaleY(1) translateY(0);
	}
	55%,
	100% {
		opacity: 0;
		transform: scaleY(0.1) translateY(-26px);
	}
}
@keyframes jv-summary {
	0%,
	50% {
		opacity: 0;
		transform: translateY(-14px);
	}
	70%,
	100% {
		opacity: 1;
		transform: translateY(-32px);
	}
}
.jv-ctx-chip {
	display: inline-flex;
	align-items: center;
	gap: 7px;
	font-size: 12px;
	color: var(--text-2);
	background: var(--surface);
	border: 1px solid var(--border);
	border-radius: 99px;
	padding: 4px 11px;
}
.jv-ctx-chip::before {
	content: "";
	width: 7px;
	height: 7px;
	border-radius: 50%;
	background: #16a34a;
}
@media (prefers-reduced-motion: reduce) {
	.jv-fold i {
		animation: none;
	}
}
/* visually-hidden live region for screen-reader announcements (UX #5) */
.jv-sr {
	position: absolute;
	width: 1px;
	height: 1px;
	margin: -1px;
	padding: 0;
	border: 0;
	overflow: hidden;
	clip: rect(0 0 0 0);
	clip-path: inset(50%);
	white-space: nowrap;
}
/* visible keyboard focus (UX #15) */
.jv-iconbtn:focus-visible,
.jv-retry:focus-visible,
.jv-modelpill:focus-visible,
.jv-macrocard-btn:focus-visible {
	outline: 2px solid var(--cta);
	outline-offset: 2px;
}
/* honor reduced-motion on the chat surface (UX #13) */
@media (prefers-reduced-motion: reduce) {
	.jv-spin {
		animation: none;
	}
	.jv-tool-dot.run,
	.jv-mic-dot {
		animation: none;
	}
	.jv-dash-thumb-loading {
		animation: none;
	}
	.jv-settings,
	.jv-skills-modal {
		animation: none;
	}
}
/* Empty-chat welcome viewport. This was inline-styled with justify-content:center,
   which is UNSAFE centring: once the four-paragraph introduction + suggestion grid
   is taller than the viewport (short phone, landscape, on-screen keyboard, 200%
   zoom) flex centring splits the overflow above AND below the scroll origin, and
   the part above it can never be scrolled back to — the exact first lines a
   first-time user is meant to read. The fix is centre-when-it-fits /
   start-when-it-overflows: justify-content:flex-start pins the scroll origin to the
   top, and block-axis auto margins on the single inner column centre it only while
   free space exists and collapse to 0 (start alignment) the instant it overflows.
   Named classes because inline styles cannot be overridden and the responsive tests
   need a stable target. */
.jv-welcome-scroll {
	/* Fill the thread area so the composer keeps its normal place at the BOTTOM
	   (it is the next flex child); the greeting then centres in the space above
	   via .jv-welcome-col's margin-block:auto. justify-content stays flex-start so
	   a tall first-run intro scrolls from its top instead of being clipped. */
	flex: 1;
	min-height: 0;
	overflow-y: auto;
	display: flex;
	flex-direction: column;
	align-items: center;
	justify-content: flex-start;
	padding: 32px;
}
.jv-welcome-col {
	width: 100%;
	max-width: 680px;
	text-align: center;
	margin-block: auto;
}
/* The orienting line under the greeting. A class, not an inline style, so the
   phone rule below can shrink it; inline styles cannot be overridden. */
.jv-welcome-sub {
	font-size: 15px;
	color: var(--text-2);
	line-height: 1.5;
	margin: 12px 0 0;
}
/* Starter card styles live in components/chat/WelcomeStarters.vue. */
/* mobile layout (UX #12): the chat had fixed 40px desktop paddings + a 2-col
   welcome grid; inline styles win over class rules, so these override with
   !important. The "Connect phone" QR flow ships people straight here. */
@media (max-width: 640px) {
	.jv-thread-inner {
		padding: 22px 12px 28px !important;
	}
	.jv-composer-wrap {
		padding: 10px 12px 14px !important;
	}
	.jv-greeting-banner {
		padding: 10px 14px 0 !important;
	}
	/* Drop the fixed 32px so the text column is not needlessly narrow on a phone,
	   matching the 16px the thread/composer use. */
	.jv-welcome-scroll {
		padding: 24px 16px;
	}
	.jv-welcome-sub {
		font-size: 14px;
		margin-top: 10px;
	}
}
/* Phone mode (< 768px, matches the shell store `mobile` flag that swaps the
   sidebar for a drawer): fold the text-wide header pill, tighten header padding
   so the hamburger + title + actions fit, and lift the composer clear of the
   home-indicator. Comes after the 640px block so the padding-bottom longhand
   wins over that block's shorthand at the smallest widths. */
@media (max-width: 767px) {
	.jv-hide-narrow {
		display: none !important;
	}
	.jv-chat-header {
		padding: 0 12px !important;
		gap: 8px !important;
	}
	.jv-composer-wrap {
		padding-bottom: calc(14px + env(safe-area-inset-bottom, 0px)) !important;
	}
}

/* inline canvas/chart artifacts (rendered sandboxed) */
.jv-canvas {
	margin-top: 12px;
	border: 1px solid var(--border-2);
	border-radius: 14px;
	overflow: hidden;
	background: var(--surface);
}
.jv-chartwrap {
	margin: 10px 0;
	border: 1px solid var(--border-2);
	border-radius: 14px;
	padding: 8px 10px;
	background: var(--surface);
}
.jv-canvas-bar {
	display: flex;
	align-items: center;
	gap: 7px;
	padding: 8px 12px;
	font-size: 12.5px;
	font-weight: 550;
	color: var(--text-2);
	background: var(--surface-1);
	border-bottom: 1px solid var(--border);
}
.jv-canvas-bar svg {
	color: var(--text-3);
	flex: none;
}
.jv-canvas-type {
	margin-left: auto;
	font-size: 10px;
	text-transform: uppercase;
	letter-spacing: 0.04em;
	color: var(--text-3);
	border: 1px solid var(--border);
	border-radius: 4px;
	padding: 1px 5px;
}
.jv-canvas-frame {
	width: 100%;
	height: 440px;
	border: 0;
	display: block;
	background: #fff;
}
.jv-canvas-pdf {
	height: 560px;
}
.jv-canvas-img {
	display: block;
	max-width: 100%;
	height: auto;
	margin: 0 auto;
	background: #fff;
}
.jv-canvas-loading {
	padding: 26px 14px;
	text-align: center;
	font-size: 12.5px;
	color: var(--text-3);
}
.jv-canvas-dl {
	margin-left: auto;
	font-size: 11px;
	font-weight: 600;
	color: var(--cta);
	text-decoration: none;
	padding: 2px 8px;
	border: 1px solid var(--border);
	border-radius: 6px;
}
.jv-canvas-dl:hover {
	background: var(--surface-1);
}
.jv-canvas-file {
	display: flex;
	align-items: center;
	gap: 10px;
	padding: 16px 16px;
	color: var(--text-2);
	text-decoration: none;
	font-size: 13px;
}
.jv-canvas-file svg {
	color: var(--text-3);
	flex: none;
}
.jv-canvas-file:hover {
	background: var(--surface-1);
}
.jv-canvas-file b {
	font-weight: 600;
	color: var(--text);
}
.jv-cards,
.jv-action,
.jv-email {
	min-width: 0;
	max-width: 100%;
}
.jv-switch {
	width: 38px;
	height: 22px;
	flex: none;
	border: none;
	border-radius: 11px;
	background: var(--surface-3);
	position: relative;
	cursor: pointer;
	padding: 0;
	transition: background 0.15s;
}
.jv-switch.on {
	background: var(--green);
}
.jv-switch-knob {
	position: absolute;
	top: 2px;
	left: 2px;
	width: 18px;
	height: 18px;
	border-radius: 50%;
	background: #fff;
	box-shadow: 0 1px 2px rgba(0, 0, 0, 0.25);
	transition: left 0.15s;
}
.jv-switch.on .jv-switch-knob {
	left: 18px;
}
/* day separators between message groups (UX #23) */
.jv-daydivider {
	display: flex;
	align-items: center;
	justify-content: center;
	margin: 6px 0 2px;
}
.jv-daydivider span {
	font-size: 12px;
	color: var(--text-3);
}
/* ===== settings panel (slide-over console) ===== */
/* The settings modal's CSS lived here (.jv-settings-overlay / .jv-settings, a
   760px shell) until the dialog was HOISTED to components/shell/SettingsDialog.vue
   — see the template note near the top of this file. These rules are <style scoped>,
   so once ChatView stopped rendering the dialog they matched nothing: edits to them
   silently did nothing while the live styles came from @/assets/settings.css.
   Removed rather than left as a decoy. Style the dialog in assets/settings.css.
   (jv-popin STAYS — .jv-skills-modal still animates with it. The confirm dialog
   moved to components/shell/ConfirmDialog.vue with its own jv-confirm-popin.) */
@keyframes jv-popin {
	from {
		transform: scale(0.97);
		opacity: 0;
	}
	to {
		transform: scale(1);
		opacity: 1;
	}
}
.jv-settings-nav {
	width: 196px;
	flex: none;
	background: var(--surface-1);
	border-right: 1px solid var(--border);
	padding: 14px 10px;
	display: flex;
	flex-direction: column;
	gap: 2px;
}
.jv-settings-nav-title {
	font-size: 15px;
	font-weight: 700;
	color: var(--text);
	padding: 4px 10px 12px;
}
.jv-settings-navitem {
	display: flex;
	align-items: center;
	gap: 9px;
	width: 100%;
	padding: 8px 10px;
	border: none;
	background: transparent;
	border-radius: 8px;
	font-family: inherit;
	font-size: 13px;
	font-weight: 500;
	color: var(--text-2);
	cursor: pointer;
	text-align: left;
}
.jv-settings-navitem svg {
	color: var(--text-3);
	flex: none;
}
.jv-settings-navitem:hover {
	background: var(--surface-2);
	color: var(--text);
}
.jv-settings-navitem.on {
	background: var(--surface-3);
	color: var(--text);
}
.jv-settings-navitem.on svg {
	color: var(--text);
}
.jv-settings-main {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
}
.jv-settings-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	padding: 15px 18px;
	border-bottom: 1px solid var(--border);
	flex: none;
}
.jv-settings-body {
	flex: 1;
	overflow-y: auto;
	padding: 18px 22px 28px;
}
.jv-set-sec {
	font-size: 11px;
	font-weight: 600;
	color: var(--text-3);
	text-transform: uppercase;
	letter-spacing: 0.04em;
	margin: 0 0 8px;
}
/* agent-style usage stat cards */
.jv-statgrid {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: 11px;
}
.jv-stat {
	background: var(--surface-1);
	border: 1px solid var(--border);
	border-radius: 12px;
	padding: 13px 15px;
}
.jv-stat-label {
	font-size: 10px;
	font-weight: 600;
	letter-spacing: 0.05em;
	text-transform: uppercase;
	color: var(--text-3);
}
.jv-stat-val {
	font-size: 22px;
	font-weight: 650;
	color: var(--text);
	margin-top: 5px;
	line-height: 1.05;
}
.jv-stat-sub {
	font-size: 11px;
	color: var(--text-3);
	margin-top: 3px;
}
.jv-set-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	padding: 9px 0;
	border-bottom: 1px solid var(--border);
	font-size: 13px;
	color: var(--text-2);
}
.jv-set-row:last-child {
	border-bottom: 0;
}
.jv-set-row b {
	font-weight: 600;
	color: var(--text);
	text-align: right;
}
.jv-set-empty {
	font-size: 12.5px;
	color: var(--text-3);
	padding: 14px 0;
}
.jv-set-hint {
	font-size: 11.5px;
	color: var(--text-3);
	margin-top: 9px;
}
.jv-kbd-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	padding: 9px 0;
	border-bottom: 1px solid var(--border);
	font-size: 13px;
	color: var(--text-2);
}
.jv-kbd-row:last-of-type {
	border-bottom: 0;
}
.jv-kbd {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	min-width: 22px;
	height: 22px;
	padding: 0 6px;
	background: var(--surface-1);
	border: 1px solid var(--border-2);
	border-bottom-width: 2px;
	border-radius: 6px;
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 11.5px;
	font-weight: 600;
	color: var(--text);
}
.jv-kbd-plus {
	color: var(--text-3);
	margin: 0 3px;
	font-size: 11px;
}
.jv-est {
	font-size: 9.5px;
	font-weight: 600;
	text-transform: uppercase;
	letter-spacing: 0.04em;
	color: var(--text-3);
	border: 1px solid var(--border);
	border-radius: 4px;
	padding: 1px 5px;
}
.jv-usage-bar {
	margin-top: 12px;
	height: 7px;
	border-radius: 99px;
	background: var(--surface-2);
	overflow: hidden;
}
.jv-usage-fill {
	height: 100%;
	border-radius: 99px;
	background: var(--cta);
	transition: width 0.25s ease;
}
/* custom skills */
.jv-skill-btn {
	padding: 6px 12px;
	background: var(--cta);
	border: 1px solid var(--cta);
	border-radius: 8px;
	font-family: inherit;
	font-size: 12.5px;
	font-weight: 600;
	color: var(--cta-fg);
	cursor: pointer;
	white-space: nowrap;
	transition: opacity 0.12s;
}
.jv-skill-btn:hover {
	opacity: 0.9;
}
.jv-skill-btn:disabled {
	opacity: 0.5;
	cursor: default;
}
.jv-skill-btn.ghost {
	background: transparent;
	color: var(--text-2);
	border-color: var(--border-2);
}
.jv-skill-form {
	border: 1px solid var(--border);
	border-radius: 10px;
	padding: 14px;
	margin: 6px 0 14px;
	background: var(--surface-1);
}
.jv-skill-err {
	font-size: 12px;
	color: var(--red);
	background: var(--red-bg);
	border: 1px solid var(--red-bd);
	border-radius: 7px;
	padding: 7px 10px;
	margin-bottom: 10px;
}
.jv-skill-l {
	display: block;
	font-size: 11px;
	font-weight: 600;
	color: var(--text-3);
	text-transform: uppercase;
	letter-spacing: 0.04em;
	margin: 0 0 4px;
}
.jv-skill-in,
.jv-skill-ta {
	width: 100%;
	box-sizing: border-box;
	padding: 8px 10px;
	background: var(--surface-2);
	border: 1px solid var(--border);
	border-radius: 8px;
	font-family: inherit;
	font-size: 13px;
	color: var(--text);
	outline: none;
}
.jv-skill-ta {
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 12px;
	resize: vertical;
	line-height: 1.5;
}
.jv-skill-in:focus,
.jv-skill-ta:focus {
	border-color: var(--cta);
}
.jv-skill-in:disabled {
	color: var(--text-3);
}
.jv-skill-row {
	display: flex;
	align-items: center;
	gap: 8px;
	margin: 0 -10px;
	padding: 11px 10px;
	border-bottom: 1px solid var(--border);
	border-radius: 10px;
	transition: background 0.12s;
}
.jv-skill-row:last-child {
	border-bottom: 0;
}
.jv-skill-row:hover {
	background: var(--surface-1);
}
/* ============ PREDEFINED PREMIUM BUTTON ============
   Reusable across the app. Compose a variant with the base:
     <button class="jv-btn jv-btn--primary">Save</button>
     <button class="jv-btn jv-btn--ghost">Cancel</button>
     <button class="jv-btn jv-btn--danger">Delete</button>
     <button class="jv-btn jv-btn--icon">…</button>   (icon-only)
   Add --sm for a compact size (header actions). */
.jv-btn {
	flex: none;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	gap: 6px;
	height: 34px;
	padding: 0 15px;
	border-radius: 10px;
	border: 1px solid transparent;
	background: transparent;
	font-family: inherit;
	font-size: 12.5px;
	font-weight: 600;
	line-height: 1;
	white-space: nowrap;
	cursor: pointer;
	user-select: none;
	transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease,
		box-shadow 0.15s ease, transform 0.12s ease;
}
.jv-btn:active {
	transform: scale(0.97);
}
.jv-btn:disabled {
	opacity: 0.5;
	cursor: default;
	pointer-events: none;
	box-shadow: none;
	transform: none;
}
.jv-btn svg {
	flex: none;
}
.jv-btn--primary {
	background: var(--cta);
	border-color: var(--cta);
	color: var(--cta-fg);
	box-shadow: 0 1px 2px rgba(20, 20, 30, 0.12);
}
.jv-btn--primary:hover {
	transform: translateY(-1px);
	box-shadow: 0 6px 16px rgba(20, 20, 30, 0.18);
}
.jv-btn--primary svg {
	stroke: var(--cta-fg);
}
.jv-btn--ghost {
	background: var(--surface);
	border-color: var(--border-2);
	color: var(--text-2);
}
.jv-btn--ghost:hover {
	background: var(--surface-2);
	border-color: var(--border);
	color: var(--text);
	transform: translateY(-1px);
}
.jv-btn--danger {
	background: var(--red);
	border-color: var(--red);
	color: #fff;
	box-shadow: 0 1px 2px rgba(220, 38, 38, 0.14);
}
.jv-btn--danger:hover {
	transform: translateY(-1px);
	box-shadow: 0 6px 16px rgba(220, 38, 38, 0.24);
}
.jv-btn--danger svg {
	stroke: #fff;
}
/* Soft/outline danger for the settings "Danger zone": clearly visible on the
   white theme (tinted fill + red text + red border), filling solid red on
   hover. Dedicated class so the solid .jv-btn--danger (confirm dialog) is left
   as-is. */
.jv-btn--danger-soft {
	background: var(--red-bg);
	border-color: var(--red-bd);
	color: var(--red);
}
.jv-btn--danger-soft:hover {
	background: var(--red);
	border-color: var(--red);
	color: #fff;
}
.jv-btn--sm {
	height: 32px;
	padding: 0 12px;
	font-size: 12px;
	border-radius: 9px;
}
.jv-btn--icon {
	width: 32px;
	height: 32px;
	padding: 0;
	border-radius: 9px;
	color: var(--text-3);
}
.jv-btn--icon:hover {
	background: var(--surface-2);
	color: var(--text);
	transform: none;
}
.jv-btn--icon:active {
	transform: scale(0.92);
}
/* row action icons (skills/macros): color-coded semantic hovers + springy pop */
.jv-btn--icon.jv-ib:hover {
	transform: translateY(-1px);
}
.jv-btn--icon.jv-ib:active {
	transform: scale(0.88);
}
.jv-btn--icon.jv-ib-accent:hover {
	background: var(--cta-bg);
	color: var(--cta);
	border-color: var(--cta-bd);
}
.jv-btn--icon.jv-ib-danger:hover {
	background: var(--red-bg);
	color: var(--red);
	border-color: var(--red-bd);
}

.jv-newpill {
	flex: none;
	display: inline-flex;
	align-items: center;
	gap: 5px;
	padding: 6px 12px 6px 10px;
	background: var(--cta);
	border: 1px solid var(--cta);
	border-radius: 9px;
	font-family: inherit;
	font-size: 12.5px;
	font-weight: 600;
	color: var(--cta-fg);
	cursor: pointer;
	transition: opacity 0.12s, transform 0.06s;
}
.jv-newpill:hover {
	opacity: 0.92;
}
.jv-newpill:active {
	transform: scale(0.97);
}
.jv-newpill svg {
	stroke: var(--cta-fg);
}
.jv-skill-name {
	font-size: 13px;
	font-weight: 600;
	color: var(--text);
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
}
.jv-skill-off {
	font-size: 9.5px;
	font-weight: 600;
	text-transform: uppercase;
	letter-spacing: 0.04em;
	color: var(--text-3);
	border: 1px solid var(--border);
	border-radius: 4px;
	padding: 1px 5px;
	margin-left: 6px;
	font-family: inherit;
}
.jv-skill-desc {
	font-size: 12px;
	color: var(--text-3);
	margin-top: 2px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
/* skill sharing: chips, dividers, read-only + share modal */
.jv-shared-chip {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	margin-left: 8px;
	padding: 1px 7px 1px 6px;
	background: var(--cta-bg);
	color: var(--cta);
	border-radius: 999px;
	font-size: 10px;
	font-weight: 600;
	font-family: inherit;
	letter-spacing: 0.01em;
	vertical-align: middle;
}
.jv-shared-chip svg {
	stroke: var(--cta);
}
.jv-sharedby-chip {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	margin-left: 8px;
	padding: 1px 7px 1px 6px;
	background: var(--surface-2);
	color: var(--text-3);
	border: 1px solid var(--border);
	border-radius: 999px;
	font-size: 10px;
	font-weight: 600;
	font-family: inherit;
	vertical-align: middle;
}
.jv-share-divider {
	margin: 14px -10px 4px;
	padding: 6px 10px 4px;
	font-size: 10.5px;
	font-weight: 700;
	text-transform: uppercase;
	letter-spacing: 0.05em;
	color: var(--text-3);
	border-top: 1px solid var(--border);
}
.jv-skill-row-shared {
	opacity: 0.96;
}
.jv-share-lock {
	flex: none;
	display: flex;
	align-items: center;
	justify-content: center;
	width: 28px;
	height: 28px;
	border-radius: 8px;
	background: var(--surface-2);
	color: var(--text-3);
	border: 1px solid var(--border);
}
.jv-ro-banner {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 9px 11px;
	margin-bottom: 13px;
	background: var(--cta-bg);
	border: 1px solid var(--cta);
	border-radius: 9px;
	font-size: 12.5px;
	color: var(--text-2);
}
.jv-ro-banner svg {
	stroke: var(--cta);
	flex: none;
}
.jv-ro-banner b {
	color: var(--text);
	font-weight: 600;
}
/* share modal */
.jv-share-modal {
	height: auto;
	max-height: 82vh;
}
.jv-share-chips {
	display: flex;
	flex-wrap: wrap;
	gap: 7px;
	margin-bottom: 12px;
}
.jv-share-chip {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 3px 6px 3px 3px;
	background: var(--surface-1);
	border: 1px solid var(--border-2);
	border-radius: 999px;
	font-size: 12px;
	color: var(--text);
	box-shadow: 0 1px 2px rgba(20, 20, 30, 0.05);
}
.jv-share-chip-name {
	font-weight: 500;
	max-width: 160px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-share-chip-x {
	flex: none;
	width: 18px;
	height: 18px;
	display: flex;
	align-items: center;
	justify-content: center;
	border: none;
	background: transparent;
	border-radius: 50%;
	color: var(--text-3);
	cursor: pointer;
	padding: 0;
	transition: background 0.12s, color 0.12s;
}
.jv-share-chip-x:hover {
	background: var(--red-bg);
	color: var(--red);
}
.jv-share-avatar {
	flex: none;
	width: 26px;
	height: 26px;
	border-radius: 50%;
	display: flex;
	align-items: center;
	justify-content: center;
	background: var(--cta);
	color: var(--cta-fg);
	font-size: 10.5px;
	font-weight: 600;
	letter-spacing: 0.01em;
	box-shadow: 0 1px 2px rgba(79, 70, 229, 0.3);
}
.jv-share-searchwrap {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 8px 11px;
	background: var(--surface-2);
	border: 1px solid var(--border);
	border-radius: 9px;
	margin-bottom: 10px;
}
.jv-share-searchwrap:focus-within {
	border-color: var(--cta);
}
.jv-share-search {
	flex: 1;
	border: none;
	outline: none;
	background: transparent;
	font-family: inherit;
	font-size: 13px;
	color: var(--text);
}
.jv-share-list {
	display: flex;
	flex-direction: column;
	gap: 2px;
	max-height: 280px;
	overflow-y: auto;
	margin: 0 -6px;
}
.jv-share-row {
	display: flex;
	align-items: center;
	gap: 10px;
	width: 100%;
	padding: 8px 10px;
	background: transparent;
	border: none;
	border-radius: 9px;
	cursor: pointer;
	text-align: left;
	transition: background 0.12s;
}
.jv-share-row:hover {
	background: var(--surface-1);
}
.jv-share-row.on {
	background: var(--cta-bg);
}
.jv-share-row-info {
	display: flex;
	flex-direction: column;
	min-width: 0;
	flex: 1;
	line-height: 1.25;
}
.jv-share-row-name {
	font-size: 13px;
	font-weight: 550;
	color: var(--text);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-share-row-id {
	font-size: 11px;
	color: var(--text-3);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-share-check {
	flex: none;
}
.jv-share-helper {
	display: flex;
	align-items: center;
	gap: 7px;
	margin-top: 13px;
	padding: 9px 11px;
	background: var(--surface-1);
	border: 1px solid var(--border);
	border-radius: 9px;
	font-size: 11.5px;
	color: var(--text-3);
	line-height: 1.4;
}
.jv-share-helper svg {
	stroke: var(--text-3);
	flex: none;
}
/* centered skills popup */
.jv-skills-overlay {
	position: absolute;
	inset: 0;
	z-index: 62;
	background: rgba(15, 15, 22, 0.34);
	display: flex;
	align-items: center;
	justify-content: center;
	padding: 24px;
}
.jv-dark .jv-skills-overlay {
	background: rgba(0, 0, 0, 0.55);
}
.jv-skills-modal {
	width: 760px;
	max-width: 100%;
	height: 560px;
	max-height: 88vh;
	display: flex;
	flex-direction: column;
	background: var(--surface);
	border: 1px solid var(--border);
	border-radius: 14px;
	overflow: hidden;
	box-shadow: 0 24px 70px rgba(20, 20, 30, 0.28);
	animation: jv-popin 0.16s ease;
}
.jv-skills-head {
	flex: none;
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	padding: 15px 16px 14px 20px;
	border-bottom: 1px solid var(--border);
}
.jv-skills-head > div:first-child {
	flex: 1 1 auto;
	min-width: 0;
	align-self: center;
}
.jv-skills-title {
	font-size: 15px;
	font-weight: 600;
	color: var(--text);
	letter-spacing: -0.01em;
}
.jv-skills-sub {
	font-size: 11.5px;
	color: var(--text-3);
	margin-top: 2px;
}
.jv-skills-status {
	flex: none;
	display: flex;
	align-items: center;
	gap: 7px;
	font-size: 11.5px;
	color: var(--text-3);
	padding: 11px 20px;
	background: var(--surface-1);
	border-bottom: 1px solid var(--border);
}
.jv-skills-status.ok {
	color: var(--green);
}
.jv-skills-status.err {
	color: var(--red);
}
.jv-skills-body {
	flex: 1;
	overflow-y: auto;
	padding: 16px 20px 20px;
}
.jv-skill-newrow {
	display: flex;
	align-items: center;
	gap: 8px;
	width: 100%;
	justify-content: center;
	padding: 10px;
	margin-bottom: 12px;
	background: var(--cta-bg);
	border: 1px dashed var(--cta);
	border-radius: 10px;
	font-family: inherit;
	font-size: 13px;
	font-weight: 600;
	color: var(--cta);
	cursor: pointer;
}
.jv-skill-newrow:hover {
	background: var(--cta);
	color: var(--cta-fg);
}
.jv-skill-newrow:hover svg {
	stroke: var(--cta-fg);
}
.jv-skill-formfoot {
	display: flex;
	align-items: center;
	gap: 10px;
	margin-top: 15px;
	flex-wrap: wrap;
}
.jv-skill-foothint {
	font-size: 11px;
	color: var(--text-3);
}
.jv-skill-dot {
	width: 7px;
	height: 7px;
	border-radius: 99px;
	background: var(--text-3);
	flex: none;
}
.jv-skill-dot.ok {
	background: var(--green);
}
.jv-skill-dot.err {
	background: var(--red);
}
.jv-skill-dot.spin {
	border: 2px solid var(--border-2);
	border-top-color: var(--cta);
	background: transparent;
	width: 11px;
	height: 11px;
	animation: jv-spin 0.7s linear infinite;
}
@keyframes jv-spin {
	to {
		transform: rotate(360deg);
	}
}
/* theme segmented control */
.jv-seg {
	display: flex;
	gap: 6px;
}
.jv-seg button {
	flex: 1;
	display: flex;
	flex-direction: column;
	align-items: center;
	gap: 5px;
	padding: 11px 6px;
	background: var(--surface-1);
	border: 1px solid var(--border);
	border-radius: 9px;
	font-family: inherit;
	font-size: 11.5px;
	font-weight: 550;
	color: var(--text-2);
	cursor: pointer;
	transition: border-color 0.12s, background 0.12s, color 0.12s;
}
.jv-seg button:hover {
	border-color: var(--border-2);
}
.jv-seg button.on {
	border-color: var(--cta);
	color: var(--text);
	background: var(--cta-bg);
}
.jv-seg button svg {
	color: var(--text-3);
}
.jv-seg button.on svg {
	color: var(--cta);
}
/* danger / delete */
.jv-danger {
	display: flex;
	align-items: center;
	gap: 8px;
	width: 100%;
	justify-content: center;
	padding: 9px 12px;
	background: var(--red-bg);
	border: 1px solid var(--red-bd);
	border-radius: 9px;
	font-family: inherit;
	font-size: 13px;
	font-weight: 550;
	color: var(--red);
	cursor: pointer;
}
.jv-danger:hover:not(:disabled) {
	filter: brightness(0.97);
}
.jv-danger:disabled {
	opacity: 0.5;
	cursor: default;
}
/* activity rows */
.jv-act {
	padding: 10px 0;
	border-bottom: 1px solid var(--border);
}
.jv-act:last-child {
	border-bottom: 0;
}
.jv-act-top {
	display: flex;
	align-items: center;
	gap: 7px;
	font-size: 12.5px;
	font-weight: 550;
	color: var(--text-2);
}
.jv-act-ms {
	margin-left: auto;
	font-variant-numeric: tabular-nums;
	color: var(--text-3);
	font-weight: 500;
}
.jv-act-names {
	font-size: 11.5px;
	color: var(--text-3);
	margin-top: 3px;
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	word-break: break-word;
}
/* macro run history dashboard (settings → Macro runs) */
.jv-runfilters {
	display: flex;
	align-items: center;
	gap: 10px;
	margin: 16px 0 6px;
	flex-wrap: wrap;
}
.jv-runchips {
	display: inline-flex;
	background: var(--surface-1);
	border: 1px solid var(--border);
	border-radius: 9px;
	padding: 3px;
	gap: 2px;
}
.jv-runchips button {
	font-family: inherit;
	font-size: 12px;
	font-weight: 550;
	padding: 5px 11px;
	border-radius: 6px;
	color: var(--text-3);
	cursor: pointer;
	border: none;
	background: transparent;
}
.jv-runchips button.on {
	background: var(--surface-3);
	color: var(--text);
}
.jv-runmacrosel {
	margin-left: auto;
	font-family: inherit;
	font-size: 12px;
	color: var(--text-2);
	background: var(--surface-1);
	border: 1px solid var(--border);
	border-radius: 8px;
	padding: 6px 10px;
	cursor: pointer;
	outline: none;
}
.jv-runmacrosel:focus {
	border-color: var(--cta);
}
.jv-run {
	display: flex;
	align-items: flex-start;
	gap: 11px;
	padding: 12px 2px;
	border-bottom: 1px solid var(--surface-2);
}
.jv-run:last-of-type {
	border-bottom: none;
}
.jv-run-dot {
	flex: none;
	width: 9px;
	height: 9px;
	border-radius: 50%;
	margin-top: 5px;
}
.jv-run-dot.d-ok {
	background: var(--green);
}
.jv-run-dot.d-err {
	background: var(--red);
}
.jv-run-dot.d-run {
	background: var(--cta);
	box-shadow: 0 0 0 3px var(--cta-bg);
}
.jv-run-dot.d-stop {
	background: var(--text-3);
}
.jv-run-main {
	flex: 1;
	min-width: 0;
}
.jv-run-top {
	display: flex;
	align-items: center;
	gap: 9px;
	flex-wrap: wrap;
}
.jv-run-name {
	font-size: 13.5px;
	font-weight: 600;
	color: var(--text);
}
.jv-run-badge {
	font-size: 10.5px;
	font-weight: 600;
	padding: 2px 8px;
	border-radius: 99px;
	text-transform: capitalize;
}
.jv-run-badge.b-ok {
	background: var(--green-bg);
	color: var(--green);
	border: 1px solid var(--green-bd);
}
.jv-run-badge.b-err {
	background: var(--red-bg);
	color: var(--red);
	border: 1px solid var(--red-bd);
}
.jv-run-badge.b-run {
	background: var(--cta-bg);
	color: var(--cta);
	border: 1px solid var(--cta-bd);
}
.jv-run-badge.b-stop {
	background: var(--surface-2);
	color: var(--text-3);
	border: 1px solid var(--border-2);
}
.jv-run-trig {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	font-size: 10.5px;
	color: var(--text-3);
}
.jv-run-meta {
	display: flex;
	align-items: center;
	gap: 8px;
	font-size: 11.5px;
	color: var(--text-3);
	margin-top: 4px;
	flex-wrap: wrap;
}
.jv-run-prog {
	font-family: ui-monospace, Menlo, monospace;
}
.jv-run-sep {
	opacity: 0.5;
}
.jv-run-err {
	display: flex;
	align-items: center;
	gap: 5px;
	margin-top: 5px;
	font-size: 11.5px;
	color: var(--red);
	word-break: break-word;
}
.jv-run-err svg {
	flex: none;
}
.jv-run-act {
	display: flex;
	align-items: center;
	gap: 6px;
	flex: none;
}
.jv-run-btn {
	display: inline-flex;
	align-items: center;
	gap: 5px;
	font-family: inherit;
	font-size: 11.5px;
	font-weight: 550;
	padding: 5px 11px;
	border-radius: 7px;
	cursor: pointer;
	background: var(--surface);
	color: var(--text-2);
	border: 1px solid var(--border-2);
}
.jv-run-btn:hover {
	color: var(--text);
	border-color: var(--text-3);
}
.jv-run-btn.stop {
	background: var(--red-bg);
	color: var(--red);
	border-color: var(--red-bd);
}
.jv-run-btn.stop:hover {
	background: var(--red);
	color: #fff;
	border-color: var(--red);
}
.jv-run-loadmore {
	display: block;
	margin: 14px auto 2px;
	font-family: inherit;
	font-size: 12px;
	font-weight: 550;
	color: var(--text-2);
	background: var(--surface-1);
	border: 1px solid var(--border);
	border-radius: 8px;
	padding: 8px 18px;
	cursor: pointer;
}
.jv-run-loadmore:disabled {
	opacity: 0.6;
	cursor: default;
}
/* fade for the overlay */
.jv-fade-enter-active,
.jv-fade-leave-active {
	transition: opacity 0.16s ease;
}
.jv-fade-enter-from,
.jv-fade-leave-to {
	opacity: 0;
}

/* artifact card (in the message) */
.jv-artifact {
	display: flex;
	align-items: center;
	gap: 11px;
	width: 100%;
	margin-top: 12px;
	padding: 10px 12px;
	border: 1px solid var(--border);
	border-radius: 10px;
	background: var(--surface);
	cursor: pointer;
	text-align: left;
	font-family: inherit;
	transition: border-color 0.12s, background 0.12s;
}
.jv-artifact:hover {
	border-color: var(--border-2);
	background: var(--surface-1);
}
.jv-artifact-ic {
	flex: none;
	width: 34px;
	height: 34px;
	border-radius: 8px;
	display: flex;
	align-items: center;
	justify-content: center;
	background: var(--cta-bg);
	color: var(--cta);
}
.jv-artifact-ic.t-pdf {
	background: var(--red-bg);
	color: var(--red);
}
.jv-artifact-ic.t-image {
	background: var(--green-bg);
	color: var(--green);
}
.jv-artifact-ic.t-html,
.jv-artifact-ic.t-svg {
	background: var(--amber-bg);
	color: var(--amber);
}
.jv-artifact-txt {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
	gap: 1px;
}
.jv-artifact-title {
	font-size: 13px;
	font-weight: 550;
	color: var(--text);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.jv-artifact-sub {
	font-size: 10px;
	color: var(--text-3);
	text-transform: uppercase;
	letter-spacing: 0.04em;
}
.jv-artifact-go {
	color: var(--text-3);
	flex: none;
}
/* degrade notes under an artifact card: quiet, but present — a degraded document
   must never look identical to a clean one. */
.jv-artifact-notes {
	display: flex;
	flex-direction: column;
	gap: 2px;
	margin-top: 4px;
	max-width: 340px;
}
.jv-artifact-note {
	font-size: 11px;
	line-height: 1.35;
	color: var(--text-3);
	padding-left: 10px;
	border-left: 2px solid var(--border);
}
/* the card plus its follow-on action ("Open in Dashboards"), so the button is a
   SIBLING of the card, never nested inside that <button> */
.jv-artifact-group {
	display: flex;
	flex-direction: column;
	align-items: flex-start;
}
/* secondary by design.md's rule (one solid action per surface): the card is the
   primary affordance, this is the quieter way out to the builder */
.jv-artifact-open {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	margin-top: 6px;
	padding: 5px 10px;
	border: 1px solid var(--border);
	border-radius: 8px;
	background: var(--surface-1);
	font-family: inherit;
	font-size: 12px;
	font-weight: 550;
	color: var(--text-2);
	cursor: pointer;
	transition: border-color 0.12s, background 0.12s, color 0.12s;
}
.jv-artifact-open:hover {
	border-color: var(--border-2);
	background: var(--surface-2);
	color: var(--text);
}

/* dashboard-build finished thumbnail (issue #858): whole card clicks through
   to the builder, so — unlike .jv-artifact — there is no separate follow-on
   button. */
.jv-dash-thumb {
	display: flex;
	flex-direction: column;
	width: 100%;
	max-width: 220px;
	margin-top: 12px;
	padding: 0;
	border: 1px solid var(--border);
	border-radius: 10px;
	background: var(--surface);
	cursor: pointer;
	text-align: left;
	font-family: inherit;
	overflow: hidden;
	transition: border-color 0.12s, background 0.12s;
}
.jv-dash-thumb:hover {
	border-color: var(--border-2);
	background: var(--surface-1);
}
.jv-dash-thumb-preview {
	position: relative;
	width: 100%;
	overflow: hidden;
	background: var(--surface-1);
	border-bottom: 1px solid var(--border);
}
.jv-dash-thumb-frame {
	border: 0;
	transform-origin: top left;
	pointer-events: none;
}
.jv-dash-thumb-loading {
	display: block;
	width: 100%;
	height: 100%;
	background: linear-gradient(
		90deg,
		var(--surface-1) 25%,
		var(--surface-2) 37%,
		var(--surface-1) 63%
	);
	background-size: 400% 100%;
	animation: jv-dashbuild-shimmer 1.6s ease infinite;
}
@keyframes jv-dashbuild-shimmer {
	0% {
		background-position: 100% 50%;
	}
	100% {
		background-position: 0 50%;
	}
}
.jv-dash-thumb-meta {
	display: flex;
	flex-direction: column;
	gap: 4px;
	padding: 9px 12px 10px;
}
.jv-dash-thumb-title {
	font-size: 13px;
	font-weight: 550;
	color: var(--text);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.jv-dash-thumb-open {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	font-size: 12px;
	font-weight: 550;
	color: var(--cta);
}

/* confirm / cancel card for a pending ERP-mutating action */
.jv-confirm {
	display: flex;
	align-items: center;
	gap: 10px;
	margin-top: 12px;
	padding: 10px 12px;
	border: 1px solid var(--amber-bd);
	background: var(--amber-bg);
	border-radius: 14px;
}
.jv-confirm > svg {
	flex: none;
}
.jv-confirm-label {
	flex: 1;
	min-width: 0;
	font-size: 13px;
	font-weight: 550;
	color: var(--text);
}
.jv-confirm-no,
.jv-confirm-yes {
	font-family: inherit;
	font-size: 12.5px;
	font-weight: 600;
	padding: 6px 14px;
	border-radius: 7px;
	cursor: pointer;
	border: 1px solid var(--border-2);
	flex: none;
}
.jv-confirm-no {
	background: var(--surface);
	color: var(--text-2);
}
.jv-confirm-no:hover {
	background: var(--text);
	color: var(--surface);
	border-color: var(--text);
}
.jv-confirm-yes {
	background: var(--cta);
	color: var(--cta-fg);
	border-color: var(--cta);
}
.jv-confirm-yes:hover {
	background: var(--text);
	color: var(--surface);
	border-color: var(--text);
}

/* scrollable record cards (alternative to a wide table) */
.jv-cards {
	margin-top: 12px;
}
.jv-cards-title {
	font-size: 12px;
	font-weight: 600;
	color: var(--text-2);
	margin-bottom: 8px;
}
.jv-cards-strip {
	display: flex;
	gap: 10px;
	overflow-x: auto;
	padding-bottom: 6px;
	scroll-snap-type: x proximity;
	max-width: 100%;
}
.jv-cards-pager {
	display: flex;
	align-items: center;
	gap: 10px;
	margin-top: 6px;
}
.jv-cards-pgbtn {
	width: 26px;
	height: 26px;
	border: 1px solid var(--border-2);
	border-radius: 7px;
	background: var(--surface-1);
	color: var(--text-2);
	font-size: 15px;
	line-height: 1;
	cursor: pointer;
}
.jv-cards-pgbtn:disabled {
	opacity: 0.35;
	cursor: default;
}
.jv-cards-pginfo {
	font-size: 11.5px;
	color: var(--text-3);
	font-variant-numeric: tabular-nums;
}
.jv-cards-strip::-webkit-scrollbar {
	height: 7px;
}
.jv-cards-strip::-webkit-scrollbar-thumb {
	background: var(--border-2);
	border-radius: 99px;
}
.jv-card {
	flex: none;
	width: 210px;
	scroll-snap-align: start;
	box-sizing: border-box;
	padding: 12px;
	background: var(--surface-1);
	border: 1px solid var(--border);
	border-radius: 11px;
}
.jv-card-title {
	display: block;
	font-size: 13.5px;
	font-weight: 600;
	color: var(--text);
	margin-bottom: 2px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
/* --link, not --cta — same reason as ReceiptChip's .jv-receipt-link: this <a>
   opens the referenced ERPNext document, and --cta is near-black, which left the
   title indistinguishable from the surrounding --text labels. */
.jv-card-link {
	color: var(--link);
	text-decoration: none;
}
.jv-card-link:hover {
	text-decoration: underline;
}
.jv-card-sub {
	font-size: 11.5px;
	color: var(--text-3);
	margin-bottom: 9px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-card-field {
	display: flex;
	justify-content: space-between;
	gap: 8px;
	padding: 4px 0;
	border-top: 1px solid var(--border);
	font-size: 12px;
}
.jv-card-field:first-of-type {
	border-top: 0;
}
.jv-card-k {
	color: var(--text-3);
	flex: none;
}
.jv-card-v {
	color: var(--text);
	font-weight: 500;
	text-align: right;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
/* reusable toast notifier (delete confirmations, "no data", any status) */
.jv-notes {
	position: absolute;
	top: 16px;
	left: 50%;
	transform: translateX(-50%);
	z-index: 90;
	display: flex;
	flex-direction: column;
	gap: 8px;
	align-items: center;
	pointer-events: none;
}
.jv-note {
	pointer-events: auto;
	display: flex;
	align-items: center;
	gap: 10px;
	min-width: 220px;
	max-width: 400px;
	padding: 10px 12px;
	background: var(--surface);
	border: 1px solid var(--border-2);
	border-radius: 11px;
	box-shadow: 0 10px 30px rgba(20, 20, 30, 0.18);
}
.jv-note-ic {
	flex: none;
	width: 22px;
	height: 22px;
	border-radius: 50%;
	display: flex;
	align-items: center;
	justify-content: center;
	color: #fff;
}
.jv-note.success .jv-note-ic {
	background: var(--green);
}
.jv-note.error .jv-note-ic {
	background: var(--red);
}
.jv-note.info .jv-note-ic {
	background: var(--cta);
	color: var(--cta-fg);
}
.jv-note-body {
	min-width: 0;
	flex: 1;
}
.jv-note-title {
	font-size: 12px;
	font-weight: 650;
	color: var(--text);
}
.jv-note-msg {
	font-size: 13px;
	color: var(--text);
}
.jv-note-x {
	flex: none;
	width: 24px;
	height: 24px;
	display: flex;
	align-items: center;
	justify-content: center;
	background: transparent;
	border: none;
	border-radius: 6px;
	color: var(--text-3);
	cursor: pointer;
}
.jv-note-x:hover {
	background: var(--surface-2);
	color: var(--text);
}
.jv-note-enter-active,
.jv-note-leave-active {
	transition: opacity 0.18s ease, transform 0.18s ease;
}
.jv-note-enter-from,
.jv-note-leave-to {
	opacity: 0;
	transform: translateY(-8px);
}

/* confirm dialog styles moved to components/shell/ConfirmDialog.vue */

/* proactive message toast */
.jv-toast {
	position: absolute;
	right: 20px;
	bottom: 22px;
	z-index: 70;
	display: flex;
	align-items: center;
	gap: 11px;
	width: 360px;
	max-width: calc(100% - 40px);
	padding: 13px 14px;
	background: var(--surface);
	border: 1px solid var(--border-2);
	border-radius: 13px;
	box-shadow: 0 12px 32px rgba(20, 20, 30, 0.22);
	cursor: pointer;
}
/* .jv-toast-ic removed — the toast icon is now <JarvisMark :size="30" :radius="8" />,
   which owns its own size, radius and gradient. */
.jv-toast-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--text);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-toast-preview {
	font-size: 12px;
	color: var(--text-3);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.jv-toast-open {
	flex: none;
	padding: 6px 12px;
	background: var(--cta);
	border: 1px solid var(--cta);
	border-radius: 7px;
	font-family: inherit;
	font-size: 12px;
	font-weight: 600;
	color: var(--cta-fg);
	cursor: pointer;
}
.jv-toast-x {
	flex: none;
	width: 26px;
	height: 26px;
	display: flex;
	align-items: center;
	justify-content: center;
	background: transparent;
	border: none;
	border-radius: 6px;
	color: var(--text-3);
	cursor: pointer;
}
.jv-toast-x:hover {
	background: var(--surface-2);
	color: var(--text);
}

/* ===== Macros ===== */
/* list rows */
.jv-macro-sub {
	display: flex;
	align-items: center;
	gap: 8px;
	font-size: 12px;
	color: var(--text-3);
	margin-top: 2px;
}
/* progress banner */
.jv-macrobar {
	display: flex;
	align-items: center;
	gap: 10px;
	padding: 10px 14px;
	border: 1px solid var(--cta);
	background: var(--cta-bg);
	border-radius: 11px;
}
.jv-macrobar.ok {
	border-color: var(--green);
	background: var(--green-bg);
}
.jv-macrobar.err {
	border-color: var(--red-bd);
	background: var(--red-bg);
}
.jv-macrobar.stopped {
	border-color: var(--border-2);
	background: var(--surface-1);
}
.jv-macrobar-dot {
	width: 11px;
	height: 11px;
	flex: none;
	border-radius: 99px;
	background: var(--cta);
}
.jv-macrobar-dot.spin {
	border: 2px solid var(--border-2);
	border-top-color: var(--cta);
	background: transparent;
	animation: jv-spin 0.7s linear infinite;
}
.jv-macrobar-txt {
	flex: 1;
	min-width: 0;
	font-size: 13px;
	font-weight: 550;
	color: var(--text);
}
.jv-macrobar-stop {
	flex: none;
	padding: 6px 14px;
	background: var(--surface);
	border: 1px solid var(--border-2);
	border-radius: 7px;
	font-family: inherit;
	font-size: 12.5px;
	font-weight: 600;
	color: var(--text-2);
	cursor: pointer;
}
.jv-macrobar-stop:hover {
	background: var(--red);
	border-color: var(--red);
	color: #fff;
}
.jv-macrobar-chip {
	font-size: 13px;
	font-weight: 600;
	color: var(--text);
}
/* save-as-macro card (in a message); the hand-off card is components/chat/GotoCard.vue */
.jv-macrocard {
	display: flex;
	align-items: center;
	gap: 11px;
	margin-top: 12px;
	padding: 11px 12px;
	border: 1px solid var(--border);
	background: var(--surface-1);
	border-radius: 11px;
}
.jv-macrocard-ic {
	flex: none;
	width: 34px;
	height: 34px;
	border-radius: 8px;
	display: flex;
	align-items: center;
	justify-content: center;
	background: var(--cta-bg);
	color: var(--cta);
}
.jv-macrocard-txt {
	flex: 1;
	min-width: 0;
	display: flex;
	flex-direction: column;
	gap: 1px;
}
.jv-macrocard-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--text);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.jv-macrocard-sub {
	font-size: 11.5px;
	color: var(--text-3);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.jv-macrocard-btn {
	flex: none;
	padding: 7px 13px;
	background: var(--cta);
	border: 1px solid var(--cta);
	border-radius: 8px;
	font-family: inherit;
	font-size: 12.5px;
	font-weight: 600;
	color: var(--cta-fg);
	cursor: pointer;
	transition: opacity 0.12s;
}
.jv-macrocard-btn:hover {
	opacity: 0.9;
}
.jv-macro-merged-badge {
	margin-left: 7px;
	font-size: 9.5px;
	font-weight: 650;
	letter-spacing: 0.05em;
	text-transform: uppercase;
	color: var(--green);
	background: var(--green-bg);
	border: 1px solid var(--green-bd);
	border-radius: 99px;
	padding: 1px 7px;
}
.jv-macro-merged-badge--pending {
	color: var(--amber);
	background: var(--amber-bg);
	border-color: var(--amber-bd);
}

/* rich action cards (doc confirm / email draft) */
.jv-action,
.jv-email {
	margin-top: 12px;
	border: 1px solid var(--border-2);
	border-radius: 14px;
	background: var(--surface);
}
.jv-email {
	overflow: hidden;
}
.jv-action-foot {
	border-radius: 0 0 13px 13px;
}
.jv-action-head {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 11px 14px;
	border-bottom: 1px solid var(--border);
}
.jv-action-head svg {
	flex: none;
}
.jv-action-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--text);
}
.jv-action-title b {
	font-weight: 700;
}
.jv-action-fields {
	padding: 4px 0;
}
.jv-action-row {
	display: flex;
	gap: 12px;
	padding: 6px 14px;
	font-size: 13px;
}
.jv-action-row:not(:last-child) {
	border-bottom: 1px solid var(--surface-2);
}
.jv-action-k {
	flex: none;
	width: 140px;
	color: var(--text-3);
	font-family: ui-monospace, Menlo, monospace;
	font-size: 12px;
}
.jv-action-v {
	flex: 1;
	min-width: 0;
	color: var(--text);
	word-break: break-word;
}
.jv-action-editrow {
	display: flex;
	align-items: flex-start;
	gap: 12px;
	padding: 7px 14px;
}
.jv-action-editrow > .jv-action-k {
	padding-top: 7px;
}
.jv-action-ctl {
	flex: 1;
	min-width: 0;
	position: relative;
}
.jv-action-input {
	width: 100%;
	box-sizing: border-box;
	font-family: inherit;
	font-size: 13px;
	line-height: 1.45;
	color: var(--text);
	background: var(--surface);
	border: 1px solid var(--border-2);
	border-radius: 7px;
	padding: 6px 9px;
	outline: none;
	resize: vertical;
	transition: border-color 0.12s, box-shadow 0.12s;
}
.jv-action-input:focus {
	border-color: var(--cta);
	box-shadow: 0 0 0 3px var(--cta-bg);
}
.jv-action-sel {
	cursor: pointer;
	appearance: auto;
}
.jv-action-link {
	position: relative;
}
.jv-action-editrow.changed .jv-action-input {
	border-color: var(--cta);
}
.jv-action-editrow.changed > .jv-action-k {
	color: var(--cta);
	font-weight: 600;
}
.jv-action-edithint {
	padding: 2px 14px 8px;
	font-size: 11.5px;
	color: var(--text-3);
	line-height: 1.4;
}
.jv-action-foot {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
	padding: 11px 14px;
	border-top: 1px solid var(--border);
	background: var(--surface-1);
}
.jv-action-primary {
	display: inline-flex;
	align-items: center;
	gap: 7px;
	font-family: inherit;
	height: 28px;
	padding: 0 10px;
	justify-content: center;
	font-size: 13px;
	font-weight: 500;
	line-height: 1;
	white-space: nowrap;
	flex: 0 0 auto;
	border-radius: 8px;
	cursor: pointer;
	background: var(--cta);
	color: var(--cta-fg);
	border: 1px solid var(--cta);
}
.jv-action-primary:hover {
	background: var(--text);
	color: var(--surface);
	border-color: var(--text);
}
.jv-action-2nd {
	display: inline-flex;
	align-items: center;
	gap: 7px;
	font-family: inherit;
	height: 28px;
	padding: 0 10px;
	justify-content: center;
	font-size: 13px;
	font-weight: 500;
	line-height: 1;
	white-space: nowrap;
	flex: 0 0 auto;
	border-radius: 8px;
	cursor: pointer;
	background: var(--surface);
	color: var(--text-2);
	border: 1px solid var(--border-2);
}
.jv-action-2nd:hover {
	background: var(--text);
	color: var(--surface);
	border-color: var(--text);
}
/* Dark mode: a black hover is invisible on the dark surface and the invert
   would flash a stark white button, so neutral buttons get a subtle elevated
   grey hover and primaries keep their colour (just brighter). */
.jv-dark .jv-iconbtn:hover,
.jv-dark .jv-artifact-head .jv-iconbtn:hover,
.jv-dark .jv-modelpill:hover,
.jv-dark .jv-confirm-no:hover,
.jv-dark .jv-action-2nd:hover {
	background: var(--surface-3) !important;
	color: var(--text) !important;
	border-color: var(--border-2) !important;
}
.jv-dark .jv-iconbtn:hover svg,
.jv-dark .jv-modelpill:hover svg {
	stroke: var(--text) !important;
}
.jv-dark .jv-modelpill:hover span {
	color: var(--text) !important;
}
.jv-dark .jv-confirm-yes:hover,
.jv-dark .jv-action-primary:hover {
	background: var(--cta) !important;
	color: var(--cta-fg) !important;
	border-color: var(--cta) !important;
	filter: brightness(1.18);
}
/* Parked before the user's latest message: only its number binds it now. */
.jv-pending-earlier {
	margin-left: 6px;
	padding: 1px 6px;
	border-radius: 999px;
	font-size: 11px;
	color: var(--text-3);
	background: var(--surface-2);
}
.jv-pending-age {
	margin-left: 6px;
	font-size: 11px;
	color: var(--text-3);
	white-space: nowrap;
}
.jv-pending-older-note {
	margin: 4px 14px 8px;
	font-size: 12px;
	color: var(--text-3);
}
/* Empty, it stays in the accessibility tree but out of the thread's flex gap. */
.jv-pending-older-note:empty {
	position: absolute;
	width: 1px;
	height: 1px;
	margin: 0;
	overflow: hidden;
	clip: rect(0 0 0 0);
}
/* The card's position in the parked stack. It is a selector, not decoration:
   "confirm 2" means this one. */
.jv-pending-num {
	margin-left: auto;
	font-size: 11.5px;
	font-weight: 600;
	color: var(--amber);
	white-space: nowrap;
}
/* The typed-approval hint. Quiet by design: the button is the primary path and
   this is the shortcut, so it must not compete with either action beside it. */
.jv-action-typehint {
	font-size: 12px;
	color: var(--text-3);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.jv-action-discard {
	margin-left: auto;
	display: inline-flex;
	align-items: center;
	gap: 6px;
	font-family: inherit;
	height: 28px;
	padding: 0 10px;
	justify-content: center;
	font-size: 13px;
	font-weight: 500;
	line-height: 1;
	white-space: nowrap;
	flex: 0 0 auto;
	border-radius: 8px;
	border: 1px solid var(--red-bd);
	background: var(--red-bg);
	color: var(--red);
	cursor: pointer;
	transition: background 0.12s, color 0.12s, border-color 0.12s;
}
.jv-action-discard:hover {
	background: var(--red);
	color: #fff;
	border-color: var(--red);
}
.jv-action-discard:hover svg {
	stroke: #fff;
}
/* A server draft card sits in the thread exactly like the confirmation card above: the card's
   own 12px margins give way to the wrapper's 12px top margin (the flex gap supplies the rest),
   so it is 12px + gap above and the gap alone below, as a .jv-action is. */
.jv-tool-draft {
	margin-top: 12px;
}
/* The stack's typed-approval hint, when its last card is a draft card with no line for it. The look of
   .jv-pending-older-note. */
.jv-stack-hint {
	margin: 4px 14px 8px;
	font-size: 12px;
	color: var(--text-3);
}
/* Where an assistant reply's text starts in the thread: the composer's left edge. A finished reply
   has no avatar (C-20), so the indent is 0; ChatView.toolDraft.spec.js pins it. */
.jv-thread-inner {
	--jv-reply-indent: 0px;
}
/* Every agent-side card and note that is a direct child of the thread starts where the replies
   do, not under the avatar: the receipts, the "didn't run" tile, the pending cards, the draft
   card, the File Box and report cards. The child combinator keeps the same components (the
   receipt in the shared read-only chat, the File Box card on the Approval Board) full width
   elsewhere. Only the left edge moves: the thread is a stretching column, so the right edge
   stays. User bubbles, day dividers and the full-width banners are not listed on purpose. */
.jv-thread-inner > :is(.jv-receipt, .jv-toolfail, .jv-action, .jv-tool-draft, .jv-fbw, .jv-rrc) {
	margin-left: var(--jv-reply-indent);
}
/* The stopped-reply event row: one plain line, as a receipt (ReceiptChip .jv-receipt). */
.jv-stopped {
	margin-left: var(--jv-reply-indent);
	display: flex;
	align-items: center;
	gap: 9px;
	font-size: 13px;
	line-height: 1.45;
	color: var(--text);
}
.jv-stopped-ico {
	flex: none;
	color: var(--text-3);
}
.jv-stopped-text {
	min-width: 0;
	overflow-wrap: anywhere;
}
/* The reply box column; the note above it shares its width and left edge. */
.jv-composer-col {
	max-width: 840px;
	margin: 0 auto;
}
/* A cancelled waiting message: the same quiet row, under the thread's reply indent. */
.jv-quiet-note {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 2px 0;
	font-size: 13px;
	color: var(--text-3);
}
.jv-stopped-time {
	margin-left: auto;
	flex: none;
	font-size: 12px;
	color: var(--text-3);
}
/* The two lines that already carry a 14px left margin keep it on top of the indent. */
.jv-thread-inner > :is(.jv-stack-hint, .jv-pending-older-note) {
	margin-left: calc(var(--jv-reply-indent) + 14px);
}
/* A reply's time/copy row (metabar) overlays under the reply instead of taking height (12-16 R2),
   like a user message's hover row. Whatever follows a reply that has one sits 16px (thread gap)
   + 16px = 32px below the reply's last line, so the 26px row fits inside that space and never
   covers a card or the next message. Hidden, the row ignores the pointer; hover or keyboard focus
   inside the reply brings it back. */
.jv-metabar {
	position: absolute;
	left: 0;
	top: 100%;
	margin-top: 0;
	gap: 14px;
	z-index: 1;
	pointer-events: none;
}
.jv-amsg:hover .jv-metabar,
.jv-amsg:focus-within .jv-metabar {
	pointer-events: auto;
}
@media (hover: none) {
	.jv-metabar {
		pointer-events: auto;
	}
}
.jv-thread-inner > .jv-amsg:has(.jv-metabar:not(:empty)) + * {
	margin-top: 16px;
}
/* The LAST finished reply keeps its row always, in the flow with its real height, so it covers
   nothing; what follows it sits the normal 16px thread gap below the row. Older replies keep the
   hover/focus overlay above (touch: always). */
.jv-metabar--last {
	position: static;
	margin-top: 12px;
	pointer-events: auto;
}
.jv-metabar--last .jv-msgbar {
	opacity: 1 !important;
}
.jv-thread-inner > .jv-amsg:has(.jv-metabar--last:not(:empty)) + * {
	margin-top: 0;
}
.jv-tool-draft :deep(.dc) {
	margin: 0;
}
.jv-safety-update {
	border-color: var(--border-2);
}
/* "What went wrong?" under a Bad reply: its own block, left-aligned with the reply text. An older
   reply's row is a 26px overlay under the reply, so the card starts below it. */
.jv-badcard-block {
	margin-top: 8px;
	max-width: 560px;
}
.jv-badcard-block--older {
	margin-top: 34px;
}
.jv-pending-body {
	padding: 11px 14px;
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.jv-pending-summary {
	font-size: 13.5px;
	line-height: 1.5;
	color: var(--text);
}
.jv-pending-note {
	font-size: 12px;
	line-height: 1.45;
	color: var(--text-3);
}
.jv-pending-expired {
	padding: 9px 11px;
	background: var(--surface-2);
	border: 1px solid var(--border);
	border-radius: 7px;
	color: var(--text-3);
	font-size: 12.5px;
	line-height: 1.45;
}
/* Collapsed wrapper for the raw dry-run JSON in the no-structured-card fallback.
   Mirrors PendingCard's own .jv-pcard-details so the two confirmation surfaces
   hide the same thing the same way. */
.jv-pending-details {
	margin: 0 14px 8px;
}
.jv-pending-details > summary {
	cursor: pointer;
	font-size: 11.5px;
	color: var(--text-3);
	user-select: none;
	padding: 2px 0;
}
.jv-pending-details > summary:hover {
	color: var(--text-2);
}
.jv-pending-details[open] > summary {
	margin-bottom: 6px;
}
.jv-pending-preview {
	margin: 0;
	padding: 9px 11px;
	background: var(--surface-2);
	border: 1px solid var(--border);
	border-radius: 7px;
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
	font-size: 11.5px;
	line-height: 1.5;
	color: var(--text);
	white-space: pre-wrap;
	word-break: break-word;
	max-height: 260px;
	overflow-y: auto;
}
.jv-pending-batch {
	margin: 0 14px 8px;
	padding-left: 18px;
	font-size: 12.5px;
	color: var(--text-2);
}
.jv-pending-batch li {
	margin: 2px 0;
}
.jv-action-primary:disabled,
.jv-action-discard:disabled {
	opacity: 0.55;
	cursor: default;
}
/* rollout-window note shown for a legacy gated-write / email card whose own
   action button was removed (issue #186, #12/#13). */
.jv-legacy-note {
	margin-top: 10px;
	padding: 9px 12px;
	border: 1px solid var(--amber-bd);
	background: var(--amber-bg);
	border-radius: 9px;
	font-size: 12.5px;
	line-height: 1.45;
	color: var(--text-2);
}
.jv-email-head {
	padding: 12px 14px 6px;
}
.jv-email-line {
	display: flex;
	gap: 10px;
	font-size: 13px;
	padding: 2px 0;
}
.jv-email-k {
	flex: none;
	width: 54px;
	color: var(--text-3);
}
.jv-email-v {
	color: var(--text-2);
	word-break: break-word;
}
.jv-email-subj {
	color: var(--text);
	font-weight: 600;
}
.jv-email-body {
	padding: 12px 14px 14px;
	font-size: 13px;
	line-height: 1.6;
	color: var(--text);
	white-space: pre-wrap;
	word-break: break-word;
	border-top: 1px solid var(--surface-2);
}

/* --- summary-first confirmation card (Task 1.3) --- */
/* The typed draft card wears the DraftCard look: grey header band with the title and a gray Badge,
   white body, buttons left. */
.jv-summary {
	margin-top: 12px;
	border-color: var(--border-2);
	border-radius: 12px;
	overflow: hidden;
}
.jv-summary .jv-action-head {
	background: color-mix(in srgb, var(--surface-2) 50%, var(--surface));
	border-bottom-color: var(--border-2);
}
.jv-summary .jv-action-title {
	font-size: 15px;
}
.jv-summary .jv-action-foot {
	border-top: 0;
	background: transparent;
	border-radius: 0;
	padding: 8px 14px 12px;
}
.jv-summary-body {
	padding: 11px 14px;
	display: flex;
	flex-direction: column;
	gap: 10px;
}
.jv-summary-headline {
	font-size: 13.5px;
	font-weight: 600;
	color: var(--text);
}
.jv-summary-fields {
	display: grid;
	grid-template-columns: max-content 1fr;
	gap: 4px 14px;
	margin: 0;
}
.jv-summary-fields dt {
	font-size: 10.5px;
	font-weight: 650;
	letter-spacing: 0.06em;
	text-transform: uppercase;
	color: var(--text-3);
	align-self: center;
}
.jv-summary-fields dd {
	margin: 0;
	font-size: 13.5px;
	color: var(--text);
}
.jv-summary-fields .jv-req {
	color: var(--red);
}
.jv-summary-diffrow {
	display: flex;
	align-items: baseline;
	gap: 8px;
	font-size: 13px;
	padding: 3px 0;
	flex-wrap: wrap;
}
.jv-summary-difflbl {
	font-weight: 600;
	color: var(--text-2);
	min-width: 120px;
}
.jv-summary-from {
	color: var(--text-3);
	text-decoration: line-through;
}
.jv-summary-arrow {
	color: var(--text-3);
}
.jv-summary-to {
	color: var(--green);
	font-weight: 600;
}
.jv-summary-nochange,
.jv-summary-loading {
	font-size: 12.5px;
	color: var(--text-3);
}
/* A draft that could not be built. Deliberately NOT jv-summary-loading's muted
   grey: this is a dead end, not a pending state, and it read as a placeholder. */
.jv-summary-err {
	display: flex;
	align-items: flex-start;
	gap: 8px;
	font-size: 12.5px;
	color: var(--red);
	line-height: 1.45;
}
.jv-summary-err svg {
	flex: none;
	margin-top: 1px;
}
.jv-summary-table {
	border: 1px solid var(--border);
	border-radius: 8px;
	overflow: hidden;
}
.jv-summary-table-h {
	padding: 7px 10px;
	background: var(--surface-2);
	font-size: 12px;
	font-weight: 650;
	color: var(--text-2);
	border-bottom: 1px solid var(--border);
}
.jv-summary-gridwrap {
	overflow-x: auto;
}
.jv-summary-grid {
	width: 100%;
	border-collapse: collapse;
	font-size: 12.5px;
}
.jv-summary-grid th {
	text-align: left;
	padding: 6px 10px;
	color: var(--text-3);
	font-weight: 600;
	font-size: 10.5px;
	letter-spacing: 0.05em;
	text-transform: uppercase;
	white-space: nowrap;
	background: var(--surface-1);
	border-bottom: 1px solid var(--border);
}
.jv-summary-grid td {
	padding: 5px 10px;
	color: var(--text);
	white-space: nowrap;
	border-bottom: 1px solid var(--border);
}
.jv-summary-grid tbody tr:last-child td {
	border-bottom: none;
}
/* ERPNext's value for a blank read-only cell (#647): muted, so it reads as
   calculated rather than proposed (the title says so). */
.jv-summary-grid td.jv-summary-computed {
	color: var(--text-2);
	font-variant-numeric: tabular-nums;
}
.jv-summary-computed-note {
	padding: 6px 10px 0;
	font-size: 11.5px;
	color: var(--text-3);
}
.jv-summary-hint {
	padding: 0 14px 11px;
	font-size: 12px;
	color: var(--text-3);
}

/* --- record draft panel --- */
.jv-draft-panel {
	position: relative;
	/* Of the overlay (the chat column), never the viewport: a definite max-width
	   also caps the flex item's automatic minimum, so a nowrap grid cannot hold
	   the panel wider than the column and push it under the sidebar (#776). */
	max-width: 92%;
	display: flex;
	flex-direction: column;
}
/* Drag handle on the inner (left) edge; 1px rule that lights up on hover/drag. */
.jv-draft-resizer {
	position: absolute;
	left: 0;
	top: 0;
	z-index: 3;
	height: 100%;
	width: 8px;
	margin-left: -4px;
	cursor: col-resize;
}
.jv-draft-resizer::before {
	content: "";
	position: absolute;
	left: 4px;
	top: 0;
	height: 100%;
	width: 1px;
	background: var(--cta);
	opacity: 0;
	transition: opacity 0.15s ease;
}
.jv-draft-resizer:hover::before,
.jv-draft-resizer-active::before {
	opacity: 1;
}
.jv-draft-panel-resizing {
	user-select: none;
}
:global(body.jv-col-resizing) {
	cursor: col-resize;
	user-select: none;
}
.jv-draft-badge {
	font-size: 10px;
	font-weight: 650;
	letter-spacing: 0.08em;
	text-transform: uppercase;
	color: var(--amber);
	background: var(--amber-bg);
	border: 1px solid var(--amber-bd);
	border-radius: 99px;
	padding: 3px 9px;
	margin-left: 8px;
}
.jv-rows-removed {
	padding: 6px 10px;
	margin-bottom: 6px;
	border-radius: 6px;
	border: 1px solid var(--red-bd);
	background: var(--red-bg);
	color: var(--red);
	font-size: 12px;
}
.jv-draft-parked {
	padding: 10px 12px;
	border: 1px solid var(--border);
	border-radius: 8px;
	color: var(--text-2);
	font-size: 13px;
}
.jv-draft-foot {
	display: flex;
	flex-wrap: wrap;
	gap: 8px;
	align-items: center;
	padding: 12px 16px;
	border-top: 1px solid var(--border);
}

/* artifact preview panel (right side-over) */
/* premium artifact-preview header actions (replaces the boxy .jv-iconbtn look) */
.jv-art-act,
.jv-art-close {
	flex: none;
	width: 32px;
	height: 32px;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	border-radius: 9px;
	border: 1px solid transparent;
	background: transparent;
	color: var(--text-3);
	cursor: pointer;
	text-decoration: none;
	transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease,
		transform 0.15s ease, box-shadow 0.15s ease;
}
.jv-art-act svg,
.jv-art-close svg {
	transition: transform 0.2s cubic-bezier(0.34, 1.56, 0.64, 1);
}
.jv-art-act:hover {
	background: var(--surface-2);
	border-color: var(--border);
	color: var(--text);
	transform: translateY(-1px);
	box-shadow: 0 4px 12px rgba(20, 20, 30, 0.1);
}
.jv-art-act:active {
	transform: translateY(0) scale(0.94);
}
.jv-art-divider {
	flex: none;
	width: 1px;
	height: 18px;
	margin: 0 3px;
	background: var(--border);
	border-radius: 1px;
}
.jv-art-close {
	border-radius: 50%;
}
.jv-art-close:hover {
	background: var(--red-bg);
	border-color: var(--red-bd);
	color: var(--red);
	box-shadow: 0 4px 12px rgba(220, 38, 38, 0.14);
}
.jv-art-close:hover svg {
	transform: rotate(90deg);
}
.jv-art-close:active {
	transform: scale(0.9);
}
.jv-artifact-panel:focus {
	outline: none;
}
.jv-artifact-overlay {
	position: absolute;
	inset: 0;
	z-index: 60;
	background: rgba(15, 15, 22, 0.32);
	display: flex;
	justify-content: flex-end;
}
.jv-dark .jv-artifact-overlay {
	background: rgba(0, 0, 0, 0.5);
}
.jv-artifact-panel {
	width: min(720px, 82%);
	height: 100%;
	background: var(--surface);
	border-left: 1px solid var(--border);
	display: flex;
	flex-direction: column;
	box-shadow: -14px 0 44px rgba(20, 20, 30, 0.14);
}
.jv-artifact-head {
	display: flex;
	align-items: center;
	gap: 9px;
	padding: 11px 12px 11px 14px;
	border-bottom: 1px solid var(--border);
	flex: none;
}
.jv-artifact-head svg {
	color: var(--text-3);
	flex: none;
}
.jv-artifact-head-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--text);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
	flex: 1;
	min-width: 0;
}
.jv-artifact-head .jv-iconbtn:hover {
	background: var(--text) !important;
	color: var(--surface) !important;
}
.jv-artifact-body {
	flex: 1;
	min-height: 0;
	overflow: auto;
	background: var(--surface-1);
	display: flex;
	flex-direction: column;
}
.jv-artifact-frame {
	flex: 1;
	width: 100%;
	border: 0;
	background: #fff;
}
/* Dark preview: the frame behind html/svg srcdoc follows the app surface (the
   srcdoc itself is themed by get_canvas's dark param); PDFs keep the white
   frame — pages are white paper either way. */
.jv-dark .jv-artifact-frame:not([title="PDF preview"]) {
	background: var(--surface-1);
}
.jv-artifact-img {
	max-width: 100%;
	height: auto;
	margin: auto;
	padding: 16px;
}
.jv-artifact-text {
	margin: 0;
	padding: 16px;
	font-size: 12.5px;
	line-height: 1.55;
	white-space: pre-wrap;
	word-break: break-word;
	color: var(--text);
	font-family: ui-monospace, "SF Mono", Menlo, monospace;
}
.jv-artifact-loading,
.jv-artifact-nopreview {
	margin: auto;
	padding: 30px;
	text-align: center;
	color: var(--text-3);
	font-size: 13px;
	display: flex;
	flex-direction: column;
	gap: 12px;
	align-items: center;
}
.jv-sheet-tabs {
	display: flex;
	gap: 4px;
	padding: 8px 10px;
	border-bottom: 1px solid var(--border);
	background: var(--surface);
	flex: none;
	overflow-x: auto;
}
.jv-sheet-tabs button {
	font-family: inherit;
	font-size: 12px;
	padding: 4px 10px;
	border: 1px solid var(--border);
	border-radius: 6px;
	background: var(--surface-1);
	color: var(--text-2);
	cursor: pointer;
	white-space: nowrap;
}
.jv-sheet-tabs button.on {
	background: var(--cta);
	color: var(--cta-fg);
	border-color: var(--cta);
}
.jv-sheet-scroll {
	flex: 1;
	min-height: 0;
	overflow: auto;
}
.jv-sheet {
	border-collapse: collapse;
	font-size: 12.5px;
	width: max-content;
	min-width: 100%;
}
.jv-sheet th,
.jv-sheet td {
	border: 1px solid var(--border);
	padding: 6px 10px;
	text-align: left;
	white-space: nowrap;
}
.jv-sheet th {
	background: var(--surface-2);
	font-weight: 600;
	color: var(--text);
	position: sticky;
	top: 0;
	z-index: 1;
}
.jv-sheet td {
	color: var(--text-2);
}
.jv-sheet tbody tr:nth-child(even) td {
	background: var(--surface);
}

.jv-slide-enter-active,
.jv-slide-leave-active {
	transition: opacity 0.18s ease;
}
.jv-slide-enter-active .jv-artifact-panel,
.jv-slide-leave-active .jv-artifact-panel {
	transition: transform 0.24s cubic-bezier(0.4, 0, 0.2, 1);
}
.jv-slide-enter-from,
.jv-slide-leave-to {
	opacity: 0;
}
.jv-slide-enter-from .jv-artifact-panel,
.jv-slide-leave-to .jv-artifact-panel {
	transform: translateX(100%);
}
.jv-err-link {
	font: inherit;
	color: inherit;
	background: none;
	border: 0;
	padding: 0;
	cursor: pointer;
	text-decoration: underline;
	text-underline-offset: 2px;
}
.jv-record-dock {
	display: flex;
	flex: none;
	height: 100%;
	min-width: 0;
}
</style>
