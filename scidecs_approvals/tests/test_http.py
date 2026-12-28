# -*- coding: utf-8 -*-
"""The same calls a browser or an API client sends."""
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
        cls.partner.company_name = "Harbour Group"
        cls._rule("res.partner", [cls._step(cls.lead)], button="create_company", domain="[('name', '=', 'Harbour Trading')]")

    def test_button_asks_for_approval(self):
        self.authenticate("approval_asker", "approval_asker")
        result, error = self._rpc("res.partner", "create_company", [self.partner.ids], button=True)
        self.assertFalse(error)
        self.assertEqual(result["tag"], "display_notification")
        request = self._pending(self.partner)
        self.assertEqual(request.requester_id, self.asker)
        self.assertFalse(self.partner.parent_id)
        # Pressing again tells the same and makes no second request
        self._rpc("res.partner", "create_company", [self.partner.ids], button=True)
        self.assertEqual(self._pending(self.partner), request)
        self.authenticate("approval_lead", "approval_lead")
        result, error = self._rpc("approval.flow.request", "action_approve", [request.ids], button=True)
        self.assertFalse(error)
        self.partner.invalidate_recordset()
        self.assertEqual(self.partner.parent_id.name, "Harbour Group")

    def test_other_records_of_the_same_click_go_on(self):
        self.other_partner.company_name = "Hill Group"
        self.authenticate("approval_asker", "approval_asker")
        # create_company works on one record at a time, so only the free one is left for it
        _result, error = self._rpc("res.partner", "create_company", [(self.partner | self.other_partner).ids], button=True)
        self.assertFalse(error)
        (self.partner | self.other_partner).invalidate_recordset()
        self.assertTrue(self._pending(self.partner))
        self.assertEqual(self.other_partner.parent_id.name, "Hill Group")

    @mute_logger("odoo.http")
    def test_api_call_is_refused(self):
        self.authenticate("approval_asker", "approval_asker")
        _result, error = self._rpc("res.partner", "create_company", [self.partner.ids])
        self.assertIn("needs approval", error)
        self.assertFalse(self._pending(self.partner))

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
        self.browser_js(path, code, ready="document.querySelector('.o_form_view')", login="approval_asker", timeout=120)
        self.assertTrue(self._pending(self.partner))
