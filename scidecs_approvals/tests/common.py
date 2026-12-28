# -*- coding: utf-8 -*-
import json

from odoo.fields import Command

from ..models.compat import OWN_GROUPS_FIELD


class ApprovalMixin:
    """Two companies, a requester, three approvers and helpers to write rules in one line."""

    @classmethod
    def _set_up_approvals(cls):
        env = cls.env
        cls.Rule, cls.Request = env["approval.flow.rule"], env["approval.flow.request"]
        cls.Rule.search([]).unlink()
        cls.addClassCleanup(cls.Rule._unregister_hook)
        cls.company_a = env.company
        cls.company_b = env["res.company"].create({"name": "Approval B"})
        cls.asker = cls._user("asker")
        cls.lead, cls.boss, cls.chief = cls._user("lead"), cls._user("boss"), cls._user("chief")
        cls.outsider = cls._user("outsider")
        cls.manager = cls._user("manager", "scidecs_approvals.group_approval_manager")
        cls.partner = env["res.partner"].create({"name": "Harbour Trading"})
        cls.other_partner = env["res.partner"].create({"name": "Hill Trading"})

    @classmethod
    def _user(cls, name, *groups, companies=None):
        wanted = ["base.group_user", "base.group_partner_manager", *groups]
        for group in ("sales_team.group_sale_manager", "purchase.group_purchase_manager", "stock.group_stock_manager",
                      "account.group_account_manager"):
            if name in ("asker", "boss") and cls.env.ref(group, raise_if_not_found=False):
                wanted.append(group)
        companies = companies or cls.company_a | cls.company_b
        return cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": name.title(), "login": "approval_%s" % name, "password": "approval_%s" % name,
            "email": "%s@example.com" % name, "company_id": companies[0].id, "company_ids": [Command.set(companies.ids)],
            OWN_GROUPS_FIELD: [Command.set([cls.env.ref(group).id for group in wanted])]})

    @classmethod
    def _action(cls, model, kind, name):
        """A button by its method, or a status as ``state=sale``."""
        actions = cls.env["approval.flow.action"]._sync(cls.env["ir.model"]._get(model))
        if kind == "button":
            found = actions.filtered(lambda a: a.kind == "button" and a.method == name)
        else:
            field, value = name.split("=")
            found = actions.filtered(lambda a: a.kind == "status" and a.field_name == field and a.value == value)
        if not found and kind == "button":  # on no screen, but any public method can be held
            found = actions.create({"model_id": cls.env["ir.model"]._get(model).id, "kind": "button", "name": "Archive",
                                    "method": name, "field_name": "", "value": ""})
        assert found, "%s %s not found on %s" % (kind, name, model)
        return found

    @classmethod
    def _step(cls, *users, **vals):
        return Command.create(dict({"name": "Step", "user_ids": [Command.set([user.id for user in users])]}, **vals))

    @classmethod
    def _rule(cls, model, steps, button=None, statuses=(), amount=None, watch=(), **vals):
        Fields, ir_model = cls.env["ir.model.fields"], cls.env["ir.model"]._get(model)
        return cls.Rule.create(dict({
            "name": "Test rule", "model_id": ir_model.id,
            "button_id": cls._action(model, "button", button).id if button else False,
            "status_ids": [Command.set([cls._action(model, "status", status).id for status in statuses])],
            "amount_field_id": Fields._get(model, amount).id if amount else False,
            "watch_field_ids": [Command.set([Fields._get(model, name).id for name in watch])],
            "currency_id": cls.company_a.currency_id.id, "step_ids": steps}, **vals))

    def setUp(self):
        super().setUp()
        # Odoo checks after each test that the document classes are as they were
        self.Rule._register_hook()
        self.addCleanup(self.Rule._unregister_hook)

    def _pending(self, doc):
        return self.Request.search([("res_model", "=", doc._name), ("res_id", "=", doc.id), ("state", "=", "pending")])

    def _ask(self, doc, user=None):
        self.Rule.with_user(user or self.asker).ask(doc._name, doc.id)
        return self._pending(doc)

    def _status(self, doc, user):
        return self.Rule.with_user(user).document_status(doc._name, doc.id)

    def _rpc(self, model, method, args=(), kwargs=None, button=False):
        """A call from the browser; returns ``(result, error text)``."""
        url = "/web/dataset/call_button" if button else "/web/dataset/call_kw"
        response = self.url_open(url, data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "call", "params": {
            "model": model, "method": method, "args": list(args), "kwargs": dict(kwargs or {}, context={})}}),
            headers={"Content-Type": "application/json"})
        body = response.json()
        error = body.get("error")
        return body.get("result"), error and (error.get("data") or {}).get("message", "error")
