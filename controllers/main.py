# -*- coding: utf-8 -*-
import logging
from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)


def _check_ebm_manager():
    """Fix H-2: Verify user has account manager group for sensitive operations."""
    if not request.env.user.has_group('account.group_account_manager'):
        return {'error': 'Access denied. Account Manager role required.'}
    return None


class EbmController(http.Controller):

    @http.route('/rra_ebm/status', type='jsonrpc', auth='user', methods=['POST'])
    def ebm_status(self):
        company = request.env.company
        return {
            'ebm_enabled':     company.ebm_enabled,
            'ebm_initialized': company.ebm_initialized,
            'ebm_status':      company.ebm_status,
            'vsdc_url':        company.ebm_vsdc_url,
            'environment':     company.ebm_environment,
        }

    @http.route('/rra_ebm/dashboard_stats', type='jsonrpc', auth='user', methods=['POST'])
    def dashboard_stats(self):
        # Fix H-2: Require at least account user group
        if not request.env.user.has_group('account.group_account_user'):
            return {'error': 'Access denied.'}

        company_id = request.env.company.id
        Queue = request.env['ebm.queue'].sudo()
        Log   = request.env['ebm.log'].sudo()

        # Fix M-10: Add company_id filter to all queries
        all_statuses = ['pending', 'queued', 'processing', 'retry', 'sent', 'dead', 'cancelled']
        queue_counts = {
            s: Queue.search_count([('status', '=', s), ('company_id', '=', company_id)])
            for s in all_statuses
        }

        dead_items = Queue.search(
            [('status', '=', 'dead'), ('company_id', '=', company_id)],
            limit=20, order='create_date desc'
        )
        dead_list = [{
            'id':        r.id,
            'ref':       r.ref,
            'operation': r.operation,
            'error':     (r.last_error or '')[:120],
            'retries':   r.retry_count,
            'date':      r.create_date.strftime('%Y-%m-%d %H:%M') if r.create_date else '',
        } for r in dead_items]

        recent_logs = Log.search(
            [('company_id', '=', company_id)],
            limit=50, order='create_date desc'
        )
        recent_list = [{
            'id':        r.id,
            'operation': r.operation,
            'status':    r.status,
            'ref':       r.move_id.name if r.move_id else (
                         r.picking_id.name if r.picking_id else (
                         r.pos_order_id.name if r.pos_order_id else r.operation)),
            'rcpt_no':   r.ebm_rcpt_no or '',
            'message':   (r.message or '')[:80],
            'date':      r.create_date.strftime('%Y-%m-%d %H:%M') if r.create_date else '',
        } for r in recent_logs]

        request.env.cr.execute("""
            SELECT DATE(create_date) AS day, status, COUNT(*) AS cnt
            FROM ebm_queue
            WHERE create_date >= NOW() - INTERVAL '7 days'
              AND company_id = %s
            GROUP BY day, status ORDER BY day
        """, (company_id,))
        daily_rows = request.env.cr.dictfetchall()

        total_terminal = queue_counts.get('sent', 0) + queue_counts.get('dead', 0)
        success_rate = (
            round(queue_counts.get('sent', 0) / total_terminal * 100, 1)
            if total_terminal > 0 else 100.0
        )

        request.env.cr.execute("""
            SELECT operation, COUNT(*) AS cnt FROM ebm_queue
            WHERE status = 'sent' AND company_id = %s GROUP BY operation
        """, (company_id,))
        op_breakdown = {r['operation']: r['cnt'] for r in request.env.cr.dictfetchall()}

        return {
            'queue':        queue_counts,
            'dead_items':   dead_list,
            'recent_logs':  recent_list,
            'daily_rows':   daily_rows,
            'success_rate': success_rate,
            'op_breakdown': op_breakdown,
            'company_name': request.env.company.name,
            'ebm_env':      request.env.company.ebm_environment,
            'initialized':  request.env.company.ebm_initialized,
        }

    @http.route('/rra_ebm/retry_dead', type='jsonrpc', auth='user', methods=['POST'])
    def retry_dead(self, queue_ids=None):
        # Fix H-2: Only managers can retry
        err = _check_ebm_manager()
        if err:
            return err
        domain = [('status', '=', 'dead'), ('company_id', '=', request.env.company.id)]
        if queue_ids:
            domain.append(('id', 'in', queue_ids))
        items = request.env['ebm.queue'].sudo().search(domain)
        items.action_retry_now()
        return {'retried': len(items)}

    @http.route('/rra_ebm/resend_invoice', type='jsonrpc', auth='user', methods=['POST'])
    def resend_invoice(self, move_id):
        # Fix H-2: Only managers can resend
        err = _check_ebm_manager()
        if err:
            return err
        # Fix H-3: Use search() which respects access rules instead of browse()
        move = request.env['account.move'].search([('id', '=', int(move_id))], limit=1)
        if not move:
            return {'success': False, 'error': 'Invoice not found or access denied.'}
        try:
            move._enqueue_to_ebm(force=True)
            return {'success': True}
        except Exception as e:
            return {'success': False, 'error': str(e)}
