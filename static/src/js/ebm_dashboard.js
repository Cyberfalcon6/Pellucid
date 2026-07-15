/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Component, useState, onMounted, onWillUnmount } from "@odoo/owl";

// ── Helpers ────────────────────────────────────────────────────────────────

// All datetimes are stored in UTC and displayed in Rwanda time, regardless of
// the viewer's browser timezone, so the dashboard matches the server logs and
// the lastReqDt values sent to RRA.
const RW_TZ = 'Africa/Kigali';

function fmtDate(dtStr) {
    if (!dtStr || dtStr === '—') return '—';
    try {
        const d = new Date(dtStr.replace(' ', 'T') + 'Z');
        return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: RW_TZ })
             + ' ' + d.toLocaleDateString([], { day: '2-digit', month: 'short', timeZone: RW_TZ });
    } catch {
        return dtStr;
    }
}

// ebm_last_sync_dt is stored as a raw RRA-format string (YYYYMMDDHHMMSS)
// that is already in Rwanda local time — no timezone conversion needed,
// just reformat for display.
function fmtRraDate(rraStr) {
    if (!rraStr || rraStr === '—') return '—';
    const m = /^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$/.exec(rraStr);
    if (!m) return rraStr;
    const [, year, month, day, hour, minute, second] = m;
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return `${hour}:${minute}:${second} ${day} ${months[parseInt(month, 10) - 1]}`;
}

// ── Main dashboard component ───────────────────────────────────────────────

class EbmDashboard extends Component {
    static template = "rra_ebm.DashboardTemplate";

    setup() {
        this.orm        = useService("orm");
        this.action     = useService("action");
        this.notification = useService("notification");

        this.state = useState({
            loading:   true,
            kpis:      {},
            companies: [],
            failing:   [],
            stock:     { diverged: [], diverged_count: 0, unmatched_count: 0 },
            lastRefresh: null,
            fetching:  {},   // keys: `${companyId}_${category}` → true while in-flight
        });

        this._refreshInterval = null;

        onMounted(() => {
            this._load();
            // Auto-refresh every 60 seconds
            this._refreshInterval = setInterval(() => this._load(), 60_000);
        });

        onWillUnmount(() => {
            if (this._refreshInterval) clearInterval(this._refreshInterval);
        });
    }

    async _load() {
        try {
            const data = await this.orm.call(
                "ebm.queue",
                "get_dashboard_data",
                [],
                {}
            );
            this.state.kpis      = data.kpis;
            this.state.companies = data.companies;
            this.state.failing   = data.failing;
            this.state.stock     = data.stock || { diverged: [], diverged_count: 0, unmatched_count: 0 };
            this.state.lastRefresh = new Date().toLocaleTimeString([], {
                hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: RW_TZ
            });
        } catch (e) {
            this.notification.add("Failed to load EBM dashboard data", { type: "danger" });
        } finally {
            this.state.loading = false;
        }
    }

    async retryItem(itemId) {
        await this.orm.call("ebm.queue", "action_retry_now", [[itemId]], {});
        this.notification.add("Item queued for retry", { type: "success" });
        await this._load();
    }

    async onRetryClick(ev) {
        const itemId = parseInt(ev.currentTarget.dataset.itemId, 10);
        if (!isNaN(itemId)) {
            await this.retryItem(itemId);
        }
    }

    openQueue(extraDomain) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: "Submission Queue",
            res_model: "ebm.queue",
            view_mode: "tree,form",
            domain: extraDomain || [],
            views: [[false, "list"], [false, "form"]],
        });
    }

    openFailed() { this.openQueue([["status", "=", "dead"]]); }
    openPending() { this.openQueue([["status", "in", ["pending", "processing", "retry"]]]); }
    openSentToday() {
        const start = new Date();
        start.setHours(0, 0, 0, 0);
        // Format as YYYY-MM-DD HH:MM:SS (UTC)
        const dateStr = start.getUTCFullYear() + "-" + 
                        String(start.getUTCMonth() + 1).padStart(2, '0') + "-" + 
                        String(start.getUTCDate()).padStart(2, '0') + " " +
                        String(start.getUTCHours()).padStart(2, '0') + ":" +
                        String(start.getUTCMinutes()).padStart(2, '0') + ":" +
                        String(start.getUTCSeconds()).padStart(2, '0');
        this.openQueue([["status", "=", "sent"], ["write_date", ">=", dateStr]]);
    }

    openUnmatchedStockLines() {
        this.action.doAction({
            type: 'ir.actions.act_window',
            name: 'Unmatched EBM Stock Movements',
            res_model: 'ebm.stock.line',
            view_mode: 'list,form',
            domain: [['vsdc_confirmed', '=', true], ['has_physical_move', '=', false], ['pos_order_id', '=', false], '|', ['sar_ty_cd', 'not in', ['06', '12', '13', '16']], ['move_id', '!=', false]],
            views: [[false, 'list'], [false, 'form']],
        });
    }

    openDivergedProduct(productId) {
        this.action.doAction({
            type: 'ir.actions.act_window',
            name: 'EBM Stock Movements',
            res_model: 'ebm.stock.line',
            view_mode: 'list,form',
            domain: [['product_id.product_tmpl_id', '=', productId], ['vsdc_confirmed', '=', true]],
            views: [[false, 'list'], [false, 'form']],
        });
    }

    async triggerFetch(companyId, category) {
        const key = `${companyId}_${category}`;
        if (this.state.fetching[key]) return;
        this.state.fetching[key] = true;
        try {
            await this.orm.call("ebm.queue", "trigger_dashboard_fetch", [], { company_id: companyId, category });
            this.notification.add(`Fetch complete`, { type: "success" });
            await this._load();
        } catch (e) {
            this.notification.add(`Fetch failed: ${e.message || e}`, { type: "danger" });
        } finally {
            this.state.fetching[key] = false;
        }
    }

    isFetching(companyId, category) {
        return !!this.state.fetching[`${companyId}_${category}`];
    }

    fmtDate(dtStr) { return fmtDate(dtStr); }
    fmtRraDate(rraStr) { return fmtRraDate(rraStr); }
}

registry.category("actions").add("rra_ebm.Dashboard", EbmDashboard);
