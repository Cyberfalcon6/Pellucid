# -*- coding: utf-8 -*-
from odoo import api, models
from odoo.exceptions import UserError


class PosConfig(models.Model):
    _inherit = 'pos.config'

    @api.model
    def read(self, ids, fields=None, load='_classic_read'):
        """Validate user has proper POS configuration before returning config data."""
        user = self.env.user
        # Skip validation for superuser (admin)
        if user.id != 2:
            self._validate_user_pos_configuration(user)
        return super().read(ids, fields=fields, load=load)

    @staticmethod
    def _validate_user_pos_configuration(user):
        """
        Check if user has proper POS configuration.

        Requirements:
        1. User must have an associated hr.employee record
        2. Employee record must have pos_role assigned (Cashier/Waiter/Manager)

        Raises UserError with clear message if not configured.
        """
        if not user:
            return

        # Find employee record for this user
        employee = user.employee_ids

        if not employee:
            raise UserError(
                f"User '{user.name}' does not have an Employee record.\n\n"
                f"To use Point of Sale, your user account must be linked to an Employee.\n"
                f"Please contact your administrator to:\n"
                f"1. Create an Employee record for you\n"
                f"2. Link it to your user account\n"
                f"3. Assign a POS Role (Cashier, Waiter, or Manager)"
            )

        # Check that at least one employee has pos_role set
        has_valid_role = any(emp.pos_role for emp in employee)

        if not has_valid_role:
            emp_names = ', '.join([e.name for e in employee])
            raise UserError(
                f"Employee '{emp_names}' linked to user '{user.name}' does not have a POS Role assigned.\n\n"
                f"To use Point of Sale, your Employee record must have a POS Role:\n"
                f"• Cashier — Process sales and payments\n"
                f"• Waiter — Take orders and print receipts\n"
                f"• Manager — Full access including refunds and session close\n\n"
                f"Please contact your administrator to assign a POS Role."
            )
