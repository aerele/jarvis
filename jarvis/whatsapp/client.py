"""The tenant's calls to admin's WhatsApp API, over the same login as every other admin call."""

from jarvis import admin_client

_MODULE = "api.whatsapp"
_LIST_TIMEOUT_S = 15
# For one call that admin passes on to Meta, which admin itself waits for up to 30 s.
_META_TIMEOUT_S = 45


def _call(method: str, *, timeout_s: int = admin_client.DEFAULT_TIMEOUT_S, **body) -> dict:
	return admin_client._post(path=admin_client._m(f"{_MODULE}.{method}"), body=body, timeout_s=timeout_s)


def get_status() -> dict:
	return _call("get_status")


def create_ticket() -> dict:
	return _call("create_ticket")


def retry_setup(phone_number_id: str) -> dict:
	return _call("retry_setup", phone_number_id=phone_number_id)


def disconnect(phone_number_id: str) -> dict:
	return _call("disconnect", phone_number_id=phone_number_id)


def list_templates() -> dict:
	# Also asked inside a pull, whose lock ends after 120 s.
	return _call("list_templates", timeout_s=_META_TIMEOUT_S)


def pull_events(after_seq: int, limit: int = 100) -> dict:
	# Short: the pull runs under a lock of 120 s and on the workers that run chat. With the
	# default of 150 s a slow admin let the lock run out, and a second pull took the same page.
	return _call("pull_events", timeout_s=_LIST_TIMEOUT_S, after_seq=after_seq, limit=limit)


def ack_events(up_to_seq: int) -> dict:
	return _call("ack_events", timeout_s=_LIST_TIMEOUT_S, up_to_seq=up_to_seq)


def create_template(spec: dict) -> dict:
	return _call("create_template", spec=spec)


def delete_template(name: str, language: str) -> dict:
	return _call("delete_template", name=name, language=language)


def send_status(idempotency_key: str) -> dict:
	"""What became of one send. Admin only reads it: this never sends."""
	return _call("send_status", idempotency_key=idempotency_key)


def send_template(**body) -> dict:
	# The default timeout (150 s) leaves room for admin to upload a PDF to Meta first.
	return _call("send_template", **body)


def send_document(**body) -> dict:
	"""A PDF without a template, to a listed person. Same 24 hours as ``send_text``."""
	return _call("send_document", **body)


def set_allowed_senders(numbers: list[str]) -> dict:
	"""Replace the whole list of numbers whose messages admin may keep for this site."""
	# A manager waits for this call. When it does not answer in time, the cron sends the list again.
	return _call("set_allowed_senders", timeout_s=_LIST_TIMEOUT_S, numbers=numbers)


def send_text(*, idempotency_key: str, to: str, text: str, buttons: list[dict] | None = None) -> dict:
	"""Free text. Meta allows it only within 24 hours of that person's last message.

	``buttons``: ``{"id", "title"}`` each. An admin that does not know them sends the text alone."""
	extra = {"buttons": buttons} if buttons else {}
	# Short: it runs on the workers that run chat. The recheck settles a send without an answer.
	return _call(
		"send_text",
		timeout_s=_META_TIMEOUT_S,
		idempotency_key=idempotency_key,
		to=to,
		text=text,
		**extra,
	)
