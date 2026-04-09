# -*- coding: utf-8 -*-
"""
ebm_item_class.py
=================
Stores the RRA EBM item classification codes downloaded from the VSDC bridge
(/itemClass/selectItemsClass).  These are hierarchical HS-style codes used by
RRA to classify every product sold through a fiscal device.

Structure
---------
Codes are 8-digit strings organised in a 4-level tree:
  Level 1 (2 digits) : Major category  e.g. "22" = Beverages
  Level 2 (4 digits) : Minor category  e.g. "2204" = Wine of fresh grapes
  Level 3 (6 digits) : Sub-category    e.g. "220421" = In containers ≤ 2L
  Level 4 (8 digits) : Leaf (selectable on products)

Only leaf-level codes (level 4) should normally be set on products.
"""

import logging
from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class EbmItemClass(models.Model):
    _name = 'ebm.item.class'
    _description = 'RRA EBM Item Class Code'
    _order = 'code asc'
    _rec_name = 'display_name'

    code = fields.Char(
        string='Class Code',
        required=True,
        index=True,
        help='8-digit RRA item classification code (e.g. 22042100).',
    )
    name = fields.Char(
        string='Description',
        required=True,
        help='Human-readable description from the RRA classification list.',
    )
    level = fields.Integer(
        string='Hierarchy Level',
        default=4,
        help='1=Major, 2=Minor, 3=Sub, 4=Leaf (selectable on products).',
    )
    is_leaf = fields.Boolean(
        string='Selectable on Products',
        default=True,
        help='Only leaf codes (level 4) should be set directly on products.',
    )
    display_name = fields.Char(
        string='Display Name',
        compute='_compute_display_name',
        store=True,
    )

    _sql_constraints = [
        ('code_unique', 'UNIQUE(code)', 'Each EBM item class code must be unique.'),
    ]

    @api.depends('code', 'name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = f'[{rec.code}] {rec.name}' if rec.code and rec.name else rec.code or ''

    # ─── Bulk upsert from VSDC response ──────────────────────────────────────

    @api.model
    def sync_from_vsdc(self, item_cls_list):
        """
        Upsert a list of dicts from the VSDC /itemClass/selectItemsClass response.
        Each dict is expected to have at least: itemClsCd, itemClsNm, (optional) itemClsLvl.

        Returns count of new records created.
        """
        if not item_cls_list:
            return 0

        existing = {r.code: r for r in self.sudo().search([])}
        created = 0

        for item in item_cls_list:
            code = (item.get('itemClsCd') or '').strip()
            name = (item.get('itemClsNm') or item.get('itemClsEngNm') or '').strip()
            level = int(item.get('itemClsLvl') or 4)
            is_leaf = item.get('useYn', 'Y') == 'Y' and level == 4

            if not code or not name:
                continue

            if code in existing:
                rec = existing[code]
                if rec.name != name or rec.level != level or rec.is_leaf != is_leaf:
                    rec.sudo().write({'name': name, 'level': level, 'is_leaf': is_leaf})
            else:
                self.sudo().create({
                    'code': code,
                    'name': name,
                    'level': level,
                    'is_leaf': is_leaf,
                })
                created += 1

        _logger.info('EBM item classes synced: %d new, %d total processed',
                     created, len(item_cls_list))
        return created
