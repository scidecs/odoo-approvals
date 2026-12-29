# -*- coding: utf-8 -*-
"""Quick Set-up: ready-made rules for the documents of the apps that are installed."""
from odoo import api, fields, models
from odoo.exceptions import UserError

# model, name, button, statuses that count as passed, amount, watched fields, condition
PRESETS = [
    ("sale", "sale.order", "Sales orders", "action_confirm", ("sale", "done"), "amount_total", ("partner_id", "order_line"), "[]"),
    ("purchase", "purchase.order", "Purchase orders", "button_confirm", ("purchase", "done"), "amount_total",
     ("partner_id", "order_line"), "[]"),
    ("bill", "account.move", "Vendor bills", "action_post", ("posted",), "amount_total", ("partner_id", "partner_bank_id"),
     "[('move_type', 'in', ['in_invoice', 'in_refund'])]"),
    ("invoice", "account.move", "Customer invoices", "action_post", ("posted",), "amount_total", ("partner_id",),
     "[('move_type', 'in', ['out_invoice', 'out_refund'])]"),
    ("payment", "account.payment", "Payments to vendors", "action_post", ("in_process", "paid", "posted", "reconciled"), "amount",
     ("partner_id", "partner_bank_id"), "[('payment_type', '=', 'outbound')]"),
    ("picking", "stock.picking", "Stock transfers", "button_validate", ("done",), None, ("partner_id",), "[]"),
    ("production", "mrp.production", "Manufacturing orders", "action_confirm", ("confirmed", "progress", "to_close", "done"), None,
     ("product_id", "product_qty"), "[]"),
]


class ApprovalFlowSetup(models.TransientModel):
    _name = "approval.flow.setup"
    _description = "Quick Set-up of approval rules"

    line_ids = fields.One2many("approval.flow.setup.line", "setup_id", string="Documents")
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.company.currency_id)
    company_id = fields.Many2one("res.company", string="Only in Company", default=lambda self: self.env.company)

    @api.model
    def _available(self):
        return [preset for preset in PRESETS if preset[1] in self.env and hasattr(type(self.env[preset[1]]), preset[3])]

    @api.model
    def _preset_values(self, model, key=None):
        """Rule values for ``model`` (an ``ir.model`` record), if the app knows this document type."""
        preset = next((p for p in self._available() if p[1] == model.model and (not key or p[0] == key)), None)
        if not preset:
            return {}
        _key, _model, _name, method, statuses, amount, watched, domain = preset
        actions = self.env["approval.flow.action"]._sync(model)
        button = actions.filtered(lambda a: a.kind == "button" and a.method == method)[:1]
        if not button:  # the button is on a screen only some set-ups have
            button = actions.create({"model_id": model.id, "kind": "button", "name": self.env._("Confirm"), "method": method,
                                     "field_name": "", "value": ""})
        Fields = self.env["ir.model.fields"].sudo()
        status = actions.filtered(lambda a: a.kind == "status" and a.field_name == "state" and a.value in statuses)
        return {
            "button_id": button.id, "status_ids": [(6, 0, status.ids)], "domain": domain,
            "amount_field_id": Fields._get(model.model, amount).id if amount else False,
            "watch_field_ids": [(6, 0, [Fields._get(model.model, name).id for name in watched if name in self.env[model.model]._fields])],
        }

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        rules = self.env["approval.flow.rule"].search([])
        if "line_ids" in fields_list:
            values["line_ids"] = [(0, 0, {
                "key": preset[0], "name": self._label(preset[0]), "has_amount": bool(preset[5]),
                "exists": any(rule.model_name == preset[1] and (rule.domain or "[]") == preset[7] for rule in rules),
            }) for preset in self._available()]
        return values

    @api.model
    def _label(self, key):
        return {
            "sale": self.env._("Sales orders"), "purchase": self.env._("Purchase orders"), "bill": self.env._("Vendor bills"),
            "invoice": self.env._("Customer invoices"), "payment": self.env._("Payments to vendors"),
            "picking": self.env._("Stock transfers"), "production": self.env._("Manufacturing orders"),
        }[key]

    def action_create(self):
        self.ensure_one()
        chosen = self.line_ids.filtered("selected")
        if not chosen:
            raise UserError(self.env._("Tick at least one document."))
        rules = self.env["approval.flow.rule"]
        for line in chosen:
            if not line.user_ids:
                raise UserError(self.env._("Choose who approves: %s.", line.name))
            preset = next(p for p in self._available() if p[0] == line.key)
            model = self.env["ir.model"].sudo()._get(preset[1])
            steps = [(0, 0, {"sequence": 10, "name": self.env._("First approval"), "user_ids": [(6, 0, line.user_ids.ids)],
                             "amount_from": line.amount_from if line.has_amount else 0})]
            if line.second_user_ids:
                if line.has_amount and line.second_amount_from < line.amount_from:
                    raise UserError(self.env._("The second amount can't be lower than the first: %s.", line.name))
                steps.append((0, 0, {"sequence": 20, "name": self.env._("Second approval"),
                                     "user_ids": [(6, 0, line.second_user_ids.ids)],
                                     "amount_from": line.second_amount_from if line.has_amount else 0}))
            hint = self.env._("Payments made with Pay on a bill can't ask by themselves. Create them under Vendors, Payments.")
            rules |= rules.create(dict(
                self._preset_values(model, line.key), name=line.name, model_id=model.id, currency_id=self.currency_id.id,
                company_id=self.company_id.id, step_ids=steps, hint=hint if line.key == "payment" else False))
        return {"type": "ir.actions.act_window", "name": self.env._("Rules"), "res_model": "approval.flow.rule",
                "view_mode": "list,form", "views": [(False, "list"), (False, "form")], "target": "main"}


class ApprovalFlowSetupLine(models.TransientModel):
    _name = "approval.flow.setup.line"
    _description = "Quick Set-up: one document type"

    setup_id = fields.Many2one("approval.flow.setup", required=True, ondelete="cascade")
    key = fields.Char(required=True)
    name = fields.Char(string="Document", required=True)
    selected = fields.Boolean(string="Use")
    exists = fields.Boolean(string="Has a Rule")
    has_amount = fields.Boolean()
    currency_id = fields.Many2one(related="setup_id.currency_id")
    amount_from = fields.Monetary(string="From")
    user_ids = fields.Many2many("res.users", "approval_flow_setup_user_rel", "line_id", "user_id", string="Any One of",
                                domain=[("share", "=", False)])
    second_amount_from = fields.Monetary(string="Second From")
    second_user_ids = fields.Many2many("res.users", "approval_flow_setup_second_rel", "line_id", "user_id",
                                       string="Then Any One of", domain=[("share", "=", False)])
