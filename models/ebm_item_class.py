# -*- coding: utf-8 -*-
"""
ebm_item_class.py
=================
Stores the RRA EBM item classification codes downloaded from the VSDC bridge
(/itemClass/selectItemsClass).  These are hierarchical HS-style codes used by
RRA to classify every product sold through a fiscal device.

Structure
---------
Codes are organised in a hierarchical HS-style tree with up to 5 levels:
  Level 1 (2 digits) : Major category  e.g. "22" = Beverages
  Level 2 (4 digits) : Minor category  e.g. "2204" = Wine of fresh grapes
  Level 3 (6 digits) : Sub-category    e.g. "220421" = In containers ≤ 2L
  Level 4 (8 digits) : Generic leaf    e.g. "20220300" = Wine
  Level 5 (10 digits): Specific leaf   e.g. "2022030100" = Red Wine

Selectability is determined by the VSDC's `useYn` flag, NOT by level alone.
Both level-4 and level-5 codes can be selectable (is_leaf=True) depending on
the category. The RRA server typically requires the most specific applicable code.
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
        help='RRA item classification code (8 or 10 digits, e.g. 22042100 or 5059690800).',
    )
    name = fields.Char(
        string='Description',
        required=True,
        help='Human-readable description from the RRA classification list.',
    )
    level = fields.Integer(
        string='Hierarchy Level',
        default=4,
        help='Hierarchy level from VSDC (1-5). Selectability is driven by is_leaf, not level alone.',
    )
    is_leaf = fields.Boolean(
        string='Selectable on Products',
        default=True,
        help='True when the VSDC marks this code as useYn=Y. Both level-4 and level-5 codes can be selectable.',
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
            # is_leaf = True whenever VSDC marks useYn='Y'.
            # The tree has up to 5 levels; both 8-digit (level 4) and 10-digit
            # (level 5) codes can be selectable — do NOT gate on level==4.
            is_leaf = item.get('useYn', 'Y') == 'Y'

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
