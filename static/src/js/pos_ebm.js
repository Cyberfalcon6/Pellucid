/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { PosTicketPrinterPlugin } from "@point_of_sale/app/plugins/pos_ticket_printer_plugin";
import { PrintPopup } from "@point_of_sale/app/components/popups/print_popup/print_popup";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { Component, proxy, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { buildEbmReceipt } from "@pellucid/js/ebm_receipt_data";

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
    props = useProps({
        partnerName: t.string(),
        close: t.function(),
        currentCode: t.string().optional(),
        onConfirm: t.function().optional(),
        onCancel: t.function().optional(),
    });

    setup() {
        this.state = proxy({ code: this.props.currentCode || "" });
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
    props = useProps({
        close: t.function(),
        onConfirm: t.function().optional(),
        onCancel: t.function().optional(),
    });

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
        this.state = proxy({ reason: null });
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
    props = useProps({
        currentType: t.string(),
        close: t.function(),
        onConfirm: t.function(),
        onCancel: t.function().optional(),
    });

    setup() {
        this.state = proxy({ type: this.props.currentType || "N" });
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

    /** Normalized input of buildEbmReceipt; mirrors pos.order._get_ebm_receipt_source (Python). */
    getEbmReceiptSource(paper) {
        const company = this.company;
        let snap = {};
        try {
            snap = JSON.parse(this.ebm_receipt_snapshot || "{}") || {};
        } catch {
            // unreadable snapshot: fall back to live data
        }
        const partner = this.partner_id;
        const qr = (size) =>
            this.ebm_qr_url
                ? `/report/barcode/?barcode_type=QR&value=${this.ebm_qr_url}&width=${size}&height=${size}`
                : "";
        const date = this.date_order?.setZone ? this.date_order.setZone("Africa/Kigali") : null;
        return {
            paper,
            logo: "/pellucid/static/description/rra_logo.png",
            checkmark: "/pellucid/static/description/rra_checkmark.png",
            training_mode: Boolean(company.ebm_training_mode),
            sales_ty: this.ebm_sales_ty_cd || "N",
            state: this.state,
            nb_print: this.nb_print || 0,
            amount_total: this.amount_total || 0,
            company: snap.company || {
                name: company.ebm_taxpr_nm || company.name || "",
                street: company.street || "",
                city: company.city || "",
                phone: company.phone || "",
                email: company.email || "",
                vat: company.vat || company.ebm_tin || "",
                mrc: company.ebm_mrc_no || "",
                sdc_id: this.ebm_sdc_id || company.ebm_sdc_id || "",
                cis: company.ebm_cis_version || "3.0.0",
                bottom_msg: company.ebm_receipt_bottom_msg || "",
            },
            customer: snap.customer || {
                name: partner?.name || "",
                vat: partner?.vat || "",
                phone: partner?.phone || "",
            },
            lines: this.lines.map((line) => {
                const tmpl = line.product_id.product_tmpl_id;
                const frozen = snap.lines?.[line.id] || {
                    name: line.product_id.name || "",
                    item_cd: tmpl?.ebm_item_cd || line.product_id.default_code || "",
                    tax_ty: company.ebm_vat_registered ? tmpl?.ebm_tax_ty_cd || "B" : "D",
                };
                return {
                    name: frozen.name,
                    item_cd: frozen.item_cd,
                    tax_ty: frozen.tax_ty,
                    qty: line.qty,
                    price_unit: line.price_unit,
                    discount: line.discount || 0,
                    price_subtotal_incl: line.price_subtotal_incl || 0,
                };
            }),
            totals: {
                taxbl_a: this.ebm_taxbl_amt_a, tax_a: this.ebm_tax_amt_a,
                taxbl_b: this.ebm_taxbl_amt_b, tax_b: this.ebm_tax_amt_b,
                taxbl_c: this.ebm_taxbl_amt_c, tax_c: this.ebm_tax_amt_c,
                taxbl_d: this.ebm_taxbl_amt_d, tax_d: this.ebm_tax_amt_d,
            },
            payments: this.payment_ids
                .filter((p) => !p.is_change)
                .map((p) => ({ name: p.payment_method_id?.name || "", amount: p.getAmount() })),
            orig_rcpt_no: this.ebm_orig_rcpt_no,
            rcpt_no: this.ebm_rcpt_no,
            sdc_id: this.ebm_sdc_id,
            intrl_data: this.ebm_intrl_data,
            rcpt_sign: this.ebm_rcpt_sign,
            qr: qr(140),
            qr_a4: qr(120),
            invoice_no: this.ebm_invoice_no,
            order_name: this.name || "",
            date: date ? date.toFormat("dd/MM/yyyy") : "",
            time: date ? date.toFormat("HH:mm:ss") : "",
        };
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
            await this.pos.data.orm.write('pos.order', [order.id], {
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
            await this.pos.data.orm.write("pos.order", [order.id], {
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
 *    before anything is printed.
 *    Odoo 20 runs it behind FeedbackScreen, whose Print button stays disabled
 *    until this resolves, and stays disabled on a draft (rejected) order.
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
                    return false;   // abort before the order is committed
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
                    if (!reason) return false;   // cancelled — abort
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
                            if (!code) return false;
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
                        if (!code) return false;   // cancelled — abort before the order is committed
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
                await this.pos.data.orm.write('pos.order', [order.id], fieldsToWrite);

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
        return this.pos.data.orm.call("pos.order", "process_ebm_sync", [[order.id]])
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
                    this.pos.data.orm.write('pos.order', [order.id], { ebm_purchase_code: false })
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
 *  Uses a proxy() object so OWL templates update immediately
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
        this.ebmState = proxy({ vsdcStatus: 'unknown', checking: false });
        this.ebmPaperSize = proxy({ size: '80mm' });
        this._vsdcPollTimer = null;

        const res = await super.setup(...arguments);
        // The printer plugin has no access to the store: hand it the live toggle.
        this.ticketPrinter.ebmPaperSize = this.ebmPaperSize;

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

    // A receipt signed by RRA cannot be modified, only refunded (CIS checklist 28).
    canEditPayment(order) {
        if (order?.company?.ebm_enabled && order.ebm_rcpt_sign) {
            return false;
        }
        return super.canEditPayment(...arguments);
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
            const status = await this.data.orm.call("res.company", "action_vsdc_heartbeat", [[companyId]]);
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
 *  EBM: printing
 *
 *  Odoo 20 replaced the OrderReceipt component with QWeb templates printed through
 *  this plugin. EBM orders always print the EBM receipt, whichever variant (full,
 *  simplified, gift) was asked for.
 * ─────────────────────────────────────────────────────────────
 */
patch(PosTicketPrinterPlugin.prototype, {
    async printOrderReceipt(options = {}) {
        const { order, printBillActionTriggered = false, webFallback = true } = options;
        if (!order?.company?.ebm_enabled) {
            return super.printOrderReceipt(...arguments);
        }
        const paper = this.ebmPaperSize?.size || "80mm";
        const ebm = buildEbmReceipt(order.getEbmReceiptSource(paper));
        ebm.is_image = false;
        const iframe = await this.generateIframe("pellucid.pos_ebm_receipt", { ebm });

        let result;
        if (paper === "A4") {
            // A full page cannot go to a ticket printer.
            this.printWeb(iframe);
        } else {
            result = await this.printWithFallback({ iframe, webFallback });
        }
        if (!printBillActionTriggered && (result || webFallback)) {
            // Unlike core, also count browser prints (result is undefined there):
            // the next print of this order must be labelled COPY.
            await this.markReceiptAsPrinted(order);
        } else if (!order.nb_print) {
            order.nb_print = 0;
        }
        if (result?.warningCode) {
            this.displayPrinterWarning(result, "Receipt Printer");
        }
        return result;
    },
});

patch(PrintPopup.prototype, {
    get printList() {
        const list = super.printList;
        return this.order.company?.ebm_enabled ? list.slice(0, 1) : list;
    },
});
