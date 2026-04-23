/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";

/**
 * EBM Immediate Sync & Formatting
 */
patch(PosStore.prototype, {
    /**
     * Override syncAllOrders to trigger EBM sync after a successful server save.
     */
    async syncAllOrders(options = {}) {
        const result = await super.syncAllOrders(options);
        
        try {
            const companyId = this.config.company_id[0];
            const company = this.models['res.company'].get(companyId);
            
            if (company && company.ebm_enabled) {
                // Find orders that were just synced but don't have EBM data yet
                const ordersToSync = this.models["pos.order"].filter(
                    o => o.finalized && o.isSynced && (!o.ebm_status || o.ebm_status === 'pending')
                );
                
                for (const order of ordersToSync) {
                    if (order.server_id) {
                        this._triggerEbmSync(order, order.server_id);
                    }
                }
            }
        } catch (err) {
            console.error("EBM Sync Trigger Error:", err);
        }
        
        return result;
    },

    /**
     * Calls `pos.order.process_ebm_sync` on the server asynchronously.
     */
    async _triggerEbmSync(order, serverId) {
        try {
            const data = await this.orm.call("pos.order", "process_ebm_sync", [[serverId]]);
            if (data && data.ebm_status === "sent") {
                order.ebm_status          = "sent";
                order.ebm_rcpt_no         = data.ebm_rcpt_no;
                order.ebm_intrl_data      = data.ebm_intrl_data;
                order.ebm_rcpt_sign       = data.ebm_rcpt_sign;
                order.ebm_qr_url          = data.ebm_qr_url;
                order.ebm_vsdc_rcpt_date  = data.ebm_vsdc_rcpt_date;
                order.ebm_sdc_id          = data.ebm_sdc_id;
                order.ebm_mrc_no          = data.ebm_mrc_no;
                order.ebm_rcpt_ty         = data.ebm_rcpt_ty;
            }
        } catch (error) {
            console.warn("[EBM] Immediate sync failed, cron will retry:", error);
        }
    },

    /**
     * Refresh VSDC status from server.
     */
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
            // Check status every 30 seconds
            setInterval(() => this.refreshVsdcStatus(), 30000);
            this.refreshVsdcStatus();
        }
        return res;
    },
});

patch(OrderReceipt.prototype, {
    formatEbmString(str) {
        if (!str || str === "PENDING") return str;
        const clean = str.replace(/-/g, "");
        const chunks = clean.match(/.{1,4}/g);
        return chunks ? chunks.join("-") : clean;
    },

    /**
     * Returns tax categories (A, B, C, D) with taxable and tax amounts.
     */
    getEbmTaxTotals() {
        const totals = {
            'A': { taxable: 0.0, tax: 0.0, rate: 'EX' },
            'B': { taxable: 0.0, tax: 0.0, rate: '18.00%' },
            'C': { taxable: 0.0, tax: 0.0, rate: '0.00%' },
            'D': { taxable: 0.0, tax: 0.0, rate: '0.00%' }
        };
        
        const taxDetails = this.order.prices?.taxDetails;
        if (taxDetails && taxDetails.subtotals) {
            for (const subtotal of taxDetails.subtotals) {
                if (subtotal.tax_groups) {
                    for (const group of subtotal.tax_groups) {
                        const label = (group.group_label || group.group_name || "").toUpperCase();
                        let key = null;
                        if (label.includes("A")) key = 'A';
                        else if (label.includes("B")) key = 'B';
                        else if (label.includes("C")) key = 'C';
                        else if (label.includes("D")) key = 'D';
                        
                        if (key) {
                            totals[key].taxable += group.tax_base_amount_currency || 0;
                            totals[key].tax += group.tax_amount_currency || 0;
                        }
                    }
                }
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