# -*- coding: utf-8 -*-
from odoo import api, models
from odoo.exceptions import UserError


class PosSession(models.Model):
    _inherit = 'pos.session'

    @api.model
    def create(self, vals):
        """Validate user has proper POS configuration before creating session."""
        user = self.env.user
        self._validate_user_pos_configuration(user)
        return super().create(vals)

    @api.model
    def load_fields_from_ir_model(self, model):
        """Override to validate user before returning any data."""
        user = self.env.user
        self._validate_user_pos_configuration(user)
        return super().load_fields_from_ir_model(model)

    @api.model
    def search_read(self, domain=None, fields=None, offset=0, limit=None, order=None):
        """Override search_read to validate user before returning session data."""
        user = self.env.user
        self._validate_user_pos_configuration(user)
        return super().search_read(domain=domain, fields=fields, offset=offset, limit=limit, order=order)

    @staticmethod
    def _validate_user_pos_configuration(user):
        """
        Check if user has proper POS configuration.

        Requirements:
        1. User must have an associated hr.employee record
        2. Employee record must have pos_role assigned (Cashier/Waiter/Manager)

        Raises UserError with clear message if not configured.
        """
        if not user or user.id == 2:  # SUPERUSER_ID
            return  # Skip validation for system user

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

    @api.model
    def validate_user_for_pos(self):
        """
        RPC endpoint that frontend calls BEFORE trying to load POS.
        Returns validation result or raises UserError if misconfigured.

        Used to catch configuration errors early (before JavaScript crashes).
        """
        user = self.env.user
        try:
            self._validate_user_pos_configuration(user)
            return {'status': 'ok', 'message': 'User configuration valid'}
        except UserError as e:
            return {'status': 'error', 'message': str(e.name if hasattr(e, 'name') else e)}

    def _load_pos_session_data(self, domain=None):
        """Override session data loading to validate user before loading."""
        user = self.env.user
        self._validate_user_pos_configuration(user)
        return super()._load_pos_session_data(domain=domain)
