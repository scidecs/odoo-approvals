# -*- coding: utf-8 -*-
"""The buttons and statuses of a document type, so an administrator can pick them by label."""
import logging

from odoo import api, fields, models

from .compat import LIST_VIEW, sql_constraints

_logger = logging.getLogger(__name__)

STATUS_FIELDS = ("state", "stage_id", "status")
# Going back, printing or sending needs no approval; leaving these out keeps the list short.
SKIPPED_BUTTONS = ("action_archive", "action_unarchive", "toggle_active", "action_cancel", "button_cancel",
                   "action_draft", "button_draft")


class ApprovalFlowAction(models.Model):
    _name = "approval.flow.action"
    _description = "Document Approvals: button or status of a document type"
    _order = "model_id, kind, sequence, id"

    name = fields.Char(required=True, translate=True)
    model_id = fields.Many2one("ir.model", string="Document Type", required=True, ondelete="cascade", index=True)
    kind = fields.Selection([("button", "Button"), ("status", "Status")], required=True)
    sequence = fields.Integer(default=10)
    method = fields.Char(help="Technical name of the button.")
    field_name = fields.Char(help="Technical name of the status field.")
    value = fields.Char(help="Stored value of the status.")
    calculated = fields.Boolean(help="Odoo works this status out itself, so it can only be held at a button.")

    sql_constraints(locals(), ("action_uniq", "UNIQUE(model_id, kind, method, field_name, value)",
                               "This button or status is already listed."))

    @api.model
    def _scan_buttons(self, model_name):
        """``{method: label}`` of the buttons on the main form and list screens."""
        found = {}
        Model = self.env[model_name]
        views = self.env["ir.ui.view"].sudo().search(
            [("model", "=", model_name), ("mode", "=", "primary"), ("type", "in", ("form", LIST_VIEW))], limit=40)
        for view in views.sorted(lambda v: v.type != "form"):
            try:
                arch = view._get_combined_arch()
            except Exception as err:  # one broken custom view must not hide the others
                _logger.info("Document Approvals skipped view %s (%s)", view.id, err)
                continue
            for node in arch.iter("button"):
                method, label = node.get("name"), (node.get("string") or "").strip()
                if (node.get("type") != "object" or not method or not label or method in found
                        or method.startswith("_") or method in SKIPPED_BUTTONS
                        or not callable(getattr(type(Model), method, None))
                        or "oe_stat_button" in (node.get("class") or "")
                        or any(up.tag == "field" for up in node.iterancestors())):
                    continue
                found[method] = label
        return found

    @api.model
    def _scan_statuses(self, model_name):
        """``[(field name, value, label, calculated)]`` for the status or stage fields of the model."""
        Model = self.env[model_name].sudo()
        found = []
        for name in STATUS_FIELDS:
            field = Model._fields.get(name)
            if not field or not field.store and not field.related:
                continue
            calculated = bool(field.compute)
            if field.type == "selection":
                options = field._description_selection(self.env)
            elif field.type == "many2one":
                options = [(record.id, record.display_name) for record in self.env[field.comodel_name].sudo().search([], limit=80)]
            else:
                continue
            title = field._description_string(self.env)
            found += [(name, str(value), "%s: %s" % (title, label), calculated) for value, label in options]
        return found

    @api.model
    def _sync(self, model):
        """List the buttons and statuses of ``model`` (an ``ir.model`` record). Known entries keep their id."""
        model = model.sudo()
        if not model or model.model not in self.env:
            return self.browse()
        entries = self.sudo().search([("model_id", "=", model.id)])
        known = {(e.kind, e.method or "", e.field_name or "", e.value or ""): e for e in entries}
        missing = []
        for index, (method, label) in enumerate(self._scan_buttons(model.model).items()):
            if ("button", method, "", "") not in known:
                missing.append({"model_id": model.id, "kind": "button", "sequence": index, "name": label,
                                "method": method, "field_name": "", "value": ""})
        for index, (name, value, label, calculated) in enumerate(self._scan_statuses(model.model)):
            entry = known.get(("status", "", name, value))
            if not entry:
                missing.append({"model_id": model.id, "kind": "status", "sequence": index, "name": label, "method": "",
                                "field_name": name, "value": value, "calculated": calculated})
            elif entry.name != label:
                entry.name = label
        return entries | self.sudo().create(missing)

    @api.depends("name", "kind", "method")
    @api.depends_context("approval_technical_names")
    def _compute_display_name(self):
        for action in self:
            name = action.name or ""
            if action.kind == "button" and self.env.context.get("approval_technical_names"):
                name = "%s (%s)" % (name, action.method)
            action.display_name = name

    def _reached(self, doc):
        """Has ``doc`` this status now?"""
        self.ensure_one()
        field = doc._fields.get(self.field_name or "")
        if self.kind != "status" or not field:
            return False
        value = doc[self.field_name]
        return str(value.id if field.type == "many2one" else value) == self.value

    def _write_value(self, doc):
        field = doc._fields[self.field_name]
        return int(self.value) if field.type == "many2one" else self.value
