"""Route overview and calendar requests to a reader for the gated build."""

from dataclasses import dataclass
from types import SimpleNamespace

import frappe
from frappe.utils import now_datetime

from jarvis.payment_calendar import pcal_gate
from jarvis.payment_calendar.open_index import state
from jarvis.payment_calendar.pcal_gate import IndexStamp
from jarvis.payment_calendar.v2 import (
	formats,
	masks,
	open_reads,
	payload,
	restricted,
	snapshot,
	states,
	switches,
	triggers,
)
from jarvis.payment_calendar.v2.args import Args
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable


@dataclass(frozen=True)
class _ChangedStamp:
	stamp: IndexStamp | None


def build_overview(gate, refresh):
	request = Args(company=gate.company, refresh=refresh)
	try:
		data, gate, snap = routed_read(gate, "get_overview", request, _read_overview)
	except TemporarilyUnavailable:
		if refresh:
			try:
				_trigger_page_open(gate, None)
			except Exception:
				# The recovery attempt must preserve the read's error.
				pass
		raise
	if snap is not None:
		note_metrics(snap, source="index")
	if refresh:
		_trigger_page_open(gate, snap)
	return data


def _trigger_page_open(gate, snap):
	if switches.triggers_allowed():
		trigger_snap = snap if snap is not None else SimpleNamespace(state=state.get(gate.company))
		triggers.page_open(gate, trigger_snap)


def routed_read(gate, op, request, read):
	"""Route first. Repeat the gate once if the index changes before the read."""
	company = gate.company
	stamp = snapshot.stamp(company)
	for attempt in range(2):
		version = snapshot.build_version(stamp)
		allowed, reasons = pcal_gate.unrestricted(company, version)
		if not allowed:
			fields = getattr(frappe.local, "pcal_v2_metrics", None)
			if fields is not None:
				fields.update(source="restricted", route_reasons=reasons)
			return restricted.answer(gate, op, request), gate, None

		def read_current():
			current = snapshot.stamp(company)
			if current != stamp:
				return _ChangedStamp(current), None
			snap = open_reads.snapshot(company)
			if snap.build_version != version:
				return _ChangedStamp(snapshot.changed_stamp(company, stamp)), None
			return read(gate, snap), snap

		result, snap = snapshot.consistent(company, read_current)
		if not isinstance(result, _ChangedStamp):
			return result, gate, snap
		if attempt:
			raise TemporarilyUnavailable
		stamp = result.stamp
		gate = pcal_gate.entry(company)


def read_access(gate, build_version):
	access = {}
	for side in gate.allowed_sides:
		indexed_masks = pcal_gate.indexed_master_masks(gate.company, side, build_version)
		access[side.lower()] = {
			"status": gate.status[side],
			"hidden": masks.hidden_map(gate, side, gate.voucher_doctypes, indexed_masks=indexed_masks),
			"masked": masks.masked_payload(gate, side, gate.voucher_doctypes, indexed_masks=indexed_masks),
		}
	return access


def read_candidates(gate, snap, access, sources):
	return {
		side.lower(): {
			source: masks.candidates(gate.company, side, source, snap.build_version, gate)
			for source in sources
		}
		for side in gate.allowed_sides
		if access[side.lower()]["hidden"]
	}


def note_metrics(snap, **fields):
	metrics = getattr(frappe.local, "pcal_v2_metrics", None)
	if metrics is not None:
		pending = getattr(snap.updating, "vouchers", ())
		metrics.update(updating=len(pending), **fields)


def _read_overview(gate, snap):
	now = now_datetime()
	info = states.overview_state(snap.state, now, updating=snap.updating, job_id=snap.job)
	access = read_access(gate, snap.build_version)
	figures = {}
	candidates = {}
	if info.state == "ready":
		info = _visible_side_state(gate, snap, now, info)
		if info.state == "ready":
			figures = {side.lower(): value for side, value in open_reads.overview(snap).items()}
			candidates = read_candidates(gate, snap, access, ("open", "el_placement"))
	head = payload.header(
		gate.company,
		info.state,
		access=access,
		today=snap.today,
		as_of=states.as_of(snap.state, now)["at"],
		job=info.job,
	)
	return payload.overview_payload(
		head,
		today=snap.today,
		currency=frappe.db.get_value("Company", gate.company, "default_currency"),
		p=formats.share_precision(gate.company),
		figures=figures,
		candidates=candidates,
	)


def _visible_side_state(gate, snap, now, ready):
	for side in gate.allowed_sides:
		if states.empty_side_state(snap, side) == "calculating":
			return states.calendar_state(snap, side, snap.today.strftime("%Y-%m"), now, window_known=False)
	return ready
