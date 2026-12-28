# -*- coding: utf-8 -*-
import unittest
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import TransactionCase, tagged

from ..models.compat import ODOO_MAJOR, OWN_GROUPS_FIELD
from .common import ApprovalMixin


@tagged("post_install", "-at_install")
class TestApprovalDocuments(ApprovalMixin, TransactionCase):
    """Real orders, bills and transfers. Runs when Sales, Purchase and Inventory are installed."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._set_up_approvals()
        if "sale.order" not in cls.env or "purchase.order" not in cls.env or "stock.picking" not in cls.env:
            raise unittest.SkipTest("needs Sales, Purchase and Inventory")
        cls.product = cls.env["product.product"].create({"name": "Pump", "list_price": 100, "taxes_id": False, "supplier_taxes_id": False})

    def _order(self, price=100, qty=1, user=None, **vals):
        return self.env["sale.order"].with_user(user or self.asker).create(dict({
            "partner_id": self.partner.id,
            "order_line": [Command.create({"product_id": self.product.id, "product_uom_qty": qty, "price_unit": price, "tax_id" if ODOO_MAJOR < 19 else "tax_ids": False})]}, **vals))

    def _purchase(self, price=100):
        return self.env["purchase.order"].with_user(self.asker).create({
            "partner_id": self.partner.id,
            "order_line": [Command.create({"product_id": self.product.id, "name": "Pump", "product_qty": 1, "price_unit": price,
                                           "date_planned": fields.Datetime.now(), "taxes_id" if ODOO_MAJOR < 19 else "tax_ids": False})]})

    def _sale_rule(self, steps=None, **vals):
        return self._rule("sale.order", steps or [self._step(self.lead)], button="action_confirm", statuses=("state=sale",),
                          amount="amount_total", watch=("partner_id", "order_line"), **vals)

    def test_steps_follow_the_amount(self):
        self._sale_rule([self._step(self.lead, amount_from=1000, sequence=1), self._step(self.boss, amount_from=5000, sequence=2)])
        small = self._order(999)
        small.action_confirm()
        self.assertEqual(small.state, "sale")
        self.assertFalse(self._status(small, self.asker))
        middle = self._order(1000)
        with self.assertRaises(UserError):
            middle.action_confirm()
        self.assertEqual(len(self._ask(middle).step_ids), 1)
        big = self._order(5000)
        request = self._ask(big)
        self.assertEqual(request.waiting_user_ids, self.lead)
        request.with_user(self.lead).action_approve()
        self.assertEqual((request.state, big.state), ("pending", "draft"))
        self.assertEqual(request.waiting_user_ids, self.boss)
        request.with_user(self.boss).action_approve()
        self.assertEqual((request.state, request.result, big.state), ("approved", "done", "sale"))

    def test_other_currency(self):
        currency = self.env["res.currency"].with_context(active_test=False).search([("id", "!=", self.company_a.currency_id.id)], limit=1)
        currency.active = True
        currency.rate_ids.unlink()
        self.env["res.currency.rate"].create({"currency_id": currency.id, "company_id": self.company_a.id,
                                              "name": fields.Date.today(), "rate": 10.0})
        rule = self._sale_rule([self._step(self.lead, amount_from=100)])
        pricelist = self.env["product.pricelist"].create({"name": "Other", "currency_id": currency.id})
        order = self._order(900, pricelist_id=pricelist.id)
        self.assertEqual(order.currency_id, currency)
        self.assertEqual(rule._doc_amount(order.sudo())[2], 90)
        order.action_confirm()  # 900 is only 90 in the currency of the limits
        self.assertEqual(order.state, "sale")

    def test_status_held_for_direct_writes(self):
        self._sale_rule()
        order = self._order()
        with self.assertRaisesRegex(UserError, "needs approval first"):
            order.write({"state": "sale"})
        self.assertEqual(order.state, "draft")
        with self.assertRaisesRegex(UserError, "needs approval first"):
            order.sudo().write({"state": "sale"})  # still the same person
        with self.assertRaisesRegex(UserError, "needs approval first"):
            self._order(state="sale")

    def test_amount_raised_in_the_same_call(self):
        self._sale_rule([self._step(self.lead, amount_from=1000)])
        order = self._order(10)
        with self.assertRaisesRegex(UserError, "needs approval first"):
            order.write({"state": "sale", "order_line": [Command.update(order.order_line.id, {"price_unit": 9000})]})

    def test_change_after_approval_asks_again(self):
        self._sale_rule(auto_run=False)
        order = self._order(100)
        request = self._ask(order)
        request.with_user(self.lead).action_approve()
        self.assertEqual((request.state, request.result, order.state), ("approved", "todo", "draft"))
        self.assertEqual(self._status(order, self.asker)["state"], "approved")
        order.order_line.price_unit = 200
        self.assertEqual(self._status(order, self.asker)["state"], "needed")
        self.assertTrue(self._status(order, self.asker)["changed"])
        with self.assertRaises(UserError):
            order.action_confirm()
        order.order_line.price_unit = 100
        order.action_confirm()
        self.assertEqual(order.state, "sale")

    def test_same_total_with_other_lines_asks_again(self):
        self._sale_rule(auto_run=False)
        order = self._order(100, qty=2)
        self._ask(order).with_user(self.lead).action_approve()
        order.order_line.write({"price_unit": 200, "product_uom_qty": 1})
        with self.assertRaises(UserError):
            order.action_confirm()

    def test_change_while_waiting_is_sent_again(self):
        self._sale_rule()
        order = self._order(100)
        request = self._ask(order)
        order.partner_id = self.other_partner
        result = request.with_user(self.lead).action_approve()
        self.assertEqual(result["tag"], "display_notification")
        self.assertEqual((request.state, order.state), ("cancelled", "draft"))
        again = self._pending(order)
        self.assertEqual((again.partner_name, again.waiting_user_ids), ("Hill Trading", self.lead))
        self.assertEqual(again.requester_id, self.asker)
        again.with_user(self.lead).action_approve()
        self.assertEqual(order.state, "sale")

    def test_change_while_waiting_below_the_limit(self):
        self._sale_rule([self._step(self.lead, amount_from=1000)])
        order = self._order(2000)
        request = self._ask(order)
        order.order_line.price_unit = 10
        request.with_user(self.lead).action_approve()
        self.assertEqual(request.state, "cancelled")
        self.assertFalse(self._pending(order))
        order.action_confirm()
        self.assertEqual(order.state, "sale")

    def test_finish_fails_but_approval_stays(self):
        self._sale_rule()
        order = self._order(100)
        request = self._ask(order)
        self.asker.write({OWN_GROUPS_FIELD: [Command.set(self.env.ref("base.group_user").ids)]})  # lost the right to sell
        request.with_user(self.lead).action_approve()
        self.assertEqual((request.state, request.result, order.sudo().state), ("approved", "failed", "draft"))

    def test_odoo_adjusts_the_document_while_confirming(self):
        self._sale_rule()
        order, cls = self._order(100), self.env.registry["sale.order"]
        request, origin = self._ask(order), cls._prepare_confirmation_values

        def with_discount(records):
            records.order_line.price_unit = 95
            return origin(records)
        with patch.object(cls, "_prepare_confirmation_values", with_discount):
            request.with_user(self.lead).action_approve()
        self.assertEqual((request.result, order.state, order.amount_total), ("done", "sale", 95))
        # Only while that button runs
        order.sudo().with_user(self.env.ref("base.user_root")).write({"state": "draft"})
        with self.assertRaises(UserError):
            order.write({"state": "sale"})

    def test_cancelled_while_waiting(self):
        self._sale_rule()
        order = self._order(100)
        request = self._ask(order)
        order.sudo().write({"state": "cancel"})
        request.with_user(self.lead).action_approve()
        self.assertEqual((request.state, order.state), ("cancelled", "cancel"))
        self.assertFalse(self._pending(order))
        with self.assertRaises(UserError):
            self._ask(order)

    def test_approval_to_cancel(self):
        """A rule can also hold the cancelling itself."""
        self._rule("sale.order", [self._step(self.lead)], statuses=("state=cancel",))
        order = self._order(100)
        with self.assertRaises(UserError):
            order.write({"state": "cancel"})
        self._ask(order).with_user(self.lead).action_approve()
        self.assertEqual(order.state, "cancel")

    def test_other_currency_after_asking(self):
        currency = self.env["res.currency"].with_context(active_test=False).search([("id", "!=", self.company_a.currency_id.id)], limit=1)
        currency.active = True
        self._rule("account.payment", [self._step(self.lead)], button="action_post", amount="amount")
        payment = self.env["account.payment"].with_user(self.asker).create({
            "payment_type": "outbound", "partner_type": "supplier", "partner_id": self.partner.id, "amount": 70})
        request = self._ask(payment)
        payment.currency_id = currency
        request.with_user(self.lead).action_approve()
        self.assertEqual((request.state, payment.state), ("cancelled", "draft"))
        self.assertEqual(self._pending(payment).currency_id, currency)

    def test_two_rules_never_block_each_other(self):
        self._rule("sale.order", [self._step(self.lead)], button="action_confirm", sequence=1)
        self._sale_rule([self._step(self.boss)], sequence=2)
        order = self._order(100)
        self._ask(order).with_user(self.lead).action_approve()
        self.assertEqual(order.state, "sale")

    def test_condition_met_in_the_same_call(self):
        self._sale_rule(domain="[('partner_id', '=', %s)]" % self.partner.id)
        order = self._order(partner_id=self.other_partner.id)
        with self.assertRaisesRegex(UserError, "needs approval first"):
            order.write({"state": "sale", "partner_id": self.partner.id})

    def test_other_description_asks_again(self):
        self._sale_rule(auto_run=False)
        order = self._order(100)
        self._ask(order).with_user(self.lead).action_approve()
        order.order_line.name = "Something else"
        with self.assertRaises(UserError):
            order.action_confirm()

    def test_refusal_tells_nothing_without_access(self):
        self._sale_rule()
        order = self._order(100)
        for call in (lambda doc: doc.action_confirm(), lambda doc: doc.write({"state": "sale"})):
            with self.assertRaises(AccessError):
                call(order.with_user(self.outsider))

    def test_first_rule_that_fits_counts(self):
        self._sale_rule([self._step(self.lead)], sequence=1, domain="[('partner_id.name', '=', 'Hill Trading')]")
        self._sale_rule([self._step(self.boss)], sequence=2)
        self.assertEqual(self._ask(self._order()).waiting_user_ids, self.boss)
        self.assertEqual(self._ask(self._order(partner_id=self.other_partner.id)).waiting_user_ids, self.lead)

    def test_rule_of_one_company(self):
        self._sale_rule(company_id=self.company_b.id)
        order = self._order()
        order.action_confirm()
        self.assertEqual(order.state, "sale")

    def test_several_orders_from_code(self):
        self._sale_rule([self._step(self.lead, amount_from=500)])
        orders = self._order(100) | self._order(600)
        with self.assertRaises(UserError):
            orders.action_confirm()
        self.assertEqual(set(orders.mapped("state")), {"draft"})

    def test_person_on_the_document(self):
        field = self.env["ir.model.fields"]._get("sale.order", "user_id")
        self._sale_rule([Command.create({"name": "Salesperson", "kind": "field", "field_id": field.id})])
        self.assertEqual(self._ask(self._order(user_id=self.boss.id)).waiting_user_ids, self.boss)
        with self.assertRaises(UserError):  # the salesperson is the one who asks
            self._ask(self._order(user_id=self.asker.id))

    def test_requesters_manager(self):
        if "hr.employee" not in self.env:
            self.skipTest("needs Employees")
        Employee = self.env["hr.employee"]
        boss = Employee.create({"name": "Boss", "user_id": self.boss.id, "company_id": self.company_a.id})
        Employee.create({"name": "Asker", "user_id": self.asker.id, "parent_id": boss.id, "company_id": self.company_a.id})
        self._sale_rule([Command.create({"name": "Manager", "kind": "manager"})])
        self.assertEqual(self._ask(self._order()).waiting_user_ids, self.boss)

    def test_purchase_and_bill(self):
        setup = self.env["approval.flow.setup"].with_user(self.manager).create({})
        self.assertLessEqual({"sale", "purchase", "bill", "invoice", "payment", "picking"}, set(setup.line_ids.mapped("key")))
        setup.line_ids.filtered(lambda line: line.key in ("purchase", "bill")).write(
            {"selected": True, "amount_from": 50, "user_ids": [Command.set(self.lead.ids)],
             "second_amount_from": 5000, "second_user_ids": [Command.set(self.boss.ids)]})
        setup.action_create()
        rules = self.Rule.search([])
        self.assertEqual(sorted(rules.mapped("model_name")), ["account.move", "purchase.order"])
        purchase = self._purchase(100)
        with self.assertRaises(UserError):
            purchase.button_confirm()
        self._ask(purchase).with_user(self.lead).action_approve()
        self.assertEqual(purchase.state, "purchase")
        bill = self.env["account.move"].with_user(self.asker).create({
            "move_type": "in_invoice", "partner_id": self.partner.id, "invoice_date": fields.Date.today(),
            "invoice_line_ids": [Command.create({"name": "Pump", "quantity": 1, "price_unit": 80, "tax_ids": False})]})
        with self.assertRaises(UserError):
            bill.action_post()
        with self.assertRaises(UserError):
            bill._post()
        request = self._ask(bill)
        request.with_user(self.lead).action_approve()
        self.assertEqual((request.result, bill.state), ("done", "posted"))
        entry = self.env["account.move"].with_user(self.asker).create({"move_type": "out_invoice", "partner_id": self.partner.id,
            "invoice_line_ids": [Command.create({"name": "Pump", "quantity": 1, "price_unit": 80, "tax_ids": False})]})
        entry.action_post()  # a customer invoice is not in the rule for bills
        self.assertEqual(entry.state, "posted")

    def test_payment(self):
        setup = self.env["approval.flow.setup"].create({})
        setup.line_ids.filtered(lambda line: line.key == "payment").write({"selected": True, "user_ids": [Command.set(self.lead.ids)]})
        setup.action_create()
        payment = self.env["account.payment"].with_user(self.asker).create({
            "payment_type": "outbound", "partner_type": "supplier", "partner_id": self.partner.id, "amount": 70})
        with self.assertRaises(UserError):
            payment.action_post()
        request = self._ask(payment)
        request.with_user(self.lead).action_approve()
        self.assertEqual(request.state, "approved")
        self.assertNotEqual(payment.state, "draft")

    def test_transfer(self):
        self._rule("stock.picking", [self._step(self.lead)], button="button_validate", statuses=("state=done",))
        warehouse = self.env["stock.warehouse"].search([("company_id", "=", self.company_a.id)], limit=1)
        picking = self.env["stock.picking"].with_user(self.asker).create({
            "picking_type_id": warehouse.in_type_id.id, "partner_id": self.partner.id,
            "location_id": self.env.ref("stock.stock_location_suppliers").id, "location_dest_id": warehouse.lot_stock_id.id,
            "move_ids": [Command.create(dict({
                "product_id": self.product.id, "product_uom_qty": 1, "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": warehouse.lot_stock_id.id}, **({"name": "Pump"} if ODOO_MAJOR < 19 else {})))]})
        picking.action_confirm()
        with self.assertRaises(UserError):
            picking.button_validate()
        picking.move_ids.write({"quantity": 1, "picked": True})
        request = self._ask(picking)
        request.with_user(self.lead).action_approve()
        self.assertEqual((request.result, picking.state), ("done", "done"))

    def test_calculated_status_needs_a_button(self):
        with self.assertRaises(UserError):
            self._rule("stock.picking", [self._step(self.lead)], statuses=("state=done",))
