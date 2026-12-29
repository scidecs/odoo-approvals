# -*- coding: utf-8 -*-
"""Rules, their steps, and the check that holds a document until it is approved."""
import ast
import collections
import contextvars
import functools
import hashlib
import json
import logging

from odoo import SUPERUSER_ID, api, fields, models, tools
from odoo.exceptions import UserError, ValidationError

from .compat import CHECK_ICON, USER_GROUPS_FIELD, check_access, clicked_button, ormcache, person_in_request, registry_changed

_logger = logging.getLogger(__name__)

# Records Odoo itself runs on. Holding them could lock everybody out.
TECHNICAL = ("ir.", "approval.flow.", "mail.", "bus.", "base.", "base_import.", "res.users", "res.groups", "res.config",
             "res.lang", "res.company", "digest.", "iap.", "web_", "web.", "discuss.", "auth_", "scidecs.")
LINE_TYPES = ("float", "monetary", "integer", "many2one", "boolean", "selection", "char", "text")
CANCELLED = ("cancel", "canceled", "cancelled")
# A change to one of these writes the gates again and tells the other workers
STRUCTURE = {"active", "sequence", "model_id", "button_id", "status_ids"}

# Documents whose button was let through and is running now. Odoo may adjust them on the way, for example a
# discount line or an untrusted bank account, before it writes the status. Only this file can fill it.
_running = contextvars.ContextVar("scidecs_approvals_running", default=frozenset())

Held = collections.namedtuple("Held", "doc rule steps")


def is_technical(model_name):
    return model_name.startswith(TECHNICAL)


def read_domain(text):
    """The conditions typed in a rule, as a list. Only plain values, never code."""
    domain = ast.literal_eval((text or "").strip() or "[]")
    if not isinstance(domain, (list, tuple)):
        raise ValueError("not a list of conditions")
    return list(domain)


def make_gate(name, origin):
    """The method behind a button, with the approval check in front of it."""
    @functools.wraps(origin)
    def gate(self, *args, **kwargs):
        Rule = self.env["approval.flow.rule"]
        held, passed = Rule._at_button(self, name)
        token = _running.set(_running.get() | {(self._name, res_id) for res_id in passed})
        try:
            return press(self, held, *args, **kwargs)
        finally:
            _running.reset(token)

    def press(self, held, *args, **kwargs):
        Rule = self.env["approval.flow.rule"]
        if not held:
            return origin(self, *args, **kwargs)
        check_access(self, "write")  # before anything about the document is told; whoever asks will also finish it
        if not clicked_button(self, name):
            raise UserError(Rule._refusal(held))
        # A person pressed the button: send what needs approval, go on with the rest.
        requests = [Rule._ask_for(item) for item in held]
        rest = self - self.browse([item.doc.id for item in held])
        result = origin(rest, *args, **kwargs) if rest else None
        if isinstance(result, dict) and result.get("type"):
            return result
        return Rule._sent_notice(requests)
    gate._scidecs_approval_gate = True
    gate._readonly = False
    return gate


class ApprovalFlowRule(models.Model):
    _name = "approval.flow.rule"
    _description = "Document Approvals: rule"
    _order = "sequence, id"

    name = fields.Char(required=True, help="For example: Purchase orders from 50,000.")
    active = fields.Boolean(default=True)
    sequence = fields.Integer(default=10, help="If several rules fit a document, only the first one counts.")
    model_id = fields.Many2one("ir.model", string="Document Type", required=True, ondelete="cascade")
    model_name = fields.Char(related="model_id.model", string="Technical Name", store=True, index=True)
    available_model_ids = fields.Many2many("ir.model", compute="_compute_available_model_ids")
    company_id = fields.Many2one("res.company", string="Only in Company", help="Empty: the rule holds in every company.")
    currency_id = fields.Many2one("res.currency", string="Currency of the Limits", required=True,
                                  default=lambda self: self.env.company.currency_id,
                                  help="A document in another currency is converted at today's rate before it is compared.")
    domain = fields.Char(string="Only When", default="[]", help="Leave empty to include every document of this type.")
    button_id = fields.Many2one("approval.flow.action", string="Hold at Button", ondelete="set null",
                                domain="[('model_id', '=', model_id), ('kind', '=', 'button')]",
                                help="Pressing this button sends the document for approval instead.")
    status_ids = fields.Many2many("approval.flow.action", "approval_flow_rule_status_rel", "rule_id", "action_id",
                                  string="Hold before Status",
                                  domain="[('model_id', '=', model_id), ('kind', '=', 'status')]",
                                  help="Nobody can bring an unapproved document into one of these statuses, also not by import or API.")
    amount_field_id = fields.Many2one("ir.model.fields", string="Amount", ondelete="set null",
                                      domain="[('model_id', '=', model_id), ('ttype', 'in', ('monetary', 'float', 'integer')), ('store', '=', True)]",
                                      help="The amount the steps are compared with. Without it, every step applies.")
    watch_field_ids = fields.Many2many("ir.model.fields", "approval_flow_rule_watch_rel", "rule_id", "field_id",
                                       string="Ask Again If These Change",
                                       domain="[('model_id', '=', model_id), ('store', '=', True)]",
                                       help="The amount is always watched. If one of these fields changes, an earlier approval no longer counts.")
    step_ids = fields.One2many("approval.flow.step", "rule_id", string="Steps", copy=True)
    auto_run = fields.Boolean(string="Finish After Approval", default=True,
                              help="After the last approval the app presses the button in the requester's name.")
    allow_self = fields.Boolean(string="People May Approve Their Own Requests")
    include_automatic = fields.Boolean(string="Also Hold Automatic and Customer Steps",
                                       help="Scheduled jobs, online payments and signatures by a customer are free unless you switch this on. "
                                            "They can't ask for approval, so they fail until somebody approves the document.")
    hint = fields.Text(string="Note for the Requester", help="Shown when a document is held. For example what to attach.")
    request_count = fields.Integer(compute="_compute_request_count", string="Requests")

    # ------------------------------------------------------------------ form
    @api.depends_context("uid")
    def _compute_available_model_ids(self):
        models_ = self.env["ir.model"].sudo().search([("transient", "=", False)])
        allowed = models_.filtered(lambda m: m.model in self.env and not is_technical(m.model)
                                   and self.env[m.model]._auto and not self.env[m.model]._abstract)
        self.available_model_ids = allowed

    def _compute_request_count(self):
        Request = self.env["approval.flow.request"]
        for rule in self:
            rule.request_count = Request.search_count([("rule_id", "=", rule.id)]) if rule.id else 0

    @api.onchange("model_id")
    def _onchange_model_id(self):
        self.button_id = self.status_ids = self.amount_field_id = self.watch_field_ids = False
        self.domain = "[]"
        if not self.model_id or self.model_id.model not in self.env or is_technical(self.model_id.model):
            return
        self.env["approval.flow.action"]._sync(self.model_id)
        preset = self.env["approval.flow.setup"]._preset_values(self.model_id)
        self.update({name: value for name, value in preset.items() if name in ("button_id", "status_ids", "amount_field_id", "watch_field_ids")})

    @api.constrains("model_id", "domain", "button_id", "status_ids", "amount_field_id", "watch_field_ids")
    def _check_rule(self):
        for rule in self:
            model = rule.model_id
            if model.model not in self.env or is_technical(model.model) or model.transient:
                raise ValidationError(self.env._("Choose a business document. %s is a record Odoo itself runs on.", model.name))
            parts = rule.button_id | rule.status_ids
            if any(part.model_id != model for part in parts) or any(
                    field.model_id != model for field in rule.amount_field_id | rule.watch_field_ids):
                raise ValidationError(self.env._("The buttons, statuses and fields must belong to the chosen document type."))
            if rule.button_id.kind == "status" or any(status.kind != "status" for status in rule.status_ids):
                raise ValidationError(self.env._("Choose a button under Hold at Button and statuses under Hold before Status."))
            if not rule.button_id and not any(not status.calculated for status in rule.status_ids):
                raise ValidationError(self.env._(
                    "Choose the button to hold. Odoo works out the chosen statuses itself, so they can't be held on their own."))
            rule._check_domain(rule.domain)

    def _check_domain(self, text):
        try:
            self.env[self.model_id.model].sudo().search(read_domain(text), limit=1)
        except Exception as err:
            raise ValidationError(self.env._("The condition can't be read: %s", err)) from err

    @api.constrains("step_ids", "active")
    def _check_steps(self):
        for rule in self:
            if rule.active and not rule.step_ids:
                raise ValidationError(self.env._("Add at least one approval step."))

    @api.model
    def _get_view(self, view_id=None, view_type="form", **options):
        arch, view = super()._get_view(view_id, view_type, **options)
        for button in arch.xpath("//button[@name='action_requests']"):
            button.set("icon", CHECK_ICON)
        return arch, view

    @api.model
    def _set_activity_icon(self):
        self.env.ref("scidecs_approvals.activity_type_approval").icon = CHECK_ICON

    def action_requests(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("scidecs_approvals.action_approval_request_all")
        action.update({"domain": [("rule_id", "=", self.id)], "context": {}})
        return action

    # ------------------------------------------------------------------ keep the gates in step with the rules
    @api.model_create_multi
    def create(self, vals_list):
        rules = super().create(vals_list)
        rules._gates_changed()
        return rules

    def write(self, vals):
        result = super().write(vals)
        if vals.get("active") is False:
            self._drop_waiting(self.env._("The rule was switched off."))
        if STRUCTURE & set(vals):
            self._gates_changed()
        return result

    def unlink(self):
        self._drop_waiting(self.env._("The rule was deleted."))
        result = super().unlink()
        self._gates_changed()
        return result

    def _drop_waiting(self, reason):
        self.env["approval.flow.request"].sudo().search([("rule_id", "in", self.ids), ("state", "=", "pending")])._cancel(reason)

    def _gates_changed(self):
        if not self.env.registry.ready:
            return
        self.env.flush_all()
        registry_changed(self.env)
        self._unregister_hook()
        self._register_hook()

    def _register_hook(self):
        super()._register_hook()
        if not self._tables_exist():
            return
        for model_name, gate in self._gates().items():
            if model_name not in self.env.registry:
                continue
            cls = self.env.registry[model_name]
            for name in gate["buttons"]:
                origin = getattr(cls, name, None)
                if callable(origin) and not hasattr(origin, "_scidecs_approval_gate"):
                    setattr(cls, name, make_gate(name, origin))

    def _unregister_hook(self):
        super()._unregister_hook()
        for cls in self.env.registry.models.values():
            for name in [key for key, value in vars(cls).items() if hasattr(value, "_scidecs_approval_gate")]:
                delattr(cls, name)

    @api.model
    def _tables_exist(self):
        return tools.sql.table_exists(self.env.cr, "approval_flow_rule_status_rel") and tools.sql.table_exists(
            self.env.cr, "approval_flow_action")

    @api.model
    @ormcache()
    def _gates(self):
        """``{model: {"buttons": {method: rule ids}, "statuses": {field: {value: rule ids}}}}`` of the active rules."""
        if not self._tables_exist():  # while the app is being removed
            return {}
        gates = {}
        for rule in self.sudo().with_context(active_test=True).search([]):
            gate = gates.setdefault(rule.model_id.model, {"buttons": {}, "statuses": {}, "rules": ()})
            gate["rules"] += (rule.id,)
            if rule.button_id.method:
                gate["buttons"][rule.button_id.method] = gate["buttons"].get(rule.button_id.method, ()) + (rule.id,)
            for status in rule.status_ids:
                values = gate["statuses"].setdefault(status.field_name, {})
                values[status.value] = values.get(status.value, ()) + (rule.id,)
        return gates

    @api.model
    def _gate(self, model_name):
        if not self.env.registry.ready or model_name.startswith("ir."):
            return None
        return self._gates().get(model_name)

    # ------------------------------------------------------------------ does a document need approval?
    def _in_force(self):
        """Rules that hold for whoever is acting now."""
        automatic = (self.env.uid == SUPERUSER_ID or not self.env.user._is_internal()) and not person_in_request()
        return self.filtered("include_automatic") if automatic else self

    def _company_of(self, doc):
        field = doc._fields.get("company_id")
        company = doc.company_id if field and field.type == "many2one" and field.comodel_name == "res.company" else None
        return company or self.company_id or self.env.company

    def _fits(self, doc):
        self.ensure_one()
        if self.company_id and self._company_of(doc) != self.company_id:
            return False
        return bool(doc.filtered_domain(read_domain(self.domain)))

    def _doc_amount(self, doc):
        """``(amount on the document, its currency, the same in the currency of the limits)``"""
        self.ensure_one()
        field = doc._fields.get(self.amount_field_id.name or "")
        if not field:
            return 0.0, self.currency_id, 0.0
        amount, currency = doc[field.name], self.currency_id
        name = field.get_currency_field(doc) if field.type == "monetary" else None
        if not name and "currency_id" in doc._fields and doc._fields["currency_id"].comodel_name == "res.currency":
            name = "currency_id"
        if name and doc[name]:
            currency = doc[name]
        compare = amount
        if currency != self.currency_id:
            compare = currency._convert(amount, self.currency_id, self._company_of(doc), fields.Date.context_today(self))
        return amount, currency, abs(compare)  # a refund of 9,000 needs the same people as an invoice of 9,000

    def _steps_for(self, doc):
        self.ensure_one()
        amount = self._doc_amount(doc)[2] if self.amount_field_id else None
        return self.step_ids.filtered(lambda step: step._applies(doc, amount))

    @api.model
    def _pick(self, rules, doc):
        """The first rule that fits ``doc``, and its steps."""
        for rule in rules:
            if rule._fits(doc):
                return Held(doc, rule, rule._steps_for(doc))
        return None

    def _snapshot(self, doc):
        """What was approved, as text that can be compared later, read the same way whoever is acting."""
        self.ensure_one()
        doc = doc.with_company(self._company_of(doc)).with_context(lang="en_US", bin_size=False)
        watched = (self.amount_field_id | self.watch_field_ids).sorted("name")
        values = {field.name: self._plain(doc, field.name) for field in watched if field.name in doc._fields}
        values["#cancelled"] = self._is_cancelled(doc)
        if self.amount_field_id:
            values["#currency"] = self._doc_amount(doc)[1].id
        return json.dumps(values, sort_keys=True)

    def _is_cancelled(self, doc):
        """Not for a rule that holds the cancelling itself."""
        self.ensure_one()
        return "state" in doc._fields and doc.state in CANCELLED and not any(s.value in CANCELLED for s in self.status_ids)

    @api.model
    def _plain(self, record, name):
        field, value = record._fields[name], record[name]
        if field.type in ("float", "monetary"):
            return round(value, 6)
        if field.type == "many2one":
            return value.id
        if field.type in ("one2many", "many2many"):
            if field.type == "many2many":
                return sorted(value.ids)
            inner = [n for n, f in value._fields.items() if f.store and f.type in LINE_TYPES and not f.readonly
                     and n not in ("sequence", field.inverse_name, "write_uid", "create_uid")]
            return [[line.id] + [self._plain(line, n) for n in sorted(inner)] for line in value.sorted("id")]
        if field.type == "binary":
            return hashlib.sha256(value if isinstance(value, bytes) else str(value or "").encode()).hexdigest()
        return str(value or "")

    def _changes(self, doc, snapshot):
        """Labels of the watched fields that differ from ``snapshot``."""
        self.ensure_one()
        before, now = json.loads(snapshot or "{}"), json.loads(self._snapshot(doc))
        special = {"#cancelled": self.env._("Cancelled"), "#currency": self.env._("Currency")}
        return [special.get(name) or doc._fields[name]._description_string(self.env) for name in now
                if name in before and before[name] != now[name]]

    def _approved(self, doc):
        """The approval that still counts for ``doc``, if any."""
        self.ensure_one()
        last = self.env["approval.flow.request"].sudo().search(
            [("res_model", "=", doc._name), ("res_id", "=", doc.id), ("rule_id", "=", self.id), ("state", "=", "approved")],
            order="id desc", limit=1)
        return last if last and not self._changes(doc, last.snapshot) else last.browse()

    @api.model
    def _held(self, docs, gate, rule_ids):
        """The documents that may not go on yet, and the ids of those that may. ``rule_ids`` hold this button or status; the first rule that
        fits a document is the only one that counts for it, also when it holds something else."""
        rules = self.sudo().browse(gate["rules"])._in_force()
        held, passed = [], []
        for doc in docs.sudo() if rules else ():
            item = self._pick(rules, doc) if doc.id else None
            if not item or item.rule.id not in rule_ids:
                continue
            if item.steps and not item.rule._approved(doc):
                held.append(item)
            else:
                passed.append(doc.id)
        return held, passed

    @api.model
    def _at_button(self, docs, method):
        gate = self._gate(docs._name)
        rule_ids = gate and gate["buttons"].get(method)
        return self._held(docs, gate, rule_ids) if rule_ids else ([], [])

    # ------------------------------------------------------------------ status changes
    @api.model
    def _check_before_write(self, docs, vals, gate):
        """Stop ``docs`` that would reach a held status unapproved. Returns the ones to look at again afterwards."""
        moving, held = [], []
        rules = self.sudo().browse(gate["rules"])._in_force()
        for name, values in gate["statuses"].items():
            if name not in vals or not rules:
                continue
            value = vals[name]
            rule_ids = values.get(str(value.id if isinstance(value, models.BaseModel) else value))
            for doc in docs.sudo() if rule_ids else ():
                if (doc._name, doc.id) in _running.get():
                    continue
                # From one held status to the next, such as Paid after In Process, nothing new is decided.
                passed = [rule.id for rule in rules if any(status._reached(doc) for status in rule.status_ids)]
                holding = [rule_id for rule_id in rule_ids if rule_id not in passed]
                item = self._pick(rules, doc)
                before = item.rule if item and item.rule.id in holding else rules.browse()  # with full rights, like the others
                if before and item.steps and not before._approved(doc):
                    held.append(item)
                moving.append((doc, rules, holding, before))
        if held:
            check_access(docs, "write")  # before anything about the document is told
            raise UserError(self._refusal(held))
        return moving

    @api.model
    def _check_after_write(self, moving):
        """The rule that held before the change, and the one that fits what was saved, must both be satisfied."""
        held = []
        for doc, rules, holding, before in moving:
            now = self._pick(rules, doc)
            for rule in before | (now.rule if now and now.rule.id in holding else before):
                steps = rule._steps_for(doc)
                if steps and not rule._approved(doc):
                    held.append(Held(doc, rule, steps))
        if held:
            raise UserError(self._refusal(held))

    @api.model
    def _check_created(self, docs, gate):
        held = []
        for name, values in gate["statuses"].items():
            for doc in docs.sudo():
                value = doc[name]
                rule_ids = values.get(str(value.id if isinstance(value, models.BaseModel) else value))
                if rule_ids:
                    held += self._held(doc, gate, rule_ids)[0]
        if held:
            raise UserError(self._refusal(held) + "\n" + self.env._("Save it in an earlier status first."))

    # ------------------------------------------------------------------ asking
    @api.model
    def _refusal(self, held):
        """Why these documents can't go on, for a call that can't ask for approval itself."""
        lines = []
        for item in held[:10]:
            waiting = self.env["approval.flow.request"]._waiting_for(item.doc, item.rule)
            if waiting:
                lines.append(self.env._("%(document)s is waiting for approval by %(people)s.",
                                        document=item.doc.display_name, people=waiting._people_text()))
            else:
                lines.append(self.env._("%(document)s needs approval first (%(rule)s). Open it and press Ask for Approval.",
                                        document=item.doc.display_name or item.doc._description, rule=item.rule.name))
        lines += {item.rule.hint for item in held if item.rule.hint}
        return "\n".join(lines)

    @api.model
    def _ask_for(self, item):
        """Send one held document for approval, or return the request that is already waiting."""
        Request = self.env["approval.flow.request"]
        return Request._waiting_for(item.doc, item.rule) or Request._submit(item, self.env.user)

    @api.model
    def _sent_notice(self, requests):
        if len(requests) == 1:
            message = self.env._("%(document)s waits for approval by %(people)s.",
                                 document=requests[0].name, people=requests[0]._people_text())
        else:
            message = self.env._("%s documents wait for approval.", len(requests))
        hints = {request.rule_id.hint for request in requests if request.rule_id.hint}
        return self._notice(self.env._("Sent for approval"), " ".join([message, *hints]), "info")

    @api.model
    def _notice(self, title, message, kind="success"):
        return {"type": "ir.actions.client", "tag": "display_notification", "params": {
            "title": title, "message": message, "type": kind, "sticky": False,
            "next": {"type": "ir.actions.act_window_close"}}}

    # ------------------------------------------------------------------ the band on a document
    @api.model
    def _document(self, model_name, res_id):
        """The document, after checking that this user may read it."""
        if not isinstance(model_name, str) or not isinstance(res_id, int) or not self._gate(model_name):
            return None
        doc = self.env[model_name].browse(res_id).exists()
        if doc:
            check_access(doc, "read")
        return doc

    @api.model
    def document_status(self, model_name, res_id):
        """What the band on a form shows. ``False`` hides it."""
        doc = self._document(model_name, res_id)
        if not doc or not self.env.user._is_internal():
            return False
        Request = self.env["approval.flow.request"].sudo()
        doc = doc.sudo()
        last = Request.search([("res_model", "=", model_name), ("res_id", "=", res_id), ("state", "!=", "cancelled")],
                              order="id desc", limit=1)
        if last.state == "pending":
            return last._band()
        item = self._pick(self.sudo().browse(self._gate(model_name)["rules"]), doc)
        passed = item and any(status._reached(doc) for status in item.rule.status_ids)
        closed = "state" in doc._fields and doc.state in CANCELLED + ("done",)
        if last.state == "approved" and (passed or closed or last.rule_id == item.rule if item else True):
            changed = last.rule_id._changes(doc, last.snapshot) if last.rule_id and not passed and not closed else []
            if not changed:
                return last._band()
        if not item or not item.steps or passed or closed:
            return last._band() if last.state == "refused" and not passed else False
        band = {
            "state": "needed", "request_id": False, "rule_id": item.rule.id, "hint": item.rule.hint or "",
            "button": item.rule.button_id.name or "", "can_ask": True, "changed": [], "refused": False,
            "steps": [{"id": step.id, "name": step.name, "people": step._people_preview(doc, self.env.user), "state": "waiting"}
                      for step in item.steps],
        }
        if last.state == "refused":
            band["refused"] = {"by": last._refusal_text(), "reason": last.refuse_reason or ""}
        elif last.state == "approved":
            band["changed"] = last.rule_id._changes(doc, last.snapshot)
        return band

    @api.model
    def ask(self, model_name, res_id):
        """The Ask for Approval button on the band."""
        doc = self._document(model_name, res_id)
        if not doc:
            raise UserError(self.env._("This document needs no approval."))
        if not self.env.user._is_internal():
            raise UserError(self.env._("Only employees can ask for approval."))
        check_access(doc, "write")  # whoever asks will also finish the document
        item = self._pick(self.sudo().browse(self._gate(model_name)["rules"]), doc.sudo())
        if (not item or not item.steps or item.rule._approved(item.doc) or item.rule._is_cancelled(item.doc)
                or any(status._reached(item.doc) for status in item.rule.status_ids)):
            raise UserError(self.env._("This document needs no approval."))
        return self._sent_notice([self._ask_for(item)])


class ApprovalFlowStep(models.Model):
    _name = "approval.flow.step"
    _description = "Document Approvals: step of a rule"
    _order = "sequence, id"

    rule_id = fields.Many2one("approval.flow.rule", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(string="Step", required=True, default=lambda self: self.env._("Approval"))
    currency_id = fields.Many2one(related="rule_id.currency_id")
    model_id = fields.Many2one(related="rule_id.model_id")
    model_name = fields.Char(related="rule_id.model_id.model", string="Model Name")
    amount_from = fields.Monetary(string="From Amount", help="0 means always.")
    domain = fields.Char(string="Only When", default="[]")
    kind = fields.Selection([
        ("users", "Chosen people"),
        ("group", "A group"),
        ("field", "Person named on the document"),
        ("manager", "Requester's manager"),
    ], string="Who", required=True, default="users")
    user_ids = fields.Many2many("res.users", "approval_flow_step_user_rel", "step_id", "user_id", string="People",
                                domain=[("share", "=", False)])
    group_id = fields.Many2one("res.groups", string="Group", ondelete="restrict")
    field_id = fields.Many2one("ir.model.fields", string="Field", ondelete="cascade",
                               domain="[('model_id', '=', model_id), ('relation', '=', 'res.users'), ('ttype', 'in', ('many2one', 'many2many'))]")
    need = fields.Selection([("any", "Any one of them"), ("all", "All of them"), ("count", "At least")],
                            string="How Many", required=True, default="any")
    need_count = fields.Integer(string="Number", default=2)
    remind_days = fields.Integer(string="Also Ask After (Days)", help="0 means never.")
    remind_user_id = fields.Many2one("res.users", string="Also Ask", domain=[("share", "=", False)],
                                     help="May decide in place of the people who have not answered in time.")
    summary = fields.Char(string="Who Approves", compute="_compute_summary")

    @api.depends("kind", "user_ids", "group_id", "field_id", "need", "need_count")
    def _compute_summary(self):
        for step in self:
            if step.kind == "users":
                who = ", ".join(step.user_ids.mapped("name"))
            elif step.kind == "group":
                who = step.group_id.sudo().display_name or ""
            elif step.kind == "field":
                who = step.field_id.sudo().field_description or ""
            else:
                who = self.env._("Requester's manager")
            if step.need == "all":
                who = self.env._("All of: %s", who)
            elif step.need == "count":
                who = self.env._("%(number)s of: %(people)s", number=step.need_count, people=who)
            step.summary = who

    @api.constrains("kind", "user_ids", "group_id", "field_id", "need", "need_count", "domain", "amount_from", "remind_days", "remind_user_id")
    def _check_step(self):
        for step in self:
            missing = {"users": not step.user_ids, "group": not step.group_id, "field": not step.field_id,
                       "manager": "hr.employee" not in self.env}[step.kind]
            if missing:
                raise ValidationError(
                    self.env._("The step %s needs the Employees app to find the requester's manager.", step.name)
                    if step.kind == "manager" else self.env._("Choose who approves in the step %s.", step.name))
            if step.kind == "field" and (step.field_id.model_id != step.rule_id.model_id or step.field_id.relation != "res.users"):
                raise ValidationError(self.env._("The person field of the step %s must belong to the document type.", step.name))
            if step.need == "count" and (step.need_count < 1 or step.kind == "users" and step.need_count > len(step.user_ids)):
                raise ValidationError(self.env._("The step %s asks for more people than it names.", step.name))
            if step.amount_from < 0 or step.remind_days < 0:
                raise ValidationError(self.env._("Amounts and days in the step %s can't be negative.", step.name))
            if step.remind_days and not step.remind_user_id:
                raise ValidationError(self.env._("Choose who is also asked in the step %s.", step.name))
            step.rule_id._check_domain(step.domain)

    def _applies(self, doc, amount):
        self.ensure_one()
        if amount is not None and self.currency_id.compare_amounts(amount, self.amount_from) < 0:
            return False
        return bool(doc.filtered_domain(read_domain(self.domain)))

    def _approvers(self, doc, requester):
        """People who can approve ``doc`` in this step: active employees who may work in its company."""
        self.ensure_one()
        step, Users = self.sudo(), self.env["res.users"].sudo()
        company = step.rule_id._company_of(doc)
        if step.kind == "users":
            users = step.user_ids
        elif step.kind == "group":
            users = Users.search([(USER_GROUPS_FIELD, "in", step.group_id.ids), ("share", "=", False)])
        elif step.kind == "field":
            users = doc.sudo()[step.field_id.name] if step.field_id.name in doc._fields else Users
        else:
            users = requester.sudo().with_company(company).employee_id.parent_id.user_id if "hr.employee" in self.env else Users
        users = users.filtered(lambda u: u.active and not u.share and u.id != SUPERUSER_ID and company in u.company_ids)
        return users if step.rule_id.allow_self else users - requester

    def _people_preview(self, doc, requester):
        users = self._approvers(doc, requester)
        return self.env["approval.flow.request"]._names(users) if users else self.env._("nobody yet")
