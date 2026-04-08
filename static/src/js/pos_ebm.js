/** @odoo-module **/
/**
 * RRA EBM POS Integration
 * =======================
 * - Patches the POS OrderReceipt component to display EBM receipt number,
 *   internal data, and signature on the receipt printout.
 * - Auto-triggers re-send on order completion if EBM status is pending.
 */

import { patch } from "@web/core/utils/patch";
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";

patch(OrderReceipt.prototype, {
    setup() {
        super.setup(...arguments);
    },

    /**
     * Returns EBM receipt data for the current order (if available).
     * Called from the receipt QWeb template via t-esc.
     */
    get ebmReceiptData() {
        const order = this.props.data;
        return {
            rcptNo: order.ebm_rcpt_no || "",
            intrlData: order.ebm_intrl_data || "",
            rcptSign: order.ebm_rcpt_sign || "",
            vsdcDate: order.ebm_vsdc_rcpt_date || "",
        };
    },

    get hasEbmData() {
        const d = this.ebmReceiptData;
        return !!(d.rcptNo || d.intrlData);
    },
});
