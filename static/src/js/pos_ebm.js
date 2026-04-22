/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";

/**
 * EBM Immediate Sync
 * ------------------
 * After each POS order is saved to the server, fire a background RPC to
 * `pos.order.process_ebm_sync`. This triggers the VSDC API call in its
 * own isolated transaction — completely separate from the order creation
 * transaction — so there is zero lock contention on the POS order row.
 *
 * When VSDC responds (usually within 1-3 seconds), the method returns
 * the receipt data and we update the reactive order object so the receipt
 * template automatically re-renders, replacing "PENDING" with the real
 * signature and internal data.
 *
 * If VSDC is unavailable or the sync fails for any reason, the receipt
 * stays as "PENDING" and the cron job will pick it up within 1 minute
 * as a safety net.
 */
patch(PosStore.prototype, {
    /**
     * Override the order push to trigger EBM sync after a successful save.
     */
    async _processOrder(order, draft, orderUids) {
        const result = await super._processOrder(order, draft, orderUids);

        // Only attempt sync if EBM is enabled for this company
        const company = this.company;
        if (company && company.ebm_enabled) {
            // The server-side ID is available after _processOrder resolves
            const serverId = order.server_id;
            if (serverId) {
                // Fire-and-forget: do NOT await here — the cashier should
                // never be blocked waiting for the VSDC response.
                this._triggerEbmSync(order, serverId);
            }
        }

        return result;
    },

    /**
     * Calls `pos.order.process_ebm_sync` on the server asynchronously.
     * Updates the local order object with real EBM data once received.
     *
     * @param {Object} order  - The local PosOrder object
     * @param {Number} serverId - The server-side pos.order ID
     */
    async _triggerEbmSync(order, serverId) {
        try {
            const data = await this.orm.call(
                "pos.order",
                "process_ebm_sync",
                [[serverId]],
            );

            if (data && data.ebm_status === "sent") {
                // Update reactive properties on the order so receipt re-renders
                order.ebm_status          = data.ebm_status;
                order.ebm_rcpt_no         = data.ebm_rcpt_no;
                order.ebm_rcpt_sign       = data.ebm_rcpt_sign;
                order.ebm_intrl_data      = data.ebm_intrl_data;
                order.ebm_vsdc_rcpt_date  = data.ebm_vsdc_rcpt_date;
                order.ebm_sdc_id          = data.ebm_sdc_id;
                order.ebm_mrc_no          = data.ebm_mrc_no;
            }
        } catch (error) {
            // Non-fatal: cron will retry. Log for diagnostics only.
            console.warn("[EBM] Immediate sync failed, cron will retry:", error);
        }
    },
});