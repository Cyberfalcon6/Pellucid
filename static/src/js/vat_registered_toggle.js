/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const fieldsRegistry = registry.category("fields");

// Grab the descriptor object {component, supportedTypes, ...} from the registry
// instead of importing from a path that can shift across Odoo versions.
const booleanToggleDescriptor = fieldsRegistry.get("boolean_toggle");
const BooleanToggleField = booleanToggleDescriptor && booleanToggleDescriptor.component;

class VatRegisteredToggle extends BooleanToggleField {
    setup() {
        super.setup();
        this.actionService = useService("action");
    }

    // Odoo 19 BooleanToggleField uses a CheckBox component whose onChange
    // callback receives the new boolean value directly — NOT a DOM event.
    // (Odoo 17 passed ev.target.checked; 19 passes the value itself.)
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

fieldsRegistry.add("vat_registered_toggle", {
    ...booleanToggleDescriptor,
    component: VatRegisteredToggle,
});
