/** @odoo-module **/
// Written for OWL 2 (Odoo 17 to 19) and OWL 3 (Odoo 20): plain hooks, no static props on OWL 3, "this." in templates.
import * as owl from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";

export class ApprovalBand extends owl.Component {
    static template = "scidecs_approvals.Band";

    setup() {
        if (owl.useProps) {
            this.props = owl.useProps(); // Owl 3 (Odoo 20)
        }
        this.orm = useService("orm");
        this.actionService = useService("action");
        this.state = (owl.proxy || owl.useState)({ data: false, busy: false });
        this.loading = 0;
        owl.onWillStart(() => this.load());
        // The form tells its model when a record was loaded, saved or changed. Only the first two matter here.
        useBus(this.props.record.model.bus, "update", () => {
            clearTimeout(this.timer);
            this.timer = setTimeout(() => {
                if (!this.record.dirty) {
                    this.load();
                }
            }, 150);
        });
        owl.onWillUnmount(() => {
            clearTimeout(this.timer);
            this.gone = true;
        });
    }

    get record() {
        return this.props.record;
    }

    async load() {
        const turn = ++this.loading;
        const { resModel, resId } = this.record;
        const data = resId
            ? await this.orm.silent.call("approval.flow.rule", "document_status", [resModel, resId])
            : false;
        if (!this.gone && turn === this.loading) {
            this.state.data = data;
        }
    }

    get data() {
        return this.state.data;
    }

    get color() {
        return { needed: "warning", pending: "info", approved: "success", refused: "danger" }[this.data.state];
    }

    get title() {
        const { state, button, result, requester } = this.data;
        if (state === "pending") {
            return this.data.can_decide ? _t("%s asks for your approval", requester) : _t("Waiting for approval");
        }
        if (state === "approved") {
            return result === "done" ? _t("Approved") : _t("Approved. Press %s to finish.", button || _t("the button"));
        }
        if (state === "refused") {
            return _t("Approval refused");
        }
        return button ? _t("%s needs approval", button) : _t("This document needs approval");
    }

    get refusedText() {
        const { by, reason } = this.data.refused;
        return _t("Refused by %(name)s: %(reason)s", { name: by, reason });
    }

    get changedText() {
        return _t("Changed since it was approved: %s", this.data.changed.join(", "));
    }

    stepClass(step) {
        return {
            waiting: "text-muted",
            asked: "fw-bold",
            approved: "text-success",
            refused: "text-danger",
        }[step.state];
    }

    // Odoo 20 draws icons with another font, under other names.
    stepIcon(step) {
        return {
            waiting: ["fa-circle-o", "radio_button_unchecked"],
            asked: ["fa-clock-o", "schedule"],
            approved: ["fa-check-circle", "check_circle"],
            refused: ["fa-times-circle", "cancel"],
        }[step.state][owl.useProps ? 1 : 0];
    }

    get newIcons() {
        return Boolean(owl.useProps);
    }

    async run(callback) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            if (this.record.isInEdition !== false && this.record.dirty && !(await this.record.save())) {
                return;
            }
            const action = await callback();
            if (action && action.tag === "display_notification") {
                action.params.next = undefined; // the form is reloaded below
            }
            if (action && action.type) {
                await this.actionService.doAction(action, { onClose: () => this.refresh() });
            }
            if (!action || action.target !== "new") {
                await this.refresh();
            }
        } finally {
            this.state.busy = false;
        }
    }

    async refresh() {
        if (!this.gone) {
            await this.record.load();
            await this.load();
        }
    }

    ask() {
        return this.run(() =>
            this.orm.call("approval.flow.rule", "ask", [this.record.resModel, this.record.resId])
        );
    }

    press(method) {
        return this.run(() => this.orm.call("approval.flow.request", method, [[this.data.request_id]]));
    }

    open() {
        return this.actionService.doAction({
            type: "ir.actions.act_window",
            res_model: "approval.flow.request",
            res_id: this.data.request_id,
            views: [[false, "form"]],
        });
    }
}

if (!owl.useProps) {
    ApprovalBand.props = { "*": true };
}

registry.category("view_widgets").add("scidecs_approval_band", { component: ApprovalBand });
