# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from ..models.compat import OWN_GROUPS_FIELD
from .common import ApprovalMixin


@tagged("post_install", "-at_install")
class TestApprovalRequests(ApprovalMixin, TransactionCase):
    """Who may answer, and what each answer does. Needs no other app."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._set_up_approvals()

    def _start(self, *steps, **vals):
        self._rule("res.partner", list(steps), button="action_archive", **vals)
        return self._ask(self.partner)

    def _answer(self, request, user, kind, **vals):
        wizard = self.env["approval.flow.answer"].with_user(user).create(dict({"request_id": request.id, "kind": kind}, **vals))
        return wizard.action_confirm()

    def test_only_people_asked_can_answer(self):
        request = self._start(self._step(self.lead))
        for user in (self.asker, self.boss, self.outsider, self.manager):
            with self.assertRaises(AccessError):
                request.with_user(user).action_approve()
        for user in (self.boss, self.outsider):
            with self.assertRaises(AccessError):
                request.with_user(user).read(["name"])
            self.assertNotIn(request, self.Request.with_user(user).search([]))
        self.assertEqual(request.state, "pending")

    def test_nobody_can_write_requests_directly(self):
        request = self._start(self._step(self.lead))
        for user in (self.asker, self.lead, self.manager):
            with self.assertRaises(AccessError):
                request.with_user(user).write({"state": "approved"})
            with self.assertRaises(AccessError):
                request.step_ids.with_user(user).write({"state": "approved"})
            with self.assertRaises(AccessError):
                self.env["approval.flow.decision"].with_user(user).create({
                    "request_id": request.id, "step_id": request.step_ids.id, "user_id": user.id, "decision": "approved",
                    "date": fields.Datetime.now()})
            with self.assertRaises(AccessError):
                self.Request.with_user(user).create({
                    "name": "x", "res_model": "res.partner", "res_id": self.partner.id, "requester_id": user.id, "state": "approved"})

    def test_own_request(self):
        rule = self._rule("res.partner", [self._step(self.asker)], button="action_archive")
        with self.assertRaises(UserError):
            self._ask(self.partner)
        rule.allow_self = True
        request = self._ask(self.partner)
        request.with_user(self.asker).action_approve()
        self.assertEqual(request.state, "approved")

    def test_any_all_count(self):
        request = self._start(self._step(self.lead, self.boss, self.chief, need="all"))
        request.with_user(self.lead).action_approve()
        with self.assertRaises(AccessError):
            request.with_user(self.lead).action_approve()
        request.with_user(self.boss).action_approve()
        self.assertEqual((request.state, request.waiting_user_ids), ("pending", self.chief))
        request.with_user(self.chief).action_approve()
        self.assertEqual(request.state, "approved")

    def test_two_of_three(self):
        request = self._start(self._step(self.lead, self.boss, self.chief, need="count", need_count=2))
        request.with_user(self.chief).action_approve()
        self.assertEqual(request.state, "pending")
        self.assertEqual(request.waiting_user_ids, self.lead | self.boss)
        request.with_user(self.lead).action_approve()
        self.assertEqual(request.state, "approved")

    def test_group_step_leaves_out_other_companies(self):
        group = self.env["res.groups"].create({"name": "Signers"})
        only_b = self._user("only_b", companies=self.company_b)
        field = "user_ids" if "user_ids" in group._fields else "users"
        group.write({field: [(4, self.lead.id), (4, only_b.id), (4, self.asker.id)]})
        rule = self._rule("res.partner", [(0, 0, {"name": "Signers", "kind": "group", "group_id": group.id})], button="action_archive")
        self.assertEqual(self._ask(self.partner).waiting_user_ids, self.lead)
        self.assertEqual(rule.step_ids.summary, group.display_name)

    def test_refuse_and_ask_again(self):
        request = self._start(self._step(self.lead), self._step(self.boss))
        with self.assertRaises(UserError):
            self._answer(request, self.lead, "refuse", reason="  ")
        self._answer(request, self.lead, "refuse", reason="Too expensive")
        self.assertEqual((request.state, request.refuse_reason), ("refused", "Too expensive"))
        self.assertTrue(self.partner.active)
        self.assertFalse(request.activity_ids)
        band = self._status(self.partner, self.asker)
        self.assertEqual((band["state"], band["can_ask"], band["refused"]["reason"]), ("needed", True, "Too expensive"))
        with self.assertRaises(UserError):
            request.with_user(self.lead).action_approve()
        self.assertEqual(self._ask(self.partner).state, "pending")

    def test_withdraw(self):
        request = self._start(self._step(self.lead))
        with self.assertRaises(AccessError):
            request.with_user(self.lead).action_withdraw()
        request.with_user(self.asker).action_withdraw()
        self.assertEqual(request.state, "cancelled")
        request = self._ask(self.partner)
        request.with_user(self.manager).action_withdraw()
        self.assertEqual(request.state, "cancelled")

    def test_asking_twice_keeps_one_request(self):
        request = self._start(self._step(self.lead))
        self.assertEqual(self._ask(self.partner), request)

    def test_hand_over(self):
        request = self._start(self._step(self.lead))
        with self.assertRaises(UserError):
            self._answer(request, self.lead, "hand_over", user_id=self.asker.id)  # the requester
        self._answer(request, self.lead, "hand_over", user_id=self.boss.id, reason="On another project")
        self.assertEqual(request.waiting_user_ids, self.boss)
        with self.assertRaises(AccessError):
            request.with_user(self.lead).action_approve()
        request.with_user(self.boss).action_approve()
        self.assertEqual(request.state, "approved")

    def test_hand_over_for_someone_who_left(self):
        request = self._start(self._step(self.lead))
        self.lead.active = False
        with self.assertRaises(AccessError):
            request.with_user(self.boss)._hand_over(self.lead, self.boss, "")
        self._answer(request, self.manager, "hand_over", from_user_id=self.lead.id, user_id=self.boss.id)
        self.assertEqual(request.waiting_user_ids, self.boss)

    def test_absence(self):
        today = fields.Date.today()
        request = self._start(self._step(self.lead))
        absence = self.env["approval.flow.absence"].with_user(self.lead).create(
            {"stand_in_id": self.boss.id, "date_from": today - timedelta(1), "date_to": today + timedelta(1)})
        self.assertEqual(request.waiting_user_ids, self.lead | self.boss)
        self.assertEqual(request.activity_ids.user_id, self.lead | self.boss)
        request.with_user(self.boss).action_approve()
        self.assertEqual((request.decision_ids.user_id, request.decision_ids.for_user_id), (self.boss, self.lead))
        self.assertEqual(request.state, "approved")
        with self.assertRaises(ValidationError):
            absence.date_to = today - timedelta(5)
        with self.assertRaises(AccessError):  # not for somebody else
            self.env["approval.flow.absence"].with_user(self.outsider).create({"user_id": self.lead.id, "stand_in_id": self.outsider.id})

    def test_nobody_makes_themselves_a_stand_in(self):
        Absence = self.env["approval.flow.absence"]
        mine = Absence.with_user(self.outsider).create({"stand_in_id": self.chief.id})
        request = self._start(self._step(self.lead))
        with self.assertRaises(AccessError):
            mine.write({"user_id": self.lead.id, "stand_in_id": self.outsider.id})
        self.assertEqual(request.waiting_user_ids, self.lead)
        with self.assertRaises(AccessError):  # an administrator may enter an absence, but not for their own benefit
            Absence.with_user(self.manager).create({"user_id": self.lead.id, "stand_in_id": self.manager.id})
        Absence.with_user(self.manager).create({"user_id": self.lead.id, "stand_in_id": self.boss.id})
        self.assertEqual(request.waiting_user_ids, self.lead | self.boss)
        with self.assertRaises(AccessError):
            self._answer(request, self.manager, "hand_over", from_user_id=self.lead.id, user_id=self.manager.id)

    def test_requester_is_never_a_stand_in(self):
        self.env["approval.flow.absence"].create({"user_id": self.lead.id, "stand_in_id": self.asker.id})
        request = self._start(self._step(self.lead))
        self.assertEqual(request.waiting_user_ids, self.lead)
        with self.assertRaises(AccessError):
            request.with_user(self.asker).action_approve()

    def test_stand_in_is_one_voice(self):
        self.env["approval.flow.absence"].create({"user_id": self.lead.id, "stand_in_id": self.boss.id})
        request = self._start(self._step(self.lead, self.boss, need="count", need_count=2))
        request.with_user(self.boss).action_approve()
        self.assertEqual((request.state, request.waiting_user_ids), ("pending", self.lead))
        with self.assertRaises(AccessError):
            request.with_user(self.boss).action_approve()

    def test_late_answer(self):
        request = self._start(self._step(self.lead, remind_days=2, remind_user_id=self.chief.id))
        self.Request._cron_follow_up()
        self.assertEqual(request.waiting_user_ids, self.lead)
        request.step_ids.asked_on = fields.Datetime.now() - timedelta(days=3)
        self.Request._cron_follow_up()
        self.assertEqual(request.waiting_user_ids, self.lead | self.chief)
        request.with_user(self.chief).action_approve()
        self.assertEqual(request.state, "approved")

    def test_several_from_the_list(self):
        self._rule("res.partner", [self._step(self.lead)], button="action_archive")
        requests = self._ask(self.partner) | self._ask(self.other_partner)
        requests.with_user(self.lead).action_approve()
        self.assertEqual(set(requests.mapped("state")), {"approved"})

    def test_band_hides_details_from_others(self):
        request = self._start(self._step(self.lead))
        band = self._status(self.partner, self.outsider)
        self.assertEqual((band["state"], band["request_id"], band["can_decide"]), ("pending", False, False))
        band = self._status(self.partner, self.lead)
        self.assertEqual((band["request_id"], band["can_decide"], band["can_withdraw"]), (request.id, True, False))

    def test_reader_without_edit_rights_cannot_ask(self):
        self._rule("res.partner", [self._step(self.lead)], button="action_archive")
        reader = self.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Reader", "login": "approval_reader", "email": "reader@example.com",
            OWN_GROUPS_FIELD: [(6, 0, self.env.ref("base.group_user").ids)], "company_id": self.company_a.id, "company_ids": [(6, 0, self.company_a.ids)]})
        with self.assertRaises(AccessError):
            self._ask(self.partner, reader)

    def test_comment_and_log(self):
        request = self._start(self._step(self.lead))
        request.with_user(self.asker).message_post(body="Two quotations are attached.")
        request.with_user(self.lead).action_approve()
        self.assertTrue(any("Lead" in (body or "") for body in self.partner.message_ids.mapped("body")))
