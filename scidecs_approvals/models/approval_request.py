# -*- coding: utf-8 -*-
"""One request per document and rule, its steps and every answer.

Nobody has write access to these records. All changes go through the methods below, which check who is asking
and then use ``sudo()``.
"""
import logging

import psycopg2

from odoo import api, fields, models
from odoo.exceptions import AccessError, RedirectWarning, UserError

from .compat import AVERAGE, check_access

_logger = logging.getLogger(__name__)

ACTIVITY = "scidecs_approvals.activity_type_approval"


class ApprovalFlowRequest(models.Model):
    _name = "approval.flow.request"
    _description = "Approval Request"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"
    _mail_post_access = "read"

    name = fields.Char(string="Document", required=True, readonly=True)
    res_model = fields.Char(string="Document Model", required=True, readonly=True, index=True)
    res_id = fields.Many2oneReference(string="Document ID", model_field="res_model", required=True, readonly=True, index=True)
    document_type = fields.Char(readonly=True)
    rule_id = fields.Many2one("approval.flow.rule", string="Rule Set-up", ondelete="set null", readonly=True, index=True,
                              groups="scidecs_approvals.group_approval_manager")
    rule_name = fields.Char(string="Rule", readonly=True)
    step_label = fields.Char(string="Held Step", readonly=True, help="The button or status the document is waiting for.")
    requester_id = fields.Many2one("res.users", string="Requested by", required=True, readonly=True, index=True)
    company_id = fields.Many2one("res.company", readonly=True, index=True)
    partner_name = fields.Char(string="Customer or Vendor", readonly=True)
    amount = fields.Monetary(readonly=True)
    has_amount = fields.Boolean(readonly=True)
    currency_id = fields.Many2one("res.currency", readonly=True)
    snapshot = fields.Text(readonly=True, groups="base.group_system")
    state = fields.Selection([("pending", "Waiting"), ("approved", "Approved"), ("refused", "Refused"), ("cancelled", "Withdrawn")],
                             string="Status", default="pending", required=True, readonly=True, index=True, tracking=True)
    result = fields.Selection([("done", "Finished"), ("todo", "Requester must finish"), ("failed", "Could not be finished")],
                              string="After Approval", readonly=True, help="What happened to the document after the approval.")
    refuse_reason = fields.Text(string="Reason", readonly=True)
    date_done = fields.Datetime(string="Decided on", readonly=True)
    hours = fields.Float(string="Hours to Decide", readonly=True, **AVERAGE)
    last_answer = fields.Datetime(readonly=True)
    step_ids = fields.One2many("approval.flow.request.step", "request_id", string="Steps", readonly=True)
    decision_ids = fields.One2many("approval.flow.decision", "request_id", string="Answers", readonly=True)
    current_step_id = fields.Many2one("approval.flow.request.step", string="Current Step", readonly=True, ondelete="set null")
    waiting_user_ids = fields.Many2many("res.users", "approval_flow_request_waiting_rel", "request_id", "user_id",
                                        string="Waiting for", readonly=True)
    participant_ids = fields.Many2many("res.users", "approval_flow_request_participant_rel", "request_id", "user_id",
                                       string="People Involved", readonly=True)
    can_decide = fields.Boolean(compute="_compute_rights")
    can_withdraw = fields.Boolean(compute="_compute_rights")
    can_hand_over = fields.Boolean(compute="_compute_rights")

    def init(self):
        # Two clicks at the same moment must not make two requests
        self.env.cr.execute("CREATE UNIQUE INDEX IF NOT EXISTS approval_flow_request_one_waiting "
                            "ON approval_flow_request (res_model, res_id, rule_id) WHERE state = 'pending'")

    @api.depends_context("uid")
    @api.depends("state", "waiting_user_ids", "requester_id")
    def _compute_rights(self):
        user = self.env.user
        manager = user.has_group("scidecs_approvals.group_approval_manager")
        for request in self:
            pending = request.state == "pending"
            decides = pending and bool(request.sudo().current_step_id._seats(user))
            request.can_decide = decides
            request.can_withdraw = pending and (request.requester_id == user or manager)
            request.can_hand_over = pending and (manager or user in request.sudo().current_step_id._undecided())

    # ------------------------------------------------------------------ text
    @api.model
    def _names(self, users, limit=3):
        names = users.sudo().mapped("name")
        text = ", ".join(names[:limit])
        return text if len(names) <= limit else self.env._("%(names)s and %(number)s more", names=text, number=len(names) - limit)

    def _people_text(self):
        self.ensure_one()
        return self._names(self.sudo().current_step_id._undecided())

    def _refusal_text(self):
        self.ensure_one()
        answer = self.sudo().decision_ids.filtered(lambda d: d.decision == "refused")[:1]
        return answer.user_id.name or ""

    def _band(self):
        """What the form of the document shows about this request."""
        self.ensure_one()
        request, user = self.sudo(), self.env.user
        involved = user in request.participant_ids or user.has_group("scidecs_approvals.group_approval_manager")
        rights = {name: involved and request[name] for name in ("can_decide", "can_withdraw", "can_hand_over")}
        steps = []
        for step in request.step_ids:
            answers = step.decision_ids
            steps.append({"id": step.id, "name": step.name, "state": step.state,
                          "people": self._names(answers.user_id if step.state in ("approved", "refused") else step.approver_ids)})
        return dict(rights, state=request.state, request_id=request.id if involved else False, rule_id=request.rule_id.id,
                    requester=request.requester_id.name, steps=steps, hint="", can_ask=False, changed=[],
                    button=request.step_label or "", result=request.result or "",
                    refused={"by": request._refusal_text(), "reason": request.refuse_reason or ""} if request.state == "refused" else False)

    # ------------------------------------------------------------------ sending
    def _doc(self):
        """The document with full rights, or an empty value when it is gone."""
        self.ensure_one()
        if self.res_model not in self.env:
            return None
        return self.env[self.res_model].sudo().browse(self.res_id).exists() or None

    @api.model
    def _waiting_for(self, doc, rule):
        return self.sudo().search([("res_model", "=", doc._name), ("res_id", "=", doc.id), ("rule_id", "=", rule.id),
                                   ("state", "=", "pending")], limit=1)

    @api.model
    def _submit(self, item, requester):
        """Create the request for one held document and ask the first people."""
        doc, rule = item.doc.sudo(), item.rule.sudo()
        steps = []
        for step in item.steps:
            users = step._approvers(doc, requester)
            if not users or step.need == "count" and len(users) < step.need_count:
                raise UserError(self.env._(
                    "Nobody can approve the step \"%(step)s\" of the rule \"%(rule)s\" for %(document)s. "
                    "People can't approve their own request, and they need access to the company. "
                    "Ask an Approvals administrator to add someone.",
                    step=step.name, rule=rule.name, document=doc.display_name))
            steps.append((0, 0, {
                "sequence": len(steps) + 1, "name": step.name, "need": step.need, "need_count": step.need_count,
                "approver_ids": [(6, 0, users.ids)], "remind_days": step.remind_days, "remind_user_id": step.remind_user_id.id}))
        amount, currency, _compare = rule._doc_amount(doc)
        partner = doc._fields.get("partner_id")
        request = self.sudo().with_context(mail_create_nosubscribe=True, mail_create_nolog=True).create({
            "name": doc.display_name or doc._description, "res_model": doc._name, "res_id": doc.id,
            "document_type": rule.model_id.name, "rule_id": rule.id, "rule_name": rule.name,
            "step_label": (rule.button_id or rule.status_ids[:1]).name, "requester_id": requester.id,
            "company_id": rule._company_of(doc).id,
            "partner_name": doc.partner_id.display_name if partner and partner.comodel_name == "res.partner" else False,
            "amount": amount, "currency_id": currency.id, "has_amount": bool(rule.amount_field_id),
            "snapshot": rule._snapshot(doc), "participant_ids": [(6, 0, requester.ids)], "step_ids": steps})
        request._start(request.step_ids[:1])
        request._log(self.env._("%(user)s asked for approval: %(people)s.", user=requester.name, people=request._people_text()), requester)
        return request

    def _start(self, step):
        step.write({"state": "asked", "asked_on": fields.Datetime.now()})
        self.write({"current_step_id": step.id})
        self._refresh_waiting()

    def _refresh_waiting(self):
        """Work out who can answer now, stand-ins included, and give each of them one to-do."""
        for request in self.sudo():
            step = request.current_step_id if request.state == "pending" else request.current_step_id.browse()
            users = step._deciders() if step else request.waiting_user_ids.browse()
            if request.waiting_user_ids != users:
                request.write({"waiting_user_ids": [(6, 0, users.ids)],
                               "participant_ids": [(4, user.id) for user in users - request.participant_ids]})
            activities = request.activity_ids.filtered(lambda a: a.activity_type_id == self.env.ref(ACTIVITY, raise_if_not_found=False))
            activities.filtered(lambda a: a.user_id not in users).unlink()
            for user in users - activities.exists().user_id:
                request.activity_schedule(ACTIVITY, user_id=user.id, summary=self.env._("Approve %s", request.name),
                                          note=self.env._("Requested by %s", request.requester_id.name))

    def _log(self, text, author=None, notify=None):
        """Write down what happened, on the request and on the document."""
        for request in self.sudo():
            values = {"author_id": author.partner_id.id} if author else {}
            request.message_post(body=text, partner_ids=notify.partner_id.ids if notify else [],
                                 subtype_xmlid="mail.mt_note", **values)
            doc = request._doc()
            if doc is not None and "message_ids" in doc._fields and hasattr(doc, "message_post"):
                doc.message_post(body=text, subtype_xmlid="mail.mt_note", **values)

    # ------------------------------------------------------------------ answering
    def _lock(self):
        """One answer at a time, so two people can't both be counted as the last one."""
        self.env.flush_all()
        self.env.cr.execute("SELECT id FROM approval_flow_request WHERE id IN %s FOR UPDATE", (tuple(self.ids),))
        self.invalidate_recordset()

    def _answer(self, decision, reason=None):
        """Record the current user's answer. Returns a text for the user."""
        self.ensure_one()
        check_access(self, "read")
        user, request = self.env.user, self.sudo()
        request._lock()
        if request.state != "pending":
            raise UserError(self.env._("%s has already been decided.", request.name))
        step = request.current_step_id
        seats = step._seats(user)
        if not seats:
            raise AccessError(self.env._("You are not asked to decide on %s now.", request.name))
        doc = request._doc()
        if doc is None:
            request._cancel(self.env._("The document no longer exists."))
            return self.env._("The document no longer exists.")
        if decision == "approved":
            changed = request.rule_id._changes(doc, request.snapshot)
            if changed and request.rule_id._is_cancelled(doc):
                request._cancel(self.env._("The document was cancelled."))
                return self.env._("%s was cancelled in the meantime, so there is nothing to approve.", request.name)
            if changed:
                return request._send_again(doc, changed)
        now = fields.Datetime.now()
        self.env["approval.flow.decision"].sudo().create([{
            "request_id": request.id, "step_id": step.id, "user_id": user.id, "decision": decision, "reason": reason or False,
            "for_user_id": seat.id if seat != user else False, "date": now} for seat in seats])
        request.last_answer = now
        others = (seats - user).mapped("name")
        who = self.env._("%(user)s, in place of %(others)s", user=user.name, others=", ".join(others)) if others else user.name
        if decision == "refused":
            step.write({"state": "refused", "done_on": now})
            request.refuse_reason = reason
            request._close("refused")
            request._log(self.env._("Refused by %(user)s: %(reason)s", user=who, reason=reason), user, notify=request.requester_id)
            return self.env._("%s was refused.", request.name)
        request._log(self.env._("Approved by %(user)s (%(step)s).", user=who, step=step.name), user)
        if step._complete():
            step.write({"state": "approved", "done_on": now})
            following = request.step_ids.filtered(lambda s: s.state == "waiting")[:1]
            if following:
                request._start(following)
                return self.env._("Approved. Next: %s.", request._people_text())
            request._close("approved")
            return request._finish()
        request._refresh_waiting()
        return self.env._("Approved. Still waiting for %s.", request._people_text())

    def _send_again(self, doc, changed):
        """The document is not what the people were asked about: start over with what it says now."""
        self.ensure_one()
        rule, requester = self.rule_id, self.requester_id
        fields_text = ", ".join(changed)
        self._cancel(self.env._("The document was changed after it was sent: %s.", fields_text))
        if rule._fits(doc):
            item = rule._pick(rule, doc)
            if item.steps:
                self._submit(item, requester)
                return self.env._("%(document)s was changed after it was sent (%(fields)s). It was not approved. "
                                  "It has been sent again, please look at it once more.", document=doc.display_name, fields=fields_text)
        return self.env._("%(document)s was changed after it was sent (%(fields)s) and needs no approval any more. "
                          "The requester can finish it.", document=doc.display_name, fields=fields_text)

    def _close(self, state):
        now = fields.Datetime.now()
        for request in self:
            request.write({"state": state, "date_done": now, "hours": (now - request.create_date).total_seconds() / 3600.0})
        self._refresh_waiting()

    def _cancel(self, reason):
        for request in self.sudo().filtered(lambda r: r.state == "pending"):
            request._close("cancelled")
            request._log(self.env._("Request for approval withdrawn: %s", reason))

    def _finish(self):
        """Everybody agreed: press the button for the requester, with the requester's own rights."""
        self.ensure_one()
        rule, requester = self.rule_id, self.requester_id
        name = self.name
        if not rule.auto_run:
            self.result = "todo"
            self._log(self.env._("%(document)s is approved. %(user)s can now finish it.", document=name, user=requester.name),
                      notify=requester)
            return self.env._("%s is approved.", name)
        companies = [self.company_id.id] + [c for c in requester.company_ids.ids if c != self.company_id.id]
        context = {"lang": requester.lang, "tz": requester.tz, "allowed_company_ids": companies}
        doc = self.env(user=requester.id, su=False, context=context)[self.res_model].browse(self.res_id)
        problem = result = None
        try:
            with self.env.cr.savepoint():
                if rule.button_id:
                    result = getattr(doc, rule.button_id.method)()
                else:
                    status = rule.status_ids.filtered(lambda s: not s.calculated)[:1]
                    doc.write({status.field_name: status._write_value(doc)})
                self.env.flush_all()
        except psycopg2.OperationalError:
            raise  # Odoo tries the whole request again
        except (UserError, RedirectWarning) as err:
            problem = str(err.args[0]) if err.args else str(err)
        except Exception as err:  # another app's button must not undo the approval
            _logger.warning("Document Approvals could not finish %s %s: %s", self.res_model, self.res_id, err, exc_info=True)
            problem = self.env._("a technical error. The server log has the details.")
        reached = not problem and any(status._reached(doc.sudo()) for status in rule.status_ids)
        if problem:
            self.result = "failed"
            text = self.env._("%(document)s is approved, but could not be finished: %(problem)s", document=name, problem=problem)
        elif not reached and (rule.status_ids or isinstance(result, dict)):
            self.result = "todo"
            text = self.env._("%(document)s is approved. %(user)s has to finish it: a question is still open.",
                              document=name, user=requester.name)
        else:
            self.result = "done"
            text = self.env._("%(document)s is approved and finished.", document=name)
        self._log(text, notify=requester)
        return text

    @api.model
    def _document_deleted(self, model_name, ids):
        self.sudo().search([("res_model", "=", model_name), ("res_id", "in", ids), ("state", "=", "pending")])._cancel(
            self.env._("The document was deleted."))

    # ------------------------------------------------------------------ buttons
    def action_approve(self):
        requests = self.filtered(lambda r: r.state == "pending" and r.can_decide) if len(self) > 1 else self
        if not requests:
            raise UserError(self.env._("None of the selected requests waits for you."))
        texts = [request._answer("approved") for request in requests]
        text = texts[0] if len(texts) == 1 else "\n".join(texts[:8])
        return self.env["approval.flow.rule"]._notice(self.env._("Approvals"), text)

    def _wizard(self, kind, title):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": title, "res_model": "approval.flow.answer", "view_mode": "form",
                "views": [(False, "form")], "target": "new", "context": {"default_request_id": self.id, "default_kind": kind}}

    def action_refuse(self):
        return self._wizard("refuse", self.env._("Refuse"))

    def action_hand_over(self):
        return self._wizard("hand_over", self.env._("Hand Over"))

    def action_withdraw(self):
        for request in self:
            check_access(request, "read")
            if not request.can_withdraw:
                raise AccessError(self.env._("Only the requester or an Approvals administrator can withdraw %s.", request.name))
            request._cancel(self.env.user.name)
        return True

    def action_open_document(self):
        self.ensure_one()
        check_access(self, "read")
        if self._doc() is None:
            raise UserError(self.env._("The document no longer exists."))
        return {"type": "ir.actions.act_window", "res_model": self.res_model, "res_id": self.res_id, "view_mode": "form",
                "views": [(False, "form")], "target": "current"}

    def _hand_over(self, from_user, to_user, note):
        self.ensure_one()
        check_access(self, "read")
        user, request = self.env.user, self.sudo()
        request._lock()
        step = request.current_step_id
        if request.state != "pending" or from_user not in step._undecided():
            raise UserError(self.env._("%s is not waiting for this person.", request.name))
        if from_user != user and not user.has_group("scidecs_approvals.group_approval_manager"):
            raise AccessError(self.env._("You can hand over only your own requests."))
        if from_user != user and to_user == user:
            raise AccessError(self.env._("You can't take over a request yourself. Hand it to someone else."))
        if to_user in step.approver_ids:
            raise UserError(self.env._("%s is already asked in this step.", to_user.name))
        if (to_user.share or not to_user.active or request.company_id and request.company_id not in to_user.sudo().company_ids
                or to_user == request.requester_id and not request.rule_id.allow_self):
            raise UserError(self.env._("%s can't approve this request.", to_user.name))
        step.approver_ids = [(3, from_user.id), (4, to_user.id)]
        request._refresh_waiting()
        text = self.env._("Handed over from %(old)s to %(new)s.", old=from_user.name, new=to_user.name)
        request._log("%s %s" % (text, note) if note else text, user)

    # ------------------------------------------------------------------ every hour
    @api.model
    def _cron_follow_up(self):
        """Absences that start or end today, and people who take too long."""
        now = fields.Datetime.now()
        for request in self.sudo().search([("state", "=", "pending")]):
            step = request.current_step_id
            if (step.remind_days and step.remind_user_id and not step.reminded and step.asked_on
                    and (now - step.asked_on).total_seconds() >= step.remind_days * 86400):
                step.reminded = True
                if step._deciders() & step.remind_user_id:
                    request._log(self.env._("No answer for %(days)s days: %(user)s is now also asked.",
                                            days=step.remind_days, user=step.remind_user_id.name))
            request._refresh_waiting()


class ApprovalFlowRequestStep(models.Model):
    _name = "approval.flow.request.step"
    _description = "Approval Request: step"
    _order = "sequence, id"

    request_id = fields.Many2one("approval.flow.request", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="request_id.company_id", store=True)
    sequence = fields.Integer()
    name = fields.Char(string="Step", required=True)
    need = fields.Selection([("any", "Any one of them"), ("all", "All of them"), ("count", "At least")], string="How Many", required=True)
    need_count = fields.Integer(string="Number")
    approver_ids = fields.Many2many("res.users", "approval_flow_request_step_user_rel", "step_id", "user_id", string="People",
                                    context={"active_test": False})  # someone who left can still be replaced
    state = fields.Selection([("waiting", "Later"), ("asked", "Asked"), ("approved", "Approved"), ("refused", "Refused")],
                             string="Status", default="waiting", required=True)
    asked_on = fields.Datetime()
    done_on = fields.Datetime(string="Answered on")
    remind_days = fields.Integer()
    remind_user_id = fields.Many2one("res.users", string="Also Asked Later")
    reminded = fields.Boolean()
    decision_ids = fields.One2many("approval.flow.decision", "step_id")

    def _undecided(self):
        """The people asked who have not answered, by themselves or through a stand-in."""
        return self.approver_ids - self.decision_ids.mapped(lambda d: d.for_user_id or d.user_id)

    def _stand_ins(self, approver):
        """Who may answer in place of ``approver`` today."""
        self.ensure_one()
        users = self.env["approval.flow.absence"].sudo()._stand_ins(approver)
        if self.reminded:
            users |= self.remind_user_id
        request = self.request_id
        return users.filtered(lambda u: u.active and not u.share and (not request.company_id or request.company_id in u.company_ids)
                              and (u != request.requester_id or request.rule_id.allow_self))

    def _seats(self, user):
        """For whom ``user`` answers in this step: a set of people, empty when it is not their turn."""
        none = self.env["res.users"]
        if not self or self.state != "asked" or not user.active:
            return none
        self.ensure_one()
        if user == self.request_id.requester_id and not self.request_id.rule_id.allow_self:
            return none
        if self.need != "all" and user in self.decision_ids.user_id:
            return none  # one person is one voice, also as a stand-in
        undecided = self._undecided()
        seats = (undecided & user) | undecided.filtered(lambda approver: user in self._stand_ins(approver))
        if self.need == "all":
            return seats
        return (seats & user) or seats[:1]

    def _deciders(self):
        self.ensure_one()
        undecided = self._undecided()
        users = undecided
        for approver in undecided:
            users |= self._stand_ins(approver)
        return users.filtered(lambda user: self._seats(user))

    def _complete(self):
        self.ensure_one()
        given = self.decision_ids.filtered(lambda d: d.decision == "approved")
        if self.need == "all":
            return not self._undecided()
        return len(given.user_id) >= (self.need_count if self.need == "count" else 1)


class ApprovalFlowDecision(models.Model):
    _name = "approval.flow.decision"
    _description = "Approval Request: answer"
    _order = "id"

    request_id = fields.Many2one("approval.flow.request", required=True, ondelete="cascade", index=True)
    step_id = fields.Many2one("approval.flow.request.step", required=True, ondelete="cascade", index=True)
    user_id = fields.Many2one("res.users", string="Answered by", required=True)
    for_user_id = fields.Many2one("res.users", string="In Place of")
    decision = fields.Selection([("approved", "Approved"), ("refused", "Refused")], string="Answer", required=True)
    reason = fields.Text()
    date = fields.Datetime(required=True)


class ApprovalFlowAnswer(models.TransientModel):
    _name = "approval.flow.answer"
    _description = "Refuse or hand over a request"

    request_id = fields.Many2one("approval.flow.request", required=True, ondelete="cascade", readonly=True)
    kind = fields.Selection([("refuse", "Refuse"), ("hand_over", "Hand Over")], required=True, readonly=True)
    reason = fields.Text()
    from_user_id = fields.Many2one("res.users", string="In Place of", compute="_compute_from_user_id", store=True, readonly=False,
                                   domain="[('id', 'in', undecided_user_ids)]")
    undecided_user_ids = fields.Many2many("res.users", compute="_compute_undecided_user_ids")
    user_id = fields.Many2one("res.users", string="New Approver", domain=[("share", "=", False)])

    @api.depends("request_id")
    def _compute_undecided_user_ids(self):
        manager = self.env.user.has_group("scidecs_approvals.group_approval_manager")
        for answer in self:
            check_access(answer.request_id, "read")
            users = answer.request_id.sudo().current_step_id._undecided()
            answer.undecided_user_ids = users if manager else users & self.env.user

    @api.depends("request_id")
    def _compute_from_user_id(self):
        for answer in self:
            users = answer.undecided_user_ids
            answer.from_user_id = (users & self.env.user) or users[:1]

    def action_confirm(self):
        self.ensure_one()
        reason = (self.reason or "").strip()
        if self.kind == "refuse":
            if not reason:
                raise UserError(self.env._("Say why you refuse, so the requester knows what to change."))
            text = self.request_id._answer("refused", reason)
        else:
            if not self.user_id:
                raise UserError(self.env._("Choose the new approver."))
            self.request_id._hand_over(self.from_user_id, self.user_id, reason)
            text = self.env._("%(document)s now waits for %(user)s.", document=self.request_id.name, user=self.user_id.name)
        return self.env["approval.flow.rule"]._notice(self.env._("Approvals"), text)
