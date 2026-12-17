"""The tenant's calls to admin's WhatsApp API, over the same login as every other admin call."""

from jarvis import admin_client

_MODULE = "api.whatsapp"


def _call(method: str, **body) -> dict:
	return admin_client._post(path=admin_client._m(f"{_MODULE}.{method}"), body=body)


def get_status() -> dict:
	return _call("get_status")


def create_ticket() -> dict:
	return _call("create_ticket")


def retry_setup(phone_number_id: str) -> dict:
	return _call("retry_setup", phone_number_id=phone_number_id)


def disconnect(phone_number_id: str) -> dict:
	return _call("disconnect", phone_number_id=phone_number_id)


def list_templates() -> dict:
	return _call("list_templates")


def pull_events(after_seq: int, limit: int = 100) -> dict:
	return _call("pull_events", after_seq=after_seq, limit=limit)


def ack_events(up_to_seq: int) -> dict:
	return _call("ack_events", up_to_seq=up_to_seq)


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
