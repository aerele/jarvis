"""Site templates: a frozen, stripped copy of an agent that people on the same site can make
again for themselves (TPL-2; design plans/2026-12-07-templates-via-builder-design.md).

``strip`` (the strip table: what an agent and its routines keep, lose or turn into a question,
and the allow-list every stored template passes), ``sharing`` (who may see and change a
template), ``store`` (save, share, delete, export; the only writer of a template row) and
``api`` (the Agents page endpoints). Slice S1 is storage only: the builder's save and make
paths (S2, S3) call ``store.save`` and read ``store.read_snapshot``.
"""
