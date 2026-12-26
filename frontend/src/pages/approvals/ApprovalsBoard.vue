<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs
					:items="[{ label: 'Approval Board', route: { name: 'ApprovalsList' } }]"
				/>
			</template>
		</LayoutHeader>

		<!-- toolbar (§15.2): search · status · type facets · Refresh - no
		     Filter/Sort/Columns; the split view IS the workflow -->
		<div class="flex items-center justify-between gap-2 border-b px-5 py-3">
			<div class="flex flex-1 flex-wrap items-center gap-2 py-0.5">
				<div class="w-60 shrink-0 max-md:w-full">
					<FormControl
						type="text"
						placeholder="Search approvals"
						:modelValue="search"
						@update:modelValue="onSearch"
					/>
				</div>
				<div class="w-36 shrink-0 max-md:min-w-0 max-md:flex-1">
					<FormControl
						type="select"
						:options="STATUS_OPTIONS"
						:modelValue="filters.status || 'Pending'"
						@update:modelValue="(v) => setQuick('status', v)"
					/>
				</div>
				<div class="w-44 shrink-0 max-md:min-w-0 max-md:flex-1">
					<FormControl
						type="select"
						:options="typeOptions"
						:modelValue="filters.document_type || ''"
						@update:modelValue="(v) => setQuick('document_type', v)"
					/>
				</div>
			</div>
			<Button
				:tooltip="'Refresh'"
				label="Refresh"
				icon="refresh-cw"
				:loading="loading"
				@click="refreshAll()"
			/>
		</div>

		<!-- Keep both review panes usable at phone widths. A 360px rail plus a
		     detail pane previously made the latter unreachable: the page clipped
		     its horizontal overflow. Stack below lg, like AgentRunsBoard, and let
		     each pane keep its own vertical scroll. -->
		<div
			ref="splitView"
			data-testid="approvals-split-view"
			class="flex min-h-0 flex-1 flex-col lg:flex-row"
		>
			<!-- LEFT rail: inbox-style rows on a standing gray-1 surface so the
			     selected row's white chip + shadow reads in light mode (CRM
			     sidebar pattern; dark gray-1 ≠ surface-selected per §2.5) -->
			<div
				data-testid="approvals-rail"
				:style="{ '--approvals-rail-w': railWidth + 'px' }"
				class="max-h-[30vh] w-full shrink-0 overflow-y-auto border-b bg-surface-gray-1 lg:max-h-none lg:w-[var(--approvals-rail-w)] lg:max-w-[60%] lg:border-b-0 lg:border-r"
			>
				<!-- "Waiting for your reply" strip (notify-approvals Part 3): prose
				     questions the agent asked in chat — derived server-side
				     (envelope.awaiting_reply, page 1 only), no approval row behind
				     them, so the answer happens in the conversation. Hidden when
				     empty; refreshes with every normal list refresh. -->
				<div v-if="awaitingReply.length" class="border-b">
					<div
						class="px-4 pb-1 pt-3 text-2xs font-medium uppercase tracking-wide text-ink-gray-7"
					>
						Waiting for your reply
					</div>
					<div class="flex flex-col divide-y">
						<button
							v-for="w in awaitingReply"
							:key="w.conversation"
							class="flex w-full items-start gap-3 px-4 py-2.5 text-left hover:bg-surface-gray-2"
							@click="openConversation(w)"
						>
							<FeatherIcon
								name="message-circle"
								class="mt-1 size-3.5 shrink-0 text-ink-gray-5"
							/>
							<div class="min-w-0 flex-1">
								<div class="truncate text-base text-ink-gray-9">
									{{ w.title || w.conversation }}
								</div>
								<div class="mt-0.5 truncate text-sm text-ink-gray-7">
									{{ w.question_excerpt }}
								</div>
								<div class="mt-1 flex items-center gap-2">
									<Tooltip :text="exactDate(w.last_at)">
										<span class="whitespace-nowrap text-sm text-ink-gray-7">{{
											timeAgo(w.last_at)
										}}</span>
									</Tooltip>
								</div>
							</div>
						</button>
					</div>
				</div>
				<!-- Create/update cards still open in the viewer's chats (envelope
				     open_drafts, first page only). Read-only: a row opens the chat,
				     where the card is edited and confirmed. Pending view only. -->
				<section
					v-if="isPending && openDrafts.length"
					class="border-b"
					aria-labelledby="drafts-title"
				>
					<div
						id="drafts-title"
						class="px-4 pb-1 pt-3 text-2xs font-medium uppercase tracking-wide text-ink-gray-7"
					>
						Drafts open in your chats
					</div>
					<div class="flex flex-col divide-y">
						<button
							v-for="d in openDrafts"
							:key="d.conversation"
							class="flex w-full items-start gap-3 px-4 py-2.5 text-left hover:bg-surface-gray-2"
							@click="openConversation(d)"
						>
							<FeatherIcon
								name="file-text"
								class="mt-1 size-3.5 shrink-0 text-ink-gray-5"
							/>
							<div class="min-w-0 flex-1">
								<div class="truncate text-base text-ink-gray-9">
									{{ d.summary || draftLabel(d) }}
								</div>
								<div class="mt-0.5 truncate text-sm text-ink-gray-7">
									{{ d.title || "Untitled chat" }}
								</div>
								<div class="mt-1 flex items-center gap-2">
									<Badge variant="subtle" theme="gray" :label="draftLabel(d)" />
									<Tooltip :text="exactDate(d.last_at)">
										<span class="whitespace-nowrap text-sm text-ink-gray-7">{{
											timeAgo(d.last_at)
										}}</span>
									</Tooltip>
								</div>
							</div>
						</button>
					</div>
				</section>
				<!-- Background reports that finished in the viewer's chats and weren't
				     shown there yet (envelope ready_reports, first page only). A row
				     opens the chat, where the report card shows the results. -->
				<section
					v-if="isPending && readyReports.length"
					class="border-b"
					aria-labelledby="reports-title"
				>
					<div
						id="reports-title"
						class="px-4 pb-1 pt-3 text-2xs font-medium uppercase tracking-wide text-ink-gray-7"
					>
						Reports ready in your chats
					</div>
					<div class="flex flex-col divide-y">
						<button
							v-for="r in readyReports"
							:key="r.conversation + ':' + r.run"
							class="flex w-full items-start gap-3 px-4 py-2.5 text-left hover:bg-surface-gray-2"
							@click="openConversation(r)"
						>
							<FeatherIcon
								name="bar-chart-2"
								class="mt-1 size-3.5 shrink-0 text-ink-gray-5"
							/>
							<div class="min-w-0 flex-1">
								<div class="truncate text-base text-ink-gray-9">
									{{ r.report_name }}
								</div>
								<div class="mt-0.5 truncate text-sm text-ink-gray-7">
									{{ [r.filters, r.title].filter(Boolean).join(" · ") }}
								</div>
								<div class="mt-1 flex items-center gap-2">
									<Tooltip :text="exactDate(r.ready_at)">
										<span class="whitespace-nowrap text-sm text-ink-gray-7"
											>Ready {{ timeAgo(r.ready_at) }}</span
										>
									</Tooltip>
								</div>
							</div>
						</button>
					</div>
				</section>
				<!-- "Needs your decision" (one inbox): held File Box writes, the
				     viewer's own chat cards and, for a reviewer, wiki notes - each
				     pauses a run until someone decides, so they lead. Pending view
				     only; the toolbar's search + type filter apply. -->
				<section v-if="showActions" class="border-b" aria-labelledby="actions-title">
					<button
						class="flex w-full items-center gap-1.5 px-4 pb-1 pt-3 text-left"
						:aria-expanded="actionsOpen ? 'true' : 'false'"
						aria-controls="actions-body"
						@click="actionsOpen = !actionsOpen"
					>
						<FeatherIcon
							:name="actionsOpen ? 'chevron-down' : 'chevron-right'"
							class="size-3.5 shrink-0 text-ink-gray-5"
							aria-hidden="true"
						/>
						<span
							id="actions-title"
							class="text-2xs font-medium uppercase tracking-wide text-ink-gray-7"
							>Needs your decision ({{ decisionCount }})</span
						>
					</button>
					<div v-if="actionsOpen" id="actions-body">
						<div
							v-if="actionsError"
							role="alert"
							class="flex items-center gap-3 px-4 py-2 text-sm"
						>
							<span class="min-w-0 flex-1 text-ink-red-5">{{ actionsError }}</span>
							<Button
								variant="subtle"
								size="sm"
								label="Try again"
								@click="loadActions()"
							/>
						</div>
						<div class="flex flex-col divide-y">
							<!-- a sheet still listing shows, but opens nothing yet -->
							<component
								:is="a.collecting ? 'div' : 'button'"
								v-for="a in visibleActions"
								:key="a.key"
								class="flex w-full items-start gap-3 px-4 py-3 text-left"
								:class="
									a.key === selectedKey
										? 'bg-surface-selected shadow-sm'
										: a.collecting
										? ''
										: 'hover:bg-surface-gray-2'
								"
								@click="a.collecting || onActionClick(a)"
							>
								<div class="min-w-0 flex-1">
									<div class="truncate text-base text-ink-gray-9">
										{{ a.title }}
									</div>
									<div class="mt-0.5 truncate text-sm text-ink-gray-7">
										{{ a.meta }}
									</div>
									<div class="mt-1 flex items-center gap-2">
										<Badge
											variant="subtle"
											:theme="KIND_THEME[a.kind]"
											:label="KIND_LABEL[a.kind]"
										/>
										<Badge
											v-if="a.kind === 'held' || a.kind === 'chat'"
											variant="subtle"
											theme="gray"
											:label="actionRowType(a)"
										/>
										<Tooltip :text="exactDate(a.created_at)">
											<span
												class="whitespace-nowrap text-sm text-ink-gray-7"
												>{{ timeAgo(a.created_at) }}</span
											>
										</Tooltip>
									</div>
								</div>
								<Badge
									class="mt-0.5 shrink-0"
									variant="subtle"
									:theme="a.badge.theme"
									:label="a.badge.label"
								/>
								<span v-if="a.collecting" class="sr-only"
									>Opens for review once the run pauses.</span
								>
							</component>
							<!-- a routine run waiting for its approval: a decision, not a question -->
							<button
								v-for="row in routineRows"
								:key="row.name"
								class="flex w-full items-start gap-3 px-4 py-3 text-left"
								:class="
									row.name === selectedId
										? 'bg-surface-selected shadow-sm'
										: 'hover:bg-surface-gray-2'
								"
								@click="onRowClick(row)"
							>
								<div class="min-w-0 flex-1">
									<div class="truncate text-base text-ink-gray-9">
										{{ row.title || row.name }}
									</div>
									<div class="mt-1 flex items-center gap-2">
										<Badge variant="subtle" theme="gray" label="Routine" />
										<Tooltip :text="exactDate(row.creation)">
											<span
												class="whitespace-nowrap text-sm text-ink-gray-7"
												>{{ timeAgo(row.creation) }}</span
											>
										</Tooltip>
									</div>
								</div>
								<Badge
									class="mt-0.5 shrink-0"
									variant="subtle"
									:theme="STATUS_THEME[row.status] || 'gray'"
									:label="row.status"
								/>
							</button>
						</div>
						<div
							v-if="wikiTotal > wikiShown"
							class="border-t px-4 py-2 text-sm text-ink-gray-7"
						>
							{{ wikiShown }} of {{ wikiTotal }} wiki notes
						</div>
					</div>
				</section>
				<template v-if="questionRows.length">
					<div
						v-if="showActions"
						class="px-4 pb-1 pt-3 text-2xs font-medium uppercase tracking-wide text-ink-gray-7"
					>
						Questions
					</div>
					<div class="flex flex-col divide-y">
						<button
							v-for="row in questionRows"
							:key="row.name"
							class="flex w-full items-start gap-3 px-4 py-3 text-left"
							:class="
								row.name === selectedId
									? 'bg-surface-selected shadow-sm'
									: 'hover:bg-surface-gray-2'
							"
							@click="onRowClick(row)"
						>
							<div class="min-w-0 flex-1">
								<div class="truncate text-base text-ink-gray-9">
									{{ row.title || row.name }}
								</div>
								<!-- a reviewer needs to know whose question this is -->
								<div
									v-if="
										row.review_scoped &&
										row.requester_name &&
										!row.is_requester
									"
									class="mt-0.5 truncate text-sm text-ink-gray-7"
								>
									From {{ row.requester_name }}
								</div>
								<div class="mt-1 flex items-center gap-2">
									<!-- source: Chat and File Box both gray (NULL = File Box) -->
									<Badge variant="subtle" theme="gray" :label="sourceOf(row)" />
									<Badge variant="subtle" theme="gray" :label="docType(row)" />
									<Tooltip v-if="row.shared" text="Shared with you for review">
										<Badge variant="subtle" theme="blue" label="Shared" />
									</Tooltip>
									<!-- a decided question whose decision did not reach the chat -->
									<Badge
										v-if="row.continuation === 'failed'"
										variant="subtle"
										theme="red"
										label="Not sent to chat"
									/>
									<Tooltip :text="exactDate(row.creation)">
										<span class="whitespace-nowrap text-sm text-ink-gray-7">{{
											timeAgo(row.creation)
										}}</span>
									</Tooltip>
								</div>
							</div>
							<Badge
								class="mt-0.5 shrink-0"
								variant="subtle"
								:theme="STATUS_THEME[row.status] || 'gray'"
								:label="row.status"
							/>
						</button>
					</div>
					<div class="flex items-center justify-between gap-2 border-t px-4 py-2">
						<Button
							v-if="hasMore"
							variant="ghost"
							label="Load More"
							:loading="loading"
							@click="loadMore()"
						/>
						<div v-else />
						<div class="text-sm text-ink-gray-7">
							{{ questionRows.length }} of
							{{ railTotal - routineRows.length }} questions
						</div>
					</div>
				</template>
				<!-- h-full centering only when the strip or the group isn't occupying
				     the column — otherwise the 100%-height block would force the rail
				     to scroll. Empty waits for the decision rows too, so it never
				     flashes before they arrive. -->
				<div
					v-else-if="loading || (isPending && !actionsLoaded)"
					class="flex items-center justify-center"
					:class="stripsShown || showActions ? 'py-16' : 'h-full'"
				>
					<JvSpinner />
				</div>
				<div
					v-else-if="!showActions"
					class="flex flex-col items-center justify-center gap-3 px-6 text-center"
					:class="stripsShown ? 'py-16' : 'h-full'"
				>
					<FeatherIcon :name="emptyState.icon" class="size-7.5 text-ink-gray-5" />
					<div class="flex flex-col items-center gap-1">
						<span class="text-lg font-medium text-ink-gray-8">{{
							emptyState.title
						}}</span>
						<span class="text-p-base text-ink-gray-7">{{
							emptyState.description
						}}</span>
					</div>
				</div>
			</div>

			<!-- Split handle (lg and up; below lg the rail is stacked, so it is hidden
			     and its handlers refuse to act). 8px hit area straddling the rail's
			     border; the visible line shows on hover, drag and keyboard focus. -->
			<div
				v-bind="railSeparatorProps"
				data-testid="approvals-rail-resizer"
				class="group relative z-10 -mx-1 hidden w-2 shrink-0 cursor-col-resize touch-none outline outline-2 -outline-offset-2 outline-transparent focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-outline-gray-4 lg:block"
			>
				<span
					class="pointer-events-none absolute inset-y-0 left-1/2 w-0.5 -translate-x-1/2 transition-colors group-hover:bg-surface-gray-4 group-focus-visible:bg-surface-gray-5"
					:class="railDragging ? 'bg-surface-gray-5' : ''"
				/>
			</div>

			<!-- RIGHT pane: review + act on the selected approval -->
			<!-- min-w-0 prevents a long detail/control row from widening the desktop
			     split view beyond its container. -->
			<div
				ref="detailPane"
				tabindex="-1"
				data-testid="approvals-detail"
				aria-label="Approval detail"
				class="min-h-0 min-w-0 flex-1 overflow-y-auto outline-none"
			>
				<!-- a held write / chat card / wiki note: its own detail, keyed so every
				     selection mounts (and loads) a fresh one -->
				<div
					v-if="selectedKey"
					class="approval-record-preview mx-auto w-full max-w-3xl px-4 py-6 sm:px-8"
				>
					<div class="flex items-center gap-3">
						<h1 class="min-w-0 flex-1 truncate text-xl font-semibold text-ink-gray-9">
							{{ selectedAction ? selectedAction.title : KIND_LABEL[selectedKind] }}
						</h1>
						<!-- a row beyond the rail has only its kind for a heading: no chip
						     repeating it -->
						<template v-if="selectedAction">
							<Badge
								variant="subtle"
								:theme="KIND_THEME[selectedKind]"
								:label="KIND_LABEL[selectedKind]"
							/>
							<Badge
								variant="subtle"
								:theme="selectedAction.badge.theme"
								:label="selectedAction.badge.label"
							/>
						</template>
					</div>
					<div class="mt-4">
						<WikiProposalDetail
							v-if="selectedKind === 'wiki'"
							:key="selectedKey"
							ref="actionDetail"
							:name="selectedName"
							:proposal="selectedAction ? selectedAction.raw : null"
							:loaded="actionsLoaded"
							:on-decided="settleSelected"
							:on-changed="loadActions"
						/>
						<PendingChatDetail
							v-else-if="selectedKind === 'chat'"
							:key="selectedKey"
							ref="actionDetail"
							:name="selectedName"
							:on-decided="settleSelected"
						/>
						<SheetDetail
							v-else-if="selectedKind === 'sheet'"
							:key="selectedKey"
							ref="actionDetail"
							:name="selectedName"
							:on-decided="settleSelected"
							:on-changed="loadActions"
							:show-file-name="!selectedAction"
						/>
						<PendingActionDetail
							v-else
							:key="selectedKey"
							ref="actionDetail"
							:name="selectedName"
							:on-decided="settleSelected"
							:on-kind="correctSelected"
						/>
					</div>
				</div>
				<div v-else-if="actionLinkPending" class="flex h-full items-center justify-center">
					<JvSpinner />
				</div>
				<div
					v-else-if="!selectedId"
					class="flex h-full flex-col items-center justify-center gap-3 px-8 text-center"
				>
					<FeatherIcon name="inbox" class="size-7.5 text-ink-gray-5" />
					<div class="flex flex-col items-center gap-1">
						<span class="text-lg font-medium text-ink-gray-8">Select an approval</span>
						<span class="text-p-base text-ink-gray-7">
							Pick a request from the list to review it, decide or tag someone in the
							comments.
						</span>
					</div>
				</div>
				<div
					v-else-if="paneError"
					class="flex h-full flex-col items-center justify-center gap-1 px-8 text-center"
				>
					<div class="text-lg font-medium text-ink-gray-8">Approval not found</div>
					<div class="text-p-base text-ink-gray-7">{{ paneError }}</div>
				</div>
				<div v-else-if="!selected" class="flex h-full items-center justify-center">
					<JvSpinner />
				</div>
				<div
					v-else-if="selected.source === 'Routine' && routineCard === undefined"
					class="flex h-full items-center justify-center"
				>
					<JvSpinner />
				</div>
				<!-- a routine's request: its own card (every change in full, ticks, the answer).
				     No card for the caller (not theirs, not found) falls back to the generic pane -->
				<div
					v-else-if="routineCard"
					data-testid="routine-pane"
					class="mx-auto w-full max-w-3xl px-4 py-6 sm:px-8"
				>
					<div class="flex items-center gap-3">
						<h1 class="min-w-0 flex-1 truncate text-xl font-semibold text-ink-gray-9">
							{{ routineCard.title || selected.title || selected.name }}
						</h1>
						<Button
							v-if="routineCard.chat"
							variant="subtle"
							label="Open chat"
							iconLeft="message-circle"
							data-testid="routine-open-chat"
							@click="router.push(routerPath(routineCard.chat))"
						/>
					</div>
					<p
						v-if="routineCard.open"
						class="mb-0 mt-3 text-base text-ink-gray-8"
						data-testid="routine-line"
					>
						{{ routineCard.agent_name || "The agent" }}
						{{
							routineCard.noun === "email"
								? "wants to send these emails. Nothing is sent until you approve."
								: "wants to make these changes. Nothing changes until you approve."
						}}
					</p>
					<div class="mt-4 flex flex-col gap-3">
						<div
							v-if="routineCard.agent_name"
							class="flex items-center gap-2 leading-5"
						>
							<div class="w-[35%] min-w-20 shrink-0 text-sm text-ink-gray-7">
								Agent
							</div>
							<div class="flex w-[65%] items-center gap-2 text-base text-ink-gray-8">
								<AgentAvatar :avatar="routineCard.avatar" size="xs" />
								<span class="truncate">{{ routineCard.agent_name }}</span>
							</div>
						</div>
						<div v-if="routineStarted" class="flex items-center gap-2 leading-5">
							<div class="w-[35%] min-w-20 shrink-0 text-sm text-ink-gray-7">
								Started
							</div>
							<div class="flex w-[65%] items-center text-base text-ink-gray-8">
								{{ routineStarted }}
							</div>
						</div>
						<div
							v-if="(routineCard.also_on || []).length"
							class="flex items-center gap-2 leading-5"
						>
							<div class="w-[35%] min-w-20 shrink-0 text-sm text-ink-gray-7">
								Also sent to
							</div>
							<div class="flex w-[65%] items-center text-base text-ink-gray-8">
								Your {{ routineCard.also_on.join(", ") }}
							</div>
						</div>
					</div>
					<div class="mt-6">
						<RoutineApprovalCard
							:key="routineCard.request"
							:card="routineCard"
							@decided="onRoutineDecided"
						/>
					</div>
				</div>
				<div v-else class="mx-auto w-full max-w-3xl px-4 py-6 sm:px-8">
					<!-- 1. title row -->
					<div class="flex items-center gap-3">
						<h1 class="min-w-0 flex-1 truncate text-xl font-semibold text-ink-gray-9">
							{{ selected.title || selected.name }}
						</h1>
						<Badge
							variant="subtle"
							:theme="STATUS_THEME[selected.status] || 'gray'"
							:label="selected.status"
						/>
						<Tooltip v-if="selected.shared" text="Shared with you for review">
							<Badge variant="subtle" theme="blue" label="Shared" />
						</Tooltip>
						<!-- a review-scoped Chat question is answered, never entered: the requester
						     has "Answer in chat" and the conversation chip below -->
						<Button
							v-if="selected.conversation && !scoped"
							variant="subtle"
							:label="
								selected.origin_page === 'dashboards'
									? 'Open Builder'
									: 'Open Chat'
							"
							iconLeft="message-circle"
							@click="openChat"
						/>
						<Button
							v-if="Number(selected.count_entry)"
							variant="solid"
							label="Record physical count"
							iconLeft="clipboard"
							@click="openCountPlan"
						/>
					</div>

					<!-- 2. question + meta rows -->
					<div class="mt-4 text-base text-ink-gray-8">
						{{ selected.question || selected.title }}
					</div>
					<div class="mt-4 flex flex-col gap-3">
						<div class="flex items-center gap-2 leading-5">
							<div class="w-[35%] min-w-20 shrink-0 text-sm text-ink-gray-7">
								Type
							</div>
							<div class="flex w-[65%] items-center text-base">
								<Badge variant="subtle" theme="gray" :label="selectedDocType" />
							</div>
						</div>
						<div
							v-if="selected.ref_doctype && selected.ref_name"
							class="flex items-center gap-2 leading-5"
						>
							<div class="w-[35%] min-w-20 shrink-0 text-sm text-ink-gray-7">
								Reference
							</div>
							<div class="flex w-[65%] items-center text-base">
								<a
									:href="refUrl"
									target="_blank"
									rel="noopener"
									class="flex min-w-0 items-center gap-1 text-ink-gray-8 hover:underline"
								>
									<span class="truncate"
										>{{ selected.ref_doctype }} {{ selected.ref_name }}</span
									>
									<FeatherIcon
										name="external-link"
										class="size-3.5 shrink-0 text-ink-gray-5"
									/>
								</a>
							</div>
						</div>
						<div class="flex items-center gap-2 leading-5">
							<div class="w-[35%] min-w-20 shrink-0 text-sm text-ink-gray-7">
								Created
							</div>
							<div class="flex w-[65%] items-center text-base text-ink-gray-8">
								<Tooltip :text="exactDate(selected.creation)">
									<span>{{ timeAgo(selected.creation) }}</span>
								</Tooltip>
							</div>
						</div>
						<div v-if="scoped" class="flex items-center gap-2 leading-5">
							<div class="w-[35%] min-w-20 shrink-0 text-sm text-ink-gray-7">
								Requested by
							</div>
							<div class="flex w-[65%] items-center text-base text-ink-gray-8">
								<span class="truncate">{{
									selected.requester_name || selected.requester
								}}</span>
							</div>
						</div>
						<div v-if="scoped" class="flex items-start gap-2 leading-5">
							<div class="w-[35%] min-w-20 shrink-0 pt-0.5 text-sm text-ink-gray-7">
								Reviewers
							</div>
							<div class="flex w-[65%] flex-wrap items-center gap-1.5 text-base">
								<div
									v-for="r in reviewers"
									:key="r.user"
									class="flex h-6 items-center gap-1 rounded bg-surface-gray-2 px-2 text-sm text-ink-gray-8"
								>
									<span class="truncate">{{ r.full_name || r.user }}</span>
									<Button
										v-if="canManage"
										variant="ghost"
										icon="x"
										class="-mr-1.5 !h-6 !w-6"
										:label="'Remove ' + (r.full_name || r.user)"
										tooltip="Remove their access to this question and its comments"
										:disabled="tagging"
										@click="removeReviewer(r)"
									/>
								</div>
								<span v-if="!reviewers.length" class="text-sm text-ink-gray-7"
									>No reviewer tagged</span
								>
							</div>
						</div>
						<div
							v-if="selected.conversation"
							class="flex items-center gap-2 leading-5"
						>
							<div class="w-[35%] min-w-20 shrink-0 text-sm text-ink-gray-7">
								Conversation
							</div>
							<div class="flex w-[65%] items-center text-base">
								<router-link
									:to="
										conversationRoute(
											selected.conversation,
											selected.origin_page
										)
									"
									class="inline-flex h-6 min-w-0 items-center gap-1.5 rounded bg-surface-gray-2 px-2 text-sm text-ink-gray-8 hover:bg-surface-gray-3"
								>
									<FeatherIcon
										name="message-circle"
										class="size-3.5 shrink-0 text-ink-gray-5"
									/>
									<span class="truncate">{{ selected.conversation }}</span>
								</router-link>
							</div>
						</div>
					</div>

					<div class="mt-4">
						<!-- 3. context -->
						<DocSection v-if="selected.context_md" :label="contextLabel">
							<!-- #793: a Chat ask's lead-in is agent-derived text, so it is shown as
							     literal text: no Markdown, no live link, no v-html -->
							<div
								v-if="contextIsPlain"
								data-testid="approval-context-plain"
								dir="auto"
								class="prose prose-sm max-w-none whitespace-pre-wrap [overflow-wrap:anywhere]"
								v-text="selected.context_md"
							/>
							<!-- O1: renderMarkdown from @/markdown (escapes HTML first - safe) -->
							<div v-else class="prose prose-sm max-w-none" v-html="contextHtml" />
						</DocSection>

						<!-- 4. decision -->
						<DocSection label="Decision" :collapsible="false">
							<template v-if="selected.status === 'Pending'">
								<!-- a Document Intake review: its own form, answers as JSON -->
								<IntakeReviewDetail
									v-if="selected.source === 'Intake' && selected.can_act"
									:key="selected.name"
									:approval="selected"
									:on-decided="onIntakeDecided"
								/>
								<div v-else-if="selected.can_act">
									<!-- the LLM's options are varied per chat - selectable chips;
									     hidden when they merely restate Approve/Reject -->
									<div v-if="showOptionChips" class="flex flex-wrap gap-2">
										<Button
											v-for="opt in options"
											:key="opt"
											:label="opt"
											:variant="selectedOption === opt ? 'solid' : 'subtle'"
											@click="toggleOption(opt)"
										/>
									</div>
									<FormControl
										v-if="!chatAnswerOnly"
										type="textarea"
										:class="showOptionChips ? 'mt-3' : ''"
										:placeholder="
											freeformReviewer
												? 'Your answer'
												: 'Add a note - optional'
										"
										:modelValue="note"
										@update:modelValue="(v) => (note = v)"
									/>
									<div
										data-testid="approval-decision-actions"
										class="flex flex-wrap items-center gap-2"
										:class="chatAnswerOnly ? '' : 'mt-3'"
									>
										<!-- chat asks without options are free-form questions: a
										     verdict decide() would be meaningless — answer in the
										     conversation instead (decide resumes chat only for
										     options-bearing rows) -->
										<Button
											v-if="chatAnswerOnly"
											variant="solid"
											:label="
												selected.origin_page === 'dashboards'
													? 'Answer in builder'
													: 'Answer in chat'
											"
											iconLeft="message-circle"
											@click="openChat"
										/>
										<template v-else>
											<Button
												variant="solid"
												:label="
													sourceOf(selected) === 'Agent Review'
														? 'Acknowledge review'
														: 'Approve'
												"
												:loading="deciding === 1"
												:disabled="approvalBusy || approveBlocked"
												@click="submitDecide(1)"
											/>
											<Button
												variant="subtle"
												theme="red"
												label="Reject"
												:loading="deciding === 0"
												:disabled="approvalBusy"
												@click="submitDecide(0)"
											/>
										</template>
										<!-- Ignore: clear it off the board without acting — no
										     verdict, no chat resume; reversible via Restore -->
										<Button
											v-if="canManage"
											variant="ghost"
											label="Ignore"
											iconLeft="bell-off"
											:tooltip="'Dismiss without acting. The assistant is not told anything'"
											:loading="dismissing"
											:disabled="approvalBusy"
											@click="submitDismiss"
										/>
										<!-- tag for review. A review-scoped Chat question: the requester's
										     explicit reviewer grant (tag/untag endpoints, chips in the meta
										     rows). Anything else: the DocShare path DocMetaPanel's "Shared
										     with" block uses (same docmeta object, so the Record details
										     block stays in sync) -->
										<Popover
											v-if="canTag"
											class="ml-auto"
											placement="bottom-end"
										>
											<template #target="{ togglePopover }">
												<Button
													variant="subtle"
													size="sm"
													label="Tag for review"
													iconLeft="user-plus"
													:tooltip="
														scoped
															? 'Invite an administrator to answer this question'
															: 'Share this approval so a colleague can review it'
													"
													@click="openTagPicker(togglePopover)"
												/>
											</template>
											<template #body>
												<div
													data-testid="approval-tag-picker"
													class="my-2 w-[320px] max-w-[calc(100vw-2rem)] rounded-lg bg-surface-modal p-3 shadow-2xl ring-1 ring-black ring-opacity-5"
												>
													<div
														v-if="!scoped && shares.length"
														class="mb-2 flex flex-wrap gap-1.5"
													>
														<div
															v-for="s in shares"
															:key="s.user"
															class="flex h-6 items-center gap-1 rounded bg-surface-gray-2 px-2 text-sm text-ink-gray-8"
														>
															<span class="truncate">{{
																s.full_name || s.user
															}}</span>
															<Button
																variant="ghost"
																icon="x"
																class="!h-4 !w-4"
																@click="
																	docmeta.toggleShare(
																		s.user,
																		'remove'
																	)
																"
															/>
														</div>
													</div>
													<Autocomplete
														:options="tagOptions"
														:modelValue="null"
														placeholder="Tag a colleague…"
														@update:modelValue="
															(opt) => opt && addTag(opt)
														"
													/>
												</div>
											</template>
										</Popover>
									</div>
									<div class="mt-2 text-sm text-ink-gray-7">
										{{ decisionHint }}
									</div>
								</div>
								<div v-else class="text-sm text-ink-gray-7">
									Waiting for a decision - comment below and @mention someone who
									can approve.
								</div>
							</template>
							<template v-else>
								<div class="text-base text-ink-gray-8">
									{{ selected.decision }}
								</div>
								<div v-if="decidedLine" class="mt-2 text-sm text-ink-gray-7">
									{{ decidedLine }}
								</div>
								<!-- a review-scoped question's decision that did not reach the
								     requester's chat: persistent, from the server's record. Only
								     the requester may send it, as themselves, once. -->
								<div
									v-if="scoped && selected.continuation === 'failed'"
									role="status"
									class="mt-3 rounded bg-surface-amber-1 p-3 text-sm text-ink-amber-3"
								>
									<div>{{ notSentNotice }}</div>
									<Button
										v-if="selected.can_continue"
										class="mt-2"
										variant="solid"
										label="Send decision to chat"
										iconLeft="send"
										:loading="sending"
										:disabled="approvalBusy"
										@click="sendDecisionToChat"
									/>
								</div>
								<div
									v-else-if="scoped && selected.continuation === 'pending'"
									role="status"
									class="mt-2 text-sm text-ink-gray-7"
								>
									{{ PENDING_NOTICE }}
								</div>
								<!-- undo an accidental Ignore: back to Pending, nothing was
								     ever told to the assistant -->
								<Button
									v-if="selected.status === 'Dismissed' && canManage"
									class="mt-3"
									variant="subtle"
									label="Restore to board"
									iconLeft="rotate-ccw"
									:loading="restoring"
									:disabled="approvalBusy"
									@click="submitRestore"
								/>
							</template>
						</DocSection>

						<!-- 5. comments - the "tag someone to approve" surface -->
						<div class="border-t py-4">
							<CommentsSection :docmeta="docmeta" :can-comment="true" />
						</div>

						<!-- 6. doc-parity block, collapsed by default -->
						<DocSection label="Record details" :opened="false">
							<div class="overflow-hidden rounded-lg border">
								<DocMetaPanel
									:docmeta="docmeta"
									:can-write="canManage"
									:allow-shares="!scoped"
									:allow-assignees="!scoped"
								/>
							</div>
						</DocSection>
					</div>
				</div>
			</div>
		</div>
	</div>
</template>

<script setup>
// Approval Board - two-pane master-detail (DESIGN-V3 §15.2, supersedes
// §5.8/§6.4). LEFT: envelope-fed inbox rail (search/status/type facets,
// Load More + "N of M", auto-select first row). RIGHT: the action pane for
// the selected approval - question + meta, Context markdown, varied option
// chips + note + Approve/Reject, CommentsSection (mentions), collapsed
// DocMetaPanel. Row click → router.replace('/approvals/'+id); both approval
// routes render this board.
// notify-approvals Part 3: source badge on rail rows (Chat blue / File Box
// gray; NULL = File Box), a "Waiting for your reply" strip above the rail
// (envelope.awaiting_reply — prose questions with no row behind them),
// chat-sourced option-less rows hand off to the conversation ("Answer in
// chat") instead of Approve/Reject, and the status filter gains "Answered".
// One inbox: held File Box writes, approval sheets, chat cards and wiki notes are
// rail rows in a "Needs your decision" group above the questions (Pending view),
// each opening its own detail in the right pane; ?held= / ?wiki= deep-link them.
import { ref, computed, watch, inject, nextTick, onMounted, onBeforeUnmount } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
	Autocomplete,
	Badge,
	Breadcrumbs,
	Button,
	FeatherIcon,
	FormControl,
	Popover,
	Tooltip,
	toast,
} from "frappe-ui";
import LayoutHeader from "@/components/LayoutHeader.vue";
import PendingActionDetail from "@/pages/approvals/PendingActionDetail.vue";
import PendingChatDetail from "@/pages/approvals/PendingChatDetail.vue";
import SheetDetail from "@/pages/approvals/SheetDetail.vue";
import WikiProposalDetail from "@/pages/approvals/WikiProposalDetail.vue";
import IntakeReviewDetail from "@/pages/approvals/IntakeReviewDetail.vue";
import RoutineApprovalCard from "@/components/approvals/RoutineApprovalCard.vue";
import DocSection from "@/components/doc/DocSection.vue";
import DocMetaPanel from "@/components/doc/DocMetaPanel.vue";
import CommentsSection from "@/components/doc/CommentsSection.vue";
import JvSpinner from "@/components/JvSpinner.vue";
import { useDocmeta } from "@/composables/useDocmeta";
import { useListPage } from "@/composables/useListPage";
import { useResizableRail } from "@/composables/useResizableRail";
import {
	useActionRows,
	filterActionRows,
	actionRowType,
	actionRowTypes,
} from "@/composables/useActionRows";
import { useShellStore } from "@/stores/shell";
import { session } from "@/data/session";
import { timeAgo, exactDate } from "@/utils/datetime";
import { getApproval, getApprovalCard } from "@/api/approvals";
import { routerPath, whenWords } from "@/lib/routineCard";
import AgentAvatar from "@/pages/agents/components/AgentAvatar.vue";
import * as api from "@/api";
import { renderMarkdown } from "@/markdown";
import { brand } from "@/branding";
import { errMessage as errMsg, errHtml } from "@/lib/errors";
import { APPROVE_RE, REJECT_RE } from "@/lib/approvalVerbs";
import { isPermissionDenied } from "@/lib/wikiReview";

const route = useRoute();
const router = useRouter();
const store = useShellStore();

// Draggable split between the rail and the detail pane (lg and up), width kept
// per user so one person's preference never leaks to another on a shared browser.
const splitView = ref(null);
const {
	width: railWidth,
	dragging: railDragging,
	separatorProps: railSeparatorProps,
} = useResizableRail({
	storageKey: `jarvis-approvals-rail-width:${session.user || "anon"}`,
	hostEl: splitView,
});

// ── rail config ──────────────────────────────────────────────────────────────
// "Answered" = a chat ask the user resolved IN CHAT (chat_asks.resolve_on_
// user_message) — filterable for audit; the sidebar badge stays Pending-only.
const STATUS_THEME = {
	Pending: "gray",
	Approved: "green",
	Rejected: "red",
	Answered: "blue",
	Dismissed: "gray",
};
const STATUS_OPTIONS = [
	{ label: "Pending", value: "Pending" },
	{ label: "Decided", value: "Decided" },
	{ label: "Answered", value: "Answered" },
	{ label: "Dismissed", value: "Dismissed" },
	{ label: "All", value: "All" },
];
const STATUS_VALUES = ["Pending", "Decided", "Answered", "Dismissed", "All"];
const DEFAULT_SORT = { field: "creation", dir: "desc" };

// deep-link seeds (?status=, ?type= - parity with the old list page)
const initialStatus = STATUS_VALUES.includes(route.query.status) ? route.query.status : "Pending";
const initialType = typeof route.query.type === "string" ? route.query.type : "";

// ── awaiting-reply strip (notify-approvals Part 3) ───────────────────────────
// Prose questions never create approval rows — the server derives them into
// the envelope (`awaiting_reply`, first page only). Captured via a fetchFn tap
// so the strip refreshes with every normal list refresh (reset/keep both hit
// start=0, and replacing with an empty array hides the strip); Load More
// responses don't carry the key and leave it alone.
const awaitingReply = ref([]);
const openDrafts = ref([]); // `open_drafts`, captured the same way
const readyReports = ref([]); // `ready_reports`, likewise
let awaitReq = 0; // monotonic — stale responses dropped (paneReq idiom)
async function fetchApprovals(p) {
	const id = ++awaitReq;
	const res = (await api.listApprovalsPage(p)) || {};
	if (id === awaitReq && Array.isArray(res.awaiting_reply))
		awaitingReply.value = res.awaiting_reply;
	if (id === awaitReq && Array.isArray(res.open_drafts)) openDrafts.value = res.open_drafts;
	if (id === awaitReq && Array.isArray(res.ready_reports))
		readyReports.value = res.ready_reports;
	return res;
}
// a strip above the rail's empty state: it then sizes to its content, not the column
const stripsShown = computed(
	() =>
		awaitingReply.value.length > 0 ||
		(isPending.value && (openDrafts.value.length > 0 || readyReports.value.length > 0))
);
function draftLabel(d) {
	return `${d.verb === "update" ? "Update" : "Create"} ${d.doctype}`;
}

const {
	rows,
	total,
	hasMore,
	loading,
	facets,
	search,
	filters,
	setFilters,
	resetLoad,
	loadMore,
	refreshKeep,
} = useListPage({
	fetchFn: fetchApprovals,
	defaultSort: DEFAULT_SORT,
	storageKey: "approvals",
	initialFilters: {
		status: initialStatus,
		...(initialType ? { document_type: initialType } : {}),
	},
});

// ── "Needs your decision" rows (one inbox) ──────────────────────────────────
const {
	rows: actionRows,
	loaded: actionsLoaded,
	error: actionsError,
	wikiShown,
	wikiTotal,
	load: loadActions,
	remove: removeAction,
} = useActionRows();
const KIND_LABEL = {
	held: "New record",
	sheet: "Approval sheet",
	chat: "Chat action",
	wiki: "Wiki note",
};
const KIND_THEME = { held: "gray", sheet: "gray", chat: "gray", wiki: "gray" };
const actionsOpen = ref(true);
const isPending = computed(() => (filters.status || "Pending") === "Pending");
// Pending view only; search narrows the rows (and their type counts), then the type
const searchedActions = computed(() =>
	isPending.value ? filterActionRows(actionRows.value, { search: search.value }) : []
);
const visibleActions = computed(() =>
	filterActionRows(searchedActions.value, { document_type: filters.document_type || "" })
);
const showActions = computed(
	() =>
		isPending.value &&
		(visibleActions.value.length > 0 || routineRows.value.length > 0 || !!actionsError.value)
);
// counted like the badge: a sheet still listing waits on no one yet
const decisionCount = computed(
	() => visibleActions.value.filter((a) => !a.collecting).length + routineRows.value.length
);

// composable debounces search → resetLoad; the input just writes the ref
function onSearch(v) {
	search.value = v;
}

// document_type quick filter options from the page-1 facets ("Type (N)"; the
// server pre-labels blank types as "Unclassified"), plus the held/chat rows'
// doctypes and each sheet's (wiki notes carry none)
const typeOptions = computed(() => {
	const counts = new Map();
	const facetRows = (facets.value && facets.value.document_type) || [];
	for (const f of facetRows) counts.set(f.value, f.count);
	for (const r of searchedActions.value) {
		if (r.kind === "wiki") continue;
		for (const t of actionRowTypes(r)) counts.set(t, (counts.get(t) || 0) + 1);
	}
	const opts = [{ label: "All types", value: "" }];
	for (const [value, count] of counts) opts.push({ label: `${value} (${count})`, value });
	// keep the deep-linked value selectable before facets arrive
	if (!facetRows.length && initialType && !counts.has(initialType))
		opts.push({ label: initialType, value: initialType });
	return opts;
});

const emptyState = computed(() => {
	if ((filters.status || "Pending") === "Pending") {
		return {
			icon: "check-square",
			title: "No pending approvals",
			description: "Approval requests from File Box and chat will appear here.",
		};
	}
	return {
		icon: "check-square",
		title: "No approvals found",
		description: "Try a different status or type filter.",
	};
});

function setQuick(key, value) {
	const next = { ...filters };
	if (value === "" || value == null) delete next[key];
	else next[key] = value;
	// status always travels explicitly (server defaults to Pending otherwise)
	if (!next.status) next.status = "Pending";
	setFilters(next);
	// the decision rows are the Pending view's: leaving it lets go of one
	if (next.status !== "Pending") selectedKey.value = "";
	syncQuery();
}
// keep ?status=/?type= in the URL so deep links preserve the view (D32);
// Pending is the default - keep the URL clean for it.
function syncQuery() {
	const q = { ...route.query };
	const status = filters.status || "Pending";
	if (status !== "Pending") {
		q.status = status;
		delete q.held;
		delete q.wiki;
	} else delete q.status;
	if (filters.document_type) q.type = filters.document_type;
	else delete q.type;
	router.replace({ query: q });
}

function docType(row) {
	return (row.document_type || "").trim() || "Unclassified";
}

// NULL/absent source predates the field — reads as File Box (backend contract)
function sourceOf(row) {
	if (row && row.source === "Agent Review") return "Agent Review";
	// An Intake review is Document Intake's, not a File Box drop: the rail says so.
	if (row && row.source === "Intake") return "Intake";
	return row && row.source === "Chat" ? "Chat" : "File Box";
}

// ── selection (right pane always reads the full record via get_approval,
//    incl. can_act - the rail row is never enough) ─────────────────────────────
const selectedId = ref("");
const selected = ref(null);
const paneError = ref("");
let paneReq = 0; // monotonic - stale responses dropped

const docmeta = useDocmeta("Jarvis Approval Request", selectedId);

// deep-link seed: a routed :id beyond the loaded page still gets a rail row,
// built from the get_approval payload and pinned on top. The computed drops
// the seed the moment the real row shows up (page 1 or Load More) - dedupe
// for free - and never mutates `rows`, so Load More's start offset stays true.
const seedTargetId = typeof route.params.id === "string" ? route.params.id : "";
let seedWanted = !!seedTargetId;
const seedRow = ref(null);
// The selected review-scoped decision that did not reach the chat ("failed") or is
// not confirmed yet ("pending") keeps its rail row after a Pending refresh drops it,
// however it was selected (list entry, click, deep link). Derived from the pane, so
// it leaves with the selection; the deep-link seed keeps priority.
const pinRow = computed(() => {
	if (seedRow.value) return seedRow.value;
	const s = selected.value;
	const undelivered = s && (s.continuation === "failed" || s.continuation === "pending");
	return undelivered && s.review_scoped && s.name === selectedId.value ? seedFrom(s) : null;
});
const railRows = computed(() => {
	const seed = pinRow.value;
	if (!seed || rows.value.some((r) => r.name === seed.name)) return rows.value;
	return [seed, ...rows.value];
});
// the seed sits outside the server's filtered total - count it explicitly
// A routine's approval is a decision to make, so it joins "Needs your decision".
const routineRows = computed(() =>
	isPending.value ? railRows.value.filter((r) => r.source === "Routine") : []
);
const questionRows = computed(() => railRows.value.filter((r) => !routineRows.value.includes(r)));
const railTotal = computed(() => total.value + (railRows.value.length - rows.value.length));

// A decision row's selection: "held:<pa>" | "sheet:<pa>" | "chat:<pa>" | "wiki:<ar>".
// selectedId stays AR-only, so a PA name never reaches get_approval, docmeta or
// comments.
const selectedKey = ref("");
const actionDetail = ref(null);
const selectedKind = computed(() => selectedKey.value.slice(0, selectedKey.value.indexOf(":")));
const selectedName = computed(() => selectedKey.value.slice(selectedKey.value.indexOf(":") + 1));
const selectedAction = computed(
	() => actionRows.value.find((r) => r.key === selectedKey.value) || null
);

function selectAction(key) {
	if (!key || key === selectedKey.value) return;
	paneReq++; // drop any in-flight get_approval
	selectedKey.value = key;
	selectedId.value = "";
	selected.value = null;
	paneError.value = "";
	seedRow.value = null;
}

function withoutActionQuery(query) {
	const q = { ...query };
	delete q.held;
	delete q.wiki;
	return q;
}

// held writes and chat cards deep-link as ?held= (File Box's "Needs approval"
// link), wiki notes as ?wiki=
function onActionClick(row) {
	selectAction(row.key);
	const q = withoutActionQuery(route.query);
	q[row.kind === "wiki" ? "wiki" : "held"] = row.name;
	router.replace({ name: "ApprovalsList", query: q });
}

// ?held= wins over ?wiki=
function actionLink() {
	const { held, wiki } = route.query;
	if (typeof held === "string" && held) return { wiki: false, name: held };
	if (typeof wiki === "string" && wiki) return { wiki: true, name: wiki };
	return null;
}
// held, sheet and chat share ?held=: the rows say which. A name beyond them (an
// SM's backlog, a settled row) still opens as held; its detail says what became
// of it (a sheet's reopens as one), and a later refresh that lists it as a chat
// card or a sheet reopens it as one.
let guessedHeld = "";
function syncActionFromRoute() {
	const link = actionLink();
	if (!link) return;
	if (link.wiki) return selectAction("wiki:" + link.name);
	if (selectedKey.value && selectedKind.value !== "wiki" && selectedName.value === link.name)
		return;
	if (!actionsLoaded.value) return;
	const row = actionRows.value.find((r) => r.kind !== "wiki" && r.name === link.name);
	guessedHeld = row ? "" : link.name;
	selectAction((row ? row.kind : "held") + ":" + link.name);
}
const actionLinkPending = computed(
	() => !selectedKey.value && !!actionLink() && !actionsLoaded.value
);

// A routine's request shows its own card: undefined = not asked yet, null = none for this
// person (the generic pane shows), else the card.
const routineCard = ref(undefined);
const routineStarted = computed(() => {
	const w = whenWords(routineCard.value?.started_at);
	const text = w ? w[0].toUpperCase() + w.slice(1) : "";
	return text && routineCard.value?.scheduled ? text + ", on its schedule" : text;
});
async function loadRoutineCard(id) {
	let card = null;
	try {
		card = (await getApprovalCard({ request: id }))?.data || null;
	} catch {
		// the generic pane still answers it
	}
	if (selectedId.value === id) routineCard.value = card;
}
// The answer went out: the list and the badge follow, the pane stays on this request.
function onRoutineDecided() {
	store.refreshApprovalsCount();
	refreshKeep();
}

function select(id) {
	if (!id || (id === selectedId.value && !paneError.value)) return;
	routineCard.value = undefined;
	selectedKey.value = "";
	// the seed row only earns its place while it is the selection
	if (seedRow.value && seedRow.value.name !== id) seedRow.value = null;
	selectedId.value = id;
	selected.value = null;
	paneError.value = "";
	selectedOption.value = "";
	note.value = "";
	loadRecord(id);
}

async function loadRecord(id, { keep = false } = {}) {
	// a keep re-read (a late decide/send/tag answer, a realtime frame) is for the open
	// record only: after a switch it must not cancel the new row's load or replace it
	if (keep && id !== selectedId.value) return;
	const rid = ++paneReq;
	try {
		const rec = (await getApproval(id)) || null;
		if (rid !== paneReq) return;
		selected.value = rec;
		paneError.value = "";
		if (!rec || rec.source !== "Routine") routineCard.value = null;
		else loadRoutineCard(rec.name);
		// a re-read of the pinned question (after a lost race, a settle) keeps its
		// row as true as the pane
		if (rec && (seedWanted ? rec.name === seedTargetId : seedRow.value?.name === rec.name)) {
			seedWanted = false;
			seedRow.value = seedFrom(rec);
		}
	} catch (e) {
		if (rid !== paneReq) return;
		// a keep-reload (post-decide, realtime) failing must not blank the pane...
		if (keep) {
			// ...unless the failure is "you may no longer see this" (a revoked tag, a
			// deleted row): that is not an error to report, the row just leaves
			if (isAccessLost(e)) advanceAfterDecide(id);
			return;
		}
		selected.value = null;
		paneError.value = errMsg(e);
	}
}

// the rail fields of a list row, from the get_approval payload
function seedFrom(rec) {
	const row = {
		name: rec.name,
		title: rec.title,
		status: rec.status,
		source: rec.source || "File Box",
		document_type: rec.document_type || "",
		creation: rec.creation,
	};
	if (rec.review_scoped) {
		Object.assign(row, {
			review_scoped: rec.review_scoped,
			requester: rec.requester,
			requester_name: rec.requester_name,
			is_requester: rec.is_requester,
			shared: rec.is_requester ? 0 : 1,
			continuation: rec.continuation || "",
		});
	}
	return row;
}

function isAccessLost(e) {
	return (
		isPermissionDenied(e) || (!!e && (e.status === 404 || e.exc_type === "DoesNotExistError"))
	);
}

function onRowClick(row) {
	select(row.name);
	// replace, not push - selection must not spam browser history
	router.replace({
		name: "ApprovalDetail",
		params: { id: row.name },
		query: withoutActionQuery(route.query),
	});
}

function openChat() {
	// a reviewer is never handed the requester's chat (the payload carries none either)
	if (scoped.value && !isRequester.value) return;
	if (selected.value && selected.value.conversation) {
		router.push(conversationRoute(selected.value.conversation, selected.value.origin_page));
	}
}

// The server exposes this only for an approved Cycle-Count Planner request that
// this user may record. The count page rechecks the authority before it shows
// source lines or writes an observation.
function openCountPlan() {
	if (selected.value?.name)
		router.push({ name: "CountPlanDetail", params: { request: selected.value.name } });
}

// awaiting-reply strip rows answer in the conversation itself
function conversationRoute(conversation, originPage = "") {
	return originPage === "dashboards"
		? { name: "DashboardsPage", query: { conversation } }
		: "/c/" + conversation;
}
function openConversation(row) {
	if (row && row.conversation) router.push(conversationRoute(row.conversation, row.origin_page));
}

// ── right-pane helpers ────────────────────────────────────────────────────────
const selectedDocType = computed(() => {
	const dt = selected.value && selected.value.document_type;
	return (dt || "").trim() || "Unclassified";
});
const refUrl = computed(() => {
	if (!selected.value || !selected.value.ref_doctype || !selected.value.ref_name) return "";
	const dt = selected.value.ref_doctype.toLowerCase().replace(/ /g, "-");
	return `/app/${dt}/${encodeURIComponent(selected.value.ref_name)}`;
});
// Chat asks carry agent-derived context_md; every other source keeps Markdown
const contextIsPlain = computed(() => !!selected.value && sourceOf(selected.value) === "Chat");
// Whose words the Chat lead-in is: the (white-label) assistant's, said just before it asked
const contextLabel = computed(() =>
	contextIsPlain.value ? `What ${brand.agentName} said before asking` : "Context"
);
const contextHtml = computed(() =>
	selected.value && selected.value.context_md ? renderMarkdown(selected.value.context_md) : ""
);
// options may arrive parsed (list) or as the raw JSON string - be defensive
const options = computed(() => {
	const raw = selected.value && selected.value.options;
	if (Array.isArray(raw)) return raw.map(String);
	if (typeof raw === "string" && raw.trim()) {
		try {
			const parsed = JSON.parse(raw);
			return Array.isArray(parsed) ? parsed.map(String) : [];
		} catch (e) {
			return [];
		}
	}
	return [];
});
// chips that only restate the Approve/Reject buttons are noise: a lone
// option, or exactly one approve-verb + one reject-verb (case-insensitive,
// "Approve as drafted"-style prefixes included). Genuinely varied sets
// (3+, or non-verb pairs like Yes/No) keep the chip row.
const showOptionChips = computed(() => {
	const opts = options.value;
	if (!opts.length) return false;
	if (opts.length === 1) return false;
	if (opts.length === 2) {
		const low = opts.map((o) => o.trim().toLowerCase());
		const approveish = low.filter((o) => APPROVE_RE.test(o)).length;
		const rejectish = low.filter((o) => REJECT_RE.test(o)).length;
		if (approveish === 1 && rejectish === 1) return false;
	}
	return true;
});
// Chat-sourced asks with NO options can't be verdict-decided — the answer is
// free-form prose, so the board hands off to the conversation ("Answer in
// chat"). Gate on options PRESENCE, not chip visibility: a chat row whose two
// options merely restate Approve/Reject keeps the plain Approve/Reject
// buttons (decide() already resumes the conversation with the decision).
const chatAnswerOnly = computed(
	() =>
		!!selected.value &&
		sourceOf(selected.value) === "Chat" &&
		!options.value.length &&
		!freeformReviewer.value
);

// ── review-scoped Chat questions (#756) ──────────────────────────────────────
// The server marks a Chat question `review_scoped` when only its requester and the
// reviewers the requester tagged may see it (a Chat question a real File Box asks
// inline is not: it keeps the original File Box behaviour everywhere below). The
// requester manages it (tag, untag, ignore, restore, record details) and answers
// free-form questions in the chat; a tagged reviewer decides it (and comments)
// but manages nothing and is never handed the chat.
const scoped = computed(() => !!selected.value && !!selected.value.review_scoped);
const isRequester = computed(() => !!selected.value && !!selected.value.is_requester);
const canManage = computed(
	() => !!selected.value && !!(scoped.value ? selected.value.can_manage : selected.value.can_act)
);
const canTag = computed(() => !scoped.value || canManage.value);
const reviewers = computed(() => (selected.value && selected.value.reviewers) || []);
// A reviewer on a question with no options has no chat to answer in, and no suggested
// option to send: they write the answer here, and Approve needs it.
const freeformReviewer = computed(
	() => scoped.value && !isRequester.value && !options.value.length
);
const approveBlocked = computed(() => freeformReviewer.value && !note.value.trim());
const decisionHint = computed(() => {
	if (scoped.value && !isRequester.value)
		return "You were tagged to review this question. Your answer goes back to the requester's chat.";
	if (chatAnswerOnly.value) return "This question needs a longer answer. Continue in chat.";
	if (scoped.value)
		return "Tag an administrator to let them answer this question. Only you and the people you tag can see it.";
	return "Tag a colleague to view and comment. Only you (or an admin) can approve.";
});
const decidedLine = computed(() => {
	const s = selected.value;
	if (!s || !s.decided_by) return "";
	const who = s.decided_by_name || s.decided_by;
	return "Decided by " + who + (s.decided_at ? " · " + timeAgo(s.decided_at) : "");
});

// ── tag for review (§15.2 addendum) ──────────────────────────────────────────
// Sharing IS tagging: same DocShare path as DocMetaPanel's "Shared with" block
// (docmeta.toggleShare), surfaced next to the Decision buttons so it's
// discoverable. The backend makes shared approvals visible on the tagged
// user's board; can_act stays owner/SM-only - tagged users view and comment.
const shares = computed(() => (docmeta.meta && docmeta.meta.shares) || []);
const shareUsers = ref([]);
let shareUsersLoaded = false;
async function loadShareUsers() {
	if (shareUsersLoaded) return;
	shareUsersLoaded = true;
	try {
		shareUsers.value = (await api.listApprovalReviewers()) || [];
	} catch (e) {
		shareUsersLoaded = false; // retry on next open
	}
}
function openTagPicker(togglePopover) {
	loadShareUsers();
	togglePopover();
}
// toggleShare returns true on success (errors toast inside the composable)
async function addTag(opt) {
	if (scoped.value) {
		if (await changeReviewer(opt.value, false))
			toast.success("Tagged " + (opt.label || opt.value));
	} else if (await docmeta.toggleShare(opt.value, "add")) {
		toast.success("Shared with " + (opt.label || opt.value));
	}
}
// A scoped question's reviewers are explicit grants; both endpoints answer with the
// current list, which replaces the chips (a refusal toasts and leaves them as they are).
const tagging = ref(false);
async function changeReviewer(user, remove) {
	if (tagging.value || !selected.value) return false;
	const id = selected.value.name;
	tagging.value = true;
	try {
		const list = remove
			? await api.untagApprovalReviewer(id, user)
			: await api.tagApprovalReviewer(id, user);
		if (selected.value && selected.value.name === id) {
			if (Array.isArray(list)) selected.value = { ...selected.value, reviewers: list };
			else loadRecord(id, { keep: true });
		}
		return true;
	} catch (e) {
		toast.error(errHtml(e));
		return false;
	} finally {
		tagging.value = false;
	}
}
async function removeReviewer(r) {
	if (await changeReviewer(r.user, true)) toast.success("Untagged " + (r.full_name || r.user));
}
const tagOptions = computed(() => {
	const taken = new Set(
		scoped.value ? reviewers.value.map((r) => r.user) : shares.value.map((s) => s.user)
	);
	if (scoped.value) taken.add(selected.value.requester);
	else if (docmeta.meta && docmeta.meta.created) taken.add(docmeta.meta.created.owner);
	return shareUsers.value
		.filter((u) => !taken.has(u.name))
		.map((u) => ({ label: u.full_name || u.name, value: u.name }));
});

// ── decide (§15.2 point 4) ────────────────────────────────────────────────────
const selectedOption = ref("");
const note = ref("");
// Requests belong to their record, including while another record is selected.
// Keep the claim until its response settles so returning to a row cannot resend it.
const approvalActions = ref(new Map());
const selectedApprovalAction = computed(() => approvalActions.value.get(selectedId.value));
const approvalBusy = computed(() => !!selectedApprovalAction.value);
const deciding = computed(() =>
	selectedApprovalAction.value === "approve"
		? 1
		: selectedApprovalAction.value === "reject"
		? 0
		: null
);
const dismissing = computed(() => selectedApprovalAction.value === "dismiss");
const restoring = computed(() => selectedApprovalAction.value === "restore");
function claimApprovalAction(id, action) {
	if (!id || approvalActions.value.has(id)) return false;
	approvalActions.value.set(id, action);
	return true;
}

function toggleOption(opt) {
	selectedOption.value = selectedOption.value === opt ? "" : opt;
}

async function submitDecide(approve) {
	if (!selected.value || (approve && approveBlocked.value)) return;
	const id = selected.value.name;
	if (!claimApprovalAction(id, approve ? "approve" : "reject")) return;
	const noteText = note.value.trim();
	// decide() requires non-empty decision text - Approve sends the selected
	// option chip, else the note, else the verdict word; Reject sends the note
	// or the verdict word (the picked option was what got refused)
	const reviewOnly = sourceOf(selected.value) === "Agent Review";
	const text = approve
		? selectedOption.value ||
		  noteText ||
		  (reviewOnly ? "Review acknowledged: no posting authorised" : "Approved")
		: noteText || "Rejected";
	const wasScoped = scoped.value;
	const requester = isRequester.value;
	try {
		const res = (await api.decideApproval(id, text, approve)) || {};
		const status = approve ? "Approved" : "Rejected";
		// a review-scoped question reports whether its decision reached the chat:
		// "done", "failed", "pending" (not confirmed) or "" (not tracked); a missing
		// answer is treated as not confirmed
		const delivery = wasScoped ? res.continuation : "";
		// optimistic: rail row swaps status, pane flips to the decided state
		const r = railRows.value.find((x) => x.name === id);
		if (r) {
			r.status = status;
			r.decision = text;
			if (wasScoped) r.continuation = delivery || "";
		}
		if (selected.value && selected.value.name === id) {
			selected.value = {
				...selected.value,
				status,
				decision: text,
				decided_by: session.user,
				decided_by_name: "",
				decided_at: "",
				...(wasScoped ? { continuation: delivery || "", can_continue: 0 } : {}),
			};
		}
		// the draft belongs to the record it was typed for: a late answer keeps another row's
		if (selectedId.value === id) {
			selectedOption.value = "";
			note.value = "";
		}
		const verdict = approve
			? reviewOnly
				? "Review acknowledged: no accounting or sending action"
				: "Approved"
			: "Rejected";
		if (res.reason === "source_unavailable") {
			toast.warning(
				"Decision saved. The source file is unavailable. Select a source file, then send a new message to continue."
			);
		} else if (wasScoped && delivery === "done") {
			toast.success(
				verdict + (requester ? " - sent to your chat" : " - sent to the requester's chat")
			);
		} else if (wasScoped && delivery === "failed") {
			toast.warning(requester ? REQUESTER_NOT_SENT : REVIEWER_NOT_SENT);
		} else if (wasScoped && delivery !== "") {
			toast.warning(PENDING_NOTICE);
		} else {
			toast.success(verdict + (res.resumed ? " - conversation resumed" : ""));
		}
		store.refreshApprovalsCount();
		// leave the record only when its outcome is known: a decision that did not
		// (or may not have) reached the chat stays open with its notice
		const settled = !wasScoped || delivery === "done" || delivery === "";
		if (settled && (filters.status || "Pending") === "Pending") {
			// the decided row no longer matches the Pending quick-filter -
			// drop it and move the selection along so triage keeps flowing
			advanceAfterDecide(id);
		} else {
			// authoritative decided_by/decided_at + the decide trace comment
			loadRecord(id, { keep: true });
			if (selectedId.value === id) docmeta.reload();
		}
	} catch (e) {
		toast.error(errHtml(e));
		if (wasScoped) {
			// decided meanwhile, or the tag was revoked: show what is true now
			refreshKeep();
			loadRecord(id, { keep: true });
		}
	} finally {
		approvalActions.value.delete(id);
	}
}

const REVIEWER_NOT_SENT =
	"Decision saved, but it was not sent to the requester's chat. Only the requester can send it, from Approvals.";
const REQUESTER_NOT_SENT =
	"Decision saved, but it was not sent to your chat. Use Send decision to chat to try again.";
const PENDING_NOTICE = "Decision saved. Sending it to the chat is not confirmed yet.";
const notSentNotice = computed(() =>
	isRequester.value ? "Decision saved, but it was not sent to your chat." : REVIEWER_NOT_SENT
);

// The requester sends the stored decision to their chat. One request at a time;
// whatever happens (sent, refused, lost response) the record is re-read from the
// server, which alone says whether it was sent - never resent automatically.
const sending = computed(() => selectedApprovalAction.value === "send");
async function sendDecisionToChat() {
	const id = selected.value?.name;
	if (!claimApprovalAction(id, "send")) return;
	try {
		const res = (await api.continueApprovalChat(id)) || {};
		if (res.ok)
			toast.success(
				res.already ? "Already sent to your chat" : "Decision sent to your chat"
			);
		else toast.error(res.reason || "The decision was not sent to your chat.");
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		approvalActions.value.delete(id);
		refreshKeep();
		await loadRecord(id, { keep: true });
	}
}

const detailPane = ref(null);
// A Document Intake review settled (approved, rejected or refused by the draft): the
// row leaves the Pending rail like any decided row.
// ``id`` is the row that was decided, not whatever is selected by now.
function onIntakeDecided(_res, id) {
	if (!id) return;
	store.refreshApprovalsCount();
	if ((filters.status || "Pending") === "Pending") advanceAfterDecide(id);
	else loadRecord(id, { keep: true });
	// The form that held focus is gone: park it on the detail pane (it shows the next row).
	nextTick(() => detailPane.value && detailPane.value.focus());
}

// Ignore = dismiss off the board with no verdict and no chat resume. Same
// optimistic swap as decide, but the row lands in "Dismissed".
async function submitDismiss() {
	const id = selected.value?.name;
	if (!claimApprovalAction(id, "dismiss")) return;
	try {
		const res = (await api.dismissApproval(id)) || {};
		const r = railRows.value.find((x) => x.name === id);
		if (r) {
			r.status = "Dismissed";
			r.decision = "(dismissed - no action taken)";
		}
		if (selected.value && selected.value.name === id) {
			selected.value = {
				...selected.value,
				status: "Dismissed",
				decision: "(dismissed - no action taken)",
				decided_by: session.user,
				decided_by_name: "",
				decided_at: "",
			};
		}
		// the draft belongs to the record it was typed for: a late answer keeps another row's
		if (selectedId.value === id) {
			note.value = "";
			selectedOption.value = "";
		}
		if (res.reason === "source_unavailable") {
			toast.warning(
				"Decision saved. The source file is unavailable. Select a source file, then send a new message to continue."
			);
		} else {
			toast.success("Ignored. The assistant was not notified");
		}
		store.refreshApprovalsCount();
		if ((filters.status || "Pending") === "Pending") advanceAfterDecide(id);
		else loadRecord(id, { keep: true });
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		approvalActions.value.delete(id);
	}
}

// Restore a dismissed request back to Pending (the undo).
async function submitRestore() {
	const id = selected.value?.name;
	if (!claimApprovalAction(id, "restore")) return;
	try {
		await api.restoreApproval(id);
		const r = railRows.value.find((x) => x.name === id);
		if (r) r.status = "Pending";
		toast.success("Restored to the board");
		store.refreshApprovalsCount();
		if ((filters.status || "Pending") === "Dismissed") advanceAfterDecide(id);
		else loadRecord(id, { keep: true });
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		approvalActions.value.delete(id);
	}
}

// Remove a just-decided row from the Pending rail and select the next row
// (same index after removal), or clear the pane when the rail runs empty.
// Splicing `rows` keeps Load More's start offset aligned with the server,
// which no longer counts the row under the Pending filter either.
function advanceAfterDecide(id) {
	advanceFrom("ar:" + id, () => {
		const idx = rows.value.findIndex((x) => x.name === id);
		if (idx !== -1) {
			rows.value.splice(idx, 1);
			total.value = Math.max(0, total.value - 1);
		}
		if (seedRow.value && seedRow.value.name === id) seedRow.value = null;
		// the pane's record pins its rail row: let go of it, or the row stays in the
		// order and advanceFrom picks it again
		if (selected.value && selected.value.name === id) selected.value = null;
	});
}

// The rail top to bottom as the viewer sees it: the open decision group, then
// the questions. Any decided row advances through this one order.
const railOrder = computed(() => [
	...(showActions.value && actionsOpen.value ? visibleActions.value : [])
		.filter((a) => !a.collecting)
		.map((a) => ({ key: a.key, action: a })),
	...railRows.value.map((r) => ({ key: "ar:" + r.name, row: r })),
]);
// A decision can answer after the board is gone (the user navigated away): it
// still drops its row and refreshes the badge, but never navigates back here.
let alive = true;
onBeforeUnmount(() => (alive = false));
function advanceFrom(key, drop) {
	const at = railOrder.value.findIndex((e) => e.key === key);
	const current = key === (selectedKey.value || (selectedId.value && "ar:" + selectedId.value));
	drop();
	if (!current || !alive) return;
	const order = railOrder.value;
	const next = at === -1 ? order[0] : order[Math.min(at, order.length - 1)];
	if (next && next.action) onActionClick(next.action);
	else if (next) onRowClick(next.row);
	else {
		paneReq++; // drop any in-flight load for the removed row
		selectedKey.value = "";
		selectedId.value = "";
		selected.value = null;
		paneError.value = "";
		router.replace({ name: "ApprovalsList", query: withoutActionQuery(route.query) });
	}
}

function onActionDecided(key) {
	advanceFrom(key, () => removeAction(key));
	store.refreshApprovalsCount();
	if (alive) loadActions();
}
// Bound to the row's key, so an answer that lands after a switch unmounted its
// detail still settles its own row (the details call it directly: Vue drops an
// unmounted instance's emits). A computed, so the prop only changes with the key.
const settleSelected = computed(() => {
	const key = selectedKey.value;
	return () => onActionDecided(key);
});
// A ?held= name the rows don't list opens as held; its detail says when it is a
// sheet (one already applied, say), and it reopens as one.
const correctSelected = computed(() => {
	const key = selectedKey.value;
	return (kind) => {
		if (!alive || selectedKey.value !== key || selectedKind.value !== "held") return;
		guessedHeld = "";
		selectAction(kind + ":" + selectedName.value);
	};
});

// ── realtime access changes (#756) ───────────────────────────────────────────
// A reviewer tagged, untagged or a question settled by someone else: re-read the
// rail, and the open question when it is the one named. A question the viewer lost
// is dropped quietly by loadRecord (no error toast, no "not found" pane). A burst
// costs one re-run, not one read per frame.
const socket = inject("$socket", null);
const ACCESS_KINDS = new Set([
	"approval:tagged",
	"approval:untagged",
	"action:settled",
	"approval:continuation_failed",
]);
let syncing = false;
let syncAgain = false;
let syncSelected = false;
async function onAccessEvent(p) {
	if (!p || !ACCESS_KINDS.has(p.kind)) return;
	if (!p.name || p.name === selectedId.value) syncSelected = true;
	if (syncing) {
		syncAgain = true;
		return;
	}
	syncing = true;
	try {
		do {
			syncAgain = false;
			const id = syncSelected ? selectedId.value : "";
			syncSelected = false;
			if (id) docmeta.reload();
			await Promise.allSettled([refreshKeep(), id && loadRecord(id, { keep: true })]);
		} while (syncAgain && alive);
	} finally {
		syncing = false;
	}
}
onMounted(() => socket && socket.on && socket.on("jarvis:event", onAccessEvent));
onBeforeUnmount(() => socket && socket.off && socket.off("jarvis:event", onAccessEvent));

// Refresh re-reads the decision rows too: wiki notes have no realtime event, and
// a System Manager gets none for other users' held rows.
function refreshAll() {
	resetLoad();
	loadActions();
}

// ── selection wiring (after every ref it touches exists - the immediate
//    watcher fires during setup) ───────────────────────────────────────────────
// route :id → selection (deep links, back/forward); absent id keeps the
// current selection (breadcrumb click doesn't blank the pane)
watch(
	() => route.params.id,
	(id) => {
		if (typeof id === "string" && id && !actionLink()) select(id);
	},
	{ immediate: true }
);
// ?held= / ?wiki= → the decision row (a no-op when it is already open)
watch([() => route.query.held, () => route.query.wiki, actionsLoaded], syncActionFromRoute, {
	immediate: true,
});
// auto-select the first row only when the route carries no :id or decision link
watch(rows, (r) => {
	if (!route.params.id && !selectedId.value && !selectedKey.value && !actionLink() && r.length)
		select(r[0].name);
});
// A refresh never yanks the pane: a selected held/chat/sheet row that left the rail
// keeps its detail, which re-reads how it settled (a wiki note sees its row go
// through its `proposal` prop). A ?held= name first opened as held is corrected
// once the rows list it as a chat card or a sheet.
watch(actionRows, (now, before) => {
	const key = selectedKey.value;
	if (guessedHeld && key === "held:" + guessedHeld) {
		const row = now.find((r) => r.kind !== "wiki" && r.name === guessedHeld);
		if (row) guessedHeld = "";
		if (row && row.kind !== "held") return selectAction(row.key);
	}
	if (!key || selectedKind.value === "wiki") return;
	const row = now.find((r) => r.key === key);
	const was = (before || []).find((r) => r.key === key);
	// a sheet that sealed or started applying re-reads itself
	const moved =
		row &&
		was &&
		row.kind === "sheet" &&
		(row.status !== was.status || row.collecting !== was.collecting);
	if ((moved || (!row && was)) && actionDetail.value) actionDetail.value.refresh();
});

// ── freshness ────────────────────────────────────────────────────────────────
// The sidebar badge is re-counted on every route change, its 60s poll and
// approval:new; a File Box question has no event of its own, and returning to the
// board reuses this instance. So when the badge moves, the lists re-read too (#616).
watch(
	() => store.approvalsCount,
	(now, before) => {
		if (now === before) return;
		refreshKeep();
		loadActions();
	}
);
// Re-entering the list (the sidebar link from a selected row) re-reads it too.
watch(
	() => route.name,
	(name, before) => {
		if (name === "ApprovalsList" && before && before !== name) refreshKeep();
	}
);
function onVisibility() {
	if (document.visibilityState === "visible") refreshKeep();
}
onMounted(() => document.addEventListener("visibilitychange", onVisibility));
onBeforeUnmount(() => document.removeEventListener("visibilitychange", onVisibility));
</script>

<style scoped>
/* Every action kind on the Board shares the detail pane's scroll. Cards in
   chat retain their compact scrolling region. */
.approval-record-preview :deep(.jv-pcard-recs) {
	max-height: none;
	overflow: visible;
}
.approval-record-preview :deep(.jv-rec-id) {
	flex: 0 1 auto;
	min-width: 0;
	overflow-wrap: anywhere;
}
</style>
