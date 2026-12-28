# -*- coding: utf-8 -*-
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger

from .common import ApprovalMixin


@tagged("post_install", "-at_install")
class TestApprovalRules(ApprovalMixin, TransactionCase):
    """Set-up of rules. Needs no other app."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._set_up_approvals()

    def _contact_rule(self, **vals):
        return self._rule("res.partner", [self._step(self.lead)], button="create_company", **vals)

    def test_no_rule_changes_nothing(self):
        self.assertFalse(self.Rule._gates())
        self.assertFalse(self._status(self.partner, self.asker))
        arch = self.env["res.partner"].get_view(view_type="form")["arch"]
        self.assertNotIn("scidecs_approval_band", arch)

    def test_band_added_to_form_only_with_a_rule(self):
        rule = self._contact_rule()
        self.assertIn("scidecs_approval_band", self.env["res.partner"].get_view(view_type="form")["arch"])
        rule.active = False
        self.assertNotIn("scidecs_approval_band", self.env["res.partner"].get_view(view_type="form")["arch"])

    def test_buttons_and_statuses_are_listed_once(self):
        model = self.env["ir.model"]._get("res.partner")
        first = self.env["approval.flow.action"]._sync(model)
        self.assertIn("create_company", first.mapped("method"))
        self.assertEqual(first, self.env["approval.flow.action"]._sync(model))

    def test_technical_records_refused(self):
        action = self.env["approval.flow.action"].create({
            "name": "x", "model_id": self.env["ir.model"]._get("res.users").id, "kind": "button", "method": "x",
            "field_name": "", "value": ""})
        with self.assertRaises(ValidationError):
            self.Rule.create({"name": "x", "model_id": action.model_id.id, "button_id": action.id, "step_ids": [self._step(self.lead)]})

    def test_bad_input(self):
        for domain in ("[('no_such_field', '=', 1)]", "__import__('os')", "{'a': 1}", "[("):
            with self.assertRaises(ValidationError), mute_logger("odoo.sql_db"):
                self._contact_rule(domain=domain)
        with self.assertRaises(ValidationError):
            self._rule("res.partner", [], button="create_company")
        with self.assertRaises(ValidationError):
            self._rule("res.partner", [self._step(self.lead)])  # nothing to hold
        with self.assertRaises(ValidationError):
            self._rule("res.partner", [self._step()], button="create_company")
        with self.assertRaises(ValidationError):
            self._rule("res.partner", [self._step(self.lead, need="count", need_count=2)], button="create_company")
        with self.assertRaises(ValidationError):
            self._rule("res.partner", [self._step(self.lead, amount_from=-1)], button="create_company")
        with self.assertRaises(ValidationError):
            self._rule("res.partner", [self._step(self.lead, remind_days=2)], button="create_company")

    def test_only_administrators_change_rules(self):
        rule = self._contact_rule()
        for user in (self.asker, self.lead):
            with self.assertRaises(AccessError):
                rule.with_user(user).read(["name"])
            with self.assertRaises(AccessError):
                rule.with_user(user).write({"active": False})
        rule.with_user(self.manager).write({"name": "Renamed"})
        self.assertEqual(rule.name, "Renamed")

    def test_rule_form_as_approvals_administrator(self):
        """Without Odoo's Settings right: choosing a document type lists its buttons."""
        values = self.Rule.with_user(self.manager).new({"model_id": self.env["ir.model"]._get("res.partner").id})
        values._onchange_model_id()
        self.assertIn(self.env["ir.model"]._get("res.partner"), values.available_model_ids._origin)
        self.assertNotIn(self.env["ir.model"]._get("res.users"), values.available_model_ids._origin)

    def test_quick_setup_without_apps_or_choice(self):
        setup = self.env["approval.flow.setup"].with_user(self.manager).create({})
        with self.assertRaises(UserError):
            setup.action_create()

    def test_rules_of_other_companies(self):
        rule = self._contact_rule(company_id=self.company_b.id)
        only_a = self._user("only_a", "scidecs_approvals.group_approval_manager", companies=self.company_a)
        self.assertNotIn(rule, self.Rule.with_user(only_a).search([]))
        self.assertIn(rule, self.Rule.with_user(self.manager).with_context(
            allowed_company_ids=[self.company_a.id, self.company_b.id]).search([]))

    def test_button_held_for_code_and_free_for_odoobot(self):
        self._contact_rule(domain="[('name', '=', 'Harbour Trading')]")
        self.partner.company_name = "Harbour Group"
        with self.assertRaises(UserError):
            self.partner.with_user(self.asker).create_company()
        self.assertFalse(self.partner.parent_id)
        self.partner.create_company()  # the tests run as OdooBot
        self.assertEqual(self.partner.parent_id.name, "Harbour Group")

    def test_rule_for_automatic_steps(self):
        self._contact_rule(include_automatic=True)
        self.partner.company_name = "Harbour Group"
        with self.assertRaises(UserError):
            self.partner.create_company()

    def test_full_run_on_a_contact(self):
        self._contact_rule()
        self.partner.company_name = "Harbour Group"
        self.assertEqual(self._status(self.partner, self.asker)["state"], "needed")
        request = self._ask(self.partner)
        self.assertEqual(request.requester_id, self.asker)
        self.assertEqual(request.waiting_user_ids, self.lead)
        request.with_user(self.lead).action_approve()
        self.assertEqual((request.state, request.result), ("approved", "done"))
        self.assertEqual(self.partner.parent_id.name, "Harbour Group")

    def test_rule_switched_off_or_deleted_withdraws_requests(self):
        rule = self._contact_rule()
        request = self._ask(self.partner)
        rule.active = False
        self.assertEqual(request.state, "cancelled")
        self.assertFalse(request.activity_ids)
        rule.active = True
        request = self._ask(self.partner)
        rule.unlink()
        self.assertEqual(request.state, "cancelled")
        self.assertFalse(self.Rule._gates())

    def test_document_deleted(self):
        self._contact_rule()
        contact = self.env["res.partner"].create({"name": "Short Lived"})
        request = self._ask(contact)
        contact.unlink()
        self.assertEqual(request.state, "cancelled")
        self.assertFalse(request.waiting_user_ids)

    def test_steps_can_be_copied(self):
        rule = self._contact_rule()
        self.assertEqual(rule.copy().step_ids.user_ids, self.lead)

    def test_change_of_people_on_a_step(self):
        rule = self._contact_rule()
        rule.write({"step_ids": [Command.update(rule.step_ids.id, {"user_ids": [Command.set(self.boss.ids)]})]})
        self.assertEqual(self._ask(self.partner).waiting_user_ids, self.boss)
