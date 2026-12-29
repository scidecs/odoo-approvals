# -*- coding: utf-8 -*-
{
    "name": "Document Approvals",
    "summary": "Multi-step approval for any Odoo document, by amount",
    "description": """
Document Approvals
==================
Multi-step approval for any Odoo document, by amount. Free, for Odoo 17, 18, 19 and 20, Community and Enterprise.
""",
    "version": "18.0.1.0.0",
    "category": "Productivity",
    "author": "Scidecs",
    "maintainer": "Scidecs",
    "website": "https://www.scidecs.com/contact?source=odoo-store-approvals",
    "support": "hello@scidecs.com",
    "license": "LGPL-3",
    "depends": ["base", "web", "mail"],
    "data": [
        "security/groups.xml",
        "security/ir.model.access.csv",
        "security/ir_rule_data.xml",
        "data/approval_data.xml",
        "views/approval_request_views.xml",
        "views/approval_setup_views.xml",
        "views/approval_rule_views.xml",
        "views/approval_absence_views.xml",
        "views/menus.xml",
        "data/scidecs_usage_data.xml",
    ],
    "assets": {"web.assets_backend": ["scidecs_approvals/static/src/band/*"]},
    "images": ["static/description/cover.png"],
    "application": True,
    "installable": True,
    "auto_install": False,
}
