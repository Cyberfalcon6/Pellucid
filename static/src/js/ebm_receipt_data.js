/**
 * EBM receipt content, as a plain object of ready-to-print strings.
 *
 * MIRROR of models/ebm_receipt_data.py: both feed the same template
 * (receipt/pos_ebm_receipt.xml) and must give identical output for identical input.
 * tests/receipt_parity/run.sh compares the two. Change them together.
 *
 * No Odoo import here on purpose, so it can run under plain Node.
 */

export function formatEbmString(str) {
    if (!str || str === "PENDING") return str;
    const clean = str.replace(/-/g, "");
    const chunks = clean.match(/.{1,4}/g);
    return chunks ? chunks.join("-") : clean;
}

export function formatEbmAmount(amount) {
    const value = Number(amount);
    if (Number.isNaN(value)) {
        return "0.00";
    }
    const [int, dec] = value.toFixed(2).split(".");
    return int.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + "." + dec;
}

// Whole-number amount, matching the backend A4 report's '{:,.0f}' format.
export function formatEbmWhole(amount) {
    const value = Number(amount);
    if (Number.isNaN(value)) {
        return "0";
    }
    return (Math.round(value) || 0).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

export function sumEbmCents(...amounts) {
    return amounts.reduce((acc, v) => acc + (Number(v) || 0), 0);
}

/**
 * Net applied amount for each payment line — what was applied to the bill, not what
 * was tendered. For a 10,000 sale paid with 12,000 cash: 10,000. Refunds: absolute.
 */
export function getAppliedPayments(payments, orderTotal) {
    const isRefund = orderTotal < 0;
    let remaining = Math.abs(orderTotal);
    return payments
        .filter((p) => (isRefund ? p.amount < 0 : p.amount > 0))
        .map((p) => {
            const applied = Math.min(Math.abs(p.amount), remaining);
            remaining = Math.max(0, remaining - applied);
            return { name: p.name.split("-").pop().trim().toUpperCase(), amount: applied };
        })
        .filter((e) => e.amount > 0);
}

/**
 * @param {Object} src normalized order, see PosOrder.getEbmReceiptSource (pos_ebm.js)
 */
export function buildEbmReceipt(src) {
    const co = src.company;
    const cu = src.customer;
    const isTraining = src.training_mode || src.sales_ty === "T";
    const isProforma = src.sales_ty === "P";
    const isRefund = src.amount_total < 0;
    const isCopy = !src.training_mode && src.state !== "draft" && src.nb_print > 0;

    let label = "";
    if ((src.training_mode && !isProforma) || src.sales_ty === "T") {
        label = "TRAINING MODE";
    } else if (isProforma) {
        label = "PROFORMA";
    } else if (isCopy) {
        label = "COPY";
    }
    let saleTy = "N";
    if (isCopy) {
        saleTy = "C";
    } else if (src.sales_ty === "T" || isProforma) {
        saleTy = src.sales_ty;
    } else if (src.training_mode) {
        saleTy = "T";
    }

    const vat = (cu.vat || "").trim();
    const hasTin = vat.length === 9 && vat !== "999999999";

    const lines = src.lines.map((l) => {
        const gross = l.price_unit * l.qty;
        const net = l.price_subtotal_incl;
        const hasDiscount = l.discount > 0;
        const a4Gross = isRefund ? -Math.abs(gross) : gross;
        const a4Net = isRefund ? -Math.abs(net) : net;
        return {
            name: l.name,
            item_cd: l.item_cd,
            tax_ty: l.tax_ty,
            qty: Math.abs(l.qty || 0).toFixed(1),
            price: formatEbmAmount(l.price_unit),
            total: formatEbmAmount(a4Gross),
            has_discount: hasDiscount,
            discount: String(l.discount || 0),
            discount_total: formatEbmAmount(net),
            a4_qty: String(Math.abs(l.qty || 0)),
            a4_price: formatEbmWhole(Math.abs(l.price_unit)),
            a4_total: formatEbmWhole(hasDiscount ? a4Gross : a4Net),
            a4_discount_total: formatEbmWhole(a4Net),
        };
    });

    const t = src.totals;
    const total = sumEbmCents(t.taxbl_a, t.taxbl_b, t.taxbl_c, t.taxbl_d);
    const totalTax = sumEbmCents(t.tax_a, t.tax_b, t.tax_c, t.tax_d);
    const taxRows = [];
    const a4Rows = [];
    // The A4 layout re-applies the refund sign to already-signed amounts, exactly as
    // the Odoo 19 template did. Kept as is: changing it changes a certified document.
    const a4Sign = isRefund ? -1 : 1;
    const row = (name, amount) => ({ name, amount: formatEbmAmount(amount || 0) });
    const a4Row = (name, amount) => ({ name, amount: formatEbmAmount(a4Sign * (amount || 0)) });
    if (t.taxbl_a !== 0) {
        taxRows.push(row("TOTAL A-EX", t.taxbl_a));
        a4Rows.push(a4Row("Total A-Ex", t.taxbl_a));
    }
    if (t.taxbl_b !== 0) {
        taxRows.push(row("TOTAL B-18%", t.taxbl_b));
        taxRows.push(row("TOTAL TAX B", t.tax_b));
        a4Rows.push(a4Row("Total B-18.00%", t.taxbl_b));
    }
    if (t.tax_b !== 0) {
        a4Rows.push(a4Row("TOTAL TAX B:", t.tax_b));
    }
    if (t.taxbl_c !== 0) {
        taxRows.push(row("TOTAL C", t.taxbl_c));
        a4Rows.push(a4Row("Total C", t.taxbl_c));
    }
    if (t.taxbl_d !== 0) {
        taxRows.push(row("TOTAL D", t.taxbl_d));
        a4Rows.push(a4Row("Total D", t.taxbl_d));
    }

    const applied = getAppliedPayments(src.payments, src.amount_total);
    const methodNames = [...new Set(applied.map((e) => e.name))];
    // A4 items table always draws a 13-row box; discount lines take two text lines.
    const padCount = Math.max(0, 13 - lines.length - lines.filter((l) => l.has_discount).length);

    return {
        paper: src.paper,
        is_a4: src.paper === "A4",
        logo: src.logo,
        checkmark: src.checkmark,
        label,
        name: co.name || "",
        address: (co.street || "") + (co.street && co.city ? ", " : "") + (co.city || ""),
        phone: co.phone || "",
        email: co.email || "",
        tin: co.vat || "",
        mrc: co.mrc || "",
        cis: co.cis || "",
        bottom_msg: co.bottom_msg || "",
        is_refund: isRefund,
        orig_rcpt_no: src.orig_rcpt_no || "",
        client_name: cu.name || "Walk-in Customer",
        client_tin: hasTin ? vat : "",
        client_phone: cu.phone || "",
        lines,
        item_count: String(lines.length),
        total: formatEbmAmount(total),
        tax_rows: taxRows,
        total_tax: totalTax !== 0 ? formatEbmAmount(totalTax) : "",
        payments: applied.map((e) => ({
            name: e.name,
            amount: formatEbmAmount(isRefund ? -Math.abs(e.amount) : e.amount),
        })),
        signed: Boolean(src.rcpt_no),
        rcpt_no: src.rcpt_no || "PENDING",
        sdc_id: src.sdc_id || co.sdc_id || "",
        show_signature: saleTy !== "T" && saleTy !== "P",
        intrl_data: formatEbmString(src.intrl_data) || "PENDING",
        rcpt_sign: formatEbmString(src.rcpt_sign) || "PENDING",
        qr: src.qr || "",
        qr_a4: src.qr_a4 || "",
        invoice_no: String(src.invoice_no || src.order_name),
        order_name: src.order_name,
        date: src.date,
        date_a4: src.date.replace(/\//g, "-"),
        time: src.time,
        a4_training: isTraining,
        a4_copy: isCopy && (isRefund || (!isTraining && !isProforma)),
        a4_proforma: isProforma && !isRefund && !isTraining,
        a4_not_official: isProforma || isTraining || isCopy,
        a4_show_signature: !isTraining && !isProforma,
        a4_total: formatEbmAmount(a4Sign * total),
        a4_rows: a4Rows,
        a4_total_tax: formatEbmAmount(a4Sign * totalTax),
        a4_payment_methods: methodNames.join(", ") || "CASH",
        a4_pad: Array.from({ length: padCount }, (_, i) => i),
    };
}
