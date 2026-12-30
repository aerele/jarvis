"""Validate requests and normalize the arguments sent to Payment Calendar v2."""

import json
import re
from dataclasses import asdict, dataclass
from dataclasses import fields as dataclass_fields
from datetime import date
from hashlib import sha256

from jarvis.payment_calendar.v2 import constants
from jarvis.payment_calendar.v2.errors import InvalidRequest

_LIST_FIELDS = ("company", "kind", "side", "view", "date", "ym", "bucket", "sort", "order")
_METHOD_FIELDS = {
	"list_companies": ("txt", "cursor", "page_size"),
	"get_context": ("company",),
	"get_preferences": (),
	"set_preferences": ("company", "view", "amount_basis", "currency"),
	"get_overview": ("company", "refresh"),
	"get_calendar": ("company", "view", "ym"),
	"get_list": (*_LIST_FIELDS, "cursor", "page_size"),
	"export_list": (*_LIST_FIELDS, "currency"),
	"get_export_status": ("export_id",),
}
_CHOICES = {
	"view": ("due", "posting"),
	"amount_basis": ("net", "grand"),
	"currency": ("company", "party"),
	"side": ("payable", "receivable"),
	"kind": ("day", "month", "overdue_and_today", "open_bucket", "adjustments"),
	"bucket": ("overdue", "this_month", "after_this_month", "no_due_date"),
	"sort": ("outstanding", "date", "party"),
	"order": ("asc", "desc"),
}
_LIST_SELECTION = {"day": ("view", "date"), "month": ("view", "ym"), "open_bucket": ("bucket",)}


@dataclass(frozen=True)
class Args:
	company: str | None = None
	view: str | None = None
	amount_basis: str | None = None
	currency: str | None = None
	ym: str | None = None
	date: str | None = None
	side: str | None = None
	kind: str | None = None
	bucket: str | None = None
	sort: str | None = None
	order: str | None = None
	cursor: str | None = None
	page_size: int | None = None
	refresh: int = 0
	txt: str = ""
	export_id: str | None = None

	def __json__(self):
		return self.job_payload()

	def job_payload(self):
		return asdict(self)

	@classmethod
	def from_job_dict(cls, values):
		if type(values) is not dict or values.keys() != _JOB_FIELDS:
			raise TypeError("Invalid Payment Calendar job args")
		return cls(**values)

	def digest(self, *, paging: bool = True) -> str:
		values = asdict(self)
		if not paging:
			del values["cursor"], values["page_size"]
		return sha256(_canonical_json(values)).hexdigest()


_JOB_FIELDS = frozenset(field.name for field in dataclass_fields(Args))


def validate(method, **raw) -> Args:
	"""Check types, choices, and the fields required by the method and list kind."""
	fields = _METHOD_FIELDS.get(method)
	if fields is None or raw.keys() - set(fields):
		raise InvalidRequest
	values = dict(raw)
	if "company" in fields and not _nonempty_text(values.get("company")):
		raise InvalidRequest
	for field, choices in _CHOICES.items():
		value = values.get(field)
		if value is not None and (not isinstance(value, str) or value not in choices):
			raise InvalidRequest

	if method == "list_companies":
		txt = values.get("txt", "")
		if not isinstance(txt, str) or len(txt) > constants.TXT_MAX:
			raise InvalidRequest
		values["page_size"] = _integer(
			values.get("page_size", constants.COMPANY_PAGE), 1, constants.COMPANY_PAGE_MAX
		)
	elif method == "set_preferences":
		_require(values, "view", "amount_basis", "currency")
	elif method == "get_overview":
		values["refresh"] = _integer(values.get("refresh", 0), 0, 1)
	elif method == "get_calendar":
		_require(values, "view", "ym")
	elif method in ("get_list", "export_list"):
		_normalize_list(method, values)
	elif method == "get_export_status":
		export_id = values.get("export_id")
		if not isinstance(export_id, str) or not re.fullmatch(constants.EXPORT_ID_RE, export_id):
			raise InvalidRequest

	_validate_dates(values.get("ym"), values.get("date"))
	token = values.get("cursor")
	if token is not None and not _nonempty_text(token):
		raise InvalidRequest
	return Args(**values)


def _normalize_list(method, values):
	_require(values, "kind", "side")
	selection = _LIST_SELECTION.get(values["kind"], ())
	_require(values, *selection)
	for field in ("view", "date", "ym", "bucket"):
		if field not in selection and values.get(field) is not None:
			raise InvalidRequest
	values["sort"] = values.get("sort") or "outstanding"
	values["order"] = values.get("order") or ("desc" if values["sort"] == "outstanding" else "asc")
	if method == "get_list":
		values["page_size"] = _integer(
			values.get("page_size", constants.PAGE_SIZE), 1, constants.PAGE_SIZE_MAX
		)
	else:
		values["currency"] = values.get("currency", "company")
		_require(values, "currency")


def _require(values, *fields):
	if any(values.get(field) is None for field in fields):
		raise InvalidRequest


def _validate_dates(ym, day):
	try:
		if ym is not None:
			if not isinstance(ym, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}", ym):
				raise InvalidRequest
			if not 1900 <= date.fromisoformat(f"{ym}-01").year <= 9998:
				raise InvalidRequest
		if day is not None:
			if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
				raise InvalidRequest
			if not 1900 <= date.fromisoformat(day).year <= 9998:
				raise InvalidRequest
	except ValueError:
		raise InvalidRequest from None


def _nonempty_text(value):
	return isinstance(value, str) and bool(value.strip()) and "\x00" not in value


def _integer(value, minimum, maximum):
	# Form-encoded POST values arrive as strings.
	if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
		value = int(value)
	if type(value) is not int or not minimum <= value <= maximum:
		raise InvalidRequest
	return value


def _canonical_json(value):
	return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
