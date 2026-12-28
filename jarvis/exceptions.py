class JarvisError(Exception):
	"""Base class for all Jarvis-raised errors."""


class ToolNotFoundError(JarvisError):
	"""Raised when a tool name is not registered."""


class PermissionDeniedError(JarvisError):
	"""Raised when the calling user lacks permission for the requested operation."""


class CapabilityDeniedError(JarvisError):
	"""JF-017 — a marketplace-agent delegate called a tool outside the capability
	contract snapshotted onto its ``Jarvis Agent Run`` at launch.

	Deliberately NOT a ``PermissionDeniedError``: the run-as user's Frappe rights
	are irrelevant here. The AGENT never declared the tool, and the snapshot is
	immutable for the life of the run — so unlike a permission denial (which an
	administrator can resolve mid-run) the answer is FIXED. Retrying, renaming the
	tool or changing the arguments can never turn it into a yes; that is what the
	``_ERROR_HINTS`` entry tells the delegate, so it stops burning turns on it.
	"""


class FeatureDisabledError(JarvisError):
	"""#493 - a tool for a feature the OPERATOR has switched off for this workspace.

	Deliberately NOT a ``PermissionDeniedError``: nothing about the caller's Frappe
	rights is wrong, and that hint ("ask your administrator to review your
	permissions") would send them hunting through roles for what is a settings
	checkbox. Like ``CapabilityDeniedError`` the answer is FIXED while the toggle is
	off, so retrying, changing the arguments or reaching for a sibling tool can never
	turn it into a yes. That instruction rides in the MESSAGE, because the plugin
	relays only code + message to the model; the ``_ERROR_HINTS`` entry carries the
	human-facing "what you can do" line.
	"""


class RunHaltedError(JarvisError):
	"""Skill "Approve & run" (design §3.4, the Halt cancel-gate): the covered write
	was REFUSED because the approved run was halted. ``stop_run`` sets a transport-
	independent run-cancel signal; the auto-run branch reads it before each covered
	write and, when set, clears ``skill_autorun`` and returns THIS instead of
	executing - so Halt stops the chain within one write, bench-guaranteed, without
	depending on the container honouring ``chat_abort``.

	Never re-raised into a 500 - the gate returns it as a ``{ok:false}`` envelope so
	the model sees a clean "the run was halted - re-approve to continue" and stops
	rather than looping. The answer is FIXED until the user re-approves, so retrying
	the same call can never turn it into a yes."""


class RunDisarmedError(JarvisError):
	"""Skill "Approve & run" (design §3.4, the documented kill lever): the covered write
	was REFUSED because the skill that authorized this run is no longer armed. The gate
	re-reads ``allow_approve_run`` and ``enabled`` LIVE off the run's
	``skill_autorun_skill`` before each uncarded covered write; when an admin un-arms the
	skill mid-run, or it is switched off (or the docname is missing), the gate clears
	``skill_autorun`` and returns THIS instead of executing - so un-arming stops the
	auto-run within one write, no deploy.

	Never re-raised into a 500 - the gate returns it as a ``{ok:false}`` envelope so the
	model sees a clean "the skill was disarmed or switched off - run stopped" and stops rather than
	looping. The answer is FIXED until an admin re-arms the skill and the user re-approves,
	so retrying the same call can never turn it into a yes."""


class PreviewSandboxLost(JarvisError):
	"""A dry run could not be undone cleanly: the savepoint of its sandbox
	(``jarvis.tools._preview_sandbox``) was gone when it came to roll back. A
	deadlock aborted the transaction, or the write altered database structure
	as its FIRST statement (DDL commits implicitly; after any write Frappe raises
	``ImplicitCommitError`` instead, which ``api._preview_error`` refuses as a
	structure change, and the structure doctypes are refused before any dry run:
	``jarvis.tools._write_risk``). The sandbox has
	already rolled back in full and written one Error Log row; the message is
	the plain-language text the model relays.

	A ``JarvisError`` so that it can never be a raw 500: a tool that lets it
	propagate (``preview_doc``, the source mapper under ``get_creation_context``)
	gets the ordinary error envelope from ``api._translate_write_error``. The
	same base class is why every caller that treats a ``JarvisError`` from a dry
	run as "the document is invalid" names this one FIRST:

	- ``api._pending_preview`` re-raises it (anything else parks a card that says
	  "preview unavailable"); its caller in ``api._run_tool``, and
	  ``api._preview_error`` for the other dry runs there, answer with the
	  ``ConfirmationUnavailableError`` refusal and park nothing.
	- ``held_writes._hold`` re-raises it to ``held_writes.apply``, which rolls
	  back, logs and refuses (instead of looking for missing fields).
	- ``approvals_api._edit_dry_run`` returns a refusal the Approval Board shows.
	- ``preview_doc`` and ``_source_mapper.mapped_values`` re-raise it (instead of
	  ``valid: false`` / "could not map").

	One caller still swallows it: ``held_writes.collect_missing`` answers "no
	missing fields found", and its callers then report the validation error they
	already had. Nothing is parked on that path, and the sandbox has rolled back
	and logged the loss by then.

	A new caller of ``preview_sandbox`` that catches ``JarvisError`` or
	``Exception`` around it must name this one first, as the callers above do."""


class WriteRefusedError(JarvisError):
	"""A write the risk guard (``jarvis.tools._write_risk``) will not run from chat.

	Carries its own wire ``code`` (``api._translate_write_error`` reads ``code``
	before the class name) plus the doctype and, for a structure change, the Desk
	page where a person sets it up. The answer is FIXED for this route: retrying the
	same call, or the same change through another tool, gets the same refusal. That
	instruction rides in the message, because the plugin relays only code + message."""

	code = "write_refused"

	def __init__(self, message: str, *, doctype: str = "", desk_path: str = "", hint: str = ""):
		super().__init__(message)
		self.doctype = doctype
		self.desk_path = desk_path
		# What to do instead, when it is not the class's usual answer (a child row is
		# changed through its parent record).
		self.hint = hint


class StructureRefusedError(WriteRefusedError):
	"""A change to the database structure (a Custom Field, a DocType, a Workflow ...):
	set up in Desk, never from chat (R2-4 REVISED AGAIN, R2-10)."""

	code = "structure_refused"


class SensitiveWriteRefusedError(WriteRefusedError):
	"""Sensitive configuration (code, outbound mail, access, sign-in; R2-8 / R2-12)
	written without the confirmation card that names exactly that record."""

	code = "sensitive_refused"


class BrakeRefusedError(WriteRefusedError):
	"""A delete or cancel inside a run_method that runs without a card (an armed
	macro, an approved skill run, auto mode): deleting and cancelling always need
	the user's confirmation, whatever route reaches them."""

	code = "brake_refused"


class InvalidArgumentError(JarvisError):
	"""Raised when tool arguments fail validation."""


class InvalidFieldValueError(InvalidArgumentError):
	"""A field value Frappe would reject or silently corrupt (``qty="abc"`` saved as 0,
	a date the database refuses, an option the Select does not list), caught before
	the write. Its message names the field and the value, so the request can be
	corrected (``jarvis._failure_kind``: FIXABLE). The envelope keeps the
	``InvalidArgumentError`` code every consumer already branches on."""

	envelope_code = "InvalidArgumentError"


class SandboxCodeError(InvalidFieldValueError):
	"""Agent-written Server Script / Report code that reads an attribute the Frappe
	sandbox blocks (``.format``). Unlike a bad field value, the model alone can fix it,
	so a held approval sheet refuses it every time instead of holding it flagged."""

	envelope_code = "InvalidArgumentError"


class ComputeCodeError(InvalidFieldValueError):
	"""Code sent to the ``compute`` tool that cannot run as written: a syntax error,
	a name the sandbox does not offer, an error the code raised, or a limit it hit
	(rows read, time, result size). The message says what to write instead, so the
	model alone can fix it and send the call again (``jarvis._failure_kind``:
	FIXABLE). The envelope keeps the ``InvalidArgumentError`` code."""

	envelope_code = "InvalidArgumentError"


class RetryLaterError(JarvisError):
	"""The site was busy (a lock held or a lock wait that timed out); nothing was
	saved and the same request can succeed in a moment (``jarvis._failure_kind``:
	RETRY_LATER). Raised by a write that takes its own lock."""


class NoDataError(InvalidArgumentError):
	"""Raised when an export/report tool has nothing to produce (e.g. no rows
	to write to a workbook). Carries a clean, user-facing message the agent
	relays as-is — the point is to say "there's nothing to export" rather than
	hand back an empty file. Inherits from InvalidArgumentError so existing
	error envelopes route it the same way."""


class ExportTooSlowError(InvalidArgumentError):
	"""An export would outlast the plugin's call abort, so it was stopped before a
	File was written (a file nobody receives is an orphan, and the agent retries the
	same heavy query). Telemetry tells it from other refusals (``too_slow``); the
	envelope keeps the ``InvalidArgumentError`` code every consumer already knows."""

	envelope_code = "InvalidArgumentError"


# Where a count, total or ranking comes from, for the two messages that say so. "Or",
# because agent delegates get those messages and have `query` but no `compute` tool.
TOTALS_ROUTES = "one compute call or a query spec with group_by and aggregates"


class ResultTooLargeError(InvalidArgumentError):
	"""Raised when a row-dumping tool's result exceeds the guard threshold
	and the caller did not opt in with ``confirm_large=True``.

	Background: the 2026-06-22 customer outage on openai/gpt-5.5 traced to
	a single chat turn that accumulated 800+ row Timesheet Detail dumps
	and 776-row joined query results into the agent transcript. Agent
	tried to auto-compact and the upstream summarization call hit a
	transport error - the whole turn died. The slim-`get_schema` walk-back
	(PR #133) cut the schema side of the bloat; the row guard handles the
	other axis (query result size).

	The guard is per-call, not per-turn. It blocks the wasteful payload
	from ever reaching the transcript by raising at the bench layer, with
	a structured error the agent can act on. Three actions the agent
	can take (in priority order): narrow the filter, get a figure by
	``TOTALS_ROUTES``, or pass ``confirm_large=True`` for the rare
	workflows where every row IS the answer (audit exports, bulk
	reconciliation).

	Inherits from InvalidArgumentError so existing error envelopes route
	it the same way; the ``row_count`` / ``limit`` / ``tool`` attributes
	let downstream classifiers branch on it specifically if needed.
	"""

	def __init__(self, row_count: int, limit: int, tool: str):
		self.row_count = row_count
		self.limit = limit
		self.tool = tool
		message = (
			f"{tool} returned {row_count} rows, which exceeds the "
			f"{limit}-row default. To resolve: (a) narrow the filter "
			f"to match fewer rows, (b) for a count, total or ranking, "
			f"use {TOTALS_ROUTES}, or (c) pass "
			f"confirm_large=True if you genuinely need every row "
			f"(rare; usually means export, not chat answer). The "
			f"{limit}-row limit exists because large row sets in the "
			f"agent transcript cause context-window failures."
		)
		super().__init__(message)


class AgentUnreachableError(JarvisError):
	"""Raised when the agent gateway can't be reached (WS handshake
	failed, container down).

	Sprint-3 (2026-06-16 review): may carry a structured ``code`` taken
	from agent's rejection payload (``device-not-paired``,
	``token-mismatch``, ``signature-invalid``, etc.). Downstream
	classifiers (e.g. _is_stale_pairing) should branch on this
	attribute, not on a substring match of the message. ``code`` is
	None when the error didn't originate from an agent response
	(e.g. network-level WS open failure).

	2026-07-09: also carries ``details`` - agent's ``error.details``
	object. Connect AUTH failures arrive with the GENERIC error.code
	"INVALID_REQUEST" and the machine-readable reason only in
	``details.authReason`` (e.g. "device_token_mismatch"), so ``code``
	alone cannot distinguish an auth rejection from any other
	malformed-request rejection."""

	def __init__(
		self,
		message: str,
		*,
		code: str | None = None,
		details: dict | None = None,
		rejected_method: str | None = None,
	):
		super().__init__(message)
		self.code = code
		self.details = details
		# Set only from an explicit negative response to this exact RPC.
		self.rejected_method = rejected_method


class AgentReloadFailedError(JarvisError):
	"""Raised when secrets.reload returned ok=false or timed out."""


class AdminUnreachableError(JarvisError):
	"""HTTPS call to jarvis_admin failed (network, timeout, 5xx, non-JSON).

	``status_code`` is the HTTP status admin (or a proxy in front of it) answered
	with, None for a transport failure. The error push reads it to tell a gateway
	502/503/504 from admin refusing a request.

	``admin_code`` is admin's own ``error.code`` when its envelope carried one
	(a 5xx or an ``ok: false`` answer), else "". Deliberately not ``code``: callers
	that read ``code`` treat it as a refusal, and this class is not one."""

	def __init__(self, *args, status_code: int | None = None, admin_code: str = ""):
		super().__init__(*args)
		self.status_code = status_code
		self.admin_code = admin_code


SITE_IS_COPY_CODE = "site_is_copy"


class SiteIsCopyError(AgentUnreachableError):
	"""This site is a restored copy of the site its agent was paired with, so
	Jarvis refuses to connect to that agent from here. Built from the pinned
	site name; the message is the user-facing copy string."""

	def __init__(self, paired_site: str):
		from jarvis.chat.site_pin import copy_message

		# Distinct code: retry loops (pump, collaboration) must not retry a copy.
		super().__init__(copy_message(paired_site), code=SITE_IS_COPY_CODE)
		self.paired_site = paired_site


class AdminSiteIsCopyError(AdminUnreachableError):
	"""Same as ``SiteIsCopyError`` for calls to jarvis_admin as the tenant."""

	def __init__(self, paired_site: str):
		from jarvis.chat.site_pin import copy_message

		super().__init__(copy_message(paired_site))
		self.paired_site = paired_site


class AdminAmbiguousError(AdminUnreachableError):
	"""The HTTPS call to jarvis_admin failed at the TRANSPORT layer in a way that
	leaves it UNKNOWN whether admin received the request: a read timeout, or a
	connection reset AFTER the request went out. The request may already be running
	admin-side, so re-sending it can DOUBLE a non-idempotent side effect.

	Contrast ``AdminUnreachableError`` (the base), which a caller may treat as "the
	request definitely did not land" only when it is one of the confirmed-not-sent
	shapes routed to it: a clean connection refusal, a connect timeout (nothing was
	sent), a 5xx (admin answered), or a non-JSON body (admin answered). Everything in
	this subclass is the ``maybe`` case.

	Deliberately a SUBCLASS of AdminUnreachableError, exactly like AdminRejectedError:
	every existing catch site already treats an admin failure as terminal and keeps
	working unchanged. Only a caller dispatching a NON-idempotent turn (the agent-run
	relay, jarvis.chat.agent_scheduler) branches on it - to leave its already-running
	run alone rather than terminalize it and mint a fresh, un-deduplicated retry
	(jarvis #743). Idempotent readers (media download, catalog fetches) never need to
	tell the two apart, so they keep catching the base class."""


class AdminRejectedError(AdminUnreachableError):
	"""jarvis_admin was REACHED and PERMANENTLY refused the request.

	The admin's fleet layer answers a config it can never accept (an unknown
	provider slug, a spec the fleet-agent rejects) with HTTP 502 carrying its
	own structured ``error.code`` - the same status a genuine gateway fault
	uses. Collapsing both into ``AdminUnreachableError`` is what let a
	deterministic rejection be recorded as "pending: admin applying config"
	forever: the caller assumed admin had persisted the desired state and
	would reconcile it, when in fact admin threw during validation and stored
	nothing (jarvis #542).

	``code`` is admin's own ``error.code`` (the raising exception's class
	name, e.g. ``FleetConfigError``); ``detail`` is admin's ``error.message``
	on its own, WITHOUT the "admin returned a 502 error: " wrapper the
	exception message carries, so a caller can put the reason in front of a
	customer without re-parsing it back out.

	Deliberately a SUBCLASS of AdminUnreachableError: every other catch site
	already treats an admin failure as terminal, so inheriting leaves them
	correct with no change at all. Only the two sites that treat an
	unreachable admin as "the apply is still landing" need to branch, and
	they do it with an explicit handler ahead of their unreachable one.
	"""

	def __init__(self, message: str, *, code: str = "", detail: str = ""):
		super().__init__(message)
		self.code = code
		self.detail = detail


class AdminAuthError(JarvisError):
	"""jarvis_admin rejected the token / site (401 / 403).

	``status_code`` carries the rejecting HTTP status (401 or 403) when known.
	The bench uses it to tell a *token* rejection (401 - revoked or raced past
	the ~15min cap; re-minting and retrying helps) apart from an
	*authorization* denial (403 - the same customer principal backs both the
	bearer and the legacy api_key:api_secret, so re-minting and the legacy
	fallback would just replay into the same 403 while storming the token
	endpoint). None when the status isn't known.

	``code`` carries admin's structured ``error.code`` from the refusal envelope
	when present (e.g. ``PENDING_PAYMENT``), so a caller can branch on a stable
	machine token instead of parsing the human sentence a hardened control plane
	may omit - see jarvis.account._is_never_paid_403. Empty when admin sent none."""

	def __init__(self, message: str, *, status_code: int | None = None, code: str = ""):
		super().__init__(message)
		self.status_code = status_code
		self.code = code


class AdminValidationError(JarvisError):
	"""jarvis_admin raised a Frappe ValidationError (or similar user-input
	error) inside a whitelisted endpoint. Carries the clean operator-facing
	message - never the traceback dump.

	``exc_type`` is admin's own exception CLASS name ("DuplicateEntryError",
	"ValidationError", ...) when the response declared one, else None. A caller
	that needs to know WHICH rejection this is branches on that - or, better, on
	the ``code`` an AdminContractError carries. Never on the message: the
	failed-payment resume matched the substring "already registered or pending",
	admin reworded the sentence on 2026-07-26, and the resume was unreachable
	for every declined-card customer while both repositories stayed green."""

	def __init__(self, message: str, *, exc_type: str | None = None):
		super().__init__(message)
		self.exc_type = exc_type


class AdminContractError(AdminValidationError):
	"""jarvis_admin refused the request with a MACHINE-READABLE error from the
	onboarding/payment contract (``jarvis_admin_v2/billing/codes.py``).

	The contract's whole point is that the caller branches on ``code`` and only
	*renders* ``message``. This class is what carries the code across
	admin_client's boundary, which used to flatten every known 4xx into a bare
	AdminValidationError holding nothing but prose.

	- ``code``          - admin's ``error.code`` (ACCOUNT_ALREADY_EXISTS, ...).
	- ``contract_code`` - the stable code where a path already shipped a legacy
	  identifier in ``code`` (Razorpay's "BadPaymentSignature", Cashfree's
	  "PaymentNotConfirmed"); the legacy string stays where deployed benches
	  look for it and the contract value rides beside it. Prefer
	  ``stable_code``, which picks it when present.
	- ``recovery``      - the advisory next action ("retry", "continue_setup",
	  "authenticate_or_reconnect", ...). Advisory: the code alone decides, and
	  an unknown hint is ignored.
	- ``error``         - the whole ``error`` object, so a facade can hand the
	  contract onward without re-deriving it (extras like
	  ``retry_after_seconds``, ``subscription_status``, ``attempt_id`` live
	  here). Contract rule 3 keeps internal document names out of it.
	- ``http_status``   - the deliberate 4xx admin chose.

	A SUBCLASS of AdminValidationError on purpose: every existing catch site
	already handles that class and keeps working unchanged, and ``str(e)`` is
	still the same clean message. An admin too old to send a code raises the
	plain parent instead - that is the fail-closed path, never a prose parse."""

	def __init__(
		self,
		message: str,
		*,
		code: str = "",
		contract_code: str = "",
		recovery: str = "",
		error: dict | None = None,
		exc_type: str | None = None,
		http_status: int = 0,
	):
		super().__init__(message, exc_type=exc_type)
		self.code = code
		self.contract_code = contract_code
		self.recovery = recovery
		self.error = error or {}
		self.http_status = http_status

	@property
	def stable_code(self) -> str:
		"""``contract_code`` when admin sent one, else ``code``."""
		return self.contract_code or self.code


class AdminRateLimitedError(JarvisError):
	"""jarvis_admin returned HTTP 429 - caller should back off and retry later.

	``retry_after_seconds`` carries the body's hint when the admin provides
	one (0 if absent).

	``code`` / ``recovery`` / ``error`` carry the contract payload when the 429
	is a CODED one (today: ``PAYMENT_CHECK_RATE_LIMITED``, the per-customer cap
	on provider-truth checks) rather than the stock per-IP limiter's bare
	status. They matter because "back off" and "your payment failed" are
	opposite instructions to a wizard, and a caller that can only read the
	status has to guess which one it got."""

	def __init__(
		self,
		message: str = "rate_limited",
		retry_after_seconds: int = 0,
		*,
		code: str = "",
		recovery: str = "",
		error: dict | None = None,
	):
		super().__init__(message)
		self.retry_after_seconds = retry_after_seconds
		self.code = code
		self.recovery = recovery
		self.error = error or {}


class SnapshotReloadRefused(JarvisError):
	"""A report snapshot reload that ``run_report`` refuses to run inline-only (the report
	became a Prepared Report: a reload never enqueues a job). The reason code is the
	first argument. Never shown to the model: the reload turns it into its own text."""

	@property
	def reason(self) -> str:
		return str(self.args[0]) if self.args else ""


class RoutineNotReportError(InvalidArgumentError):
	"""A report tool was given the title of one of the person's routines (``jarvis.agents.
	routine_names``). A redirect the model can follow (``jarvis._failure_kind``: FIXABLE); the
	wire code stays ``InvalidArgumentError``."""

	envelope_code = "InvalidArgumentError"


class MainChatRoutineRefused(InvalidArgumentError, PermissionDeniedError):
	"""A routine action that works only in an agent's own chat, called from the main chat.
	The message says how to add a routine from there, so it is a redirect the model can
	follow (``jarvis._failure_kind``: FIXABLE) with no "ask your administrator" hint. Still a
	``PermissionDeniedError`` for callers that catch one; the wire code is
	``InvalidArgumentError``."""

	envelope_code = "InvalidArgumentError"


class FefoScopeRefused(InvalidArgumentError):
	"""``run_report`` refused the call at the FEFO scope gate. A subclass only so a snapshot
	reload can tell a context refusal (keep the snapshot) from a definite one; the wire
	code, hint and failure kind stay those of ``InvalidArgumentError``."""

	envelope_code = "InvalidArgumentError"


class DelegateReportRefused(PermissionDeniedError):
	"""``run_report`` refused a saved report to a snapshot-config delegate. A subclass only
	so a snapshot reload can tell a context refusal from a permission change; the wire
	code, hint and activity ``denied`` event stay those of ``PermissionDeniedError``."""

	envelope_code = "PermissionDeniedError"


class SnapshotReloadedError(JarvisError):
	"""``query_report`` found a report snapshot expired and re-ran its report with the same
	filters. The call is answered with this error, never with rows: nothing the model asked
	for ran against the old rows, and a plugin only accepts a result whose version is the
	pinned one. The message carries the reload note and, when an inspect fitted the call
	budget, the new version. ``version`` is that version (or None). The wire code is
	``snapshot_reloaded``."""

	envelope_code = "snapshot_reloaded"

	def __init__(self, message: str, version: str | None = None):
		super().__init__(message)
		self.version = version
