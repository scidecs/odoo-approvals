# -*- coding: utf-8 -*-
"""Small shims so one code base installs on Odoo 17, 18, 19 and 20."""
from odoo import api, models, release
from odoo.http import request

ODOO_MAJOR = int(str(release.version_info[0]).split("~")[-1].split(".")[0])

# Odoo 19+ ignores ``_sql_constraints``; ``models.Constraint`` does not exist on
# Odoo 18. Both forms yield the same PostgreSQL constraint name.
HAS_CONSTRAINT = hasattr(models, "Constraint")

# ``type='json'`` is a deprecated alias of ``jsonrpc`` since Odoo 19.
JSON_ROUTE = "jsonrpc" if ODOO_MAJOR >= 19 else "json"


def sql_constraints(namespace, *specs):
    """Declare ``(key, definition, message)`` constraints in a model body."""
    if HAS_CONSTRAINT:
        for key, definition, message in specs:
            namespace["_%s" % key] = models.Constraint(definition, message)
    else:
        namespace["_sql_constraints"] = [tuple(spec) for spec in specs]


def has_field(env, model, field):
    return field in env[model]._fields


# Odoo 20 moved ``ormcache`` to ``odoo.api``; importing it from tools warns there.
if hasattr(api, "ormcache"):
    ormcache = api.ormcache
else:
    from odoo.tools import ormcache  # noqa: F401

# All groups of a user, implied ones included.
USER_GROUPS_FIELD = "all_group_ids" if ODOO_MAJOR >= 19 else "groups_id"

# The groups given to a user directly.
OWN_GROUPS_FIELD = "group_ids" if ODOO_MAJOR >= 19 else "groups_id"

# List views were called "tree" up to Odoo 17.
LIST_VIEW = "list" if ODOO_MAJOR >= 18 else "tree"

# How a report sums up a number: this attribute has another name up to Odoo 17.
AVERAGE = {"aggregator": "avg"} if ODOO_MAJOR >= 18 else {"group_operator": "avg"}


# Odoo 20 draws icons with another font, under other names.
CHECK_ICON = "check_box" if ODOO_MAJOR >= 20 else "fa-check-square-o"


def registry_changed(env):
    """Tell every worker to load the rules again. Odoo then calls ``_register_hook`` there, and browsers
    drop the views they kept, as those are stored per registry number."""
    if ODOO_MAJOR >= 20:
        env.transaction.invalidate_ormcache()
        env.transaction.invalidate_ormcache("templates")
        env.transaction.will_change_registry()
    else:
        env.registry.clear_cache()
        env.registry.clear_cache("templates")
        env.registry.registry_invalidated = True


def check_access(records, operation):
    """Raise ``AccessError`` when the user may not do ``operation`` on ``records``."""
    if ODOO_MAJOR >= 18:
        records.check_access(operation)
    else:
        records.check_access_rights(operation)
        records.check_access_rule(operation)


def person_in_request():
    """Is an employee signed in on the web request being handled, whoever Odoo runs the code as?"""
    env = getattr(request, "env", None) if request else None
    return bool(env is not None and env.uid and env.user._is_internal())


def clicked_button(records, method):
    """Is this the very call a person made by pressing the button ``method`` on ``records``?"""
    if not request or not records:
        return False
    params = request.params or {}
    if not request.httprequest.path.startswith("/web/dataset/call_button"):
        return False
    if params.get("model") != records._name or params.get("method") != method:
        return False
    args = params.get("args") or [[]]
    ids = args[0] if isinstance(args[0], (list, tuple)) else [args[0]]
    return set(records.ids) <= set(ids)
