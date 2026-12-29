# -*- coding: utf-8 -*-
"""Where documents are held: every hook ends after one cache lookup for a document type without a rule."""
from lxml import etree

from odoo import api, models

BAND = "scidecs_approval_band"


class Base(models.AbstractModel):
    _inherit = "base"

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        gate = self.env["approval.flow.rule"]._gate(self._name)
        if gate and gate["statuses"]:
            self.env["approval.flow.rule"]._check_created(records, gate)
        return records

    def write(self, vals):
        gate = self.env["approval.flow.rule"]._gate(self._name)
        if not gate or not self or not any(name in vals for name in gate["statuses"]):
            return super().write(vals)
        moving = self.env["approval.flow.rule"]._check_before_write(self, vals, gate)
        result = super().write(vals)
        # The same call may also have changed the amount: look again at what was really saved.
        self.env["approval.flow.rule"]._check_after_write(moving)
        return result

    def unlink(self):
        gate = self.env["approval.flow.rule"]._gate(self._name)
        ids = self.ids if gate else []
        result = super().unlink()
        if ids:
            self.env["approval.flow.request"]._document_deleted(self._name, ids)
        return result

    @api.model
    def _get_view(self, view_id=None, view_type="form", **options):
        arch, view = super()._get_view(view_id, view_type, **options)
        if view_type == "form" and self.env["approval.flow.rule"]._gate(self._name) and not arch.xpath("//widget[@name='%s']" % BAND):
            band = etree.Element("widget", {"name": BAND, "class": "o_scidecs_approval_band_holder"})
            header = arch.find("header")
            if header is not None:
                band.tail, header.tail = header.tail, None
                header.addnext(band)
            else:
                arch.insert(0, band)
        return arch, view
