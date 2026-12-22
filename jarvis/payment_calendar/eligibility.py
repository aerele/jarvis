"""Audited ERPNext permission hooks and their source names."""

_COMPANY_RESTRICTION = "erpnext.stock.doctype.company_restriction.company_restriction."

# The same ERPNext functions as permission_hooks.AUDITED_WILDCARD_HOOKS, plus the doctype-specific pair.
# Both kinds are checked for source drift.
AUDITED_HOOKS = {
	"permission_query_conditions": frozenset(
		{
			_COMPANY_RESTRICTION + "get_permission_query_conditions",
			_COMPANY_RESTRICTION + "get_inherited_permission_query_conditions",
		}
	),
	"has_permission": frozenset(
		{
			_COMPANY_RESTRICTION + "has_permission",
			_COMPANY_RESTRICTION + "has_inherited_permission",
		}
	),
}


AUDITED_SOURCE_NAMES = tuple(sorted(path for paths in AUDITED_HOOKS.values() for path in paths))
