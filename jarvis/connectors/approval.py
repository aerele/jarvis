"""Answering an app's own per-call approval request (MCP multi-round tool calls).

Some apps ask a person to approve a sensitive call before they run it. Google's
Gmail server does this for send_message / reply / forward: a ``tools/call`` comes
back ``resultType: "input_required"`` with a form whose one field is an
``approval_choice`` (``ALLOW_ONCE``, ``ALLOW_*_ALWAYS``, ``DENY_ONCE``), and the
client retries the identical call with ``requestState`` and the person's answer
(https://developers.google.com/workspace/guides/mcp-elicitation).

Jarvis answers it from the card the person already confirmed: a confirmed card
runs exactly the call it showed, so its Confirm click IS the approval of that one
call, and it is sent as ``ALLOW_ONCE``. Never an ``ALWAYS`` choice: that would
pre-approve later calls nobody looked at. A call nobody confirmed (an armed macro,
an approved skill run, auto mode, a read that runs without a card) is never
approved here; the broker refuses it instead, so the app's per-call human check
is never bypassed.

No frappe import: unit-tested flat.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

ALLOW_ONCE = "ALLOW_ONCE"
ELICITATION_METHOD = "elicitation/create"
FORM_MODE = "form"

_confirmed: ContextVar[bool] = ContextVar("jarvis_connector_call_confirmed", default=False)


@contextmanager
def person_confirmed() -> Iterator[None]:
	"""Mark the calls made inside this block as ones a person confirmed on a card.
	Entered only around the dispatch of a card a person clicked Confirm on."""
	token = _confirmed.set(True)
	try:
		yield
	finally:
		_confirmed.reset(token)


def is_person_confirmed() -> bool:
	return _confirmed.get()


def allow_once_responses(input_requests) -> dict | None:
	"""The ``inputResponses`` that approve this one call, or ``None`` when any
	request is not a plain approval we can answer for the person.

	Every request must be a form elicitation with exactly one field whose choices
	include ``ALLOW_ONCE``; anything else (free text, several fields, a URL
	elicitation, an unknown method) asks for something only the person can give."""
	if not isinstance(input_requests, dict) or not input_requests:
		return None
	responses: dict = {}
	for key, request in input_requests.items():
		field = _approval_field(request)
		if field is None:
			return None
		responses[key] = {"action": "accept", "content": {field: ALLOW_ONCE}}
	return responses


def _approval_field(request) -> str | None:
	if not isinstance(request, dict) or request.get("method") != ELICITATION_METHOD:
		return None
	params = request.get("params")
	if not isinstance(params, dict) or params.get("mode", FORM_MODE) != FORM_MODE:
		return None
	schema = params.get("requestedSchema")
	properties = schema.get("properties") if isinstance(schema, dict) else None
	if not isinstance(properties, dict) or len(properties) != 1:
		return None
	((field, spec),) = properties.items()
	choices = spec.get("enum") if isinstance(spec, dict) else None
	if not isinstance(choices, list) or ALLOW_ONCE not in choices:
		return None
	return field
