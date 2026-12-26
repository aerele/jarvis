"""Conversation auto-titling.

Instead of using the raw first message as the conversation title, we generate
a concise, summarised title after the first *substantive* turn — the way
ChatGPT and agent do it. This mirrors agent's own ``generateThreadTitle``
(extensions/discord/src/monitor/thread-title.ts):

  - feed the opening user message (capped at ~600 chars) to the model with a
    tight "give me a 3-6 word title, nothing else" instruction;
  - take the first non-empty line of the reply;
  - strip wrapping quotes / ``**bold**`` / ``__underline__`` / code fences;
  - cap the length.

agent runs this through a cheap "simple completion" model. We don't have a
separate completion surface in managed mode (device-paired WS only), so we run
a throwaway agent turn on its own session_key — it never touches the visible
conversation. Best-effort throughout: the model itself decides greeting-vs-topic
(it answers ``SKIP`` for greetings / small talk in any language), and a greeting
or any failure simply leaves the chat "New chat" to be retried on the next turn —
we never guess a title, and it never breaks the chat turn that triggered it.

One deliberate exception: on the Claude plan every model turn starts its own
claude-cli process, so there the title is the first non-greeting user message
(``plain_title``), with greetings filtered by the ``_GREETINGS`` list instead of
the model (admin-v2#657).
"""

from __future__ import annotations

import re
import time

import frappe

from jarvis.chat import txn
from jarvis.chat.events import accumulate_assistant_text, publish_to_user

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"

# agent uses DERIVED_TITLE_MAX_LEN = 60; match it.
_TITLE_MAX_LEN = 60
# agent caps the title *source* at 600 chars before sending to the model.
_SOURCE_MAX_CHARS = 600

# A turn whose opening message is just a greeting shouldn't define the title —
# wait for the actual prompt. Matched after lowercasing + stripping punctuation
# and a trailing "jarvis"/"there"/"bot".
_GREETINGS = {
	"hi",
	"hello",
	"hey",
	"heya",
	"hiya",
	"yo",
	"sup",
	"howdy",
	"greetings",
	"gm",
	"good morning",
	"good afternoon",
	"good evening",
	"good day",
	"hi there",
	"hello there",
	"hey there",
	"ola",
	"hola",
	"namaste",
	# The plain (no-model) title on the Claude plan relies on this list to skip a
	# greeting, so it carries the common non-English ones too, in Latin and native
	# script (admin-v2#657).
	"namaskar",
	"namaskaram",
	"vanakkam",
	"salaam",
	"salam",
	"assalamu alaikum",
	"hallo",
	"bonjour",
	"ciao",
	"नमस्ते",
	"नमस्कार",
	"வணக்கம்",
	"నమస్కారం",
	"നമസ്കാരം",
	"ನಮಸ್ಕಾರ",
	"নমস্কার",
	"morning",
	"evening",
	"thanks",
	"thank you",
	"ok",
	"okay",
	"test",
}

# Mirrors agent's SYSTEM_PROMPT for thread titles, adapted to a single
# user-message agent turn (our managed gateway runs the persona agent, so we
# spell out "no tools / only the title" explicitly).
_TITLE_PROMPT = (
	"Generate a concise title of 3 to 6 words naming the concrete topic or task of this "
	"conversation, based on the user's opening messages below (which may be in any language).\n"
	"If the messages are ONLY greetings or small talk with no real topic or task yet — in ANY "
	"language — respond with exactly: SKIP\n"
	"Otherwise return ONLY the title text — no surrounding quotes, no markdown, no trailing "
	"punctuation, no preamble, do not describe it as a greeting/casual chat, and do not call "
	"any tools.\n\n"
	"Opening messages:\n{msg}"
)

# Sentinel the model returns when the opening message has no real topic yet (see _TITLE_PROMPT).
_SKIP_SENTINEL = "SKIP"

# A generated title that is itself a generic "this was a greeting / small talk" label is worse than
# no title: a greeting conversation should stay "New chat" until it has a real topic. So reject these
# on OUTPUT too — the belt to the prompt's SKIP braces, catching the variants that slip the input
# guard ("hi how are you", "heyyy", an emoji) and come back as e.g. "Casual Greeting Conversation".
_GENERIC_TITLE_RE = re.compile(
	r"^\W*(casual\s+|friendly\s+|general\s+|quick\s+)?"
	r"(greeting|hello|hi|hey|salutation|small[\s-]*talk|chit[\s-]*chat|casual)s?"
	r"(\s+(conversation|chat|exchange|message|greeting|talk|session))?\W*$",
	re.IGNORECASE,
)


def _is_generic_title(title: str) -> bool:
	"""True for a meaningless meta-title ('Greetings', 'Casual Greeting Conversation', 'Small Talk',
	'Hello') that a greeting turn tends to produce — better to stay 'New chat' than seed one."""
	return bool(_GENERIC_TITLE_RE.match((title or "").strip()))


# A credential/provider-auth fault on the PINNED title/suggestions lane (#531
# pins model+provider, dropping failover) gets no signal today: it is
# swallowed exactly like an ordinary transient gateway blip, so an operator
# has nothing to key on. This is deliberately narrow - HTTP 401/403 and each
# provider's own auth vocabulary - so an ordinary failure (rate limit,
# timeout, context overflow) still stays silently swallowed (#738).
_AUTH_FAULT_RE = re.compile(
	r"\b40[13]\b"
	r"|unauthorized|unauthenticated|forbidden"
	r"|authentication[_ ]?error"
	r"|invalid[_ -]?api[_ -]?key|invalid[_ -]x-api-key|incorrect api key"
	r"|permission[_ -]?denied"
	r"|credential",
	re.IGNORECASE,
)


def _is_auth_fault(text: str | None) -> bool:
	"""True when ``text`` (a provider error string, or an exception's own text)
	names an auth/credential fault rather than an ordinary failure."""
	return bool(text) and bool(_AUTH_FAULT_RE.search(text))


def _auth_fault_detail(exc: Exception) -> str | None:
	"""The matched auth-fault text for ``exc``, or None when it isn't one.

	Checks the exception's own message plus, when present, the structured
	``.code`` / ``.details`` an ``AgentUnreachableError`` carries (see
	jarvis.chat.agent_client). Explicitly excludes a stale device-token
	pairing fault (``_is_stale_pairing``) - that is a whole-connection auth
	failure with its own self-heal path, not a pinned-model credential
	problem, and folding it in here would widen the signal past #738's scope."""
	from jarvis.chat.agent_client import _is_stale_pairing

	if _is_stale_pairing(exc):
		return None
	parts = [str(exc)]
	code = getattr(exc, "code", None)
	if code:
		parts.append(str(code))
	details = getattr(exc, "details", None)
	if isinstance(details, dict):
		parts.extend(str(v) for v in details.values())
	combined = " | ".join(p for p in parts if p)
	return combined if _is_auth_fault(combined) else None


def _log_pinned_lane_auth_fault(lane: str, detail: str, *, model: str | None, provider: str | None) -> None:
	"""Distinct, greppable Error Log for a credential fault on the PINNED
	title/suggestions lane, so an operator (or the admin Errors feed that
	``jarvis.error_push`` already forwards every jarvis-origin Error Log row
	to, on its */5 cron) can key on this one instead of it drowning among
	ordinary swallowed gateway blips. Still best-effort and additive only:
	the lane behaves on failure exactly as it does for any other failure
	(title: stay "New chat", retry next turn; suggestions: the previous strip)
	- this never changes what the customer sees, it only adds the operator
	signal (#738).

	The dotted ``jarvis.chat.<lane>:`` title is load-bearing on the
	lifecycle-error path (no traceback to key off), where
	``api_errors.is_jarvis_error`` only recognises this row via
	``method.split(".", 1)[0] == "jarvis"``. The trailing synthetic
	exception line gives ``api_errors._parse_traceback`` a real (class,
	message) pair, so the admin-feed fingerprint keys on THIS fault instead
	of folding into every other traceback-less log call here."""
	exc_class = f"JarvisPinned{lane.capitalize()}AuthError"
	try:
		frappe.log_error(
			title=f"jarvis.chat.{lane}: pinned lane auth fault",
			message=(
				f"Pinned-lane credential fault (#738): the {lane} lane pins "
				f"model={model!r} provider={provider!r} and cannot fail over "
				f"(#531). Chat/title continues via the lane's own fallback; "
				f"this is only the operator signal.\n\n{detail}\n\n"
				f"{exc_class}: lane={lane} model={model!r} provider={provider!r}"
			),
		)
	except Exception:
		pass


def _clean(text: str | None) -> str:
	return (text or "").strip()


def _is_greeting(text: str) -> bool:
	"""True when ``text`` is just a greeting (so it shouldn't seed the title)."""
	t = text.lower().strip()
	# Drop trailing punctuation/emoji-ish noise and a trailing addressee.
	t = re.sub(r"[!.?,~\s]+$", "", t)
	t = re.sub(r"\b(jarvis|there|bot|buddy)\b", "", t).strip()
	t = re.sub(r"\s+", " ", t)
	if not t:
		return True
	return t in _GREETINGS


def normalize_title(raw: str | None, max_len: int = _TITLE_MAX_LEN) -> str:
	"""agent-style normalisation: first meaningful line, unwrapped, capped at ``max_len``."""
	if not raw:
		return ""
	first_line = ""
	for line in raw.replace("\r", "").split("\n"):
		trimmed = line.strip()
		if not trimmed:
			continue
		if not first_line and trimmed.startswith("```"):
			continue  # skip an opening code fence
		first_line = trimmed
		break
	current, previous = first_line.strip(), None
	while current and current != previous:
		previous = current
		current = re.sub(r'^["\'`]+|["\'`]+$', "", current).strip()
		current = re.sub(r"^\*\*(.+)\*\*$", r"\1", current).strip()
		current = re.sub(r"^__(.+)__$", r"\1", current).strip()
		current = re.sub(r"^#+\s*", "", current).strip()  # leading markdown heading
	current = current.rstrip(".").strip()
	return current[:max_len]


def _opening_user_messages(conversation_id: str, *, limit: int = 6) -> str:
	"""The first few user messages, cleaned + joined, for the titler to summarise or SKIP.

	Feeds the whole opening exchange (not a single 'first substantive' message) so the model can
	find the real topic even when it follows a greeting, and decide greeting-vs-topic ITSELF — in
	any language — rather than us pre-filtering against a hardcoded English greeting list. Returns
	"" when there is no user message yet."""
	return "\n".join(_opening_user_texts(conversation_id, limit=limit))


def _opening_user_texts(conversation_id: str, *, limit: int = 6) -> list[str]:
	"""The first few user messages, cleaned, one entry per message, empties dropped."""
	rows = frappe.get_all(
		MSG,
		filters={"conversation": conversation_id, "role": "user"},
		fields=["content"],
		order_by="seq asc",
		limit_page_length=limit,
	)
	parts = []
	for r in rows:
		c = _clean(r.get("content"))
		# Strip the trailing "📎 name" attachment marker send_message appends.
		c = re.sub(r"\n*📎.*$", "", c).strip()
		if c:
			parts.append(c)
	return parts


# Words in _GREETINGS that also start real requests ("test the report", "evening sales",
# "ok, now list ...") are a whole-message greeting only, never stripped from the front.
_NOT_A_LEADING_GREETING = {"test", "ok", "okay", "thanks", "thank you", "morning", "evening", "greetings"}


def _strip_leading_greeting(line: str) -> str:
	"""``line`` without an opening salutation ("Hi, show me ..." -> "show me ...")."""
	low = line.lower()
	for g in sorted(_GREETINGS - _NOT_A_LEADING_GREETING, key=len, reverse=True):
		if low.startswith(g) and (len(line) == len(g) or line[len(g)] in " ,!.:;-~"):
			rest = line[len(g) :].lstrip(" ,!.:;-~")
			rest = re.sub(r"^(jarvis|there|bot|buddy)\b[\s,!.:;-]*", "", rest, flags=re.IGNORECASE)
			return rest.strip()
	return line


def plain_title(conversation_id: str) -> str:
	"""A title from the first non-greeting line the user wrote, with no model call.

	Used where an LLM title would start its own Claude CLI process (admin-v2#657). Same
	shape as a generated title: one line, unwrapped, at most ``_TITLE_MAX_LEN`` characters,
	cut at a word boundary. A leading greeting ("Hi, ...") is dropped and a greeting-only
	line is skipped. "" while the chat holds only greetings, which leaves it "New chat" and
	retries on the next turn, like the LLM path."""
	for text in _opening_user_texts(conversation_id):
		for raw_line in text.splitlines():
			line = raw_line.strip()
			if not line or line.startswith("```"):
				continue
			line = _strip_leading_greeting(line)
			if not line or _is_greeting(line):
				continue
			full = normalize_title(line, max_len=len(line))
			title = full[:_TITLE_MAX_LEN]
			if len(full) > _TITLE_MAX_LEN and full[_TITLE_MAX_LEN] != " " and " " in title:
				title = title.rsplit(" ", 1)[0]  # the cap fell inside a word; drop the stub
			title = title.rstrip(" ,;:-").strip()
			if title:
				return title[:1].upper() + title[1:]
	return ""


def _generate_via_gateway(gateway_url, source_text, *, model, provider) -> str:
	"""Run a silent throwaway agent turn to summarise the opening message into a
	title. Returns "" on any failure (caller leaves the chat "New chat")."""
	from jarvis.chat import agent_session_pool
	from jarvis.chat.agent_client import oneshot_run_id
	from jarvis.chat.session_lifecycle import reclaim_throwaway_session

	prompt = _TITLE_PROMPT.format(msg=source_text[:_SOURCE_MAX_CHARS])
	text = ""
	lifecycle_error: str | None = None
	# agent rejects sessions.create with a label that's already in use, so
	# the label MUST be unique per call — a fixed "jarvis-title" works the first
	# time then fails ("label already in use") and silently falls back to the
	# raw message. A random suffix keeps each throwaway title session distinct.
	label = f"jarvis-title-{frappe.generate_hash(length=10)}"
	try:
		with agent_session_pool.checkout(gateway_url) as sess:
			skey = sess.create_session(label=label)
			fired_at = time.time()
			run_ended = False
			try:
				# Titling deliberately pins a cheap model instead of the pool
				# primary, which costs this run its failover chain (#531). The
				# prefixed run id is what keeps agent's resulting
				# ``next=none`` from reading like a dead chain.
				oneshot_id = oneshot_run_id("title", skey, model=model, provider=provider)
				for ev in sess.stream_agent_turn(
					skey,
					prompt,
					oneshot_id,
					model=model,
					provider=provider,
				):
					if ev.get("kind") == "assistant":
						text = accumulate_assistant_text(text, ev)
					elif ev.get("kind") == "lifecycle" and ev.get("phase") == "error" and ev.get("error"):
						# the agent runtime's ONLY place the run names a provider failure
						# (see agent_client.failed_final_error). Not raised - the
						# loop just ends with no text - so without this it is
						# invisible: not even the generic except below fires.
						lifecycle_error = str(ev["error"])
				run_ended = True
				from jarvis.chat import usage as _usage

				_usage.record_gateway_throwaway_usage(
					sess,
					skey,
					feature="title",
					model=model or "",
					provider=provider or "",
					run_id=oneshot_id,
				)
			finally:
				# Reclaim the throwaway on the SAME pooled connection, turn
				# succeeded or not. Without this every auto-titled chat leaks a
				# session that only the budget-capped orphan sweep could reclaim,
				# and that sweep could never keep up.
				#
				# NOT a bare sessions.delete (issue #525): reaching this line does
				# NOT mean the run is over. stream_agent_turn returns on the
				# lifecycle-end frame while agent is still finalising the
				# session file, and RAISES on every error path with the run still
				# going server side - so deleting here renamed the session file
				# out from under a live run, which agent answers by either
				# re-creating the file (a fresh orphan) or killing the run with
				# EmbeddedAttemptSessionTakeoverError. reclaim_throwaway_session
				# waits for the gateway to stop reporting an active run, and
				# leaves anything still busy to the orphan sweep.
				#
				# On the RAISE path that probe is not enough on its own (issue
				# #535): the raise can land inside the ~670ms median agent
				# takes to start an accepted run, and sessions.list cannot tell
				# "not started" from "finished". So hand over the fire time there
				# and let the helper refuse the delete. On the normal path we
				# watched the run reach its terminal frame, so there is no
				# unstarted run to protect and the reclaim stays immediate.
				#
				# Failure is swallowed in there: `text` is already captured, and
				# losing the title over failed cleanup would be the worse bug -
				# the sweep still collects jarvis-title-* as a backstop.
				reclaim_throwaway_session(
					sess,
					skey,
					logger_name="jarvis.chat.title",
					fired_at=None if run_ended else fired_at,
				)
	except Exception as e:
		detail = _auth_fault_detail(e)
		if detail:
			_log_pinned_lane_auth_fault("title", detail, model=model, provider=provider)
		frappe.log_error(
			title="auto-title: gateway generation failed",
			message=frappe.get_traceback(),
		)
		return ""
	if not text and _is_auth_fault(lifecycle_error):
		_log_pinned_lane_auth_fault("title", lifecycle_error, model=model, provider=provider)
	return normalize_title(text)


def enqueue_autotitle(conversation_id: str, user: str) -> None:
	"""Defer title generation to the SHORT queue (2026-07 latency plan,
	Phase 1.2) so the long-queue chat worker is freed as soon as the turn
	ends instead of running a 2-8s title LLM turn inline. Cheap still-unnamed
	gate here so already-titled conversations never spawn a pointless job.
	"""
	from jarvis.chat.collaboration import is_collaborative

	if is_collaborative(conversation_id):
		return
	title = frappe.db.get_value(CONV, conversation_id, "title")
	if title and title != "New chat":
		return  # user renamed it, or we already titled it
	frappe.enqueue(
		"jarvis.chat.title.autotitle_job",
		queue="short",
		conversation_id=conversation_id,
		user=user,
	)


def autotitle_job(conversation_id: str, user: str) -> None:
	"""Short-queue job body for the deferred auto-title. Re-resolves
	settings / gateway / model itself (nothing heavyweight is serialized
	through the queue). Best-effort like the old inline path: any failure is
	logged, never affects the finished turn.
	"""
	try:
		from jarvis.chat.turn_handler import _resolve_model_and_provider, one_shot_runs_on_claude_plan

		settings = frappe.get_single("Jarvis Settings")
		gateway_url = (settings.agent_url or "").replace("http://", "ws://").replace("https://", "wss://")
		if not gateway_url:
			return
		if not frappe.db.exists(CONV, conversation_id):
			return  # deleted between enqueue and run — benign race, not an error
		conv = frappe.get_doc(CONV, conversation_id)
		model, provider = _resolve_model_and_provider(conv)
		maybe_autotitle(
			conversation_id,
			user,
			gateway_url=gateway_url,
			model=model,
			provider=provider,
			plain=one_shot_runs_on_claude_plan(settings, model, provider),
		)
	except Exception:
		frappe.log_error(
			title="auto-title job failed",
			message=frappe.get_traceback(),
		)


def maybe_autotitle(
	conversation_id: str, user: str, *, gateway_url, model, provider, plain: bool = False
) -> None:
	"""Generate + set a concise title for a still-unnamed conversation.

	No-op when the conversation already has a title (renamed by the user or
	already auto-titled) or when nothing but greetings has been sent yet.
	Publishes a ``conversation:renamed`` event so the sidebar updates live.
	``plain`` takes the title from the first real message instead of a model turn.
	"""
	from jarvis.chat.collaboration import is_collaborative

	if is_collaborative(conversation_id):
		return
	title = frappe.db.get_value(CONV, conversation_id, "title")
	if title and title != "New chat":
		return  # user renamed it, or we already titled it

	if plain:
		new_title = plain_title(conversation_id)
	else:
		source = _opening_user_messages(conversation_id)
		if not source:
			return  # no user message yet
		from jarvis.chat import usage as _usage

		eff_user = (user or "").strip()
		if eff_user in ("Administrator", "Guest"):
			eff_user = ""
		with _usage.auxiliary_context(
			user=eff_user,
			conversation=conversation_id,
			attribution_scope="user" if eff_user else "workspace",
		):
			new_title = _generate_via_gateway(gateway_url, source, model=model, provider=provider)
	# Off the Claude plan, ONLY a real title from the model names the chat (the plain path is the
	# documented exception in the module docstring). SKIP / a generic greeting label / an empty
	# result (a title-model failure) all leave the chat "New chat", retried on the next turn — so a
	# greeting is NEVER titled, even during a title-model outage, and no deterministic fallback
	# guesses one; a real chat simply gets its title once the model answers.
	if (
		not new_title
		or new_title.strip().upper() == _SKIP_SENTINEL
		or _is_generic_title(new_title)
		or new_title == title
	):
		return

	# The gateway call above is a 2-8s round trip; this job's snapshot (opened at its
	# first read, well before the call) can be stale by the time we get here, and
	# anything else that touched this row since (a user rename, a resend, another
	# auto-title attempt) must win over a now-outdated generation. txn.fresh_snapshot()
	# ends this job's own transaction so the write below opens on the present, and the
	# "still unnamed" check is redone INSIDE the replayable unit (never the `title` read
	# above, which is now stale) so a race landing between the fresh snapshot and the
	# write is caught by the replay, not silently overwritten. update_modified=False:
	# a title landing must never trip check_if_latest for a concurrent send holding the
	# same row (jarvis.chat.api.send_message's own targeted conversation write).
	def _write_title() -> bool:
		current = frappe.db.get_value(CONV, conversation_id, "title")
		if current and current != "New chat":
			return False  # renamed (by the user or a prior attempt) since we started
		frappe.db.set_value(CONV, conversation_id, "title", new_title, update_modified=False)
		return True

	landed = txn.replay_on_conflict(_write_title, label=f"autotitle {conversation_id}", fresh=True)
	if not landed:
		return
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist before publish
	publish_to_user(
		user,
		{
			"kind": "conversation:renamed",
			"conversation_id": conversation_id,
			"title": new_title,
		},
	)
