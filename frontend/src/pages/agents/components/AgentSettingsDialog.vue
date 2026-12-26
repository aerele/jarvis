<template>
	<Dialog
		:modelValue="modelValue"
		:options="{ title: 'Agent settings', size: '4xl' }"
		@update:modelValue="(v) => emit('update:modelValue', v)"
	>
		<template #body>
			<!-- One fixed size on every tab, the New agent dialog's: 896 px wide (4xl) by 704 px
			     (896 / 1.618 = 554 -> 552, one 1.272 step up = 702, on the 8 px grid). Only the
			     panel scrolls; the head, the tabs and the Save bar stay where they are. -->
			<div class="flex h-[min(704px,calc(100vh-64px))] flex-col" data-shell>
				<div class="flex shrink-0 flex-col gap-4 px-6 pb-3 pt-5" data-head>
					<div class="flex items-center gap-3" data-settings-header>
						<AgentAvatar :avatar="agent.avatar || {}" size="md" />
						<div class="min-w-0 flex-1">
							<h3
								class="truncate text-xl font-semibold leading-6 text-ink-gray-9"
								data-settings-title
							>
								{{ agent.agent_name || "Agent" }}
							</h3>
							<Badge
								v-if="agent.draft && agent.is_owner"
								data-draft-badge
								variant="subtle"
								theme="gray"
								label="Draft"
							/>
							<p class="text-p-sm text-ink-gray-7" data-settings-sub>
								{{
									agent.is_owner
										? "Settings"
										: "Shared with you. Only the owner can change it."
								}}
							</p>
						</div>
						<Button
							variant="ghost"
							icon="x"
							aria-label="Close"
							data-settings-close
							@click="emit('update:modelValue', false)"
						/>
					</div>
					<!-- on a phone the six tabs are wider than the dialog: the strip scrolls sideways -->
					<div class="overflow-x-auto" data-tabs-strip>
						<TabButtons
							data-settings-tabs
							class="w-full min-w-max [&>div]:flex [&>div]:w-full"
							:buttons="tabButtons"
							:modelValue="activeKey"
							@update:modelValue="selectTab"
						/>
					</div>
				</div>
				<div
					ref="bodyEl"
					class="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-6 pb-6 pt-1"
					data-body
				>
					<!-- About: who it is and what it is for -->
					<div
						v-if="activeKey === 'about'"
						data-tab-panel="about"
						class="flex flex-col gap-4"
					>
						<div class="rounded-xl bg-surface-gray-2 p-4">
							<AgentLookFields
								:disabled="!editable"
								:shape="draft.avatar_shape"
								:color="draft.avatar_color"
								@update:shape="(v) => (draft.avatar_shape = v)"
								@update:color="(v) => (draft.avatar_color = v)"
							/>
						</div>
						<FormControl
							v-if="editable"
							type="text"
							label="Name"
							:modelValue="draft.agent_name"
							@update:modelValue="(v) => (draft.agent_name = v)"
						/>
						<div v-else class="flex flex-col gap-1.5">
							<span class="text-xs text-ink-gray-7">Name</span>
							<p data-name class="text-p-base text-ink-gray-9">
								{{ agent.agent_name }}
							</p>
						</div>
						<!-- Provenance, read only. The server sends it to the owner only. Same label and
						     value block as the read-only Name above. -->
						<div v-if="madeFrom" class="flex flex-col gap-1.5">
							<span class="text-xs text-ink-gray-7">Made from</span>
							<p data-made-from class="text-p-base text-ink-gray-9">
								{{ madeFrom }}
							</p>
						</div>
						<FormControl
							v-if="editable"
							type="textarea"
							label="What it is for"
							:rows="4"
							:modelValue="draft.instructions"
							@update:modelValue="(v) => (draft.instructions = v)"
						/>
						<div v-else class="flex flex-col gap-1.5">
							<span class="text-xs text-ink-gray-7">What it is for</span>
							<p data-brief class="whitespace-pre-wrap text-p-base text-ink-gray-9">
								{{ agent.instructions }}
							</p>
						</div>
						<FormControl
							v-if="editable"
							type="textarea"
							label="Company notes"
							description="Facts about your company the agent should always know."
							:rows="4"
							:modelValue="draft.company_notes"
							@update:modelValue="(v) => (draft.company_notes = v)"
						/>
						<div v-else-if="agent.company_notes" class="flex flex-col gap-1.5">
							<span class="text-xs text-ink-gray-7">Company notes</span>
							<p
								data-company-notes
								class="whitespace-pre-wrap text-p-base text-ink-gray-9"
							>
								{{ agent.company_notes }}
							</p>
						</div>
						<FormControl
							v-if="models.length > 1 && editable"
							type="select"
							label="Model"
							:options="modelOptions"
							:modelValue="draft.model_ref"
							@update:modelValue="(v) => (draft.model_ref = v)"
						/>
						<div v-else-if="models.length > 1" class="flex flex-col gap-1.5">
							<span class="text-xs text-ink-gray-7">Model</span>
							<p data-model class="text-p-base text-ink-gray-9">
								{{ modelLabel }}
							</p>
						</div>
						<FormControl
							v-if="editable"
							type="select"
							label="Effort"
							:options="EFFORT_OPTIONS"
							:modelValue="draft.thinking_level"
							@update:modelValue="(v) => (draft.thinking_level = v)"
						/>
						<div v-else class="flex flex-col gap-1.5">
							<span class="text-xs text-ink-gray-7">Effort</span>
							<p data-effort class="text-p-base text-ink-gray-9">
								{{ effortLabel }}
							</p>
						</div>
						<!-- Only the owner switches an agent off. -->
						<div
							v-if="agent.is_owner"
							data-section="enabled"
							class="rounded-xl bg-surface-gray-2"
						>
							<div class="flex items-center gap-3 px-4 py-3">
								<FeatherIcon
									name="power"
									class="size-4 shrink-0 text-ink-gray-7"
								/>
								<div class="min-w-0 flex-1">
									<div class="text-base text-ink-gray-9">Switched on</div>
									<div class="text-p-sm text-ink-gray-7">
										Off: it stops answering.
									</div>
								</div>
								<Switch
									:label="'Switched on'"
									labelClasses="sr-only"
									class="!py-0"
									:modelValue="!!draft.enabled"
									:disabled="!editable"
									@update:modelValue="(v) => (draft.enabled = v ? 1 : 0)"
								/>
							</div>
						</div>
						<ErrorMessage :message="errors.about" />
						<div
							v-if="agent.is_owner"
							data-section="other-actions"
							class="flex flex-col gap-2"
						>
							<span class="px-1 text-sm text-ink-gray-7">Other actions</span>
							<div
								class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
							>
								<div
									class="flex items-center gap-3 px-4 py-3"
									data-change-rules-row
								>
									<FeatherIcon
										name="shield"
										class="size-4 shrink-0 text-ink-gray-7"
									/>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">Change rules</div>
										<div class="text-p-sm text-ink-gray-7">
											What it will never do.
										</div>
									</div>
									<Button
										data-change-rules
										label="Change rules"
										@click="emit('change-rules')"
									/>
								</div>
								<div v-if="thread" class="flex items-center gap-3 px-4 py-3">
									<FeatherIcon
										name="rotate-ccw"
										class="size-4 shrink-0 text-ink-gray-7"
									/>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">Start over</div>
										<div class="text-p-sm text-ink-gray-7">
											A fresh chat. The old chat is archived.
										</div>
									</div>
									<Button label="Start over" @click="emit('restart')" />
								</div>
								<div class="flex items-center gap-3 px-4 py-3">
									<FeatherIcon
										name="trash-2"
										class="size-4 shrink-0 text-ink-red-4"
									/>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-red-4">Delete agent</div>
										<div class="text-p-sm text-ink-gray-7">
											Deletes its routines and their run history.
										</div>
									</div>
									<Button theme="red" label="Delete" @click="emit('delete')" />
								</div>
							</div>
						</div>
					</div>

					<!-- Abilities: what it always does, the extras, then its apps -->
					<div
						v-else-if="activeKey === 'abilities'"
						data-tab-panel="abilities"
						class="flex flex-col gap-4"
						data-section="abilities"
					>
						<div
							data-section="extras"
							class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
						>
							<div
								v-if="isCustom && (agent.abilities || []).length"
								class="px-4 py-3"
							>
								<ul
									data-ability-lines
									class="list-inside list-disc text-p-base text-ink-gray-8"
								>
									<li v-for="(line, i) in agent.abilities" :key="i">
										{{ line }}
									</li>
								</ul>
							</div>
							<div v-else class="flex items-center gap-3 px-4 py-3">
								<FeatherIcon
									name="check-circle"
									class="size-4 shrink-0 text-ink-gray-7"
								/>
								<div class="min-w-0 flex-1">
									<div class="text-base text-ink-gray-9">Your ERP records</div>
									<div data-ability-line class="text-p-sm text-ink-gray-7">
										{{ ABILITY_SENTENCE }}
									</div>
								</div>
								<Badge variant="subtle" theme="gray" label="Always on" />
							</div>
							<div
								v-for="x in extras"
								:key="x.key"
								:data-extra="x.key"
								class="flex items-center gap-3 px-4 py-3"
							>
								<FeatherIcon
									:name="EXTRA_ICONS[x.key] || 'zap'"
									class="size-4 shrink-0 text-ink-gray-7"
								/>
								<div class="min-w-0 flex-1">
									<div class="text-base text-ink-gray-9">{{ x.label }}</div>
									<div class="text-p-sm text-ink-gray-7">{{ x.help }}</div>
									<ErrorMessage
										v-if="
											x.notReady &&
											draft[x.key] &&
											agent[x.notReady.key] === false
										"
										data-extra-note
										:message="x.notReady.text"
									/>
								</div>
								<Switch
									:label="x.label"
									labelClasses="sr-only"
									class="!py-0"
									:modelValue="!!draft[x.key]"
									:disabled="!editable"
									@update:modelValue="(v) => (draft[x.key] = v ? 1 : 0)"
								/>
							</div>
						</div>
						<FormControl
							v-if="agent.is_owner"
							type="number"
							label="Money cap"
							data-money-cap
							description="A routine asks you first when a change is above this amount. 0 means no cap."
							:modelValue="draft.money_cap"
							:disabled="!editable"
							@update:modelValue="(v) => (draft.money_cap = Number(v) || 0)"
						/>
						<!-- Teammates (the owner's): who this agent may ask, and whether others may ask it -->
						<div
							v-if="agent.is_owner"
							data-section="teammates"
							class="flex flex-col gap-2"
						>
							<FormControl
								type="select"
								label="Teammates"
								data-teammates-mode
								:options="TEAMMATE_MODES"
								:modelValue="draft.teammates_mode"
								:disabled="!editable"
								description="Other agents this one may ask a question. They only read and answer, and you see every ask in the chat."
								@update:modelValue="(v) => (draft.teammates_mode = v)"
							/>
							<template v-if="draft.teammates_mode === 'Only these'">
								<div
									v-if="teammateRows.length"
									class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
								>
									<div
										v-for="t in teammateRows"
										:key="t.name"
										:data-teammate="t.name"
										class="flex items-center gap-3 px-4 py-3"
									>
										<span
											class="min-w-0 flex-1 truncate text-base text-ink-gray-9"
											>{{ t.agent_name }}</span
										>
										<Checkbox
											:modelValue="draft.teammates_json.includes(t.name)"
											:disabled="!editable"
											:aria-label="t.agent_name"
											@update:modelValue="(v) => tickTeammate(t.name, v)"
										/>
									</div>
								</div>
								<p
									v-else
									data-teammates-empty
									class="px-1 text-p-sm text-ink-gray-7"
								>
									You have no other agent to pick yet.
								</p>
							</template>
							<div
								class="flex items-center gap-3 rounded-xl bg-surface-gray-2 px-4 py-3"
							>
								<div class="min-w-0 flex-1">
									<div class="text-base text-ink-gray-9">
										Can be asked by other agents
									</div>
									<div class="text-p-sm text-ink-gray-7">
										Off stops every teammate link to this agent.
									</div>
								</div>
								<Switch
									label="Can be asked by other agents"
									labelClasses="sr-only"
									class="!py-0"
									data-can-be-asked
									:modelValue="!!draft.can_be_asked"
									:disabled="!editable"
									@update:modelValue="(v) => (draft.can_be_asked = v ? 1 : 0)"
								/>
							</div>
						</div>
						<!-- Apps: one tick per app; a legacy custom agent keeps its own picks -->
						<div v-if="!isCustom" data-section="apps" class="flex flex-col gap-2">
							<div class="flex items-center justify-between px-1">
								<span class="text-sm text-ink-gray-7">Apps it may use</span>
								<!-- One Connect button at a time: the empty box below has its own. -->
								<Button
									v-if="agent.is_owner && appRows.length"
									variant="ghost"
									label="Connect apps"
									iconLeft="plus"
									data-connect-apps-header
									@click="openConnectors"
								/>
							</div>
							<div
								v-if="appRows.length"
								class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
							>
								<div
									v-for="a in appRows"
									:key="a.key"
									:data-app="a.key"
									class="flex items-center gap-3 px-4 py-3"
								>
									<span
										class="flex size-6 shrink-0 items-center justify-center rounded-md border border-outline-gray-1 bg-surface-white"
									>
										<ConnectorLogo :preset="a.preset || a.label" :size="15" />
									</span>
									<span
										class="min-w-0 flex-1 truncate text-base text-ink-gray-9"
										>{{ a.label }}</span
									>
									<Badge
										v-if="!a.connected"
										variant="subtle"
										theme="gray"
										label="Not connected"
									/>
									<Checkbox
										:modelValue="draft.apps.includes(a.key)"
										:disabled="!editable"
										:aria-label="a.label"
										@update:modelValue="(v) => tickApp(a.key, v)"
									/>
								</div>
							</div>
							<div
								v-else
								data-apps-empty
								class="flex items-center gap-3 rounded-xl bg-surface-gray-2 px-4 py-3"
							>
								<div class="min-w-0 flex-1">
									<div class="text-base text-ink-gray-9">
										{{ agent.is_owner ? "No apps connected yet" : "No apps" }}
									</div>
									<div v-if="agent.is_owner" class="text-p-sm text-ink-gray-7">
										Connect an app, then tick it here.
									</div>
								</div>
								<Button
									v-if="agent.is_owner"
									label="Connect apps"
									@click="openConnectors"
								/>
							</div>
							<p v-if="appRows.length" class="px-1 text-p-sm text-ink-gray-7">
								Your connected apps. Tick the ones this agent may use; it uses no
								others.
							</p>
						</div>
						<!-- Skills: the agent's own copies, read-only (added in the builder chat) -->
						<div
							v-if="(agent.skills || []).length"
							data-section="skills"
							class="flex flex-col gap-2"
						>
							<div class="px-1">
								<span class="text-sm text-ink-gray-7">Skills</span>
							</div>
							<div
								class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
							>
								<div
									v-for="s in agent.skills"
									:key="s.name"
									:data-skill="s.name"
									class="flex items-center gap-3 px-4 py-3"
								>
									<FeatherIcon
										name="book-open"
										class="size-4 shrink-0 text-ink-gray-7"
									/>
									<div class="min-w-0 flex-1">
										<div class="truncate text-base text-ink-gray-9">
											{{ s.name }}
										</div>
										<div class="text-p-sm text-ink-gray-7">
											{{ s.description }}
										</div>
									</div>
								</div>
							</div>
						</div>
						<AgentStacksSection :key="agent.name" :agent="agent" />
						<ErrorMessage :message="errors.abilities" />
					</div>

					<!-- Computer (the owner's): the switch, the sites, and the rare thing folded away -->
					<div
						v-else-if="activeKey === 'computer'"
						data-tab-panel="computer"
						data-section="computer"
						class="flex flex-col gap-4"
					>
						<template v-if="agent.is_owner">
							<div class="rounded-xl bg-surface-gray-2">
								<div class="flex items-center gap-3 px-4 py-3">
									<FeatherIcon
										name="monitor"
										class="size-4 shrink-0 text-ink-gray-7"
									/>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">
											Give it a computer
										</div>
										<div class="text-p-sm text-ink-gray-7">
											A private browser for the person chatting. It starts
											empty each time.
										</div>
									</div>
									<Switch
										:label="'Give it a computer'"
										labelClasses="sr-only"
										class="!py-0"
										:modelValue="!!draft.computer"
										:disabled="!editable"
										@update:modelValue="(v) => (draft.computer = v ? 1 : 0)"
									/>
								</div>
							</div>
							<ErrorMessage :message="errors.computer" />
							<div v-if="draft.computer" class="flex flex-col gap-2">
								<span class="px-1 text-sm text-ink-gray-7">Sites it may open</span>
								<div
									class="flex flex-col gap-3 rounded-xl bg-surface-gray-2 px-4 py-3"
								>
									<div class="flex flex-wrap gap-2">
										<Button
											v-for="o in SITE_MODES"
											:key="o.value"
											:label="o.label"
											:variant="
												draft.computer_sites_mode === o.value
													? 'solid'
													: 'subtle'
											"
											:disabled="!editable"
											:aria-pressed="
												draft.computer_sites_mode === o.value
													? 'true'
													: 'false'
											"
											:data-sites-mode="o.value"
											@click="draft.computer_sites_mode = o.value"
										/>
									</div>
									<template v-if="draft.computer_sites_mode === 'list'">
										<FormControl
											type="textarea"
											placeholder="example.com"
											:rows="3"
											:disabled="!editable"
											:modelValue="draft.computer_sites"
											@update:modelValue="(v) => (draft.computer_sites = v)"
										/>
										<p class="text-p-sm text-ink-gray-7">
											One per line. Use *.example.com for subdomains.
										</p>
									</template>
								</div>
							</div>
						</template>
						<div v-if="agent.is_owner && showMore" class="flex flex-col gap-2">
							<div>
								<Button
									variant="ghost"
									data-more-options
									:label="moreOpen ? 'Fewer options' : 'More options'"
									:iconLeft="moreOpen ? 'chevron-down' : 'chevron-right'"
									:aria-expanded="moreOpen ? 'true' : 'false'"
									@click="moreOpen = !moreOpen"
								/>
							</div>
							<div
								v-if="moreOpen && agent.is_owner && draft.computer"
								data-computer-ask
								class="rounded-xl bg-surface-gray-2"
							>
								<div class="flex items-center gap-3 px-4 py-3">
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">
											Ask before opening the computer
										</div>
										<div class="text-p-sm text-ink-gray-7">
											Off: it opens when you ask. People you share it with
											are always asked.
										</div>
									</div>
									<Switch
										:label="'Ask before opening the computer'"
										labelClasses="sr-only"
										class="!py-0"
										:modelValue="!!draft.computer_ask_first"
										:disabled="!editable"
										@update:modelValue="
											(v) => (draft.computer_ask_first = v ? 1 : 0)
										"
									/>
								</div>
								<div
									data-computer-routines
									class="flex items-center gap-3 border-t border-outline-gray-1 px-4 py-3"
								>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">
											Use the computer in routines
										</div>
										<div class="text-p-sm text-ink-gray-7">
											Off: scheduled runs cannot open it. On: they can, but
											every payment waits up to 30 minutes for your press.
										</div>
									</div>
									<Switch
										:label="'Use the computer in routines'"
										labelClasses="sr-only"
										class="!py-0"
										:modelValue="!!draft.computer_in_routines"
										:disabled="!editable"
										@update:modelValue="
											(v) => (draft.computer_in_routines = v ? 1 : 0)
										"
									/>
								</div>
							</div>
						</div>
					</div>

					<!-- Logins: the viewer's own saved site logins, saved in their own popup -->
					<div
						v-else-if="activeKey === 'logins'"
						data-tab-panel="logins"
						data-section="logins"
						class="flex flex-col gap-4"
					>
						<SavedLoginsList
							:agent="agent.name"
							:available="!!agent.logins_available"
						/>
					</div>

					<!-- Telegram: only the owner sets the bot up -->
					<div
						v-else-if="activeKey === 'telegram'"
						data-tab-panel="telegram"
						data-section="telegram"
						class="flex flex-col gap-4"
					>
						<div class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2">
							<div class="flex items-center gap-3 px-4 py-3">
								<span
									class="flex size-6 shrink-0 items-center justify-center rounded-full"
									style="background: #229ed9"
								>
									<FeatherIcon
										name="send"
										aria-label="Telegram"
										class="size-3 text-white"
									/>
								</span>
								<div class="min-w-0 flex-1">
									<div class="text-base text-ink-gray-9">
										Chat with it on Telegram
									</div>
									<div class="text-p-sm text-ink-gray-7">
										Uses your bot. Only you and people you share it with.
									</div>
								</div>
								<Switch
									:label="'Chat with it on Telegram'"
									labelClasses="sr-only"
									class="!py-0"
									:modelValue="!!draft.telegram_enabled"
									:disabled="!editable"
									@update:modelValue="
										(v) => (draft.telegram_enabled = v ? 1 : 0)
									"
								/>
							</div>
							<template v-if="draft.telegram_enabled">
								<div
									v-if="tokenSet && !replacingToken"
									class="flex items-center gap-3 px-4 py-3"
									data-token-saved
								>
									<span class="flex-1 text-base text-ink-gray-9"
										>A token is saved</span
									>
									<Button
										label="Replace"
										:disabled="!editable"
										@click="replacingToken = true"
									/>
								</div>
								<div
									v-else
									class="flex flex-col gap-1.5 px-4 py-3"
									@keydown.enter.prevent
								>
									<FormControl
										type="password"
										label="Bot token"
										autocomplete="off"
										:disabled="!editable"
										:modelValue="draft.telegram_bot_token"
										@update:modelValue="(v) => (draft.telegram_bot_token = v)"
									/>
									<p class="text-p-sm text-ink-gray-7">
										Paste the token from BotFather. It is stored encrypted.
									</p>
									<p class="text-p-sm text-ink-gray-7" data-bot-name-help>
										Give the bot the same name as this agent in BotFather, so
										people know who they are talking to. Jarvis also sets the
										bot's name to this agent's name.
									</p>
								</div>
								<div v-if="botNameLine" class="px-4 py-3">
									<p class="text-p-sm text-ink-gray-9" data-bot-name>
										{{ botNameLine }}
									</p>
								</div>
								<div
									v-if="changesOffered"
									class="flex items-center gap-3 px-4 py-3"
									data-changes-row
								>
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">
											Approve changes on Telegram
										</div>
										<div class="text-p-sm text-ink-gray-7">
											You can approve or reject there. A change that is too
											long for a message opens in Jarvis.
										</div>
									</div>
									<Switch
										:label="'Approve changes on Telegram'"
										labelClasses="sr-only"
										class="!py-0"
										:modelValue="!!draft.telegram_changes"
										:disabled="!editable"
										data-changes-switch
										@update:modelValue="
											(v) => (draft.telegram_changes = v ? 1 : 0)
										"
									/>
								</div>
							</template>
						</div>
						<p v-if="draft.telegram_enabled" class="px-1 text-p-sm text-ink-gray-7">
							Each person links their own Telegram once, from the panel. Anyone else
							who messages the bot is told they cannot use it.
						</p>
						<div
							v-if="draft.telegram_enabled && groupsOffered"
							class="flex flex-col gap-2"
						>
							<span class="px-1 text-sm text-ink-gray-7">Groups</span>
							<div
								class="divide-y divide-outline-gray-1 rounded-xl bg-surface-gray-2"
							>
								<div class="flex items-center gap-3 px-4 py-3">
									<div class="min-w-0 flex-1">
										<div class="text-base text-ink-gray-9">
											Use this agent in Telegram groups
										</div>
										<div class="text-p-sm text-ink-gray-7">
											It answers when mentioned. Other people's ERP questions
											ask you first.
										</div>
									</div>
									<Switch
										:label="'Use it in Telegram groups'"
										labelClasses="sr-only"
										class="!py-0"
										:modelValue="!!draft.telegram_groups"
										:disabled="!editable"
										data-groups-switch
										@update:modelValue="
											(v) => (draft.telegram_groups = v ? 1 : 0)
										"
									/>
								</div>
								<div
									v-if="draft.telegram_groups && groupRows.length"
									data-group-list
									class="divide-y divide-outline-gray-1"
								>
									<div
										v-for="g in groupRows"
										:key="g.name"
										data-group-row
										class="flex items-center gap-3 px-4 py-3"
									>
										<span class="flex-1 truncate text-base text-ink-gray-9">{{
											g.title || "Untitled group"
										}}</span>
										<Button
											label="Remove"
											:disabled="!editable"
											:loading="removing === g.name"
											@click="removeGroup(g)"
										/>
									</div>
								</div>
							</div>
							<p
								v-if="draft.telegram_groups"
								class="px-1 text-p-sm text-ink-gray-7"
								data-group-hint
							>
								<template v-if="!groupRows.length">No groups yet. </template>Add
								the bot to a group, then in the group send:
								<b>{{ groupCommand }}</b>
							</p>
						</div>
						<ErrorMessage :message="errors.telegram || telegramProblem" />
					</div>

					<!-- Memory: the viewer's own, saved on its own -->
					<div
						v-else-if="activeKey === 'memory'"
						data-tab-panel="memory"
						class="flex flex-col gap-3"
					>
						<AgentMemorySection :key="agent.name" :agent="agent" />
					</div>
				</div>
				<div
					v-if="showFooter"
					class="flex shrink-0 items-center justify-between gap-2 border-t border-outline-gray-1 px-6 py-4"
					data-settings-footer
				>
					<span v-if="changed.length" class="text-p-sm text-ink-gray-7" data-unsaved
						>Unsaved changes</span
					>
					<span v-else />
					<div class="flex items-center gap-2">
						<Button
							v-if="changed.length"
							variant="ghost"
							label="Discard"
							data-discard
							@click="discard"
						/>
						<Button
							variant="solid"
							label="Save"
							:loading="saving"
							:disabled="!changed.length"
							@click="save"
						/>
					</div>
				</div>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// The settings of one agent behind the gear of the panel, in tabs: About (name, look, what it is
// for, model, Switched on), Abilities (the extras and the agent's apps, one tick each), Computer (the owner's), Logins (the viewer's
// own saved site logins), Telegram (the owner's bot) and Memory (the viewer's own). Start over
// and Delete agent sit under Other actions on About. The owner edits; a shared person reads the same things and
// manages only their own memory and logins.
// ONE Save sends every changed field of every tab in ONE update_agent call; a refusal shows
// on the tab it belongs to and selects it. The draft is a copy: a fresh agent from the server
// updates only the fields the person has not touched, so a toggle never discards typed text.
import { computed, h, reactive, ref, watch } from "vue";
import {
	Badge,
	Button,
	Checkbox,
	Dialog,
	ErrorMessage,
	FeatherIcon,
	FormControl,
	Switch,
	TabButtons,
	toast,
} from "frappe-ui";
import * as api from "@/api/agentsFramework";
import { waitForAgentSync } from "@/lib/agentSync";
import { AVATAR_COLORS, AVATAR_SHAPES } from "@/lib/agentAvatar";
import { EXTRAS } from "@/lib/agentAbility";
import { errMessage } from "@/lib/errors";
import { useShellStore } from "@/stores/shell";
import ConnectorLogo from "@/components/settings/ConnectorLogo.vue";
import AgentAvatar from "./AgentAvatar.vue";
import AgentLookFields from "./AgentLookFields.vue";
import AgentMemorySection from "./AgentMemorySection.vue";
import AgentStacksSection from "./AgentStacksSection.vue";
import SavedLoginsList from "./SavedLoginsList.vue";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// the tab to open on ("computer"), when the dialog opens from a card
	section: { type: String, default: "" },
	agent: { type: Object, required: true },
	// false where no chat is open (nothing to start over)
	thread: { type: Boolean, default: true },
});
const emit = defineEmits(["update:modelValue", "updated", "restart", "delete", "change-rules"]);

const DEFAULT_MODEL = { label: "Workspace default", value: "" };
const EFFORT_OPTIONS = [
	{ label: "Default (Medium)", value: "" },
	{ label: "Low", value: "low" },
	{ label: "Medium", value: "medium" },
	{ label: "High", value: "high" },
];
const TEAMMATE_MODES = [
	{ label: "Only these", value: "Only these" },
	{ label: "Any of my agents", value: "Any agent I can use" }, // stored value unchanged: only your own agents are asked
	{ label: "None", value: "None" },
];
const FIELDS = [
	"agent_name",
	"instructions",
	"company_notes",
	"avatar_shape",
	"avatar_color",
	"model_ref",
	"thinking_level",
	"enabled",
	"computer",
	"computer_ask_first",
	"computer_in_routines",
	"computer_sites_mode",
	"computer_sites",
	"telegram_enabled",
	"telegram_bot_token",
	"telegram_groups",
	"telegram_changes",
	"apps",
	"money_cap",
	"teammates_mode",
	"teammates_json",
	"can_be_asked",
	...EXTRAS.map((x) => x.key),
];
// What the runtime says when it cannot run an agent's Telegram bot (the sentence comes from the server).
const TELEGRAM_SYNC_CODES = [
	"telegram_guard_missing",
	"telegram_policy_unreadable",
	"user_agent_telegram_unsupported",
];
const ABILITY_SENTENCE = "Reads and changes them. Every change asks you first.";
const EXTRA_ICONS = { routines_enabled: "clock", web_enabled: "globe", email_enabled: "mail" };
// the red dot on a tab whose save was refused (TabButtons has no slot, so it is a suffix icon)
const ProblemDot = () =>
	h("span", {
		"data-tab-problem": "",
		class: "rounded-full bg-surface-red-5",
		style: "width: 6px; height: 6px",
	});
// Which tab a field lives on, and which tab a refusal belongs to first (the server checks the
// computer and the Telegram bot; the rest only fails on a name or a plain error).
const TAB_OF = {
	computer: "computer",
	computer_ask_first: "computer",
	computer_in_routines: "computer",
	computer_sites_mode: "computer",
	computer_sites: "computer",
	telegram_enabled: "telegram",
	telegram_bot_token: "telegram",
	telegram_groups: "telegram",
	telegram_changes: "telegram",
	apps: "abilities",
	money_cap: "abilities",
	teammates_mode: "abilities",
	teammates_json: "abilities",
	can_be_asked: "abilities",
	...Object.fromEntries(EXTRAS.map((x) => [x.key, "abilities"])),
};
const REFUSAL_ORDER = ["computer", "telegram", "abilities", "about"];
const SITE_MODES = [
	{ value: "any", label: "Any public website" },
	{ value: "list", label: "Only these sites" },
];

const editable = computed(() => !!props.agent.can_edit);

function fromAgent(a) {
	return {
		agent_name: a.agent_name || "",
		instructions: a.instructions || "",
		company_notes: a.company_notes || "",
		avatar_shape: (a.avatar && a.avatar.shape) || AVATAR_SHAPES[0].value,
		avatar_color: (a.avatar && a.avatar.color) || AVATAR_COLORS[0].value,
		model_ref: a.model_ref || "",
		thinking_level: a.thinking_level || "",
		enabled: a.enabled ? 1 : 0,
		computer: a.computer ? 1 : 0,
		computer_ask_first: a.computer_ask_first ? 1 : 0,
		computer_in_routines: a.computer_in_routines ? 1 : 0,
		// the agent's real mode; anything but "any" is the list (the server fails closed)
		computer_sites_mode: a.computer_sites_mode === "any" ? "any" : "list",
		computer_sites: (a.computer_sites || []).join("\n"),
		telegram_enabled: a.telegram && a.telegram.enabled ? 1 : 0,
		// typed by the owner and sent once; the saved token is never read back
		telegram_bot_token: "",
		telegram_groups: a.telegram && a.telegram.groups_enabled ? 1 : 0,
		telegram_changes: a.telegram && a.telegram.changes ? 1 : 0,
		// the keys of the apps on the agent's list, in its order
		apps: (a.apps || []).map((x) => x.key),
		money_cap: Number(a.money_cap) || 0,
		// Teamwork: the stored words; a server that does not send them shows the defaults
		teammates_mode: a.teammates_mode || "Any agent I can use",
		teammates_json: a.teammates || [],
		can_be_asked: a.can_be_asked === false ? 0 : 1,
		// a stored agent without the key (an older server) shows the defaults
		...Object.fromEntries(EXTRAS.map((x) => [x.key, Number(a[x.key] ?? x.on)])),
	};
}
const draft = reactive(fromAgent(props.agent));
const saving = ref(false);
const replacingToken = ref(false);
const moreOpen = ref(false);
const activeKey = ref("about");
// one message per tab, shown under the control it belongs to
const errors = reactive({});
const clearErrors = () => Object.keys(errors).forEach((k) => delete errors[k]);
const models = ref([]);

const modelOptions = computed(() => [
	DEFAULT_MODEL,
	...models.value.map((m) => ({ label: m.label || m.ref, value: m.ref })),
]);

// Another agent, or the dialog opening again: start from the stored agent, on the first tab
// (or the Computer tab when a card asked for it). The last tab is not remembered.
function openFresh() {
	Object.assign(draft, fromAgent(props.agent));
	clearErrors();
	replacingToken.value = false;
	moreOpen.value = false;
	loadModels();
	loadMyApps();
	activeKey.value =
		["computer", "abilities", "telegram"].includes(props.section) &&
		tabs.value.some((t) => t.key === props.section)
			? props.section
			: "about";
}
watch(
	// one string, not an array: an array is a new value on every run and would reset the draft
	() => `${props.agent.name}|${props.modelValue}`,
	() => props.modelValue && openFresh()
);
// A fresher agent from the server (after a save elsewhere) replaces only the clean fields.
watch(
	() => fromAgent(props.agent),
	(fresh, old) => {
		for (const k of FIELDS) if (same(draft[k], old[k])) draft[k] = fresh[k];
	}
);

// The apps list is an array: compared by value and in any order, never by identity.
function same(a, b) {
	if (!Array.isArray(a) || !Array.isArray(b)) return a === b;
	return JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());
}

// The owner's connected apps, to tick for this agent (a shared person sees the agent's list only).
const shell = useShellStore();
const myApps = ref([]);
async function loadMyApps() {
	if (!props.agent.is_owner) return (myApps.value = []);
	try {
		myApps.value = ((await api.listMyApps()) || {}).apps || [];
	} catch {
		myApps.value = [];
	}
}
// Every connected app, then any app on the list the owner no longer has connected.
const appRows = computed(() => {
	const rows = myApps.value.map((a) => ({
		key: a.key,
		label: a.label,
		preset: a.preset,
		connected: true,
	}));
	const known = new Set(rows.map((r) => r.key));
	for (const a of props.agent.apps || [])
		if (!known.has(a.key))
			rows.push({ key: a.key, label: a.label, preset: a.preset, connected: false });
	return rows;
});
// The agents the owner may pick as teammates: the ones the agents list returns, except this one.
const otherAgents = ref([]);
async function loadOtherAgents() {
	if (!props.agent.is_owner) return (otherAgents.value = []);
	try {
		otherAgents.value = (await api.listAgents()) || [];
	} catch {
		otherAgents.value = [];
	}
}
const teammateRows = computed(() =>
	otherAgents.value.filter(
		(a) => a.name !== props.agent.name && a.is_owner && !a.draft && a.enabled
	)
);
function tickTeammate(name, on) {
	const rest = draft.teammates_json.filter((k) => k !== name);
	draft.teammates_json = on ? [...rest, name] : rest;
}
function tickApp(key, on) {
	const rest = draft.apps.filter((k) => k !== key);
	draft.apps = on ? [...rest, key] : rest;
}
function openConnectors() {
	emit("update:modelValue", false);
	shell.openSettings("connectors", { browse: true });
}

// One or zero models: nothing to choose, the row is hidden. A list that fails to load hides it too.
async function loadModels() {
	try {
		models.value = (await api.listModels()) || [];
	} catch {
		models.value = [];
	}
}
if (props.modelValue) {
	loadModels();
	loadMyApps();
	loadOtherAgents();
}

// A legacy custom agent has the routines switch only: its other abilities are its own picks.
// The web is its own switch for every agent, shown only while the workspace offers it.
const CUSTOM_EXTRAS = ["routines_enabled", "web_enabled"];
const extras = computed(() =>
	EXTRAS.filter((x) => !x.needs || props.agent[x.needs]).filter(
		(x) => props.agent.ability !== "custom" || CUSTOM_EXTRAS.includes(x.key)
	)
);

const tokenSet = computed(() => !!(props.agent.telegram && props.agent.telegram.token_set));
// The bot's display name as Telegram shows it, and its fixed @username (read only).
const botNameLine = computed(() => {
	const t = props.agent.telegram || {};
	const user = /^[A-Za-z0-9_]{5,64}$/.test(t.bot_username || "") ? ` (@${t.bot_username})` : "";
	return t.bot_name ? `Bot name on Telegram: ${t.bot_name}${user}` : "";
});
// Telegram groups (Amendments 29): offered only while the site switch is on; the owner sees the
// registered groups by title and can remove one at once (as /group off there).
const groupsOffered = computed(
	() => !!(props.agent.telegram && props.agent.telegram.groups_offered)
);
const changesOffered = computed(
	() => !!(props.agent.telegram && props.agent.telegram.changes_offered)
);
const removed = ref([]);
const groupRows = computed(() =>
	((props.agent.telegram && props.agent.telegram.groups) || []).filter(
		(g) => !removed.value.includes(g.name)
	)
);
const removing = ref("");
// The form the runtime lets through in a group: the command WITH the bot's mention (live,
// 2026-12-02: a bare "/group on" never reaches the bot).
const groupCommand = computed(() => {
	const name = (props.agent.telegram && props.agent.telegram.bot_username) || "";
	return /^[A-Za-z0-9_]{5,64}$/.test(name) ? `@${name} /group on` : "@your_bot /group on";
});
async function removeGroup(g) {
	removing.value = g.name;
	try {
		await api.removeChannelGroup(props.agent.name, g.name);
		removed.value = [...removed.value, g.name];
		toast.success("Removed. The bot stays quiet in that group.");
	} catch (e) {
		errors.telegram = errMessage(e);
	} finally {
		removing.value = "";
	}
}
// The runtime could not run the bot (this server cannot check Telegram senders): its own sentence.
const telegramProblem = computed(() => {
	const sync = props.agent.sync || {};
	return sync.status === "Failed" && TELEGRAM_SYNC_CODES.includes(sync.error)
		? sync.message || ""
		: "";
});

const isCustom = computed(() => props.agent.ability === "custom");
const showComputerTab = computed(() => !!props.agent.computer_available && !!props.agent.is_owner);
// More options holds the rare thing: ask first, while the computer is on.
const showMore = computed(() => !!draft.computer);

// A tab only when it has something for this viewer.
const tabs = computed(() => {
	const list = [
		{ key: "about", label: "About" },
		{ key: "abilities", label: "Abilities" },
	];
	if (showComputerTab.value) list.push({ key: "computer", label: "Computer" });
	// Logins: always, for every viewer (each sees their own); while saved logins are off it says so.
	list.push({ key: "logins", label: "Logins" });
	if (props.agent.is_owner) list.push({ key: "telegram", label: "Telegram" });
	list.push({ key: "memory", label: "Memory" });
	return list.map((t) => ({ ...t, problem: !!errors[t.key] }));
});
// the segmented switch, as the panel's Activity | Library; each button keeps its data-tab hook
const tabButtons = computed(() =>
	tabs.value.map((t) => ({
		label: t.label,
		value: t.key,
		"data-tab": t.key,
		class: "flex-1",
		...(t.problem ? { iconRight: ProblemDot } : {}),
	}))
);
const selectTab = (key) => (activeKey.value = key || "about");
// every tab shares one scroll box, so a new tab starts at its top
const bodyEl = ref(null);
watch(activeKey, () => {
	if (bodyEl.value) bodyEl.value.scrollTop = 0;
});
// Logins and Memory save per person with their own buttons; the rest ride the one Save.
const SAVED_TABS = ["about", "abilities", "computer", "telegram"];
const showFooter = computed(() => editable.value && SAVED_TABS.includes(activeKey.value));
const modelLabel = computed(
	() => modelOptions.value.find((o) => o.value === draft.model_ref)?.label || ""
);
const effortLabel = computed(
	() => EFFORT_OPTIONS.find((o) => o.value === draft.thinking_level)?.label || ""
);
// "Made from <template>": the name and the version it was made at. The server sends the name
// only while the owner can still read the template; a gone or unshared one says so in plain words.
const madeFrom = computed(() => {
	const m = props.agent.made_from;
	if (!m) return "";
	const version = m.version > 0 ? ` (version ${m.version})` : "";
	return m.name ? `${m.name}${version}` : `A template you can no longer open${version}`;
});
// Discard: the draft goes back to the stored agent.
function discard() {
	Object.assign(draft, fromAgent(props.agent));
	clearErrors();
	replacingToken.value = false;
}

// The fields that differ from the stored agent.
const changed = computed(() => {
	const base = fromAgent(props.agent);
	return FIELDS.filter((k) => {
		// the computer's own settings ride along only while it is on
		if (
			[
				"computer_ask_first",
				"computer_in_routines",
				"computer_sites",
				"computer_sites_mode",
			].includes(k) &&
			!draft.computer
		)
			return false;
		// the list rides along only while "Only these sites" is chosen
		if (k === "computer_sites" && draft.computer_sites_mode !== "list") return false;
		if (k === "telegram_bot_token")
			return !!draft.telegram_enabled && !!draft.telegram_bot_token.trim();
		if (k === "agent_name") return draft.agent_name.trim() !== base.agent_name;
		// only the owner sees these fields; a shared person's draft never carries them
		if (
			["money_cap", "teammates_mode", "teammates_json", "can_be_asked"].includes(k) &&
			!props.agent.is_owner
		)
			return false;
		// the list rides along only while "Only these" is chosen, and a list not touched stays
		if (k === "teammates_json" && draft.teammates_mode !== "Only these") return false;
		return !same(draft[k], base[k]);
	});
});

const siteList = (text) =>
	String(text || "")
		.split("\n")
		.map((l) => l.trim())
		.filter(Boolean);

// The bot reaches the runtime a moment after the save. If this server cannot run it, say so
// in the server's own words even though the dialog has closed.
async function watchTelegramSync() {
	const name = props.agent.name;
	let last = null;
	const state = await waitForAgentSync(() => api.getAgent(name), {
		onAgent: (dto) => (last = dto),
	});
	if (last) emit("updated", { ...props.agent, ...last });
	const sync = (last && last.sync) || {};
	if (state === "failed" && TELEGRAM_SYNC_CODES.includes(sync.error) && sync.message) {
		toast.error(sync.message);
	}
}

// The tab a refusal belongs to: the first of the tabs with a change, computer and Telegram
// first (the server checks those); a lone name or brief change belongs to About.
function refusalTab(keys) {
	const tabsWithChange = new Set(keys.map((k) => TAB_OF[k] || "about"));
	return REFUSAL_ORDER.find((t) => tabsWithChange.has(t)) || "about";
}

async function save() {
	clearErrors();
	if (!draft.agent_name.trim()) {
		errors.about = "Give your agent a name.";
		activeKey.value = "about";
		return;
	}
	const keys = [...changed.value];
	const fields = {};
	for (const k of keys) {
		if (k === "agent_name") fields[k] = draft.agent_name.trim();
		else if (k === "computer_sites") fields[k] = siteList(draft.computer_sites);
		else if (k === "telegram_bot_token") fields[k] = draft.telegram_bot_token.trim();
		else fields[k] = draft[k];
	}
	saving.value = true;
	try {
		const res = await api.updateAgent(props.agent.name, fields);
		emit("updated", { ...props.agent, ...res });
		toast.success("Saved.");
		emit("update:modelValue", false);
		if (fields.telegram_enabled === 1 || fields.telegram_bot_token) watchTelegramSync();
	} catch (e) {
		const tab = refusalTab(keys);
		// a refused computer goes back to off, as the stored agent has it
		if (tab === "computer" && keys.includes("computer"))
			draft.computer = props.agent.computer ? 1 : 0;
		errors[tab] = errMessage(e);
		activeKey.value = tab;
	} finally {
		saving.value = false;
	}
}
</script>
