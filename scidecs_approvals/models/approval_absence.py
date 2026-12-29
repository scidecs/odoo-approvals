# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


class ApprovalFlowAbsence(models.Model):
    _name = "approval.flow.absence"
    _description = "Absence with a stand-in for approvals"
    _order = "date_from desc, id desc"

    user_id = fields.Many2one("res.users", string="Person Away", required=True, default=lambda self: self.env.user,
                              ondelete="cascade", index=True, domain=[("share", "=", False)])
    stand_in_id = fields.Many2one("res.users", string="Stand-in", required=True, ondelete="cascade",
                                  domain=[("share", "=", False)])
    date_from = fields.Date(string="From", required=True, default=fields.Date.context_today)
    date_to = fields.Date(string="Until", required=True, default=fields.Date.context_today)
    note = fields.Char()
    active = fields.Boolean(default=True)

    @api.depends("user_id", "stand_in_id")
    def _compute_display_name(self):
        for absence in self:
            absence.display_name = "%s: %s" % (absence.user_id.name or "", absence.stand_in_id.name or "")

    @api.constrains("user_id", "stand_in_id", "date_from", "date_to")
    def _check_absence(self):
        for absence in self:
            if absence.user_id == absence.stand_in_id:
                raise ValidationError(self.env._("Choose another person as the stand-in."))
            if absence.date_to < absence.date_from:
                raise ValidationError(self.env._("The last day can't be before the first day."))
            if absence.stand_in_id.share:
                raise ValidationError(self.env._("The stand-in must be an employee with an Odoo login."))

    def _check_own(self):
        """People choose their own stand-in. Odoo checks the owner before a change, so look again after it."""
        if self.env.su:
            return
        manager = self.env.user.has_group("scidecs_approvals.group_approval_manager")
        for absence in self:
            if absence.user_id != self.env.user and (not manager or absence.stand_in_id == self.env.user):
                raise AccessError(self.env._("You can't make yourself the stand-in of someone else."))

    @api.model
    def _stand_ins(self, user):
        """Stand-ins of ``user`` today, in that person's time zone. A stand-in's own stand-in is not asked."""
        today = fields.Date.context_today(self.with_context(tz=user.sudo().tz or "UTC"))
        return self.search([("user_id", "=", user.id), ("date_from", "<=", today), ("date_to", ">=", today)]).stand_in_id

    def _refresh_requests(self, users):
        self.env["approval.flow.request"].sudo().search(
            [("state", "=", "pending"), ("current_step_id.approver_ids", "in", users.ids)])._refresh_waiting()

    @api.model_create_multi
    def create(self, vals_list):
        absences = super().create(vals_list)
        absences._check_own()
        absences._refresh_requests(absences.user_id)
        return absences

    def write(self, vals):
        users = self.user_id
        result = super().write(vals)
        self._check_own()
        self._refresh_requests(users | self.user_id)
        return result

    def unlink(self):
        users = self.user_id
        result = super().unlink()
        self._refresh_requests(users)
        return result
