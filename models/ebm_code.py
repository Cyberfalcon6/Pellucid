# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models

_logger = logging.getLogger(__name__)

class EbmCode(models.Model):
    _name = 'ebm.code'
    _description = 'RRA EBM Standard Code'
    _order = 'code_class asc, code asc'
    _rec_name = 'display_name'

    code_class = fields.Char(
        string='Code Class', required=True, index=True,
        help='Class of the code (cdCls), e.g., 07 for Payment Method, 10 for Qty Unit.',
    )
    code = fields.Char(
        string='Code', required=True, index=True,
        help='The actual RRA code (cd), e.g., 01, KG, BX.',
    )
    name = fields.Char(
        string='Description',
        required=True,
        help='Human-readable description from the RRA code list.',
    )
    use_yn = fields.Selection([
        ('Y', 'Yes'),
        ('N', 'No'),
    ], string='Used?', default='Y')

    display_name = fields.Char(
        string='Display Name',
        compute='_compute_display_name',
        store=True,
    )

    _sql_constraints = [
        ('code_unique', 'UNIQUE(code_class, code)', 'The combination of Code Class and Code must be unique.'),
    ]

    @api.depends('code_class', 'code', 'name')
    def _compute_display_name(self):
        for rec in self:
            cls = f"({rec.code_class}) " if rec.code_class else ""
            rec.display_name = f'{cls}[{rec.code}] {rec.name}' if rec.code and rec.name else rec.code or ''

    @api.model
    def sync_from_vsdc(self, code_class, cls_list):
        """
        Upsert a list of codes for a specific class from /code/selectCodes.
        Expects a list of dicts with 'cd' and 'cdNm'.
        """
        if not cls_list:
            return 0

        existing = {r.code: r for r in self.sudo().search([('code_class', '=', code_class)])}
        created = 0

        for item in cls_list:
            code = (item.get('cd') or '').strip()
            name = (item.get('cdNm') or '').strip()
            use_yn = item.get('useYn', 'Y')

            if not code or not name:
                continue

            if code in existing:
                rec = existing[code]
                if rec.name != name or rec.use_yn != use_yn:
                    rec.sudo().write({'name': name, 'use_yn': use_yn})
            else:
                self.sudo().create({
                    'code_class': code_class,
                    'code': code,
                    'name': name,
                    'use_yn': use_yn,
                })
                created += 1

        _logger.info('EBM codes synced for class %s: %d new', code_class, created)
        return created
