/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import {
    BooleanToggleField,
    booleanToggleField,
} from "@web/views/fields/boolean_toggle/boolean_toggle_field";

class VatRegisteredToggle extends BooleanToggleField {
    setup() {
        super.setup();
        this.actionService = useService("action");
    }

    // onChange receives the new boolean value directly, not a DOM event.
    async onChange(newValue) {
        if (newValue) {
            // OFF → ON: open the migration wizard instead of writing the field.
            // Don't call super — the field stays false; OWL re-renders accordingly.
            await this.actionService.doAction({
                type: "ir.actions.act_window",
                name: "VAT Registration Migration",
                res_model: "ebm.vat.migration.wizard",
                // Inline (client-built) actions must supply `views` explicitly —
                // unlike server-loaded actions, `view_mode` alone is not expanded,
                // and _preprocessAction does action.views.map(...).
                views: [[false, "form"]],
                view_mode: "form",
                target: "new",
                context: { default_company_id: this.props.record.resId },
            });
        } else {
            // ON → OFF (testing-mode reversal): pass through to normal behaviour.
            await super.onChange(newValue);
        }
    }
}

registry.category("fields").add("vat_registered_toggle", {
    ...booleanToggleField,
    component: VatRegisteredToggle,
});
