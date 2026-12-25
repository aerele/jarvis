"""Tell every user who can answer an Approval Board item that it is waiting (#3226).

``sources`` says, per kind of item, who can answer it; ``channels`` delivers and
removes one person's notice; ``sync`` keeps the notices equal to that answer.
After anything that changes an item or who may answer it, call
``trigger.approval_changed`` or ``trigger.action_changed``; when only one person's
access or switches change, ``trigger.user_changed``. On by default;
``jarvis_approval_notices_enabled: 0`` in the site config stops every one of them.
"""
