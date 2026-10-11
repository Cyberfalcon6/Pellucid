/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { Component, useState, useRef, reactive } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";

/**
 * Returns true if the POS partner qualifies as a B2B customer for EBM purposes:
 * a company partner OR any partner with a valid 9-digit Rwandan TIN (not 999999999).
 * Mirrors the server-side _is_ebm_b2b_customer() / _ebmIsB2BPartner logic.
 */
function _ebmIsB2BPartner(partner) {
    if (!partner) return false;
    const vat = (partner.vat || '').trim();
    const isBiz = partner.is_company || (vat.length === 9 && /^\d{9}$/.test(vat));
    return isBiz && vat !== '999999999';
}

/**
 * True when the order is a refund, BEFORE the order has ever been synced.
 *
 * order.amount_total is NOT live: core only writes it in setOrderPrices()
 * when the order is pushed to the backend. On a fresh refund it's undefined,
 * so any `amount_total < 0` check silently reads "not a refund" until a
 * (failed) validation attempt syncs the order. Use the is_refund flag the
 * ticket screen sets at refund creation, plus the live priceIncl getter to
 * also catch manually keyed negative orders — mirrors the server-side
 * `order.is_refund or order.amount_total < 0`.
 */
function _ebmIsRefundOrder(order) {
    if (!order) return false;
    if (order.isRefund) return true;
    try {
        return (order.priceIncl ?? order.amount_total ?? 0) < 0;
    } catch (e) {
        return (order.amount_total || 0) < 0;
    }
}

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
    static template = "pellucid.EbmPurchaseCodeDialog";
    static components = { Dialog };
    static props = {
        partnerName: String,
        close: Function,
        currentCode: { type: String, optional: true },
        onConfirm: { type: Function, optional: true },
        onCancel:  { type: Function, optional: true },
    };

    setup() {
        this.state = useState({ code: this.props.currentCode || "" });
        this.inputRef = useRef("codeInput");
    }

    confirm() {
        if (this.props.onConfirm) this.props.onConfirm(this.state.code.trim());
        this.props.close();
    }

    cancel() {
        if (this.props.onCancel) this.props.onCancel();
        this.props.close();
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
    static template = "pellucid.EbmRefundReasonDialog";
    static components = { Dialog };
    static props = {
        close: Function,
        onConfirm: { type: Function, optional: true },
        onCancel:  { type: Function, optional: true },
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
        this.state = useState({ reason: null });
        this.reasons = EbmRefundReasonDialog.REFUND_REASONS;
    }

    select(code) {
        this.state.reason = code;
    }

    confirm() {
        if (this.props.onConfirm) this.props.onConfirm(this.state.reason);
        this.props.close({ confirmed: true, payload: { reason: this.state.reason } });
    }

    cancel() {
        if (this.props.onCancel) this.props.onCancel();
        this.props.close({ confirmed: false, payload: {} });
    }
}

class EbmReceiptTypeDialog extends Component {
    static template = "pellucid.EbmReceiptTypeDialog";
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
    async openRefundReasonDialog() {
        const order = this.currentOrder;
        if (!order) return;

        const reason = await new Promise((resolve) => {
            this.dialog.add(EbmRefundReasonDialog, {
                onConfirm: (code) => resolve(code),
                onCancel:  ()     => resolve(null),
            });
        });

        if (!reason) return;

        order.ebm_refund_reason = reason;
        if (typeof order.id === 'number') {
            await this.env.services.orm.write('pos.order', [order.id], {
                ebm_refund_reason: reason,
            });
        }
    },

    getRefundReasonLabel(code) {
        const found = EbmRefundReasonDialog.REFUND_REASONS.find(r => r.code === code);
        return found ? found.label : code;
    },

    // Pre-sync refund check for the payment-screen buttons template —
    // currentOrder.amount_total is unset until the order is first pushed.
    isEbmRefundOrder() {
        return _ebmIsRefundOrder(this.currentOrder);
    },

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
            await this.env.services.orm.write("pos.order", [order.id], {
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
     * B2B purchase-code gate — THE universal hook. Both the normal PaymentScreen
     * flow and restaurant fast-pay (pos_store.validateOrderFast) funnel through
     * OrderPaymentValidation.validateOrder, so patching here (unlike the old
     * PaymentScreen.validateOrder patch) fires on every payment path.
     *
     * Runs BEFORE the order is committed. The collected code is a synced
     * pos.order field (see pos_order._load_pos_data_fields), so it reaches the
     * server with the order — in time for the EBM submission (no [881]).
     *
     * Respects company.ebm_enforce_purchase_code. NOTE: the VSDC bridge itself
     * rejects B2B sales with no purchase code ([881]); keep this setting ON or
     * B2B orders will fail at the bridge.
     */
    async validateOrder(isForceValidate) {
        const company = this.pos.company;
        const order = this.order;

        if (company && company.ebm_enabled && order) {
            const isRefund = _ebmIsRefundOrder(order);

            // ── Non-VAT-registered guard: only Type D products can be sold ──
            // Mirrors sale_order.action_confirm / account_move.action_send_to_ebm.
            // Without this the server-side payload prep silently coerces every
            // line to type D and the sale reaches RRA misclassified. Refunds are
            // exempt (as in account_move) so pre-guard sales stay refundable.
            if (!isRefund && !company.ebm_vat_registered) {
                const nonDLines = order.lines.filter((l) => {
                    const tmpl = l.product_id?.product_tmpl_id;
                    if (!tmpl) return false;
                    // Effective type under a non-VAT company: explicit code, else D.
                    return (tmpl.ebm_effective_tax_ty_cd || tmpl.ebm_tax_ty_cd || 'D') !== 'D';
                });
                if (nonDLines.length) {
                    const names = nonDLines
                        .map((l) => `  • ${l.product_id.display_name || l.product_id.name}`)
                        .join("\n");
                    this.pos.dialog.add(AlertDialog, {
                        title: "VAT Registration Required",
                        body:
                            "Your company is not VAT registered. Only Type D (Non-Taxable) " +
                            "products can be sold.\n\n" +
                            "The following products have a non-D tax type:\n" + names,
                    });
                    return;   // abort before the order is committed
                }
            }

            if (isRefund) {
                const refundLine = order.lines.find(l => l.refunded_orderline_id);
                const originalOrder = refundLine?.refunded_orderline_id?.order_id;

                // ── Inherit EBM sales type (Training/Proforma) from the original order ──
                // RRA has no concept of a "Normal" refund against a Training/Proforma sale —
                // the refund must carry the same classification as what it refunds. Without
                // this, a refund defaults to 'N' regardless of the original, so the training
                // skip in stock_picking._enqueue_stock_to_ebm / pos_order's synthetic stock_io
                // never triggers and the refund's stock movement gets reported to RRA.
                if ((!order.ebm_sales_ty_cd || order.ebm_sales_ty_cd === 'N') && originalOrder?.ebm_sales_ty_cd) {
                    order.ebm_sales_ty_cd = originalOrder.ebm_sales_ty_cd;
                }

                // ── Refund reason gate: before committing so it's on the order at sync time ──
                if (!order.ebm_refund_reason) {
                    const reason = await new Promise((resolve) => {
                        this.pos.dialog.add(EbmRefundReasonDialog, {
                            onConfirm: (code) => resolve(code),
                            onCancel:  ()     => resolve(null),
                        });
                    });
                    if (!reason) return;   // cancelled — abort
                    order.ebm_refund_reason = reason;
                }

                // ── Purchase code for B2B refunds: auto-populate from original order ──
                if (company.ebm_enforce_purchase_code && !order.ebm_purchase_code) {
                    const partner = order.getPartner();
                    if (_ebmIsB2BPartner(partner)) {
                        if (originalOrder?.ebm_purchase_code) {
                            order.ebm_purchase_code = originalOrder.ebm_purchase_code;
                        } else {
                            // Original had no code or can't be resolved — ask cashier
                            const code = await new Promise((resolve) => {
                                this.pos.dialog.add(EbmPurchaseCodeDialog, {
                                    partnerName: partner.name,
                                    onConfirm: (c) => resolve(c),
                                    onCancel:  ()  => resolve(null),
                                });
                            });
                            if (!code) return;
                            order.ebm_purchase_code = code;
                        }
                    }
                }
            } else {
                // ── Normal sale: B2B purchase code gate ──
                if (company.ebm_enforce_purchase_code) {
                    const partner = order.getPartner();
                    // Show dialog if: no code yet, OR code was set but the order was never
                    // successfully sent (payment retry, held order with wrong code, etc.).
                    // Skip only when already confirmed by VSDC (ebm_status === 'sent').
                    const needsCode = !order.ebm_purchase_code || order.ebm_status !== 'sent';
                    if (_ebmIsB2BPartner(partner) && needsCode) {
                        const code = await new Promise((resolve) => {
                            this.pos.dialog.add(EbmPurchaseCodeDialog, {
                                partnerName: partner.name,
                                currentCode: order.ebm_purchase_code || '',
                                onConfirm: (c) => resolve(c),
                                onCancel:  ()  => resolve(null),
                            });
                        });
                        if (!code) return;   // cancelled — abort before the order is committed
                        order.ebm_purchase_code = code;
                    }
                }
            }
        }
        return super.validateOrder(isForceValidate);
    },

    async afterOrderValidation(...args) {
        try {
            const company = this.pos.company;
            const order = this.order;
            if (company && company.ebm_enabled && company.ebm_initialized
                && order && typeof order.id === 'number'
                && !order.ebm_rcpt_sign && order.ebm_status !== 'sent') {

                // ── Persist EBM fields so the server signs with the right codes ──
                const fieldsToWrite = {};
                if (order.ebm_purchase_code) fieldsToWrite.ebm_purchase_code = order.ebm_purchase_code;
                if (order.ebm_refund_reason) fieldsToWrite.ebm_refund_reason = order.ebm_refund_reason;
                fieldsToWrite.ebm_sales_ty_cd = order.ebm_sales_ty_cd || 'N';
                await this.pos.orm.write('pos.order', [order.id], fieldsToWrite);

                // ── Sign with the VSDC BEFORE printing ──
                // The cashier must hand the customer the legal SIGNED receipt, not a
                // provisional one — so we await the single signing round-trip here
                // (the redundant health pre-check was removed server-side, so this is
                // now one quick call). If it fails the cron retries and the receipt
                // prints provisional instead of blocking the till indefinitely.
                await this._syncEbmBackground(order);
            }
        } catch (err) {
            console.error("[EBM] pre-print VSDC sync failed (cron will retry):", err);
        }

        // Print / preparation display now run with the signed data populated.
        return await super.afterOrderValidation(...args);
    },

    _syncEbmBackground(order) {
        console.log("[EBM] VSDC sync started for order", order.id);
        // Returns the promise so callers can await signing before printing.
        // The .catch() below swallows errors (cron retries), so awaiting never throws.
        return this.pos.orm.call("pos.order", "process_ebm_sync", [[order.id]])
            .then((data) => {
                if (data && data.ebm_status === "sent") {
                    order.ebm_status         = "sent";
                    order.ebm_rcpt_no        = data.ebm_rcpt_no;
                    order.ebm_orig_rcpt_no   = data.ebm_orig_rcpt_no;
                    order.ebm_intrl_data     = data.ebm_intrl_data;
                    order.ebm_rcpt_sign      = data.ebm_rcpt_sign;
                    order.ebm_qr_url         = data.ebm_qr_url;
                    order.ebm_vsdc_rcpt_date = data.ebm_vsdc_rcpt_date;
                    order.ebm_sdc_id         = data.ebm_sdc_id;
                    order.ebm_mrc_no         = data.ebm_mrc_no;
                    order.ebm_rcpt_ty        = data.ebm_rcpt_ty;
                    order.ebm_receipt_snapshot = data.ebm_receipt_snapshot;
                    console.log("[EBM] signed. Receipt No:", data.ebm_rcpt_no);
                } else if (data && data.ebm_status === "error") {
                    // Genuine failure, not just "still queued for the cron" (pending/queued).
                    // Rare in the live flow — the 'paid' write() block normally catches a
                    // rejection before this ever runs; this is the race-correction re-dispatch
                    // path (sales-type/refund-reason changed after payment) failing afresh.
                    const msg = "EBM submission failed — this receipt was not signed by RRA. Contact an administrator.";
                    this.pos.notification.add(msg, { type: "danger", sticky: true });
                    console.warn("[EBM] process_ebm_sync non-sent status:", data);
                } else {
                    console.warn("[EBM] process_ebm_sync non-sent status:", data);
                }
            })
            .catch((err) => {
                const msg = err?.data?.message || err?.message || String(err);
                if (/\[88[1-4]\]/.test(msg)) {
                    // Bad purchase code — clear it so the dialog re-appears next time
                    order.ebm_purchase_code = null;
                    this.pos.orm.write('pos.order', [order.id], { ebm_purchase_code: false })
                        .catch(() => {});
                    this.pos.notification.add(msg, { type: 'danger', sticky: true });
                    console.warn("[EBM] purchase code rejected, cleared:", msg);
                } else {
                    console.error("[EBM] background VSDC sync failed (cron will retry):", err);
                }
            });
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
const EBM_PAPER_SIZES = ['80mm', '58mm', 'A4'];

patch(PosStore.prototype, {
    async setup() {
        // Declare reactive state BEFORE super so templates can bind on first render.
        this.ebmState = reactive({ vsdcStatus: 'unknown', checking: false });
        this.ebmPaperSize = reactive({ size: '80mm' });
        this._vsdcPollTimer = null;

        const res = await super.setup(...arguments);

        // Initialise paper size from the per-terminal pos.config setting.
        const cfgSize = this.config?.ebm_receipt_paper_size;
        if (cfgSize && EBM_PAPER_SIZES.includes(cfgSize)) {
            this.ebmPaperSize.size = cfgSize;
        }

        if (this.company.ebm_enabled && this.company.ebm_initialized) {
            await this.refreshVsdcStatus();   // immediate first check
            this._scheduleVsdcPoll();
        }

        return res;
    },

    cycleEbmPaperSize() {
        const idx = EBM_PAPER_SIZES.indexOf(this.ebmPaperSize.size);
        this.ebmPaperSize.size = EBM_PAPER_SIZES[(idx + 1) % EBM_PAPER_SIZES.length];
    },

    /**
     * EBM: one product = one line on the receipt.
     *
     * Core calls this right after creating a new orderline. When the same
     * product at the same price/discount is added, core merges it into the
     * existing line (quantity bumps) — that stays untouched. But when the
     * merge is NOT possible (different price, different discount, or a manual
     * price that disables merging), core would keep a second line for the
     * same product, and that duplicate is exactly what must never reach the
     * printed EBM receipt. In that case: drop the new line, select the
     * existing one, and tell the cashier to adjust it instead.
     *
     * Refund orders are exempt — their lines must mirror the original order.
     * Combo child lines are exempt — they belong to their combo parent.
     */
    tryMergeOrderline(order, line, merge, selectedOrderline) {
        if (
            this.company.ebm_enabled &&
            !line.combo_parent_id &&
            !line.combo_line_ids?.length &&
            !line.refunded_orderline_id &&
            !_ebmIsRefundOrder(order)
        ) {
            const existing = order.lines.find(
                (l) =>
                    l.id !== line.id &&
                    !l.combo_parent_id &&
                    l.product_id &&
                    l.product_id.id === line.product_id?.id
            );
            if (existing && !(merge !== false && existing.canBeMergedWith(line))) {
                const productName = line.product_id?.name || "This product";
                line.delete();
                this.selectOrderLine(order, existing);
                this.dialog.add(AlertDialog, {
                    title: "Product already on the order",
                    body:
                        `"${productName}" is already on this order. ` +
                        "EBM receipts must show one line per product — " +
                        "adjust the quantity (or the price/discount) on the " +
                        "existing line instead of adding a new one.",
                });
                return;
            }
        }
        return super.tryMergeOrderline(...arguments);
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
            // Use the server's authoritative result directly (same check Settings
            // uses). No field read-back — that removes a race and an extra failure
            // point.
            const status = await this.orm.call("res.company", "action_vsdc_heartbeat", [[companyId]]);
            const next = status || 'offline';
            this.ebmState.vsdcStatus = next;

            if (prev !== 'online' && next === 'online') {
                this.notification.add(
                    'EBM connection restored — receipts will be signed normally.',
                    { type: 'success', sticky: false }
                );
            } else if (prev === 'online' && next !== 'online') {
                this.notification.add(
                    'EBM VSDC is unreachable. Receipts will print as PENDING and be signed automatically once connectivity is restored.',
                    { type: 'warning', sticky: true }
                );
            }
        } catch (_err) {
            // This is a transport error talking to OUR Odoo server (RPC/session/
            // timeout) — it tells us nothing about whether the VSDC bridge is up.
            // Flipping to OFFLINE here is exactly why the POS showed OFFLINE while
            // a genuinely-reachable VSDC stayed ONLINE in Settings. Leave the last
            // known status untouched instead of guessing offline.
            console.warn("[EBM] heartbeat RPC failed; keeping last status:", this.ebmState.vsdcStatus, _err);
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
    setup() {
        super.setup(...arguments);
        // OrderReceipt is a presentational component with no pos by default —
        // it's rendered (often detached) for printing. Without the store we
        // can't read the live paper-size toggle, so getEbmPaperSize() always
        // fell back to 80mm and A4 never applied. useService("pos") works in
        // both the on-screen and the print render (same app env).
        this.pos = useService("pos");
    },

    getEbmPaperSize() {
        return this.pos?.ebmPaperSize?.size || '80mm';
    },

    // ── Receipt snapshot (frozen-at-signing) helpers ──
    // order.ebm_receipt_snapshot is a JSON string set when the order was signed.
    // These return frozen values when present, else live ones — so a reprint
    // reproduces the signed document even if company/product master data changed.
    getEbmSnap(order) {
        const raw = order && order.ebm_receipt_snapshot;
        if (!raw) return null;
        try { return JSON.parse(raw); } catch (e) { return null; }
    },

    ebmCompany(order) {
        const s = this.getEbmSnap(order);
        if (s && s.company) return s.company;
        const c = order.company;
        return {
            name:   c.ebm_taxpr_nm || c.name || '',
            street: c.street || '',
            city:   c.city || '',
            zip:    c.zip || '',
            phone:  c.phone || '',
            email:  c.email || '',
            vat:    c.vat || c.ebm_tin || '',
            mrc:    c.ebm_mrc_no || '',
            sdc_id: order.ebm_sdc_id || c.ebm_sdc_id || '',
            cis:    c.ebm_cis_version || '3.0.0',
            bottom_msg: c.ebm_receipt_bottom_msg || '',
        };
    },

    ebmCustomer(order) {
        const s = this.getEbmSnap(order);
        if (s && s.customer) return s.customer;
        const p = order.partner_id;
        return {
            name:  p ? (p.name || '') : '',
            vat:   p && p.vat ? p.vat.trim() : '',
            phone: p ? (p.phone || '') : '',
        };
    },

    ebmLine(order, line) {
        const s = this.getEbmSnap(order);
        const sl = s && s.lines && s.lines[line.id];
        if (sl) return sl;
        const tmpl = line.product_id.product_tmpl_id;
        return {
            name:    line.product_id.name || '',
            item_cd: (tmpl && tmpl.ebm_item_cd) || line.product_id.default_code || '',
            tax_ty:  order.company.ebm_vat_registered ? ((tmpl && tmpl.ebm_tax_ty_cd) || 'B') : 'D',
        };
    },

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
        const [int, dec] = value.toFixed(2).split(".");
        return int.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + "." + dec;
    },

    // Whole-number amount, matching the backend A4 report's '{:,.0f}' format.
    formatEbmWhole(amount) {
        const value = Number(amount);
        if (Number.isNaN(value)) {
            return "0";
        }
        return Math.round(value)
            .toString()
            .replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    },

    sumEbmCents(...amounts) {
        return amounts.reduce((acc, v) => acc + (Number(v) || 0), 0);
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

    // dd-mm-yyyy, matching the backend A4 report's date format.
    getReceiptDateA4() {
        return this.getReceiptDate().replace(/\//g, "-");
    },

    // Filler rows so the A4 items table always draws a 13-row bordered box,
    // like the backend report (discount lines take a second text line, so
    // they count double).
    getA4PadRows(order) {
        const lines = order.lines || [];
        const discountCount = lines.filter((l) => l.discount > 0).length;
        const pad = Math.max(0, 13 - lines.length - discountCount);
        return Array.from({ length: pad }, (_, i) => i);
    },

    // "PAYMENT METHOD:" cell content for the A4 layout — method names only,
    // no amounts, matching the backend report.
    getA4PaymentMethodNames(appliedLines) {
        if (!appliedLines || !appliedLines.length) {
            return "CASH";
        }
        const names = appliedLines.map((e) =>
            e.line.payment_method_id.name.split("-").pop().trim().toUpperCase()
        );
        return [...new Set(names)].join(", ");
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

    /**
     * Print receipt with custom paper size selected at print time.
     * User chooses: 58mm, 80mm, 100mm, A4, or custom CSS width.
     */
    printWithCustomPaperSize(sizes) {
        const { Dialog } = this.env.services.dialog;
        let selectedSize = '80mm'; // default

        Dialog.create({
            title: 'Print Receipt — Select Paper Size',
            contentTemplate: 'pellucid.PrintReceiptSizeDialog',
            contentData: { sizes },
            buttons: [
                {
                    text: 'Cancel',
                    close: true,
                },
                {
                    text: 'Print',
                    primary: true,
                    onClick: (size) => {
                        this._applyPaperSizeAndPrint(size || selectedSize);
                    },
                },
            ],
        });
    },

    /**
     * Apply paper width CSS, trigger print, then revert.
     * For A4: opens a clean popup with only the receipt to bypass POS container constraints.
     * For thermal widths: sets receipt width inline and calls window.print().
     */
    _applyPaperSizeAndPrint(sizeValue) {
        const receipt = document.querySelector('.pos-receipt');
        if (!receipt) {
            console.warn('[EBM] Receipt element not found');
            return;
        }

        if (sizeValue && sizeValue.toLowerCase() === 'a4') {
            // Capture receipt HTML before any DOM mutation
            const receiptHtml = receipt.outerHTML;

            // Pull in all linked CSS bundles (Odoo assets) and inline <style> blocks
            const linkTags = Array.from(document.querySelectorAll('link[rel="stylesheet"]'))
                .map(l => l.outerHTML).join('\n');
            const styleTags = Array.from(document.querySelectorAll('style'))
                .map(s => `<style>${s.textContent}</style>`).join('\n');

            const htmlDoc = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
${linkTags}
${styleTags}
<style>
@page { size: A4 portrait; margin: 10mm; }
*, *::before, *::after { box-sizing: border-box; }
html, body { margin: 0; padding: 0; width: 100%; background: #fff; }
.pos-receipt { width: 100% !important; max-width: none !important; margin: 0 !important; padding: 0 !important; }
</style>
</head>
<body>${receiptHtml}</body>
</html>`;

            const printWin = window.open('', '_blank', 'width=900,height=700');
            if (!printWin) {
                // Popup blocked — fall back to window.print() with inline width
                receipt.style.width = '210mm';
                receipt.style.margin = '0 auto';
                setTimeout(() => {
                    window.print();
                    setTimeout(() => { receipt.style.width = ''; receipt.style.margin = ''; }, 500);
                }, 100);
                return;
            }

            printWin.document.write(htmlDoc);
            printWin.document.close();
            // Give stylesheets time to load before triggering the print dialog
            setTimeout(() => {
                printWin.focus();
                printWin.print();
                printWin.addEventListener('afterprint', () => printWin.close());
            }, 800);
            return;
        }

        // Thermal sizes: set receipt width inline and call window.print()
        const widthMap = { '58mm': '58mm', '80mm': '80mm', '100mm': '100mm' };
        const width = widthMap[sizeValue] || sizeValue;
        const originalWidth = receipt.style.width;

        receipt.style.width = width;
        receipt.style.margin = '0 auto';
        receipt.style.padding = '8px';

        setTimeout(() => {
            window.print();
            setTimeout(() => {
                receipt.style.width = originalWidth;
                receipt.style.margin = '';
                receipt.style.padding = '';
            }, 500);
        }, 100);
    },
});
