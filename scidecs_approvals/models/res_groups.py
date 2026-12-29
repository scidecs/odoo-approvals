# -*- coding: utf-8 -*-
from odoo import api, models

from .compat import OWN_GROUPS_FIELD


class ResGroups(models.Model):
    _inherit = "res.groups"

    @api.model
    def _approval_group_heading(self):
        """Show the role under its own heading: a category up to Odoo 18, a privilege from 19."""
        manager = self.env.ref("scidecs_approvals.group_approval_manager")
        field, model = (("privilege_id", "res.groups.privilege") if "privilege_id" in self._fields
                        else ("category_id", "ir.module.category"))
        if manager[field]:
            return
        # First install: the administrator sets the rules until the role is given out.
        self.env.ref("base.user_admin").write({OWN_GROUPS_FIELD: [(4, manager.id)]})
        heading = self.env[model].create({"name": "Document Approvals"})
        self.env["ir.model.data"].create({"module": "scidecs_approvals", "name": "approval_role_heading", "model": model,
                                          "res_id": heading.id, "noupdate": True})
        manager[field] = heading.id
