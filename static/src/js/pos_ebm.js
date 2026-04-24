/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";

/**
 * ─────────────────────────────────────────────────────────────
 *  EBM: Trigger VSDC signing inside afterOrderValidation()
 *
 *  WHY HERE:
 *    afterOrderValidation() is called at the very end of finalizeValidation(),
 *    which runs while ui.block() is active (the spinner is showing).
 *    Navigation to ReceiptScreen only happens AFTER it resolves.
 *    By awaiting process_ebm_sync here, the receipt screen will render
 *    with the signed data already populated — no flash of the warning banner.
 *
 *  HOW WE GET THE SERVER ID:
 *    The order's local .id is set to the server integer ID once it has been
 *    saved via syncAllOrders. We confirm it's a number (not a UUID string)
 *    before calling the server.
 * ─────────────────────────────────────────────────────────────
 */
patch(OrderPaymentValidation.prototype, {
    async afterOrderValidation(...args) {
        // Run original first (handles printing, preparation display, etc.)
        const result = await super.afterOrderValidation(...args);

        try {
            const companyId = this.pos.config.company_id[0];
            const company = this.pos.models['res.company'].get(companyId);
            if (!company || !company.ebm_enabled) return result;

            const order = this.order;
            if (!order) return result;

            // The order must have been saved to the server already (integer ID).
            // If it's still a UUID string, it failed to sync — skip.
            if (typeof order.id !== 'number') {
                console.warn("[EBM] Order has no server ID yet — skipping immediate sync.");
                return result;
            }

            // Skip if already signed.
            if (order.ebm_rcpt_sign || order.ebm_status === 'sent') {
                console.log("[EBM] Order already signed, skipping.");
                return result;
            }

            console.log("[EBM] afterOrderValidation — triggering immediate VSDC sync for server order", order.id);

            const data = await this.pos.orm.call("pos.order", "process_ebm_sync", [[order.id]]);
            if (data && data.ebm_status === "sent") {
                order.ebm_status         = "sent";
                order.ebm_rcpt_no        = data.ebm_rcpt_no;
                order.ebm_intrl_data     = data.ebm_intrl_data;
                order.ebm_rcpt_sign      = data.ebm_rcpt_sign;
                order.ebm_qr_url         = data.ebm_qr_url;
                order.ebm_vsdc_rcpt_date = data.ebm_vsdc_rcpt_date;
                order.ebm_sdc_id         = data.ebm_sdc_id;
                order.ebm_mrc_no         = data.ebm_mrc_no;
                order.ebm_rcpt_ty        = data.ebm_rcpt_ty;
                console.log("[EBM] Signed. Receipt No:", data.ebm_rcpt_no, "Sign:", data.ebm_rcpt_sign);
            } else {
                console.warn("[EBM] process_ebm_sync returned non-sent status:", data);
            }
        } catch (err) {
            console.error("[EBM] Immediate VSDC sync failed (cron will retry):", err);
        }

        return result;
    },
});

/**
 * ─────────────────────────────────────────────────────────────
 *  EBM: VSDC heartbeat monitor on PosStore
 * ─────────────────────────────────────────────────────────────
 */
patch(PosStore.prototype, {
    async refreshVsdcStatus() {
        if (!this.company.ebm_enabled) return;
        try {
            const companyId = this.config.company_id[0];
            await this.orm.call("res.company", "action_vsdc_heartbeat", [[companyId]]);
            const data = await this.orm.read("res.company", [companyId], ["ebm_vsdc_status"]);
            if (data && data[0]) {
                this.company.ebm_vsdc_status = data[0].ebm_vsdc_status;
            }
        } catch (error) {
            console.error("VSDC Heartbeat error:", error);
            this.company.ebm_vsdc_status = 'offline';
        }
    },

    async setup() {
        const res = await super.setup(...arguments);
        if (this.company.ebm_enabled) {
            setInterval(() => this.refreshVsdcStatus(), 30000);
            this.refreshVsdcStatus();
        }
        return res;
    },
});

/**
 * ─────────────────────────────────────────────────────────────
 *  EBM: Receipt formatting helpers
 * ─────────────────────────────────────────────────────────────
 */
patch(OrderReceipt.prototype, {
    formatEbmString(str) {
        if (!str || str === "PENDING") return str;
        const clean = str.replace(/-/g, "");
        const chunks = clean.match(/.{1,4}/g);
        return chunks ? chunks.join("-") : clean;
    },

    /**
     * Returns tax categories (A, B, C, D) with taxable and tax amounts.
     * Primary source: order.prices.taxDetails (live Odoo 19 structure).
     * Fallback: compute from order lines (when loaded from server history).
     */
    getEbmTaxTotals() {
        const totals = {
            'A': { taxable: 0.0, tax: 0.0, rate: 'EX' },
            'B': { taxable: 0.0, tax: 0.0, rate: '18.00%' },
            'C': { taxable: 0.0, tax: 0.0, rate: '0.00%' },
            'D': { taxable: 0.0, tax: 0.0, rate: '0.00%' }
        };

        // ── Primary: Odoo 19 taxDetails structure ─────────────────────────────
        const taxGroups = this.order.prices?.taxDetails?.subtotals?.[0]?.tax_groups;
        if (taxGroups && taxGroups.length > 0) {
            for (const group of taxGroups) {
                const label = (group.group_label || group.group_name || "").toUpperCase();
                let key = null;
                if (/\bA\b/.test(label)) key = 'A';
                else if (/\bB\b/.test(label)) key = 'B';
                else if (/\bC\b/.test(label)) key = 'C';
                else if (/\bD\b/.test(label)) key = 'D';

                if (key) {
                    totals[key].taxable += (group.base_amount_currency ?? group.base_amount ?? 0);
                    totals[key].tax     += (group.tax_amount_currency  ?? group.tax_amount  ?? 0);
                }
            }
        } else if (this.order.lines && this.order.lines.length > 0) {
            // ── Fallback: compute from order lines ─────────────────────────
            for (const line of this.order.lines) {
                const taxTy = line.product_id?.product_tmpl_id?.ebm_tax_ty_cd || 'B';
                const key = ['A','B','C','D'].includes(taxTy) ? taxTy : 'B';
                const taxable = Math.abs(line.price_subtotal || 0);
                const total   = Math.abs(line.price_subtotal_incl || 0);
                totals[key].taxable += taxable;
                totals[key].tax     += Math.abs(total - taxable);
            }
        }

        return Object.entries(totals).map(([key, val]) => ({
            label: key,
            rate_label: val.rate,
            taxable: val.taxable,
            tax: val.tax
        }));
    },
});