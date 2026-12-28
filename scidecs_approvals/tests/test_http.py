# -*- coding: utf-8 -*-
"""The same calls a browser or an API client sends."""
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import HttpCase, tagged
from odoo.tools import mute_logger

from ..models.compat import ODOO_MAJOR
from .common import ApprovalMixin


@tagged("post_install", "-at_install")
class TestApprovalHttp(ApprovalMixin, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._set_up_approvals()
        cls._rule("res.partner", [cls._step(cls.lead)], button="action_archive", domain="[('name', '=', 'Harbour Trading')]")

    def test_button_asks_for_approval(self):
        self.authenticate("approval_asker", "approval_asker")
        result, error = self._rpc("res.partner", "action_archive", [self.partner.ids], button=True)
        self.assertFalse(error)
        self.assertEqual(result["tag"], "display_notification")
        request = self._pending(self.partner)
        self.assertEqual(request.requester_id, self.asker)
        self.assertTrue(self.partner.active)
        # Pressing again tells the same and makes no second request
        self._rpc("res.partner", "action_archive", [self.partner.ids], button=True)
        self.assertEqual(self._pending(self.partner), request)
        self.authenticate("approval_lead", "approval_lead")
        result, error = self._rpc("approval.flow.request", "action_approve", [request.ids], button=True)
        self.assertFalse(error)
        self.partner.invalidate_recordset()
        self.assertFalse(self.partner.active)

    def test_other_records_of_the_same_click_go_on(self):
        self.authenticate("approval_asker", "approval_asker")
        _result, error = self._rpc("res.partner", "action_archive", [(self.partner | self.other_partner).ids], button=True)
        self.assertFalse(error)
        (self.partner | self.other_partner).invalidate_recordset()
        self.assertTrue(self._pending(self.partner))
        self.assertFalse(self.other_partner.active)

    @mute_logger("odoo.http")
    def test_api_call_is_refused(self):
        self.authenticate("approval_asker", "approval_asker")
        _result, error = self._rpc("res.partner", "action_archive", [self.partner.ids])
        self.assertIn("needs approval", error)
        self.assertFalse(self._pending(self.partner))

    def test_code_run_as_odoobot_for_an_employee(self):
        """Signing one's own quotation on the customer page runs as OdooBot: it is still that employee."""
        rules = self.Rule.search([])
        self.assertFalse(rules.with_user(self.env.ref("base.user_root"))._in_force())
        for user, held in ((self.asker, True), (self.env["res.users"], False)):
            env = self.env(user=user.id or self.env.ref("base.public_user").id)
            with patch("odoo.addons.scidecs_approvals.models.compat.request", SimpleNamespace(env=env)):
                self.assertEqual(bool(rules.with_user(self.env.ref("base.user_root"))._in_force()), held)

    @mute_logger("odoo.http")
    def test_private_methods_and_bad_values(self):
        self.authenticate("approval_asker", "approval_asker")
        for args in (["res.partner", "x"], ["no.such.model", 1], [None, None], ["res.partner", 0]):
            result, _error = self._rpc("approval.flow.rule", "document_status", args)
            self.assertFalse(result)
        _result, error = self._rpc("approval.flow.request", "_finish", [[1]])
        self.assertTrue(error)

    def test_band_in_the_browser(self):
        """The band is drawn on a real form, and its button sends the request."""
        path = "/odoo/res.partner/%s" % self.partner.id
        if ODOO_MAJOR < 18:
            path = "/web#model=res.partner&view_type=form&id=%s" % self.partner.id
        code = """
            const wait = async (check) => { for (let i = 0; i < 150; i++) { const el = check(); if (el) { return el; }
                await new Promise((done) => setTimeout(done, 100)); } throw new Error("band: timeout " + check); };
            (async () => {
                const button = await wait(() => [...document.querySelectorAll(".o_scidecs_approval_band button")]
                    .find((el) => el.textContent.includes("Ask for Approval")));
                button.click();
                await wait(() => document.querySelector(".o_scidecs_approval_band.alert-info"));
                console.log("test successful");
            })().catch((error) => console.error(error.message));
        """
        self.browser_js(path, code, ready="Boolean(document.querySelector('.o_scidecs_approval_band button'))", login="approval_asker", timeout=120)
        self.assertTrue(self._pending(self.partner))
