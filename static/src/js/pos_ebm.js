/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { Component, useState, useRef, reactive } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";

/**
 * ─────────────────────────────────────────────────────────────
 *  EBM: B2B Purchase Code Dialog
 *
 *  Shown when a business customer (with a valid TIN) is
 *  attached to a POS order and the ebm_enforce_purchase_code
 *  setting is enabled.  The cashier must enter the RRA Purchase
 *  Code before the VSDC signing step can proceed.
 * ─────────────────────────────────────────────────────────────
 */
class EbmPurchaseCodeDialog extends Component {
    static template = "rra_ebm_connector.EbmPurchaseCodeDialog";
    static components = { Dialog };
    static props = {
        partnerName: String,
        close: Function,
    };

    setup() {
        this.state = useState({ code: "" });
        this.inputRef = useRef("codeInput");
    }

    confirm() {
        this.props.close({ confirmed: true, payload: { code: this.state.code } });
    }

    cancel() {
        this.props.close({ confirmed: false, payload: { code: "" } });
    }
}

/**
 * ─────────────────────────────────────────────────────────────
 *  EBM: Refund Reason Dialog
 *
 *  Shown when a refund order is validated. Mirrors the
 *  ebm_refund_reason Selection field on account.move (backend
 *  credit notes). The cashier selects the reason code before
 *  VSDC signing so the correct rfdRsnCd is sent to RRA.
 *
 *  Reason codes mirror REFUND_REASON_CODES in account_move.py.
 * ─────────────────────────────────────────────────────────────
 */
class EbmRefundReasonDialog extends Component {
    static template = "rra_ebm_connector.EbmRefundReasonDialog";
    static components = { Dialog };
    static props = {
        close: Function,
    };

    static REFUND_REASONS = [
        { code: '01', label: '01 - Missing Quantity' },
        { code: '02', label: '02 - Missing Item' },
        { code: '03', label: '03 - Damaged' },
        { code: '04', label: '04 - Wasted' },
        { code: '05', label: '05 - Raw Material Shortage' },
        { code: '06', label: '06 - Refund' },
        { code: '07', label: '07 - Wrong Customer TIN' },
        { code: '08', label: '08 - Wrong Customer name' },
        { code: '09', label: '09 - Wrong Amount/price' },
        { code: '10', label: '10 - Wrong Quantity' },
        { code: '11', label: '11 - Wrong Item(s)' },
        { code: '12', label: '12 - Wrong tax type' },
        { code: '13', label: '13 - Other reason' },
    ];

    setup() {
        // Default to '04' (Wasted) — same neutral default used server-side fallback.
        this.state = useState({ reason: '04' });
        this.reasons = EbmRefundReasonDialog.REFUND_REASONS;
    }

    select(code) {
        this.state.reason = code;
    }

    confirm() {
        this.props.close({ confirmed: true, payload: { reason: this.state.reason } });
    }

    cancel() {
        this.props.close({ confirmed: false, payload: { reason: '04' } });
    }
}

class EbmReceiptTypeDialog extends Component {
    static template = "rra_ebm_connector.EbmReceiptTypeDialog";
    static components = { Dialog };
    static props = {
        currentType: String,
        close: Function,
        onConfirm: Function,
        onCancel: { type: Function, optional: true },
    };

    setup() {
        this.state = useState({ type: this.props.currentType || "N" });
    }

    select(type) {
        this.state.type = type;
    }

    confirm() {
        this.props.onConfirm(this.state.type);
        this.props.close();
    }

    cancel() {
        if (this.props.onCancel) this.props.onCancel();
        this.props.close();
    }
}

patch(PosOrder.prototype, {
    setup(...args) {
        super.setup(...args);
        const vals = args[0] || {};
        this.ebm_sales_ty_cd = vals.ebm_sales_ty_cd || "N";
    },
});

patch(PaymentScreen.prototype, {
    async openReceiptTypeDialog() {
        const order = this.currentOrder;
        if (!order) return;

        // dialog.add() returns a close function in Odoo 17+, not a Promise.
        // Wrap in a Promise so we can await the user's choice.
        const ebmType = await new Promise((resolve) => {
            this.dialog.add(EbmReceiptTypeDialog, {
                currentType: order.ebm_sales_ty_cd || "N",
                onConfirm: (type) => resolve(type),
                onCancel:  ()     => resolve(null),
            });
        });

        if (!ebmType) return;

        order.ebm_sales_ty_cd = ebmType;

        if (typeof order.id === "number") {
            await this.pos.orm.write("pos.order", [order.id], {
                ebm_sales_ty_cd: ebmType,
            });
        }
    },
});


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
    /**
     * Identify a B2B customer — mirrors the server-side _is_ebm_b2b_customer() logic.
     * Returns true if the partner is a company OR has a valid 9-digit TIN
     * that is NOT the generic B2C placeholder (999999999).
     */
    _ebmIsB2BPartner(partner) {
        if (!partner) return false;
        const vat = (partner.vat || '').trim();
        const isBiz = partner.is_company || (vat.length === 9 && /^\d{9}$/.test(vat));
        return isBiz && vat !== '999999999';
    },

    async afterOrderValidation(...args) {
        // Run original first (handles printing, preparation display, etc.)
        const result = await super.afterOrderValidation(...args);

        try {
            const company = this.pos.company;
            if (!company || !company.ebm_enabled || !company.ebm_initialized) return result;

            const order = this.order;
            if (!order) return result;

            // ── B2B Purchase Code gate ────────────────────────────────────────
            if (company.ebm_enforce_purchase_code) {
                const partner = order.get_partner();
                if (this._ebmIsB2BPartner(partner) && !order.ebm_purchase_code) {
                    const { confirmed, payload } = await this.pos.dialog.add(
                        EbmPurchaseCodeDialog,
                        { partnerName: partner.name }
                    );
                    if (!confirmed || !payload.code) {
                        // User cancelled — do not block order (it's already saved),
                        // but warn; code will be missing from VSDC payload.
                        console.warn("[EBM] B2B Purchase Code was not provided. VSDC may reject with error 881.");
                    } else {
                        order.ebm_purchase_code = payload.code.trim();
                        // Persist to the server record so the queue picks it up
                        await this.pos.orm.write('pos.order', [order.id], {
                            ebm_purchase_code: order.ebm_purchase_code,
                        });
                        console.log("[EBM] Purchase Code saved:", order.ebm_purchase_code);
                    }
                }
            }

            // ── Refund Reason gate ────────────────────────────────────────────
            // Mirrors the ebm_refund_reason Selection field on account.move credit notes.
            // The cashier selects the reason; process_ebm_sync detects the mismatch with
            // the initial '04' default and re-enqueues with the correct rfdRsnCd.
            const isRefund = (order.amount_total || 0) < 0;
            if (isRefund && !order.ebm_refund_reason) {
                const { confirmed: rConfirmed, payload: rPayload } = await this.pos.dialog.add(
                    EbmRefundReasonDialog,
                    {}
                );
                const selectedReason = (rConfirmed && rPayload.reason) ? rPayload.reason : '04';
                order.ebm_refund_reason = selectedReason;
                if (typeof order.id === 'number') {
                    await this.pos.orm.write('pos.order', [order.id], {
                        ebm_refund_reason: order.ebm_refund_reason,
                    });
                    console.log("[EBM] Refund reason saved:", order.ebm_refund_reason);
                }
            }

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

            // Persist the receipt type selected in the UI before signing.
            // orm.write in openReceiptTypeDialog is skipped when the order hasn't
            // been synced yet (UUID id), so we always write it here where the
            // integer id is guaranteed.
            await this.pos.orm.write('pos.order', [order.id], {
                ebm_sales_ty_cd: order.ebm_sales_ty_cd || 'N',
            });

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
 *
 *  Uses a reactive() object so OWL templates update immediately
 *  when connectivity changes — direct property assignment on a
 *  plain model record isn't guaranteed to trigger re-renders.
 *
 *  Polling is adaptive:
 *    • Online  → check every 30 s (low overhead)
 *    • Offline → check every 15 s (recover quickly)
 * ─────────────────────────────────────────────────────────────
 */
patch(PosStore.prototype, {
    async setup() {
        // Declare reactive state BEFORE super so templates can bind on first render.
        this.ebmState = reactive({ vsdcStatus: 'unknown', checking: false });
        this._vsdcPollTimer = null;

        try {
            const res = await super.setup(...arguments);

            // VALIDATION: Check user configuration AFTER super.setup completes
            // This prevents "this.config is undefined" errors by catching misconfiguration early
            try {
                const validation = await this.orm.call("pos.session", "validate_user_for_pos", []);
                if (validation.status === 'error') {
                    throw new Error(validation.message);
                }
            } catch (validationErr) {
                console.error("[EBM] User validation failed:", validationErr);
                throw new Error(
                    "POS Configuration Error:\n" +
                    (validationErr.message || "User is not properly configured for POS access.\n\n" +
                    "Please contact your administrator.")
                );
            }

            if (this.company.ebm_enabled && this.company.ebm_initialized) {
                await this.refreshVsdcStatus();   // immediate first check
                this._scheduleVsdcPoll();
            }

            return res;
        } catch (err) {
            // Log full error for debugging
            console.error("[EBM] POS Setup Error:", err);

            // If setup fails due to missing user/employee configuration,
            // provide a friendly error message instead of cryptic stack trace
            const errorMsg = err?.message || String(err);
            if (errorMsg.includes("Employee") || errorMsg.includes("pos_role")) {
                throw new Error(
                    "Configuration Error: User does not have an Employee record or POS Role assigned.\n\n" +
                    "Please contact your administrator to:\n" +
                    "1. Create an Employee record for you\n" +
                    "2. Link it to your user account\n" +
                    "3. Assign a POS Role (Cashier, Waiter, or Manager)"
                );
            }

            // For other errors, check if it's a data processing error
            if (errorMsg.includes("Cannot read") || errorMsg.includes("undefined")) {
                throw new Error(
                    "POS Configuration Error: Missing or incomplete setup.\n\n" +
                    "Please contact your administrator to verify your user account is properly configured.\n" +
                    "Error details: " + errorMsg
                );
            }

            throw err;
        }
    },

    _scheduleVsdcPoll() {
        clearTimeout(this._vsdcPollTimer);
        const delay = this.ebmState.vsdcStatus === 'online' ? 30_000 : 15_000;
        this._vsdcPollTimer = setTimeout(async () => {
            await this.refreshVsdcStatus();
            if (this.company.ebm_enabled && this.company.ebm_initialized) this._scheduleVsdcPoll();
        }, delay);
    },

    async refreshVsdcStatus() {
        if (!this.company.ebm_enabled || !this.company.ebm_initialized) return;
        if (this.ebmState.checking) return;   // prevent concurrent pings

        const prev = this.ebmState.vsdcStatus;
        this.ebmState.checking = true;

        try {
            const companyId = this.company.id;
            await this.orm.call("res.company", "action_vsdc_heartbeat", [[companyId]]);
            const rows = await this.orm.read("res.company", [companyId], ["ebm_vsdc_status"]);
            const next = rows?.[0]?.ebm_vsdc_status || 'offline';
            this.ebmState.vsdcStatus = next;

            if (prev !== 'online' && next === 'online') {
                this.notification.add(
                    'EBM connection restored — receipts will be signed normally.',
                    { type: 'success', sticky: false }
                );
            }
        } catch (_err) {
            this.ebmState.vsdcStatus = 'offline';
            if (prev === 'online') {
                this.notification.add(
                    'EBM VSDC is unreachable. Receipts will print as PENDING and be signed automatically once connectivity is restored.',
                    { type: 'warning', sticky: true }
                );
            }
        } finally {
            this.ebmState.checking = false;
        }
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

    formatEbmAmount(amount) {
        const value = Number(amount);
        if (Number.isNaN(value)) {
            return "0.00";
        }
        return value.toFixed(2);
    },

    getPhoneTin(phone) {
        if (!phone) return "";
        const digits = phone.split("").filter(c => c >= "0" && c <= "9").join("");
        return digits.length >= 9 ? digits.slice(-9) : "";
    },

    /**
     * Returns the net applied amount for each payment line — what was actually
     * applied to the bill, not what was physically tendered.
     *
     * For a 10,000 sale paid with 12,000 cash: returns 10,000 (not 12,000).
     * For split payments (7,000 cash + 3,000 mobile = 10,000): returns each as-is.
     * For refunds: returns the absolute value of each line.
     *
     * This aligns with the 80mm backend receipt which shows total_amount for the
     * payment method, never the tendered amount.
     */
    getAppliedPaymentLines(paymentLines, orderTotal) {
        if (!paymentLines || !paymentLines.length) return [];
        const isRefund = orderTotal < 0;
        const target = Math.abs(orderTotal);

        const relevant = paymentLines.filter(p => {
            const amt = p.getAmount();
            return isRefund ? amt < 0 : amt > 0;
        });

        let remaining = target;
        return relevant.map(p => {
            const tendered = Math.abs(p.getAmount());
            const applied = Math.min(tendered, remaining);
            remaining = Math.max(0, remaining - applied);
            return { line: p, amount: applied };
        }).filter(e => e.amount > 0);
    },

    getReceiptDate() {
        const date = this.order.date_order;
        if (!date) return "";
        if (date.toFormat) {
            return date.setZone("Africa/Kigali").toFormat("dd/MM/yyyy");
        }
        const d = new Date(date);
        return d.toLocaleDateString("en-GB");
    },

    getReceiptTime() {
        const date = this.order.date_order;
        if (!date) return "";
        if (date.toFormat) {
            return date.setZone("Africa/Kigali").toFormat("HH:mm:ss");
        }
        const d = new Date(date);
        return d.toLocaleTimeString("en-GB", { hour12: false });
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
