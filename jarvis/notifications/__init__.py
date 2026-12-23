"""Tell every user who can answer an Approval Board item that it is waiting (#3226).

``sources`` says, per kind of item, who can answer it; ``channels`` delivers and
removes one person's notice; ``sync`` keeps the notices equal to that answer.
Call ``sync.request_sync(doctype, name)`` after anything that changes an item or
who may answer it. Off unless ``jarvis_approval_notices_enabled`` is set.
"""
