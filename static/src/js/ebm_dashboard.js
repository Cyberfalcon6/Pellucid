/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Component, useState, onMounted, onWillUnmount } from "@odoo/owl";

// ── Helpers ────────────────────────────────────────────────────────────────

function fmtDate(dtStr) {
    if (!dtStr || dtStr === '—') return '—';
    try {
        const d = new Date(dtStr.replace(' ', 'T') + 'Z');
        return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
             + ' ' + d.toLocaleDateString([], { day: '2-digit', month: 'short' });
    } catch {
        return dtStr;
    }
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
            lastRefresh: null,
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
            this.state.lastRefresh = new Date().toLocaleTimeString([], {
                hour: '2-digit', minute: '2-digit', second: '2-digit'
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

    fmtDate(dtStr) { return fmtDate(dtStr); }
}

registry.category("actions").add("rra_ebm.Dashboard", EbmDashboard);
