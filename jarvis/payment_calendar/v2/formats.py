"""Read the number, currency and date formats for Payment Calendar v2."""

import json
from hashlib import sha1

import frappe
from frappe.utils import cint, get_system_timezone

from jarvis.payment_calendar.open_index import voucher_build
from jarvis.payment_calendar.v2 import constants, format_rules


def share_precision(company: str) -> int:
	return voucher_build.precisions(company)[1]


def settings_fp(company: str) -> str:
	"""Fingerprint the site and company settings that affect book results."""
	settings = [
		frappe.db.get_single_value("System Settings", field, cache=False)
		for field in ("currency_precision", "number_format", "time_zone")
	]
	code = frappe.db.get_value("Company", company, "default_currency")
	currency_format = frappe.db.get_value("Currency", code, "number_format") if code else None
	value = json.dumps([*settings, constants.BOOK_FORMAT, code, currency_format])
	return sha1(value.encode(), usedforsecurity=False).hexdigest()


def currency_block(code: str) -> dict:
	data = (
		frappe.db.get_value("Currency", code, ["symbol", "symbol_on_right", "number_format"], as_dict=True)
		or {}
	)
	major = _frappe_major()
	pattern = (
		data.get("number_format")
		if cint(frappe.get_system_settings("use_number_format_from_currency"))
		else None
	)
	return format_rules.number_format_block(
		code,
		pattern or _number_format(major),
		symbol=data.get("symbol"),
		symbol_on_right=bool(cint(data.get("symbol_on_right"))),
		show_symbol=not format_rules.hide_symbol(
			frappe.defaults.get_global_default("hide_currency_symbol"), frappe_major=major
		),
		currency_precision=frappe.db.get_default("currency_precision"),
	)


def context_formats(company: str) -> dict:
	code = frappe.db.get_value("Company", company, "default_currency", cache=True)
	language = getattr(frappe.local, "lang", None) or "en"
	return {
		"precision": share_precision(company),
		"currency": {code: currency_block(code)},
		"date": _date_block(),
		"language": {"code": language, "intl_chain": format_rules.intl_chain(language)},
	}


def clear() -> None:
	"""Keep the test interface. Format blocks and fingerprints have no process cache."""


def _number_format(major: int) -> str | None:
	if major == 16:
		from frappe.locale import get_number_format

		return get_number_format().string
	return frappe.defaults.get_user_default("number_format") or frappe.db.get_default("number_format")


def _date_block() -> dict:
	if _frappe_major() == 16:
		from frappe.locale import get_date_format, get_locale_value, get_time_format

		date_format = get_date_format()
		time_format = get_time_format()
		first_weekday = get_locale_value("first_day_of_the_week")
	else:
		date_format = frappe.db.get_default("date_format") or "yyyy-mm-dd"
		time_format = frappe.db.get_default("time_format") or "HH:mm:ss"
		first_weekday = frappe.db.get_default("first_day_of_the_week")
	return {
		"date_format": date_format,
		"time_format": time_format,
		"time_zone": get_system_timezone(),
		"first_weekday": first_weekday or "Monday",
	}


def _frappe_major() -> int:
	return int(frappe.__version__.partition(".")[0])
