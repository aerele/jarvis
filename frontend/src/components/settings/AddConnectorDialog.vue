<template>
	<Dialog v-model="show" :options="{ title: dialogTitle, size: '2xl' }" @after-leave="onClosed">
		<template #body-content>
			<!-- ── 1 ━━━ 2 Stepper ─────────────────────────────────────────── -->
			<nav aria-label="Setup steps" class="jv-stepper">
				<button type="button" class="jv-stepper__item" @click="step = 1">
					<span class="jv-stepper__num" :class="step === 1 ? 'is-active' : 'is-done'">
						<FeatherIcon v-if="step === 2" name="check" class="size-3.5" />
						<span v-else>1</span>
					</span>
					<span class="jv-stepper__label" :class="{ 'is-active': step === 1 }">
						Connect
					</span>
				</button>

				<span class="jv-stepper__line" :class="{ 'is-complete': step === 2 }" />

				<button
					type="button"
					class="jv-stepper__item"
					:class="{ 'is-disabled': !canOpenPermissions }"
					:disabled="!canOpenPermissions"
					@click="openPermissionsTab"
				>
					<span
						class="jv-stepper__num"
						:class="
							step === 2 ? 'is-active' : canOpenPermissions ? 'is-ready' : 'is-muted'
						"
					>
						2
					</span>
					<span
						class="jv-stepper__label"
						:class="{
							'is-active': step === 2,
							'is-muted': !canOpenPermissions && step !== 2,
						}"
					>
						Permissions
					</span>
				</button>
			</nav>

			<!-- ── Unified Split-Field Card (Step 1: Connect) ──────────────── -->
			<div v-if="step === 1" class="jv-auth-wrap">
				<article class="jv-auth-card">
					<!-- Tinted top identity field -->
					<header class="jv-auth-card__head">
						<div class="jv-auth-card__identity">
							<div class="jv-auth-card__logo" aria-hidden="true">
								<ConnectorLogo
									:preset="form.preset"
									:size="20"
									class="text-ink-gray-7"
								/>
							</div>
							<div class="jv-auth-card__titles">
								<div class="jv-auth-card__title-row">
									<span class="jv-auth-card__name">{{ chipName }}</span>
								</div>
								<p v-if="chipSub" class="jv-auth-card__sub">{{ chipSub }}</p>
							</div>
						</div>

						<div v-if="isAdmin && !isEdit" class="jv-auth-card__scope">
							<span class="jv-auth-card__scope-label">Who can use it</span>
							<TabButtons
								v-if="!scopeLocked"
								:buttons="SCOPE_OPTIONS"
								:model-value="form.scope"
								@update:model-value="onScopeChange"
							/>
							<span v-else class="jv-auth-card__scope-value">
								{{ form.scope === "Shared" ? "Everyone" : "Only me" }}
							</span>
						</div>
					</header>
					<div
						v-if="isAdmin && !isEdit && !scopeLocked"
						class="jv-auth-card__scope-hint"
					>
						{{
							form.scope === "Shared"
								? `Everyone in your workspace can ask ${brand.agentName} to use this.`
								: "Only you can use this."
						}}
					</div>

					<!-- Custom URL inline probe strip -->
					<div v-if="form.preset === 'Custom URL'" class="jv-auth-card__probe">
						<div class="flex items-end gap-3">
							<FormControl
								class="flex-1"
								type="text"
								label="Base URL"
								placeholder="https://example.com/mcp"
								:modelValue="form.base_url"
								@update:modelValue="(v) => (form.base_url = v)"
							/>
							<Button
								variant="subtle"
								:label="probing ? 'Checking…' : 'Check'"
								:loading="probing"
								:disabled="!form.base_url.trim()"
								@click="runProbe"
							/>
						</div>
						<p v-if="probeError" class="mt-2 text-xs text-ink-red-4">
							{{ probeError }}
						</p>
					</div>

					<!-- White auth action field -->
					<div class="jv-auth-card__body">
						<template v-if="cardKind === 'need-check'">
							<p class="jv-copy">
								Check the server URL above to verify how this connector signs in.
							</p>
						</template>

						<template v-else-if="cardKind === 'signin'">
							<template v-if="signingIn">
								<div class="jv-split-row">
									<div class="flex items-start gap-3">
										<FeatherIcon
											name="loader"
											class="mt-0.5 size-4 shrink-0 animate-spin text-ink-gray-6"
										/>
										<div>
											<h4 class="jv-heading">
												<template v-if="!rowName"
													>Preparing connection…</template
												>
												<template v-else-if="waitingForVendor"
													>Waiting for {{ signinAppName }}…</template
												>
												<template v-else
													>Finish signing in to {{ signinAppName }} in
													the other tab.</template
												>
											</h4>
											<p
												v-if="rowName && waitingForVendor"
												class="jv-copy mt-1"
											>
												If you closed the sign-in window, try again.
											</p>
										</div>
									</div>
									<div class="flex shrink-0 items-center gap-2">
										<Button
											v-if="waitingForVendor"
											variant="solid"
											size="sm"
											label="Try again"
											@click="retrySignIn"
										/>
										<Button
											variant="ghost"
											size="sm"
											label="Cancel"
											@click="cancelSignIn"
										/>
									</div>
								</div>
							</template>

							<template v-else-if="rowOauthConnected">
								<div v-if="testing" class="flex items-center gap-3 py-1">
									<FeatherIcon
										name="loader"
										class="size-4 animate-spin text-ink-gray-6"
									/>
									<span class="jv-copy">
										Verifying connection and loading permissions…
									</span>
								</div>
								<div
									v-else-if="testState.status === 'passed'"
									class="jv-split-row"
								>
									<div
										class="flex items-center gap-2.5 text-xs font-medium text-ink-green-3"
									>
										<span
											class="flex size-6 items-center justify-center rounded-full bg-surface-green-2"
										>
											<FeatherIcon name="check" class="size-3.5" />
										</span>
										<span>
											Connected · {{ testState.tools.length }}
											{{
												testState.tools.length === 1 ? "action" : "actions"
											}}
											available
										</span>
									</div>
									<Button
										variant="subtle"
										size="sm"
										iconLeft="log-out"
										label="Disconnect"
										:loading="disconnectingInline"
										@click="disconnectInline"
									/>
								</div>
								<div
									v-else-if="testState.status === 'failed'"
									class="flex flex-col gap-3"
								>
									<div class="jv-split-row">
										<p class="text-xs leading-relaxed text-ink-red-4">
											{{ testState.message }}
										</p>
										<Button
											variant="subtle"
											size="sm"
											iconLeft="log-out"
											label="Disconnect"
											class="shrink-0"
											:loading="disconnectingInline"
											@click="disconnectInline"
										/>
									</div>
									<a
										v-if="guideUrl"
										:href="guideUrl"
										target="_blank"
										rel="noopener"
										class="jv-ext-link"
									>
										Setup guide
										<FeatherIcon name="external-link" class="size-3" />
									</a>
								</div>
								<div
									v-if="signinMissingScopes"
									data-signin-missing
									class="mt-3 jv-split-row"
								>
									<p class="jv-copy">{{ missingScopesCopy }}</p>
									<Button
										variant="subtle"
										size="sm"
										label="Sign in again"
										class="shrink-0"
										@click="beginSignIn"
									/>
								</div>
								<!-- The sign-in stays: a failed "Sign in again" or Disconnect
								shows its reason here, not in the signed-out block below. -->
								<p
									v-if="connectError"
									data-connected-error
									class="mt-3 text-xs leading-relaxed text-ink-red-4"
								>
									{{ connectError }}
								</p>
							</template>

							<template v-else-if="connectError">
								<div class="flex flex-col gap-3.5">
									<p class="text-xs leading-relaxed text-ink-red-4">
										{{ connectError }}
									</p>
									<div class="flex items-center justify-between gap-3">
										<a
											v-if="guideUrl"
											:href="guideUrl"
											target="_blank"
											rel="noopener"
											class="jv-ext-link"
										>
											Setup guide
											<FeatherIcon name="external-link" class="size-3" />
										</a>
										<span v-else />
										<Button
											variant="solid"
											label="Try again"
											iconRight="external-link"
											@click="beginSignIn"
										/>
									</div>
								</div>
							</template>

							<template v-else>
								<div class="jv-split-row">
									<div class="min-w-0 flex-1">
										<h4 class="jv-heading">Sign in to {{ signinAppName }}</h4>
										<p v-if="oneClick" class="jv-copy mt-1.5">
											One click: Jarvis Fleet signs you in and keeps the
											sign-in, so there is no app to register. You confirm on
											a Fleet page, then approve access.
											{{ brand.agentName }} can only use the actions you
											switch on next.
										</p>
										<p v-else class="jv-copy mt-1.5">
											You will be sent to
											{{ displaySigninHost || "the provider" }} to approve
											access. {{ brand.agentName }} can only use the actions
											you switch on next, even if {{ signinAppName }} asks
											for more.
										</p>
									</div>
									<Button
										variant="solid"
										label="Connect"
										iconRight="external-link"
										class="shrink-0"
										:disabled="switchingToFleet"
										@click="beginSignIn"
									/>
								</div>
							</template>
						</template>

						<template v-else-if="cardKind === 'register'">
							<div class="flex flex-col gap-4">
								<div class="flex flex-wrap items-baseline justify-between gap-2">
									<div>
										<h4 class="jv-heading">
											Register your {{ form.preset }} app once
										</h4>
										<p v-if="staticHint" class="jv-copy mt-1">
											{{ staticHint }}
										</p>
									</div>
									<a
										v-if="guideUrl"
										:href="guideUrl"
										target="_blank"
										rel="noopener"
										class="jv-ext-link shrink-0"
									>
										Setup guide
										<FeatherIcon name="external-link" class="size-3" />
									</a>
								</div>

								<!-- Hairline spec grid: 2 columns separated cleanly -->
								<div class="jv-reg-grid">
									<div class="jv-reg-col">
										<div class="jv-reg-step">
											<span class="jv-reg-num">1</span>
											<div class="min-w-0 flex-1 space-y-1.5">
												<div class="jv-reg-title">
													Copy this callback address
												</div>
												<div
													v-if="registerRedirectUri"
													class="flex items-center gap-1.5"
												>
													<code
														:title="registerRedirectUri"
														class="jv-code-box"
														>{{ registerRedirectUri }}</code
													>
													<Button
														variant="subtle"
														size="sm"
														:icon="copied ? 'check' : 'copy'"
														:tooltip="copied ? 'Copied' : 'Copy'"
														class="shrink-0"
														@click="copyRedirectUri"
													/>
												</div>
											</div>
										</div>

										<div class="jv-reg-step">
											<span class="jv-reg-num">2</span>
											<div class="min-w-0 flex-1 space-y-1">
												<div class="jv-reg-title">
													{{ registerStepTwo }}
												</div>
												<a
													v-if="staticHelpUrl"
													:href="staticHelpUrl"
													target="_blank"
													rel="noopener"
													class="jv-ext-link"
												>
													Open {{ form.preset }} app settings
													<FeatherIcon
														name="external-link"
														class="size-3"
													/>
												</a>
											</div>
										</div>
									</div>

									<div class="jv-reg-col jv-reg-col--right">
										<div class="jv-reg-step">
											<span class="jv-reg-num">3</span>
											<div class="min-w-0 flex-1 space-y-2.5">
												<div class="jv-reg-title">
													Paste app credentials
												</div>
												<FormControl
													type="text"
													label="Client ID"
													:modelValue="staticClient.id"
													@update:modelValue="
														(v) => (staticClient.id = v)
													"
												/>
												<FormControl
													type="password"
													label="Client secret"
													:modelValue="staticClient.secret"
													@update:modelValue="
														(v) => (staticClient.secret = v)
													"
												/>
												<div
													class="flex items-center justify-between gap-2 pt-0.5"
												>
													<p
														v-if="connectError"
														class="text-xs text-ink-red-4"
													>
														{{ connectError }}
													</p>
													<span v-else />
													<Button
														variant="solid"
														label="Save credentials"
														class="shrink-0"
														:loading="savingClient"
														:disabled="
															!staticClient.id.trim() ||
															!staticClient.secret.trim()
														"
														@click="saveStaticClient()"
													/>
												</div>
											</div>
										</div>
									</div>
								</div>
							</div>
						</template>

						<template v-else-if="cardKind === 'ask-admin'">
							<p class="jv-copy">
								Ask your workspace admin to finish setup for this app.
							</p>
						</template>

						<template v-else-if="cardKind === 'key'">
							<div class="flex flex-col gap-3.5">
								<div>
									<h4 class="jv-heading">Enter API key</h4>
									<p v-if="tokenHint" class="jv-copy mt-1.5">{{ tokenHint }}</p>
								</div>
								<FormControl
									type="password"
									label="Key"
									:placeholder="
										isEdit
											? 'Leave blank to keep the saved key'
											: 'Paste your API key'
									"
									:modelValue="form.credential"
									@update:modelValue="onCredentialChange"
								/>
								<div class="flex items-center justify-between gap-3 pt-0.5">
									<a
										v-if="tokenDocsUrl"
										:href="tokenDocsUrl"
										target="_blank"
										rel="noopener"
										class="jv-ext-link"
									>
										How to create this key
										<FeatherIcon name="external-link" class="size-3" />
									</a>
									<span v-else />
									<Button
										variant="solid"
										:label="testing ? 'Connecting…' : 'Connect'"
										:loading="testing"
										:disabled="!canConnectKey"
										@click="runConnect"
									/>
								</div>
								<div
									v-if="testState.status === 'passed'"
									class="flex items-center gap-1.5 text-xs font-medium text-ink-green-3"
								>
									<FeatherIcon name="check" class="size-3.5" />
									Connected · {{ testState.tools.length }}
									{{ testState.tools.length === 1 ? "action" : "actions" }}
									available
								</div>
								<p
									v-else-if="testState.status === 'failed'"
									class="text-xs text-ink-red-4"
								>
									{{ testState.message }}
								</p>
							</div>
						</template>

						<template v-else-if="cardKind === 'open'">
							<div class="jv-split-row">
								<p class="jv-copy">Public connector — no sign-in required.</p>
								<Button
									variant="solid"
									:label="testing ? 'Connecting…' : 'Connect'"
									class="shrink-0"
									:loading="testing"
									@click="runConnect"
								/>
							</div>
							<div
								v-if="testState.status === 'passed'"
								class="mt-3 flex items-center gap-1.5 text-xs font-medium text-ink-green-3"
							>
								<FeatherIcon name="check" class="size-3.5" />
								Connected · {{ testState.tools.length }}
								{{ testState.tools.length === 1 ? "action" : "actions" }} available
							</div>
							<p
								v-else-if="testState.status === 'failed'"
								class="mt-3 text-xs text-ink-red-4"
							>
								{{ testState.message }}
							</p>
						</template>
					</div>
				</article>

				<!-- Other ways to connect, below the card -->
				<div
					v-if="
						showUseKeyInsteadLink ||
						showSignInInsteadLink ||
						showOwnAppLink ||
						showOneClickLink
					"
					class="flex items-center justify-end"
				>
					<Button
						v-if="showUseKeyInsteadLink"
						variant="ghost"
						size="sm"
						icon-left="key"
						label="Use a key instead"
						data-label="Use a key instead"
						@click="switchAuthMethod('API Key')"
					/>
					<Button
						v-if="showSignInInsteadLink"
						variant="ghost"
						size="sm"
						icon-left="log-in"
						:label="`Sign in with ${signinAppName} instead`"
						:data-label="`Sign in with ${signinAppName} instead`"
						@click="switchAuthMethod('OAuth')"
					/>
					<Button
						v-if="showOwnAppLink"
						variant="ghost"
						size="sm"
						icon-left="settings"
						label="Use your own app instead"
						data-label="Use your own app instead"
						@click="chooseOwnApp(true)"
					/>
					<Button
						v-if="showOneClickLink"
						variant="ghost"
						size="sm"
						icon-left="zap"
						label="Use one-click sign-in instead"
						data-label="Use one-click sign-in instead"
						:loading="switchingToFleet"
						@click="useOneClick()"
					/>
				</div>
			</div>

			<!-- ── Step 2: Permissions (Stacked collapsible Read/Write sections) ── -->
			<div v-else class="flex flex-col gap-3.5">
				<div class="jv-auth-card">
					<header class="jv-auth-card__head">
						<div class="jv-auth-card__identity">
							<div class="jv-auth-card__logo" aria-hidden="true">
								<ConnectorLogo
									:preset="form.preset"
									:size="20"
									class="text-ink-gray-7"
								/>
							</div>
							<div class="jv-auth-card__titles">
								<div class="jv-auth-card__name">{{ chipName }}</div>
								<p v-if="chipSub" class="jv-auth-card__sub">{{ chipSub }}</p>
							</div>
						</div>
						<Badge
							v-if="testState.status === 'passed' || rowOauthConnected"
							variant="subtle"
							size="sm"
							theme="green"
							label="Connected"
						/>
					</header>
				</div>

				<div
					v-if="testing && !testState.tools.length"
					class="flex flex-col items-center gap-2 py-8 text-center"
				>
					<FeatherIcon name="loader" class="size-4 animate-spin text-ink-gray-5" />
					<p class="jv-copy">Loading permissions…</p>
				</div>

				<div
					v-else-if="testState.status === 'failed' && !testState.tools.length"
					class="flex flex-col items-center gap-2.5 rounded-xl border border-outline-gray-1 bg-surface-gray-1 p-5 text-center"
				>
					<FeatherIcon name="alert-circle" class="size-4 text-ink-red-4" />
					<p class="text-xs text-ink-red-4">
						{{ testState.message || "Could not load permissions." }}
					</p>
					<Button variant="subtle" size="sm" label="Retry" @click="runOauthTest" />
				</div>

				<template v-else>
					<p v-if="!canEditActions" data-admin-policy class="jv-copy">
						Your admin chooses the actions {{ brand.agentName }} may use for everyone.
						Your own sign-in can allow fewer.
					</p>
					<FormControl
						v-if="testState.tools.length > 5"
						type="text"
						placeholder="Search permissions…"
						:modelValue="actionQuery"
						@update:modelValue="(v) => (actionQuery = v)"
					>
						<template #prefix>
							<FeatherIcon name="search" class="size-3.5 text-ink-gray-5" />
						</template>
					</FormControl>

					<div
						v-if="permissionSections.length"
						data-perm-scroll
						class="flex h-80 flex-col gap-3 overflow-y-auto pr-1"
					>
						<div
							v-for="sec in permissionSections"
							:key="sec.key"
							:data-perm-section="sec.key"
							class="flex shrink-0 flex-col overflow-hidden rounded-xl border border-outline-gray-1 bg-surface-white"
						>
							<div class="flex items-center justify-between gap-3 px-4 py-3">
								<button
									type="button"
									class="flex min-w-0 flex-1 items-center gap-2.5 text-left"
									:aria-expanded="sec.expanded"
									:aria-controls="`perm-panel-${sec.key}`"
									@click="sec.toggleExpanded()"
								>
									<FeatherIcon
										:name="sec.expanded ? 'chevron-down' : 'chevron-right'"
										class="size-4 shrink-0 text-ink-gray-5"
									/>
									<div class="min-w-0">
										<div class="flex flex-wrap items-center gap-2">
											<span class="text-xs font-medium text-ink-gray-9">
												{{ sec.title }}
											</span>
											<Badge
												variant="subtle"
												size="sm"
												:theme="
													sec.enabledCount > 0 ? sec.activeTheme : 'gray'
												"
												:label="`${sec.enabledCount}/${sec.tools.length}`"
											/>
										</div>
										<p class="mt-0.5 text-xs text-ink-gray-5">
											{{ sec.subtitle }}
										</p>
									</div>
								</button>
								<div class="shrink-0" @click.stop>
									<Switch
										:modelValue="sec.masterEnabled"
										:disabled="!canEditActions || sec.noneGranted"
										@update:modelValue="sec.toggleMaster"
									/>
								</div>
							</div>

							<div
								v-if="sec.expanded"
								:id="`perm-panel-${sec.key}`"
								class="border-t border-outline-gray-1 bg-surface-gray-1/60 px-4 py-2.5"
							>
								<div class="mb-2 flex items-center justify-between">
									<span class="text-2xs font-medium text-ink-gray-5">
										{{ sec.listHeading }}
									</span>
									<div class="flex items-center gap-2">
										<Button
											variant="ghost"
											size="sm"
											label="All"
											:disabled="!canEditActions || sec.noneGranted"
											@click="sec.setAll(true)"
										/>
										<Button
											variant="ghost"
											size="sm"
											label="None"
											:disabled="!canEditActions || sec.noneGranted"
											@click="sec.setAll(false)"
										/>
									</div>
								</div>

								<div
									v-if="sec.filtered.length"
									:data-perm-list="sec.key"
									class="flex flex-col gap-1"
								>
									<label
										v-for="a in sec.filtered"
										:key="a.action"
										class="flex cursor-pointer items-start gap-2.5 rounded-lg px-2 py-1.5 transition-colors hover:bg-surface-gray-2/70"
									>
										<Checkbox
											class="mt-0.5 shrink-0"
											:modelValue="isOn(a)"
											:disabled="!canEditActions || locked.has(a.action)"
											@update:modelValue="
												(on) => setActionAllowed(a.action, on)
											"
										/>
										<span class="min-w-0 flex-1">
											<span class="flex flex-wrap items-center gap-1.5">
												<span
													class="break-words text-xs font-medium text-ink-gray-9"
												>
													{{ a.action }}
												</span>
												<Badge
													v-if="
														sec.showDestructiveBadge && a.destructive
													"
													theme="red"
													variant="subtle"
													size="sm"
													label="Destructive"
												/>
												<Badge
													v-if="!canEditActions && !selected[a.action]"
													data-admin-off
													theme="orange"
													variant="subtle"
													size="sm"
													label="Turned off by your admin"
												/>
												<!-- An admin on a Shared row sets everyone's policy: their
												own grant is not a reason to label an action here. -->
												<Badge
													v-if="a.granted === false && !setsSharedPolicy"
													data-not-granted
													theme="gray"
													variant="subtle"
													size="sm"
													label="Not allowed by your sign-in"
												/>
											</span>
											<span
												v-if="a.description"
												class="mt-0.5 block break-words text-xs leading-snug text-ink-gray-5"
											>
												{{ a.description }}
											</span>
										</span>
									</label>
								</div>
								<p v-else class="py-2 text-center text-xs text-ink-gray-5">
									{{ sec.emptyMessage }}
								</p>
							</div>
						</div>
					</div>

					<p
						v-if="!readOnlyTools.length && !writeTools.length"
						class="py-4 text-center text-xs text-ink-gray-5"
					>
						No actions reported by this connector.
					</p>
				</template>
			</div>
		</template>
		<template #actions>
			<div v-if="confirmingDelete" class="flex items-center justify-end gap-2">
				<p class="mr-auto text-p-sm text-ink-gray-7">
					Delete this connector? {{ brand.agentName }} will no longer be able to use it.
					This cannot be undone.
				</p>
				<Button label="Cancel" :disabled="deleting" @click="confirmingDelete = false" />
				<Button
					variant="solid"
					theme="red"
					label="Delete"
					:loading="deleting"
					@click="confirmDelete"
				/>
			</div>
			<div v-else class="flex items-center justify-end gap-2">
				<Button
					v-if="isEdit && canEditActions"
					variant="ghost"
					theme="red"
					label="Delete"
					:disabled="saving"
					class="mr-auto"
					@click="requestDelete"
				/>
				<Button
					v-if="step === 1"
					variant="solid"
					label="Continue"
					:disabled="!canOpenPermissions"
					@click="openPermissionsTab"
				/>
				<Button
					v-if="step === 2 && !canEditActions"
					variant="solid"
					label="Close"
					@click="show = false"
				/>
				<Button
					v-if="step === 2 && canEditActions"
					variant="solid"
					label="Save"
					:loading="saving"
					:disabled="testing && !testState.tools.length"
					@click="save"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
// Add/edit an MCP connector (Option B, chosen 2026-09-06 - see build.py's
// note-b). The app is always picked on the Browse tab first
// (ConnectorDirectory); this dialog opens straight onto that preset (or
// "Custom URL"), no in-dialog Select any more.
//
// ── State machine (six connect-card shapes, one at a time) ──────────────────
//   cardKind:
//     "need-check" - Custom URL, Check not run yet. No action; Continue stays
//         disabled (testState never reaches "passed" from here).
//     "signin"     - dcr, or static once a client is on file, or Custom URL
//         once Check found needs_signin. Sub-states: signingIn (itself either
//         "creating the row" or "waiting on the other tab", see signingIn +
//         rowName in the template) -> (rowOauthConnected -> testing ->
//         passed/failed) | connectError.
//     "register"   - static, no client on file yet, current user allowed to
//         set one. Numbered mini-steps; "Save" creates the row first if none
//         exists yet, then persists the client, and the card flips to
//         "signin" on the next render.
//     "ask-admin"  - static, no client, current user NOT allowed to set one.
//     "key"        - token preset, or Custom URL once Check found no sign-in
//         needed, or any sign-in preset the user explicitly switched off of.
//     "open"       - open preset (no credential, no sign-in).
//
// No row is ever created just from opening this dialog or from touching the
// form (scope, auth method, Custom URL's Check) - only an actual connect
// press does: "Sign in with X" (via a factory `signIn()` runs AFTER it opens
// the vendor tab - see oauthSignin.js), "Save" on the register card, or
// "Connect" on the key/open card. Every one of those creates the row with
// enabled:0 (F8) - nobody but this dialog's owner can see it until the final
// Save in step 2 flips it to enabled:1.
//
// isPlaceholder is the one predicate that reconciles every tension the spec
// itself narrates: a row THIS dialog created that nobody has invested in yet
// (no saved client, no live sign-in) is disposable. A passing Connect test is
// not investment: Save is the commit point, so Cancel after a test still
// deletes the row (otherwise it lingers, disabled, and blocks a re-add). It
// drives three things at once: the Cancel-rule cleanup below, whether "Who
// can use it" is still a live toggle or already plain text, and whether the
// "use a key/sign in instead" switch links still show. Switching the auth
// method away from a placeholder row still discards it (auth_method is
// immutable server side, so a fresh row is what a later press will create);
// switching scope can no longer discard-and-recreate anything because the
// toggle isn't even rendered once a row exists - see scopeLocked below.
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import {
	Badge,
	Button,
	Checkbox,
	confirmDialog,
	Dialog,
	FeatherIcon,
	FormControl,
	Switch,
	TabButtons,
	toast,
} from "frappe-ui";
import ConnectorLogo from "@/components/settings/ConnectorLogo.vue";
import { CUSTOM_URL_TOKEN_HINT } from "@/components/settings/connectorHelp.js";
// oauthSignin.js's signIn() - opens the vendor tab synchronously and returns
// a promise (with a .cancel()) that resolves once the flow has a verdict.
import { signIn } from "@/components/settings/oauthSignin";
import { isDisposableRow } from "@/components/settings/connectorRowState";
import {
	addConnector,
	deleteConnector,
	disconnectOauth,
	oauthSigninStatus,
	probeConnectorAuth,
	setConnectorAllowedActions,
	setOauthClientCredentials,
	testConnector,
	updateConnector,
	useFleetSignin,
} from "@/api";
import { brand } from "@/branding";
import { errMessage, errHtml } from "@/lib/errors";

const props = defineProps({
	modelValue: { type: Boolean, default: false },
	// "Shared" or "Personal" - the default scope handed in from the pane. It is
	// Personal unless an admin pressed the Shared section's Add button; a
	// non-admin's is always Personal. Ignored in edit mode.
	scope: { type: String, default: "Personal" },
	// The catalog name chosen on Browse, or "Custom URL". Ignored in edit mode.
	preset: { type: String, default: "" },
	// listConnectors()'s site-wide oauth_redirect_uri - the register card's step 1
	// needs this BEFORE any row exists (a static preset's register card can show
	// first, on the very first render, with no connector created yet); once a row
	// exists its own oauth status carries the same value and takes over.
	redirectUri: { type: String, default: "" },
	// The row being edited, or null for a fresh Add.
	connector: { type: Object, default: null },
	// listConnectors()'s catalog: [{ name, key, auth, category, description,
	// logo, help_url, hint, token_hint, token_help_url, guide_url }], enabled providers,
	// catalog order.
	catalog: { type: Array, default: () => [] },
});
// "kept" - a row this dialog created is still around (oauth-connected) when
// the dialog closes without going through save() - the pane reloads so it
// shows up on Installed (F8/F6).
const emit = defineEmits(["update:modelValue", "saved", "change", "kept", "deleted"]);

const show = computed({
	get: () => props.modelValue,
	set: (v) => emit("update:modelValue", v),
});

const SCOPE_OPTIONS = [
	{ label: "Everyone", value: "Shared" },
	{ label: "Only me", value: "Personal" },
];

const isAdmin = !!window.is_system_manager || !!window.is_jarvis_admin;
// Who may enter an app's client id/secret: an admin for a Shared row, or the
// owner of their own Personal row (their app, their connector).
const canSetStaticClient = computed(
	() => isAdmin || (isEdit.value ? props.connector.scope : form.scope) === "Personal"
);

const isEdit = computed(() => !!props.connector);
const dialogTitle = computed(() => {
	if (isEdit.value) return "Edit connector";
	return form.preset === "Custom URL" ? "Add a custom server" : `Connect ${form.preset}`;
});

const step = ref(1);
const saving = ref(false);
const testing = ref(false);
// Delete asks "are you sure?" in the dialog's own footer, so Cancel there
// leaves the edit form open. The dialog closes only after the delete succeeds.
const confirmingDelete = ref(false);
const deleting = ref(false);

const form = reactive({
	preset: "",
	base_url: "",
	credential: "",
	auth_method: "API Key",
	scope: "Personal",
});

function catalogAuthOf(name) {
	if (name === "Custom URL") return null;
	const entry = props.catalog.find((c) => c.name === name);
	return entry ? entry.auth : null;
}
const catalogEntry = computed(() => props.catalog.find((c) => c.name === form.preset) || null);
// Fleet signs in to this preset and keeps the tokens: one click, no app to register.
const presetUsesFleetOauth = computed(() => Boolean(catalogEntry.value?.fleet_oauth));
// Whether Connect signs in through Fleet: the row decides once there is one (an
// own-app row on a Fleet preset is not one-click), the catalog before that.
const signsInWithFleet = computed(() =>
	rowName.value ? rowFleetSignin.value : presetUsesFleetOauth.value
);
const oneClick = computed(() => signsInWithFleet.value && !useOwnApp.value);
// "Use your own app" was chosen and its details are saved: the row signs in with it.
const ownAppSaved = computed(
	() => !!rowName.value && !rowFleetSignin.value && !rowNeedsStaticClient.value
);
const ownAppCard = computed(() => (canSetStaticClient.value ? "register" : "ask-admin"));
// dcr/static both default to a sign-in flow; token/open never do.
function presetDefaultsToOauth(auth) {
	return auth === "dcr" || auth === "static";
}
const presetAuthClass = computed(() => {
	if (isEdit.value) return props.connector.auth_class;
	return form.preset === "Custom URL" ? "custom" : catalogAuthOf(form.preset);
});
// Whether the selected preset offers a sign-in option at all. Custom URL only
// joins this once Check finds the pasted server needs one.
const presetHasOauth = computed(() => {
	if (form.preset === "Custom URL") return customUrlOauth.active;
	return presetDefaultsToOauth(presetAuthClass.value);
});

// ── the one saved (or placeholder) row this dialog is working against ──────
const rowName = ref("");
// Only true for a row THIS dialog session created (never for an edited row).
const createdThisSession = ref(false);
const savedClientThisSession = ref(false);
const rowOauthConnected = ref(false);
const rowNeedsStaticClient = ref(false);
// Fleet one-click preset, but the person chose to register their own app instead.
const useOwnApp = ref(false);
// The row's own answer: its client signs in through Fleet. A Fleet preset row can
// sign in with the customer's own app once their details are saved.
const rowFleetSignin = ref(false);
const rowRedirectUri = ref("");
// Step 1's callback address for the register card: the row's own value once one
// exists (applyOauthRowMeta), else the site-wide value list_connectors shipped
// (props.redirectUri) - same address either way (connectors_api.oauth_redirect_uri
// is the ONE value both come from), this only decides which is on hand first so
// the register card can show the callback before any row has been created.
const registerRedirectUri = computed(() => rowRedirectUri.value || props.redirectUri);
// The known sign-in host, once a row exists (any preset - set from the row's
// own signin_host, same field a Custom URL's pre-row Check already surfaces
// into customUrlOauth.signinHost below).
const signinHost = ref("");
const testState = reactive({ status: "idle", tools: [], message: "" }); // idle | passed | failed

// A row THIS session created that nobody has invested in yet - see the state
// machine note above. onClosed() applies the same rule to an unsaved close.
const isPlaceholder = computed(() =>
	isDisposableRow({
		createdThisSession: createdThisSession.value,
		oauthConnected: rowOauthConnected.value,
		savedClient: savedClientThisSession.value,
	})
);
// "Who can use it" only stays a live toggle while no row exists yet - once
// one does (even a placeholder), scope is locked, never discarded-and-redone.
const scopeLocked = computed(() => !!rowName.value);

const signingIn = ref(false);
// True once the vendor tab looks closed. The poll keeps running (a tab that
// only navigated cross-origin reads closed too), so this shows the calm
// "Waiting for ..." state with Try again, never an error.
const waitingForVendor = ref(false);
// Set the moment "Sign in with X" is first pressed this dialog session -
// onClosed() uses it to decide whether a final status check is worth making
// before deleting an unfinished row (F6: a token can land just after the
// poll gives up, and a plain close must not race it away).
const signInStartedThisSession = ref(false);
// The in-flight signIn() promise, if any - cancelSignIn() and onClosed() both
// call its .cancel() (see oauthSignin.js's module doc for the contract).
let currentSignIn = null;
// Bumped on every session-changing event (sign-in start/cancel, dialog
// close, dialog reopen) so any async call this dialog has in flight -
// signIn(), or a row-creation/test await in saveStaticClient(), runConnect()
// or onClosed() - can tell once it resolves whether the user has since moved
// on (Cancel, Escape/close, Change, or a reopen for a different preset) and
// back out instead of mutating a row or card that isn't this session's any
// more. The dialog instance persists across close/reopen (see the module
// doc above), so this is the only thing that tells one session from the next.
let sessionGen = 0;
const connectError = ref("");
const disconnectingInline = ref(false);
// Set in save()'s success path so onClosed doesn't fire a second "kept"
// reload on top of the "saved" one it already emitted (Save closes the
// dialog too, so onClosed still runs via @after-leave).
const savedThisClose = ref(false);

// Custom URL's Check step: probes the pasted server and decides whether it
// needs a sign-in at all.
const customUrlOauth = reactive({ active: false, signinHost: "", registration: "" });
const probing = ref(false);
const probeError = ref("");
const probeDone = ref(false);

const staticClient = reactive({ id: "", secret: "" });
const savingClient = ref(false);
const copied = ref(false);

function resetCustomUrlOauthState() {
	customUrlOauth.active = false;
	customUrlOauth.signinHost = "";
	customUrlOauth.registration = "";
	probing.value = false;
	probeError.value = "";
	probeDone.value = false;
	rowNeedsStaticClient.value = false;
	applyAccessMeta(null);
	useOwnApp.value = false;
	rowFleetSignin.value = false;
	rowRedirectUri.value = "";
	staticClient.id = "";
	staticClient.secret = "";
	savingClient.value = false;
	copied.value = false;
	connectError.value = "";
}

function defaultPreset() {
	// A coming-soon preset cannot be added, so it is never the default.
	return props.catalog.find((c) => !c.coming_soon)?.name || "Custom URL";
}

// ── the connect card this render shows ──────────────────────────────────────
const cardKind = computed(() => {
	if (isEdit.value) {
		const auth = presetAuthClass.value;
		// F3: a sign-in Custom URL row's auth_class is "custom", same as any
		// other Custom URL row - only auth_method distinguishes it, so it must
		// be checked here too, not just auth === "dcr".
		// A key row on a sign-in preset ("Use a key instead", or a row saved before
		// its preset moved from key-only to sign-in) keeps its key card.
		if (auth === "dcr") return form.auth_method === "API Key" ? "key" : "signin";
		if (auth === "custom" && form.auth_method === "OAuth") return "signin";
		// F2: rowNeedsStaticClient (seeded from the row in resetForEdit), not
		// props.connector.needs_static_client - the latter is a snapshot from
		// dialog-open and never updates after saveStaticClient() writes the
		// client, so Save never left the register card.
		if (auth === "static") {
			// Same as dcr above: a key row on a static preset keeps its key card.
			if (form.auth_method === "API Key") return "key";
			if (useOwnApp.value) return ownAppSaved.value ? "signin" : ownAppCard.value;
			if (signsInWithFleet.value) return "signin";
			return rowNeedsStaticClient.value
				? canSetStaticClient.value
					? "register"
					: "ask-admin"
				: "signin";
		}
		if (auth === "open") return "open";
		return "key"; // token, or a Custom URL row (any auth_method not caught above)
	}
	if (form.preset === "Custom URL") {
		if (!probeDone.value) return "need-check";
		// Check sets auth_method from the server; "Use a key instead" flips it, so
		// honour it here the same way the edit branch above already does.
		return customUrlOauth.active && form.auth_method === "OAuth" ? "signin" : "key";
	}
	const auth = catalogAuthOf(form.preset);
	if (form.auth_method === "API Key") return auth === "open" ? "open" : "key";
	if (auth === "dcr") return "signin";
	// No row exists yet, so the row's own needs_static_client (still its
	// reset-state false) cannot answer this - a bring-your-own-app static preset
	// always needs one, so show "register" (or "ask-admin") from the very first
	// render instead of a "Sign in with X" that would create the row, fail server
	// side for want of app credentials, and only then flip.
	if (auth === "static") {
		if (useOwnApp.value) return ownAppSaved.value ? "signin" : ownAppCard.value;
		if (signsInWithFleet.value) return "signin";
		return !rowName.value || rowNeedsStaticClient.value
			? canSetStaticClient.value
				? "register"
				: "ask-admin"
			: "signin";
	}
	if (auth === "open") return "open";
	return "key";
});

// "Use a key instead" / "Sign in with X instead": only while the row (if any)
// backing the current shape is still a placeholder, never once something is
// actually saved on it - see the module doc above.
const showUseKeyInsteadLink = computed(
	() =>
		!isEdit.value &&
		(cardKind.value === "signin" || cardKind.value === "register") &&
		// Some servers take only their own sign-in tokens (Google); the catalog
		// says so, and a Custom URL has no entry, so it keeps the option.
		catalogEntry.value?.accepts_key !== false &&
		(!rowName.value || isPlaceholder.value)
);
// A Fleet one-click preset can still use the customer's own registered app.
// Not while a Fleet sign-in is open (its tab and poll would keep running), and not
// on a connected Fleet row: saving your own app there signs out every user's Fleet
// sign-in on it, so that takes a Disconnect first.
const showOwnAppLink = computed(
	() =>
		signsInWithFleet.value &&
		!useOwnApp.value &&
		!signingIn.value &&
		!rowOauthConnected.value &&
		canSetStaticClient.value &&
		cardKind.value === "signin" &&
		form.auth_method !== "API Key"
);
// Back to one click: before your own app's details are saved, only a switch of
// card; after, the server swaps the row's client back (same rules as the switch
// to your own app: not mid sign-in, and a connected row takes a Disconnect first).
const showOneClickLink = computed(() => {
	if (!presetUsesFleetOauth.value || signingIn.value || form.auth_method === "API Key") {
		return false;
	}
	if (ownAppSaved.value) {
		return canSetStaticClient.value && !rowOauthConnected.value && cardKind.value === "signin";
	}
	return signsInWithFleet.value && useOwnApp.value && cardKind.value === "register";
});
const showSignInInsteadLink = computed(
	() =>
		!isEdit.value &&
		cardKind.value === "key" &&
		presetHasOauth.value &&
		(!rowName.value || isPlaceholder.value)
);

const signinAppName = computed(() =>
	form.preset === "Custom URL" ? customUrlOauth.signinHost || "this server" : form.preset
);
const displaySigninHost = computed(() => signinHost.value || customUrlOauth.signinHost || "");

const chipName = computed(() => (form.preset === "Custom URL" ? "Custom URL" : form.preset));
const chipSub = computed(() => {
	if (form.preset === "Custom URL") {
		return customUrlOauth.signinHost
			? `Signs in at ${customUrlOauth.signinHost}`
			: "Paste your own server address";
	}
	return catalogEntry.value?.description || "";
});

const tokenHint = computed(() => {
	if (form.preset === "Custom URL") return CUSTOM_URL_TOKEN_HINT;
	const entry = catalogEntry.value;
	if (!entry) return "";
	if (entry.token_hint) return entry.token_hint;
	return entry.auth !== "static" ? entry.hint || "" : "";
});
const tokenDocsUrl = computed(() => {
	if (form.preset === "Custom URL") return "";
	const entry = catalogEntry.value;
	if (!entry) return "";
	if (entry.token_help_url) return entry.token_help_url;
	return entry.auth !== "static" ? entry.help_url || "" : "";
});
const staticHint = computed(() => {
	if (form.preset === "Custom URL") return "";
	return catalogEntry.value?.hint || "";
});
// Step 2 of the register card. Google's apps are OAuth clients made in a Google
// Cloud project; the Google presets are the ones whose setup link is its console.
const registerStepTwo = computed(() =>
	(catalogEntry.value?.help_url || "").includes("console.cloud.google.com")
		? "Create the OAuth client in your Google Cloud project"
		: `Create the app in ${form.preset}'s developer settings`
);
const staticHelpUrl = computed(() => {
	if (form.preset === "Custom URL") return "";
	return catalogEntry.value?.help_url || "";
});
const guideUrl = computed(() => {
	if (form.preset === "Custom URL") return "";
	return catalogEntry.value?.guide_url || "";
});

// ── reset on open ───────────────────────────────────────────────────────────
function resetForCreate() {
	form.preset = props.preset || defaultPreset();
	form.base_url = "";
	form.credential = "";
	form.scope = isAdmin && props.scope === "Shared" ? "Shared" : "Personal";
	form.auth_method = presetDefaultsToOauth(catalogAuthOf(form.preset)) ? "OAuth" : "API Key";
	rowName.value = "";
	createdThisSession.value = false;
	savedClientThisSession.value = false;
	rowOauthConnected.value = false;
	signinHost.value = "";
	signingIn.value = false;
	signInStartedThisSession.value = false;
	savedThisClose.value = false;
	connectError.value = "";
	testState.status = "idle";
	testState.tools = [];
	testState.message = "";
	step.value = 1;
	selected.value = {};
	touchedActions.value = new Set();
	actionQuery.value = "";
	resetCustomUrlOauthState();
}
function resetForEdit(row) {
	form.preset = row.preset || defaultPreset();
	form.base_url = row.base_url || "";
	form.credential = "";
	form.auth_method = row.auth_method || "API Key";
	form.scope = row.scope || "Personal";
	rowName.value = row.name;
	createdThisSession.value = false;
	savedClientThisSession.value = false;
	rowOauthConnected.value = !!row.oauth_connected;
	signinHost.value = row.signin_host || "";
	signingIn.value = false;
	signInStartedThisSession.value = false;
	savedThisClose.value = false;
	connectError.value = "";
	testState.status = "idle";
	testState.tools = [];
	testState.message = "";
	selected.value = {};
	touchedActions.value = new Set();
	actionQuery.value = "";
	resetCustomUrlOauthState();
	if (row.preset === "Custom URL" && row.auth_method === "OAuth") {
		customUrlOauth.active = true;
		customUrlOauth.signinHost = row.signin_host || "";
		probeDone.value = true;
	}
	rowNeedsStaticClient.value = !!row.needs_static_client;
	applyAccessMeta(row);
	rowFleetSignin.value = !!row.fleet_signin;
	rowRedirectUri.value = row.oauth_redirect_uri || "";
	// A sign-in row is per user: its last test may be another user's (an admin's test
	// of a Shared row), so only this user's own sign-in counts.
	const alreadyConnected =
		row.auth_method === "OAuth" ? rowOauthConnected.value : row.last_test_status === "Passed";
	step.value = alreadyConnected ? 2 : 1;
	if (alreadyConnected) runOauthTest();
}

watch(
	() => props.modelValue,
	(open) => {
		if (!open) return;
		sessionGen++; // invalidate any stale in-flight session from before this open
		testing.value = false; // a stale test no longer owns the spinner
		if (props.connector) resetForEdit(props.connector);
		else resetForCreate();
	}
);

watch([() => form.preset, () => form.base_url], () => {
	if (testState.status !== "idle") {
		testState.status = "idle";
		testState.tools = [];
		testState.message = "";
	}
});
watch(
	() => form.base_url,
	async () => {
		if (rowName.value) {
			if (!isPlaceholder.value) return;
			await discardPlaceholderRow();
		}
		if (!customUrlOauth.active && !probeError.value && !probeDone.value) return;
		resetCustomUrlOauthState();
		if (form.preset === "Custom URL") form.auth_method = "API Key";
	}
);

// ── who-can-use-it / auth-method switches (may discard a placeholder row) ───
async function discardPlaceholderRow() {
	const name = rowName.value;
	if (!name) return;
	rowName.value = "";
	createdThisSession.value = false;
	rowOauthConnected.value = false;
	rowNeedsStaticClient.value = false;
	applyAccessMeta(null);
	useOwnApp.value = false;
	rowFleetSignin.value = false;
	rowRedirectUri.value = "";
	testState.status = "idle";
	testState.tools = [];
	testState.message = "";
	connectError.value = "";
	try {
		await deleteConnector(name);
	} catch (e) {
		/* best-effort cleanup */
	}
}
// With no row yet, flipping "who can use it" is just a form change - nothing
// to discard (the toggle isn't even rendered once a row exists, see
// scopeLocked above).
function onScopeChange(v) {
	if (!v || v === form.scope) return;
	form.scope = v;
}
// A placeholder row's auth_method is set once, server side - switching away
// from it (via the "use a key/sign in instead" links) discards it rather
// than trying to mutate it. With no row yet this is just a form change; a
// later connect press creates the row that matches the new choice.
async function switchAuthMethod(method) {
	if (method === form.auth_method) return;
	form.auth_method = method;
	form.credential = "";
	connectError.value = "";
	testState.status = "idle";
	testState.tools = [];
	testState.message = "";
	if (rowName.value && isPlaceholder.value) await discardPlaceholderRow();
}

function customUrlKey(url) {
	try {
		return slugifyKey(new URL(url).hostname);
	} catch (e) {
		return slugifyKey(url);
	}
}
function slugifyKey(text) {
	const slug = (text || "")
		.toLowerCase()
		.replace(/[^a-z0-9_-]+/g, "-")
		.replace(/^-+/, "")
		.slice(0, 64);
	return slug || "custom";
}
function applyOauthRowMeta(row) {
	if (!row) return;
	rowOauthConnected.value = !!row.oauth_connected;
	rowNeedsStaticClient.value = !!row.needs_static_client;
	applyAccessMeta(row);
	rowFleetSignin.value = !!row.fleet_signin;
	rowRedirectUri.value = row.oauth_redirect_uri || "";
	if (row.signin_host) signinHost.value = row.signin_host;
}

// Set when this user's sign-in did not allow every action the app asks for.
const signinMissingScopes = ref(false);
// Fleet's app always offers its scopes. An own app offers only what its OAuth consent
// screen lists, so signing in again helps only once the app is set up for them.
const missingScopesCopy = computed(() => {
	const base =
		"Your sign-in did not allow some of this app's actions. Sign in again to allow them.";
	if (signsInWithFleet.value) return base;
	return canSetStaticClient.value
		? `${base} If the sign-in page does not offer them, add them to your app's OAuth consent screen first.`
		: `${base} If the sign-in page does not offer them, ask your admin to add them to the app.`;
});
function applyAccessMeta(row) {
	signinMissingScopes.value = !!(row && row.signin_missing_scopes);
}
// Shared shape for every "create the row this connect press needs" call -
// always enabled:0 (F8): a row nobody has finished setting up yet stays
// invisible to everyone else until the final Save (step 2) turns it on.
function connectRowPayload(extra) {
	return {
		preset: form.preset,
		scope: form.scope,
		enabled: 0,
		...(form.preset === "Custom URL"
			? { base_url: form.base_url.trim(), key: customUrlKey(form.base_url.trim()) }
			: {}),
		...extra,
	};
}

// ── sign-in ──────────────────────────────────────────────────────────────
const SIGNIN_STATUS_MESSAGE = {
	timeout: "Sign-in took too long.",
	error: "Connector sign-in did not finish. Close the sign-in window, then try again.",
};
// signIn()'s factory (F4): runs AFTER the vendor tab is open and BEFORE
// connect_oauth, so the row is only created once the user has actually
// pressed "Sign in with X". A static preset with no client on file yet can't
// sign in at all - see the register card - so that's surfaced as a thrown
// error, which signIn() turns into a closed tab + {status:"error"} that the
// (now "register") card's own connectError line shows.
// `gen` is beginSignIn's own sessionGen snapshot - Cancel, Escape/close and a
// dialog reopen all bump sessionGen, so checking it after the create's await
// catches every way the user could have moved on during the ~45s a discovery
// + registration can take. runConnect and saveStaticClient guard their own
// row-creation awaits the same way, snapshotting sessionGen before the await
// and comparing after.
async function createRowForSignIn(gen) {
	const row = await addConnector(connectRowPayload({ auth_method: "OAuth" }));
	if (gen !== sessionGen) {
		deleteConnector(row.name).catch(() => {});
		throw new Error("Connector sign-in did not finish.");
	}
	rowName.value = row.name;
	createdThisSession.value = true;
	applyOauthRowMeta(row);
	if (row.needs_static_client) throw new Error("Register your app first.");
	return row.name;
}
async function beginSignIn() {
	if (signingIn.value) return;
	const gen = ++sessionGen;
	signingIn.value = true;
	signInStartedThisSession.value = true;
	connectError.value = "";
	// A row already on hand (a retry, or one "Sign in with X" already created)
	// signs in directly by name; otherwise the factory above creates it -
	// signIn() calls it synchronously in this same click, after opening the
	// tab, per the interface contract.
	const target = rowName.value || (() => createRowForSignIn(gen));
	waitingForVendor.value = false;
	const pending = signIn(target, {
		label: signinAppName.value,
		agentName: brand.agentName,
		onTabClosed: () => {
			if (gen === sessionGen) waitingForVendor.value = true;
		},
	});
	currentSignIn = pending;
	try {
		const res = await pending;
		if (gen !== sessionGen) return; // superseded by Cancel / a later open
		if (res && res.status === "connected") {
			rowOauthConnected.value = true;
			await runOauthTest();
			if (gen === sessionGen && testState.status === "passed") {
				step.value = 2;
			}
		} else if (res && res.status === "navigated") {
			// The whole page is leaving - nothing to do.
		} else {
			connectError.value =
				(res && res.message) ||
				SIGNIN_STATUS_MESSAGE[res && res.status] ||
				"Connector sign-in did not finish.";
		}
	} catch (e) {
		if (gen !== sessionGen) return;
		connectError.value = errMessage(e, "Connector sign-in did not finish.");
	} finally {
		if (gen === sessionGen) {
			signingIn.value = false;
			waitingForVendor.value = false;
		}
		if (currentSignIn === pending) currentSignIn = null;
	}
}
// "Try again" while waiting: drops the current poll and opens a fresh sign-in.
// Runs inside the click, so the new tab still counts as user-initiated.
function retrySignIn() {
	cancelSignIn();
	beginSignIn();
}
function cancelSignIn() {
	sessionGen++; // the pending signIn() promise, whenever it settles, is now stale
	signingIn.value = false;
	if (currentSignIn) currentSignIn.cancel();
}
async function runOauthTest() {
	if (!rowName.value) return;
	// A result that lands after Cancel or a reopen belongs to another row: drop it,
	// or a signed_out reply would sign out the row that is open now.
	const gen = sessionGen;
	testing.value = true;
	try {
		const res = await testConnector(rowName.value);
		if (gen === sessionGen) applyTestResult(res);
	} catch (e) {
		if (gen !== sessionGen) return;
		testState.status = "failed";
		testState.tools = [];
		testState.message = errMessage(e, "The connector was not tested.");
	} finally {
		if (gen === sessionGen) testing.value = false;
	}
}
// No sign-in any more: no permissions to show and nothing to sign in again for.
function clearSignIn() {
	rowOauthConnected.value = false;
	applyAccessMeta(null);
	testState.status = "idle";
	testState.tools = [];
	testState.message = "";
}
async function disconnectInline() {
	if (!rowName.value || disconnectingInline.value) return;
	disconnectingInline.value = true;
	connectError.value = "";
	try {
		await disconnectOauth(rowName.value);
		clearSignIn();
	} catch (e) {
		connectError.value = errMessage(e, "Could not disconnect.");
	} finally {
		disconnectingInline.value = false;
	}
}

// ── register-your-app ────────────────────────────────────────────────────
// F4/F8: creates the row first when this dialog doesn't have one yet - the
// primary path for a fresh bring-your-own-app static preset, whose card is
// "register" from the very first render (see cardKind), no prior "Sign in
// with X" press required. Also covers a row a "Sign in with X" press already
// created and found needs_static_client on (createRowForSignIn) and an
// edit-mode row that never got a client - then saves the pasted credentials,
// one press, one handler.
async function saveStaticClient(signOutOthers = false) {
	if (savingClient.value) return;
	const id = staticClient.id.trim();
	const secret = staticClient.secret.trim();
	if (!id || !secret) return;
	// Snapshot before the awaits below - Cancel/Escape/reopen bump sessionGen,
	// so a create or save that resolves after the user has moved on to a
	// different preset can tell and back out instead of binding to it.
	const gen = sessionGen;
	savingClient.value = true;
	connectError.value = "";
	try {
		if (!rowName.value) {
			const row = await addConnector(connectRowPayload({ auth_method: "OAuth" }));
			if (gen !== sessionGen) {
				deleteConnector(row.name).catch(() => {});
				return;
			}
			rowName.value = row.name;
			createdThisSession.value = true;
			applyOauthRowMeta(row);
		}
		const saved = await setOauthClientCredentials(
			rowName.value,
			id,
			secret,
			signOutOthers === true
		);
		if (gen !== sessionGen) return; // stale - rowName above is no longer this session's
		applyOauthRowMeta(saved);
		savedClientThisSession.value = true;
		staticClient.id = "";
		staticClient.secret = "";
	} catch (e) {
		if (gen !== sessionGen) return; // stale - don't surface an error onto a moved-on session
		if (e?.exc_type === SIGNS_OUT_OTHERS) {
			confirmSigningOutOthers(e, "Use your own app?", () => saveStaticClient(true));
			return;
		}
		connectError.value = errMessage(e, "Could not save these details.");
	} finally {
		savingClient.value = false;
	}
}
function chooseOwnApp(own) {
	useOwnApp.value = own;
	connectError.value = ""; // one mode's error says nothing about the other
}
// The server refuses a switch of the sign-in app that would sign other people out
// until the caller confirms it here.
const SIGNS_OUT_OTHERS = "SignsOutOthersError";
function confirmSigningOutOthers(e, title, retry) {
	confirmDialog({
		title,
		message: `${errMessage(e)} They will need to sign in again.`,
		onConfirm: ({ hideDialog }) => {
			hideDialog();
			retry();
		},
	});
}
const switchingToFleet = ref(false);
async function useOneClick(signOutOthers = false) {
	if (!ownAppSaved.value) {
		chooseOwnApp(false);
		return;
	}
	if (switchingToFleet.value) return;
	const gen = sessionGen;
	switchingToFleet.value = true;
	connectError.value = "";
	try {
		const row = await useFleetSignin(rowName.value, signOutOthers === true);
		if (gen !== sessionGen) return; // closed or reopened meanwhile
		applyOauthRowMeta(row);
		useOwnApp.value = false;
		savedClientThisSession.value = false;
	} catch (e) {
		if (gen !== sessionGen) return;
		if (e?.exc_type === SIGNS_OUT_OTHERS) {
			confirmSigningOutOthers(e, "Use one-click sign-in?", () => useOneClick(true));
			return;
		}
		connectError.value = errMessage(e, "Could not switch to one-click sign-in.");
	} finally {
		// Not gated on `gen`: a closed or reopened dialog must not keep the link spinning.
		switchingToFleet.value = false;
	}
}
function copyRedirectUri() {
	const text = registerRedirectUri.value;
	if (!text) return;
	const done = () => {
		copied.value = true;
		setTimeout(() => {
			copied.value = false;
		}, 1400);
	};
	if (navigator.clipboard && window.isSecureContext) {
		navigator.clipboard
			.writeText(text)
			.then(done)
			.catch(() => {});
		return;
	}
	const ta = document.createElement("textarea");
	ta.value = text;
	ta.style.position = "fixed";
	ta.style.left = "-9999px";
	document.body.appendChild(ta);
	ta.focus();
	ta.select();
	try {
		if (document.execCommand("copy")) done();
	} catch (e) {
		/* best-effort - see the comment above */
	}
	document.body.removeChild(ta);
}

// ── Custom URL Check ─────────────────────────────────────────────────────
// Only probes - creates nothing. A needs_signin result just flips the card
// to "signin"; the row itself is created by that card's own sign-in press
// (F4), same as every other preset.
async function runProbe() {
	const url = form.base_url.trim();
	if (!url || probing.value) return;
	if (rowName.value && isPlaceholder.value) await discardPlaceholderRow();
	probing.value = true;
	probeError.value = "";
	try {
		const res = await probeConnectorAuth(url);
		if (res && res.ok) {
			probeDone.value = true;
			customUrlOauth.active = !!res.needs_signin;
			customUrlOauth.signinHost = res.needs_signin ? res.signin_host || "" : "";
			customUrlOauth.registration = res.needs_signin ? res.registration || "" : "";
			form.auth_method = res.needs_signin ? "OAuth" : "API Key";
		} else {
			probeDone.value = false;
			probeError.value =
				(res && res.error && res.error.message) || "Could not check this address.";
		}
	} catch (e) {
		probeDone.value = false;
		probeError.value = errMessage(e, "Could not check this address.");
	} finally {
		probing.value = false;
	}
}

// ── key / open connect ───────────────────────────────────────────────────
function onCredentialChange(v) {
	form.credential = v;
	if (testState.status !== "idle") {
		testState.status = "idle";
		testState.tools = [];
		testState.message = "";
	}
}
const canConnectKey = computed(() => {
	if (isEdit.value || rowName.value) return true; // re-test: blank credential keeps the saved one
	return !!form.credential.trim();
});
function applyTestResult(res) {
	if (res && res.signed_out) {
		// The provider revoked this sign-in and the server dropped it: the same
		// state as Disconnect, with the reason shown on the sign-in card.
		clearSignIn();
		connectError.value = (res.error && res.error.message) || "Connect this app again.";
		step.value = 1;
		return;
	}
	if (res && "signin_missing_scopes" in res) {
		// Fresh from the server after every test, so the note follows the sign-in
		// that just finished rather than the row as it was when the dialog opened.
		signinMissingScopes.value = !!res.signin_missing_scopes;
	}
	if (res && res.ok) {
		testState.status = "passed";
		testState.tools = res.tools || [];
		testState.message = "";
	} else {
		testState.status = "failed";
		testState.tools = [];
		testState.message =
			(res && res.error && res.error.message) ||
			"The connector did not answer. Check the address, then test again.";
	}
}
// F8: this is the key/open card's own connect press, so it creates the row
// (enabled:0) itself rather than relying on anything eager.
async function runConnect() {
	if (testing.value) return;
	// Snapshot before the awaits below - see saveStaticClient's comment.
	const gen = sessionGen;
	testing.value = true;
	try {
		if (!rowName.value) {
			const row = await addConnector(
				connectRowPayload({ credential: form.credential, auth_method: "API Key" })
			);
			if (gen !== sessionGen) {
				deleteConnector(row.name).catch(() => {});
				return;
			}
			rowName.value = row.name;
			createdThisSession.value = true;
		} else {
			const patch = {};
			if (form.preset === "Custom URL") patch.base_url = form.base_url.trim();
			if (form.credential.trim()) patch.credential = form.credential.trim();
			if (Object.keys(patch).length) await updateConnector(rowName.value, patch);
		}
		if (gen !== sessionGen) return; // stale - don't run/apply the test against a moved-on session
		applyTestResult(await testConnector(rowName.value));
		if (gen === sessionGen && testState.status === "passed") {
			step.value = 2;
		}
	} catch (e) {
		if (gen !== sessionGen) return; // stale - don't surface an error onto a moved-on session
		testState.status = "failed";
		testState.tools = [];
		testState.message = errMessage(e, "The connector was not tested.");
	} finally {
		testing.value = false;
	}
}

// ── step 2: allowed actions (2-level hierarchy) ──────────────────────────────
const selected = ref({});
const touchedActions = ref(new Set());
const actionQuery = ref("");
const readMasterEnabled = ref(true);
const writeMasterEnabled = ref(false);
const readExpanded = ref(true);
const writeExpanded = ref(true);

const canOpenPermissions = computed(() => {
	if (testState.status === "passed") return true;
	if (
		isEdit.value &&
		(rowOauthConnected.value || props.connector?.last_test_status === "Passed")
	) {
		return true;
	}
	return false;
});

function openPermissionsTab() {
	if (!canOpenPermissions.value) return;
	step.value = 2;
	if (testState.status === "idle" && rowName.value && !testing.value) {
		runOauthTest();
	}
}

watch(
	() => testState.tools,
	(tools) => {
		const next = {};
		for (const t of tools)
			next[t.action] = t.allowed !== undefined ? !!t.allowed : !!t.read_only;
		selected.value = next;
		touchedActions.value = new Set();
		const rTools = tools.filter((t) => t.read_only);
		const wTools = tools.filter((t) => !t.read_only);
		const on = (t) => !locked.value.has(t.action) && !!next[t.action];
		readMasterEnabled.value = rTools.length ? rTools.some(on) : true;
		writeMasterEnabled.value = wTools.some(on);
		readExpanded.value = true;
		writeExpanded.value = true;
	}
);
function setActionAllowed(action, value) {
	// Not granted by this user's sign-in: left untouched, so Save keeps its stored
	// setting for when the scope is granted again.
	if (!canEditActions.value || locked.value.has(action)) return;
	selected.value[action] = value;
	touchedActions.value.add(action);
	if (readOnlyTools.value.some((t) => t.action === action)) {
		readMasterEnabled.value = readOnlyTools.value.some(isOn);
	} else {
		writeMasterEnabled.value = writeTools.value.some(isOn);
	}
}
// Actions the user's own sign-in does not cover (the server refuses them).
const notGranted = computed(
	() => new Set(testState.tools.filter((t) => t.granted === false).map((t) => t.action))
);
// An admin on a Shared row sets the policy for everyone. Each user's call is
// checked against their own sign-in, so the admin's own grant neither locks nor
// labels anything here (step 1's "Sign in again" note still tells them).
const setsSharedPolicy = computed(() => form.scope === "Shared" && isAdmin);
// A plain user on a Shared row only sees the admin's policy: the server refuses
// their save (can_edit_connector).
const canEditActions = computed(() => form.scope !== "Shared" || isAdmin);
// Actions this user cannot turn on: those their own sign-in does not cover.
const locked = computed(() => (setsSharedPolicy.value ? new Set() : notGranted.value));
// Switching between Shared and Personal changes what is locked: keep the section
// switches in step with the checkboxes they summarize.
watch(locked, () => {
	const rTools = readOnlyTools.value;
	readMasterEnabled.value = rTools.length ? rTools.some(isOn) : true;
	writeMasterEnabled.value = writeTools.value.some(isOn);
});
function isOn(t) {
	return !locked.value.has(t.action) && !!selected.value[t.action];
}
const readOnlyTools = computed(() => testState.tools.filter((t) => t.read_only));
const writeTools = computed(() => testState.tools.filter((t) => !t.read_only));
const readEnabledCount = computed(() => readOnlyTools.value.filter(isOn).length);
const writeEnabledCount = computed(() => writeTools.value.filter(isOn).length);
function matchesQuery(t) {
	const q = actionQuery.value.trim().toLowerCase();
	if (!q) return true;
	return t.action.toLowerCase().includes(q) || (t.description || "").toLowerCase().includes(q);
}
const filteredReadOnly = computed(() => readOnlyTools.value.filter(matchesQuery));
const filteredWrites = computed(() => writeTools.value.filter(matchesQuery));

watch(actionQuery, (q) => {
	if (!q.trim()) return;
	if (filteredReadOnly.value.length) readExpanded.value = true;
	if (filteredWrites.value.length) writeExpanded.value = true;
});

function toggleReadMaster(enabled) {
	readMasterEnabled.value = !!enabled;
	if (enabled) readExpanded.value = true;
	for (const t of readOnlyTools.value) {
		setActionAllowed(t.action, !!enabled);
	}
}
function toggleWriteMaster(enabled) {
	writeMasterEnabled.value = !!enabled;
	if (enabled) writeExpanded.value = true;
	if (!enabled) {
		for (const t of writeTools.value) {
			setActionAllowed(t.action, false);
		}
	}
}
function setAllRead(value) {
	for (const t of readOnlyTools.value) setActionAllowed(t.action, value);
}
function setAllWrite(value) {
	for (const t of writeTools.value) setActionAllowed(t.action, value);
}

const permissionSections = computed(() => {
	const sections = [];
	if (readOnlyTools.value.length) {
		sections.push({
			key: "read",
			title: "Read access",
			subtitle: "View and search data",
			listHeading: "Allowed read actions",
			emptyMessage: "No read actions match.",
			tools: readOnlyTools.value,
			filtered: filteredReadOnly.value,
			enabledCount: readEnabledCount.value,
			activeTheme: "green",
			masterEnabled: readMasterEnabled.value,
			noneGranted: readOnlyTools.value.every((t) => locked.value.has(t.action)),
			expanded: readExpanded.value,
			showDestructiveBadge: false,
			toggleExpanded: () => (readExpanded.value = !readExpanded.value),
			toggleMaster: toggleReadMaster,
			setAll: setAllRead,
		});
	}
	if (writeTools.value.length) {
		sections.push({
			key: "write",
			title: "Write access",
			subtitle: "Create, update, or delete data",
			listHeading: "Allowed write actions",
			emptyMessage: "No write actions match.",
			tools: writeTools.value,
			filtered: filteredWrites.value,
			enabledCount: writeEnabledCount.value,
			activeTheme: "blue",
			masterEnabled: writeMasterEnabled.value,
			noneGranted: writeTools.value.every((t) => locked.value.has(t.action)),
			expanded: writeExpanded.value,
			showDestructiveBadge: true,
			toggleExpanded: () => (writeExpanded.value = !writeExpanded.value),
			toggleMaster: toggleWriteMaster,
			setAll: setAllWrite,
		});
	}
	return sections;
});

async function save() {
	if (!rowName.value) return;
	saving.value = true;
	try {
		const actions = testState.tools
			// A locked action keeps its stored setting, even if it was touched
			// before the row was switched from Shared to Personal.
			.filter((t) => touchedActions.value.has(t.action) && !locked.value.has(t.action))
			.map((t) => ({ action: t.action, allowed: !!selected.value[t.action] }));
		await setConnectorAllowedActions(rowName.value, actions);
		// F8: the row was created enabled:0 (or already was, in edit mode's case
		// simply staying enabled) - this is what makes it visible to everyone
		// else the row's scope allows.
		const row = await updateConnector(rowName.value, { enabled: 1 });
		toast.success(isEdit.value ? "Connector updated" : "Connector added");
		savedThisClose.value = true; // onClosed's own reload would be redundant
		emit("saved", row);
		show.value = false;
	} catch (e) {
		toast.error(errHtml(e, "The connector was not saved."));
	} finally {
		saving.value = false;
	}
}
function requestDelete() {
	if (saving.value || !props.connector) return;
	confirmingDelete.value = true;
}
async function confirmDelete() {
	const target = props.connector;
	if (deleting.value || !target) return;
	// A sign-in still in flight must not land a token into the row we delete.
	if (signingIn.value) cancelSignIn();
	// Escape can close the dialog mid-delete, and the person can open another
	// connector. Close only the session this delete started in.
	const gen = sessionGen;
	deleting.value = true;
	try {
		await deleteConnector(target.name);
		toast.success("Connector deleted");
		emit("deleted", target);
		if (gen === sessionGen) show.value = false;
	} catch (e) {
		toast.error(errHtml(e, "The connector was not deleted."));
	} finally {
		deleting.value = false;
	}
}

onBeforeUnmount(() => {
	if (currentSignIn) currentSignIn.cancel(); // stop the sign-in poll with the dialog
});

// Fires on every close - Cancel, the dialog's own X, Escape, a backdrop click
// and Save (which sets show.value itself) all land here via @after-leave.
// Only a still-placeholder row is an orphan worth cleaning up - see the
// module doc's isPlaceholder note. A sign-in still in flight is cancelled
// FIRST (closes the vendor tab, stops the poll) so it can't land a token into
// a row this function is about to delete out from under it (F6).
async function onClosed() {
	// Bump first - this both invalidates any signIn() still pending from a
	// previous open (same as cancelSignIn) and gives this close its own
	// generation: `gen` stops matching sessionGen the moment anything (a
	// reopen, another close) moves the session on while the awaits below are
	// in flight.
	const gen = ++sessionGen;
	confirmingDelete.value = false;
	if (currentSignIn) currentSignIn.cancel();
	// Never keep a pasted key or client secret in memory past the dialog.
	form.credential = "";
	staticClient.id = "";
	staticClient.secret = "";
	// Snapshot rowName and everything isPlaceholder reads, plus what the
	// branches below need - a reopen during the awaits resets/reassigns all
	// of these (resetForCreate/resetForEdit), so reading the live refs
	// afterwards would describe whatever session is on screen now, not the
	// one this close is actually for.
	const name = rowName.value;
	const wasCreatedThisSession = createdThisSession.value;
	const wasSavedClientThisSession = savedClientThisSession.value;
	const wasRowOauthConnected = rowOauthConnected.value;
	const wasSavedThisClose = savedThisClose.value;
	const hadSignInStarted = signInStartedThisSession.value;
	// Save deletes nothing: it already flipped the row to enabled.
	const wasPlaceholder =
		!wasSavedThisClose &&
		isDisposableRow({
			createdThisSession: wasCreatedThisSession,
			oauthConnected: wasRowOauthConnected,
			savedClient: wasSavedClientThisSession,
		});

	let keep = !wasPlaceholder && wasRowOauthConnected;
	if (wasPlaceholder && name) {
		if (hadSignInStarted) {
			// The poll may have given up (timeout) a moment before a token
			// actually landed - one last check before writing the row off.
			try {
				const s = await oauthSigninStatus(name);
				keep = !!(s && s.ok !== false && s.connected);
			} catch (e) {
				/* best-effort - fall through to delete on a failed check */
			}
		}
		if (keep) {
			// Only touch the live ref if nothing reopened while we awaited -
			// otherwise it belongs to whatever session is showing now.
			if (gen === sessionGen) rowOauthConnected.value = true;
		} else {
			// Safe regardless of a reopen: this targets the snapshotted row
			// by name, not the live rowName ref.
			try {
				await deleteConnector(name);
			} catch (e) {
				/* best-effort cleanup */
			}
		}
	}
	// A reopen has moved the session on since this close started - anything
	// below only makes sense for the session that was actually closing, so
	// stop here. The new session's own reset already covers
	// testState/selected/touchedActions, and its own eventual close decides
	// "kept" for itself.
	if (gen !== sessionGen) return;
	// F8: a row this dialog created is still around, connected, but was never
	// saved (Cancel/close after a sign-in, or the late-arriving token just
	// above) - the pane's own lists don't know about it yet, so ask for a
	// reload. Skipped after a real Save, which already asked via "saved".
	// The same for a row kept for its saved own-app details, not signed in yet:
	// unannounced, the pane would offer a blank form, and saving that would hit
	// "You already have a Personal connector".
	const survived = !!name && (!wasPlaceholder || keep);
	if (!wasSavedThisClose && wasCreatedThisSession && survived) {
		emit("kept");
	}
	testState.status = "idle";
	testState.tools = [];
	selected.value = {};
	touchedActions.value = new Set();
}
</script>

<style scoped>
/* ── 1 ━━━ 2 Stepper ──────────────────────────────────────────────────────── */
.jv-stepper {
	display: flex;
	align-items: center;
	justify-content: center;
	gap: 12px;
	margin-bottom: 16px;
}

.jv-stepper__item {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-shrink: 0;
	background: transparent;
	border: 0;
	padding: 0;
	cursor: pointer;
}

.jv-stepper__item.is-disabled {
	cursor: not-allowed;
}

.jv-stepper__item:focus-visible {
	outline: 2px solid var(--focus-ring);
	outline-offset: 4px;
	border-radius: 6px;
}

.jv-stepper__num {
	display: flex;
	align-items: center;
	justify-content: center;
	width: 24px;
	height: 24px;
	border-radius: 9999px;
	font-size: 12px;
	line-height: 16px;
	font-weight: 500;
	font-variant-numeric: tabular-nums;
	transition: background-color 180ms ease, color 180ms ease, border-color 180ms ease;
}

.jv-stepper__num.is-active {
	background: var(--surface-gray-7);
	color: var(--ink-white);
}

.jv-stepper__num.is-done {
	background: var(--surface-green-2);
	color: var(--ink-green-3);
}

.jv-stepper__num.is-ready {
	border: 1px solid var(--outline-gray-3);
	background: var(--surface-white);
	color: var(--ink-gray-9);
}

.jv-stepper__num.is-muted {
	border: 1px solid var(--outline-gray-2);
	background: var(--surface-gray-1);
	color: var(--ink-gray-4);
}

.jv-stepper__label {
	font-size: 12px;
	line-height: 16px;
	font-weight: 500;
	color: var(--ink-gray-6);
}

.jv-stepper__label.is-active {
	color: var(--ink-gray-9);
}

.jv-stepper__label.is-muted {
	color: var(--ink-gray-4);
}

.jv-stepper__line {
	width: 56px;
	height: 2px;
	flex-shrink: 0;
	border-radius: 9999px;
	background: var(--outline-gray-3);
	transition: background-color 180ms ease;
}

.jv-stepper__line.is-complete {
	background: var(--surface-gray-7);
}

/* ── Unified Split-Field Auth Card (R=16px, p=16px, ir=8px) ──────────────── */
.jv-auth-wrap {
	display: flex;
	flex-direction: column;
	gap: 12px;
}

.jv-auth-card {
	border: 1px solid var(--outline-gray-1);
	border-radius: 16px;
	background: var(--surface-white);
	overflow: hidden;
}

.jv-auth-card__head {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	justify-content: space-between;
	gap: 12px 16px;
	padding: 12px 16px;
	background: var(--surface-gray-1);
	border-bottom: 1px solid var(--outline-gray-1);
}

.jv-auth-card__identity {
	display: flex;
	align-items: center;
	gap: 12px;
	min-width: 0;
	flex: 1;
}

.jv-auth-card__logo {
	display: flex;
	align-items: center;
	justify-content: center;
	width: 36px;
	height: 36px;
	flex-shrink: 0;
	border-radius: 8px;
	border: 1px solid var(--outline-gray-1);
	background: var(--surface-white);
}

.jv-auth-card__titles {
	min-width: 0;
	flex: 1;
}

.jv-auth-card__title-row {
	display: flex;
	align-items: baseline;
	gap: 8px;
}

.jv-auth-card__name {
	font-size: 14px;
	line-height: 20px;
	font-weight: 500;
	color: var(--ink-gray-9);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}

.jv-auth-card__change {
	font-size: 12px;
	line-height: 16px;
	font-weight: 500;
	color: var(--ink-gray-6);
	background: transparent;
	border: 0;
	padding: 0;
	cursor: pointer;
}

.jv-auth-card__change:hover {
	color: var(--ink-gray-9);
	text-decoration: underline;
}

.jv-auth-card__sub {
	margin: 2px 0 0;
	font-size: 12px;
	line-height: 16px;
	color: var(--ink-gray-5);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}

.jv-auth-card__scope {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-shrink: 0;
}

.jv-auth-card__scope-label {
	font-size: 12px;
	line-height: 16px;
	color: var(--ink-gray-5);
}

.jv-auth-card__scope-value {
	font-size: 12px;
	line-height: 16px;
	font-weight: 500;
	color: var(--ink-gray-7);
}

.jv-auth-card__scope-hint {
	padding: 8px 16px;
	font-size: 12px;
	line-height: 16px;
	color: var(--ink-gray-5);
	background: var(--surface-gray-1);
	border-bottom: 1px solid var(--outline-gray-1);
}

.jv-auth-card__probe {
	padding: 14px 16px;
	border-bottom: 1px solid var(--outline-gray-1);
	background: var(--surface-white);
}

.jv-auth-card__body {
	padding: 18px 20px;
	background: var(--surface-white);
}

.jv-split-row {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	justify-content: space-between;
	gap: 16px;
}

.jv-heading {
	margin: 0;
	font-size: 15px;
	line-height: 22px;
	font-weight: 500;
	letter-spacing: -0.01em;
	color: var(--ink-gray-9);
}

.jv-copy {
	margin: 0;
	font-size: 13px;
	line-height: 20px;
	font-weight: 400;
	color: var(--ink-gray-6);
	text-wrap: pretty;
}

.jv-ext-link {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	width: fit-content;
	font-size: 12px;
	line-height: 16px;
	font-weight: 500;
	color: var(--ink-blue-link);
}

.jv-ext-link:hover {
	text-decoration: underline;
}

/* ── Signature Move: Hairline Spec Grid for Register State ───────────────── */
.jv-reg-grid {
	display: grid;
	grid-template-columns: 1fr;
	gap: 16px;
	padding-top: 12px;
	border-top: 1px solid var(--outline-gray-1);
}

@media (min-width: 640px) {
	.jv-reg-grid {
		grid-template-columns: 1fr 1fr;
		gap: 20px;
	}
	.jv-reg-col--right {
		padding-left: 20px;
		border-left: 1px solid var(--outline-gray-1);
	}
}

.jv-reg-col {
	display: flex;
	flex-direction: column;
	gap: 16px;
	min-width: 0;
}

.jv-reg-step {
	display: flex;
	align-items: flex-start;
	gap: 10px;
	min-width: 0;
}

.jv-reg-num {
	display: flex;
	align-items: center;
	justify-content: center;
	width: 20px;
	height: 20px;
	margin-top: 1px;
	flex-shrink: 0;
	border-radius: 9999px;
	background: var(--surface-gray-2);
	color: var(--ink-gray-7);
	font-size: 11px;
	font-weight: 500;
	font-variant-numeric: tabular-nums;
}

.jv-reg-title {
	font-size: 12px;
	line-height: 18px;
	font-weight: 500;
	color: var(--ink-gray-9);
}

.jv-code-box {
	min-width: 0;
	flex: 1;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
	padding: 6px 10px;
	border-radius: 8px;
	border: 1px solid var(--outline-gray-1);
	background: var(--surface-gray-1);
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
	line-height: 18px;
	color: var(--ink-gray-7);
}

@media (prefers-reduced-motion: reduce) {
	.jv-stepper__num,
	.jv-stepper__line {
		transition: none;
	}
}
</style>
