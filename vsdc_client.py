# -*- coding: utf-8 -*-
"""
RRA VSDC API Client
===================
Implements all 8 VSDC function categories from RRA_VSDC_DOC_v1.0.5:
  1. Initialization
  2. Code Data
  3. Branch Information
  4. Item Information
  5. Import Item
  6. Sales Management
  7. Purchase Information
  8. Stock Information

VSDC is a local WAR deployed on Tomcat/Jetty at http://localhost:8080 (default).
All calls are JSON REST.
"""

import json
import logging
import re
import socket
import requests
import pytz
from datetime import datetime
from urllib.parse import urlparse

_RW_TZ = pytz.timezone('Africa/Kigali')

_logger = logging.getLogger(__name__)

VSDC_PATHS = {
    # 1. Initialization
    'init':                     '/initializer/selectInitInfo',
    # 2. Code Data
    'codes':                    '/code/selectCodes',
    'item_cls':                 '/itemClass/selectItemsClass',
    # Both bulk sync and per-TIN lookup use the same path.
    # Bulk: payload has lastReqDt.  Per-TIN: payload has custmTin (spec §3.3.2.3).
    'tin_list':                 '/customers/selectCustomer',
    'notices':                  '/notices/selectNotices',
    # 3. Branch Information
    'branch_list':              '/branches/selectBranches',
    'branch_customers':         '/branches/saveBrancheCustomers',
    'branch_users':             '/branches/saveBrancheUsers',
    # 4. Item Information
    'save_item':                '/items/saveItems',
    'save_item_composition':    '/items/saveItemsComposition',
    'select_items':             '/items/selectItems',
    # 5. Import Items
    'get_imports':              '/imports/selectImportItems',
    'update_imports':           '/imports/updateImportItems',
    # 6. Sales
    'save_sale_transaction':    '/trnsSales/saveSales',
    # 7. Purchases
    'get_purchases':            '/trnsPurchase/selectTrnsPurchaseSales',
    'confirm_purchase':         '/trnsPurchase/savePurchases',
    # 8. Stock
    'select_stock_items':       '/stock/selectStockItems',
    'save_stock_io':            '/stock/saveStockItems',
    'save_stock_master':        '/stockMaster/saveStockMaster',
}

EBM_RESPONSE_CODES = {
    '000': 'Success',
    '001': 'TIN Not Registered',
    '002': 'Invalid TIN',
    '003': 'Invalid Branch ID',
    '004': 'Invalid Serial Number',
    '005': 'Device Not Approved',
    '006': 'Data Already Exists',
    '007': 'Data Not Found',
    '008': 'Invalid Data Format',
    '009': 'Server Error',
    '010': 'Unauthorized',
    '801': 'Invalid Operation',
    '802': 'Duplicate Receipt',
    '803': 'Invalid Signature',
    '881': 'Purchase Code is mandatory (B2B customer)',
    '882': 'Purchase Code is invalid (not found on RRA)',
    '883': 'Purchase Code already used in another transaction',
    '884': 'Invalid Customer TIN (does not match purchase code)',
    '900': 'Unknown Error',
    '902': 'Already Registered',
    '924': 'Invoice number already exists.',
}

# RRA purchase-code rejections — terminal validation errors, not transient failures.
PURCHASE_CODE_ERROR_CODES = ('881', '882', '883', '884')

# RRA duplicate-invoice-number rejection — also terminal: the CIS-side counter is out
# of sync, so retrying the same payload will fail identically every time.
DUPLICATE_INVOICE_ERROR_CODES = ('924',)


def extract_purchase_code_error(error_msg):
    """Return the 88x RRA purchase-code error code in error_msg, else None.

    Matches the structured '[88x]' form produced by _check_result
    ("EBM error [882]: ...") so an unrelated '882' inside an amount or TIN
    can't be misclassified.
    """
    if not error_msg:
        return None
    m = re.search(r'\[(88[1-4])\]', error_msg)
    return m.group(1) if m else None


def extract_duplicate_invoice_error(error_msg):
    """Return the RRA duplicate-invoice-number error code ('924') in error_msg, else None.

    Matches the structured '[924]' form produced by _check_result
    ("EBM error [924]: Invoice number already exists.").
    """
    if not error_msg:
        return None
    m = re.search(r'\[(924)\]', error_msg)
    return m.group(1) if m else None


class VSDCClient:
    """
    HTTP client for the local VSDC web service (WAR on Tomcat/Jetty).
    Instantiate with the base URL of the locally deployed VSDC.
    """

    def __init__(self, vsdc_url, tin, branch_id, device_serial, timeout=60):
        self.vsdc_url = vsdc_url.rstrip('/')
        self.tin = tin
        self.branch_id = branch_id
        self.device_serial = device_serial
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        })

    def _url(self, path):
        return self.vsdc_url + path

    def check_health(self):
        """
        Test VSDC bridge availability by opening a raw TCP connection to its
        host:port. This is purely local — no HTTP endpoint, no RRA forwarding.
        If the port accepts a connection the bridge process is running.
        """
        try:
            parsed = urlparse(self.vsdc_url)
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == 'https' else 80)
            with socket.create_connection((host, port), timeout=5):
                pass
            return {'resultCd': '000', 'resultMsg': 'VSDC reachable'}
        except Exception as e:
            _logger.error("VSDC Heartbeat failed: %s", e)
            return {'resultCd': '999', 'resultMsg': str(e)}

    def _post(self, path, payload):
        url = self._url(path)
        
        # Spec v1.0.5 limits these fields (max 20 for IDs, some bridges enforce 20 for all)
        # We also enforce limits on item names and barcodes here as a safety layer.
        trunc_map = {
            'regrId': 20, 'modrId': 20, 'regrNm': 20, 'modrNm': 20,
            'itemCd': 20, 'bcd': 20, 'itemNm': 200
        }
        for key, length in trunc_map.items():
            if key in payload and payload[key]:
                payload[key] = str(payload[key])[:length]

        # Same safety layer, one level deeper: the sales 'receipt' sub-object's trdeNm maps to
        # the VSDC bridge's own TRNS_SALE_RECEIPT.TRDE_NM column, VARCHAR(20) — confirmed
        # directly against the bridge's WAR. Callers already truncate at the source (see
        # account_move.py/pos_order.py), this is the second layer so a future caller that
        # forgets to can't silently reproduce the same "[899] VSDC disconnected" failure
        # (observed live 2026-10-07 — a 22-char legal name overflowed it).
        receipt = payload.get('receipt')
        if isinstance(receipt, dict) and receipt.get('trdeNm'):
            receipt['trdeNm'] = str(receipt['trdeNm'])[:20]

        _logger.info('EBM → POST %s | %s', url, json.dumps(payload))
        
        # Tomcat 9+ strictly enforces RFC 3986 and rejects un   derscores in the Host header.
        # This causes docker-compose services like 'vsdc_bridge' to fail with HTTP 400.
        import urllib.parse
        parsed = urllib.parse.urlparse(url)
        headers = {}
        if parsed.hostname and '_' in parsed.hostname:
            headers['Host'] = 'localhost'
            
        try:
            resp = self.session.post(url, json=payload, headers=headers, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            _logger.info('EBM ← %s | %s', url, json.dumps(data))
            return data
        except requests.exceptions.ConnectionError as e:
            raise EBMConnectionError(
                f"Cannot reach VSDC at {self.vsdc_url}. "
                "Ensure the VSDC WAR is deployed and running."
            ) from e
        except requests.exceptions.Timeout as e:
            raise EBMConnectionError(
                f"VSDC request timed out after {self.timeout}s."
            ) from e
        except requests.exceptions.HTTPError as e:
            # Capture the raw bridge response body for diagnostics.
            # On a 500, the bridge often includes a Java stack trace or a
            # meaningful JSON error — display up to 500 chars to aid debugging.
            raw_body = ''
            try:
                raw_body = e.response.text[:500] if e.response is not None else ''
            except Exception:
                pass
            detail = f' | Bridge response: {raw_body}' if raw_body else ''
            raise EBMAPIError(f'VSDC HTTP error: {e}{detail}') from e
        except Exception as e:
            raise EBMAPIError(f'Unexpected VSDC error: {e}') from e

    def _get(self, path, payload):
        """VSDC GET calls also use POST with a JSON body per spec."""
        return self._post(path, payload)

    def _base_payload(self):
        return {
            'tin': self.tin,
            'bhfId': self.branch_id,
        }

    # ─── 1. Initialization ───────────────────────────────────────────────────

    def initialize(self):
        """
        POST /initializer/selectInitInfo
        Performs device authentication (one-time handshake with RRA EBM server).
        """
        payload = {
            'tin': self.tin,
            'bhfId': self.branch_id,
            'dvcSrlNo': self.device_serial,
        }
        result = self._post(VSDC_PATHS['init'], payload)
        self._check_result(result)
        return result

    def manual_initialize(self, vsdc_url=None):
        """
        Trigger hand-shake with RRA (/initializer/selectInitInfo).
        Returns the full RRA response dictionary.
        """
        if vsdc_url:
            self.vsdc_url = vsdc_url.rstrip('/')

        payload = {
            'tin': self.tin,
            'bhfId': self.branch_id or '00',
            'dvcSrlNo': self.device_serial,
        }
        try:
            result = self._post(VSDC_PATHS['init'], payload)
            
            rc = str(result.get('resultCd', ''))
            if rc not in ['000', '902']:
                msg = result.get('resultMsg', EBM_RESPONSE_CODES.get(rc, 'Unknown error'))
                raise EBMAPIError(f"EBM error [{rc}]: {msg}")
            
            if rc == '902' and not result.get('data'):
                # Special case for deadlock diagnosis
                _logger.warning("RRA says 'Already Registered' (902) but returned no keys. "
                                "Reset on RRA portal required.")
                
            return result
        except (EBMConnectionError, EBMAPIError) as e:
            _logger.error("Initialization failed: %s", e)
            raise

    # ─── 2. Code Data ────────────────────────────────────────────────────────

    def get_codes(self, last_req_dt=None):
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['codes'], payload)

    def get_item_classes(self, last_req_dt=None):
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['item_cls'], payload)

    def get_tin_list(self, last_req_dt=None):
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['tin_list'], payload)

    def get_customer_by_tin(self, custm_tin):
        """POST /customers/selectCustomer — look up a single customer by TIN (spec §3.3.2.3).

        Same path as get_tin_list but uses custmTin instead of lastReqDt.
        Response: data.custList (list of matching taxpayer records).

        NOTE: RRA has not yet activated this lookup mode — it currently returns empty
        data or errors. Once RRA confirms it is working, call this from
        ResPartner.check_tin_with_rra() by replacing the get_tin_list() fallback block.
        """
        payload = dict(self._base_payload())
        payload['custmTin'] = custm_tin
        return self._get(VSDC_PATHS['tin_list'], payload)

    def get_branch_list(self, last_req_dt=None):
        """GET /branches/selectBranches — returns all branches registered for this TIN."""
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['branch_list'], payload)

    def get_notices(self, last_req_dt=None):
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['notices'], payload)

    # ─── 4. Item Information ─────────────────────────────────────────────────

    def save_item(self, item_data: dict):
        """
        POST /items/saveItems
        item_data keys (required by RRA spec):
          itemCd, itemClsCd, itemTyCd, itemNm, orgnNatCd, pkgUnitCd,
          qtyUnitCd, taxTyCd, dftPrc, useYn, regrNm, regrId, modrNm, modrId
        """
        payload = dict(self._base_payload())
        payload.update(item_data)
        result = self._post(VSDC_PATHS['save_item'], payload)
        self._check_result(result)
        return result

    def get_items(self, last_req_dt=None):
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['select_items'], payload)

    # ─── 6. Sales Management ─────────────────────────────────────────────────

    def save_sale(self, sale_data: dict):
        """
        POST /trnsSales/saveSalesTrans
        Sends BOTH the sales transaction AND invoice in one payload.
        The VSDC returns: rcptNo, intrlData, rcptSign, totRcptNo, vsdcRcptPbctDate

        sale_data top-level keys:
          invcNo, orgInvcNo, trdInvcNo, cfmDt, pmtTyCd, rcptTyCd,
          salesTyCd, custTin, custNm, custBhfId, prchrAcptcYn,
          totItemCnt, taxblAmtA, taxblAmtB, taxblAmtC, taxblAmtD,
          taxRtA, taxRtB, taxRtC, taxRtD,
          taxAmtA, taxAmtB, taxAmtC, taxAmtD,
          totTaxblAmt, totTaxAmt, totAmt, prchrAcptcYn,
          remark, regrId, regrNm, modrId, modrNm,
          itemList: [ { itemSeq, itemCd, itemClsCd, itemNm, bcd, pkgUnitCd,
                        pkg, qtyUnitCd, qty, prc, splyAmt, dcRt, dcAmt,
                        taxblAmt, taxTyCd, taxAmt, totAmt, itemExprDt } ]
        """
        payload = dict(self._base_payload())
        payload.update(sale_data)
        result = self._post(VSDC_PATHS['save_sale_transaction'], payload)
        self._check_result(result)
        return result

    # ─── 7. Purchase Information ─────────────────────────────────────────────

    def get_purchases(self, last_req_dt=None):
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['get_purchases'], payload)

    def confirm_purchase(self, purchase_data: dict):
        """
        POST /trnsPurchase/updateTrnsPurchase
        Confirms receipt of a purchase transaction from RRA server.
        purchase_data keys: invcNo, orgInvcNo, spplrTin, spplrNm, spplrBhfId,
          regTyCd, pchsTyCd, rcptTyCd, pmtTyCd, cfmDt, pchsDt,
          totItemCnt, totTaxblAmt, totTaxAmt, totAmt, remark,
          itemList: [...]
        """
        payload = dict(self._base_payload())
        payload.update(purchase_data)
        result = self._post(VSDC_PATHS['confirm_purchase'], payload)
        self._check_result(result)
        return result

    # ─── 8. Stock Information ─────────────────────────────────────────────────

    def select_stock_items(self, last_req_dt=None):
        """
        GET /stock/selectStockItems — fetch stock movement list from RRA.
        Returns shifts between head office and branches for items registered by this TIN.
        """
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['select_stock_items'], payload)

    def save_stock_io(self, stock_data: dict):
        """
        POST /stockMaster/saveStockItems
        stock_data keys: sarNo, orgSarNo, regTyCd, custTin, custNm, custBhfId,
          sarTyCd, ocrnDt, totItemCnt, totTaxblAmt, totTaxAmt, totAmt,
          remark, regrId, regrNm, modrId, modrNm,
          itemList: [ { itemSeq, itemCd, itemClsCd, itemNm, bcd,
                        pkgUnitCd, pkg, qtyUnitCd, qty, unitCostAmt,
                        totCostAmt, taxblAmt, taxTyCd, taxAmt, totAmt } ]
        """
        payload = dict(self._base_payload())
        payload.update(stock_data)
        result = self._post(VSDC_PATHS['save_stock_io'], payload)
        self._check_result(result)
        return result

    def save_stock_master(self, item_cd, rsd_qty, user_id, user_name):
        """
        POST /stockMaster/saveStockMaster
        Push initial real-time stock levels to RRA.
        """
        payload = dict(self._base_payload())
        payload.update({
            'itemCd': item_cd,
            'rsdQty': round(rsd_qty, 2),
            'regrNm': str(user_name)[:20],
            'regrId': str(user_id)[:20],
            'modrNm': str(user_name)[:20],
            'modrId': str(user_id)[:20],
        })
        result = self._post(VSDC_PATHS['save_stock_master'], payload)
        self._check_result(result)
        return result

    # ─── 3. Branch Information ───────────────────────────────────────────────

    def save_branch_user(self, user_data: dict):
        """POST /branches/saveBrancheUsers — one user per call (flat payload).

        Expected top-level keys:
          userId, userNm, adrs, telNo, useYn
        The client automatically prepends tin + bhfId.
        """
        payload = dict(self._base_payload())
        payload.update(user_data)
        result = self._post(VSDC_PATHS['branch_users'], payload)
        self._check_result(result)
        return result

    def save_branch_customer(self, customer_data: dict):
        """POST /branches/saveBrancheCustomers — one customer per call (flat payload).

        The VSDC bridge mirrors the /items/saveItems pattern: it expects every
        field (custNo, custNm, custTin, useYn, regrId, regrNm, modrId, modrNm …)
        at the TOP LEVEL of the JSON body.  Wrapping in a 'custList' array
        causes the bridge to silently read all fields as null → EBM error 910.

        Expected top-level keys:
          custNo, custNm, custTin, adrs, telNo, useYn,
          regrId, regrNm, modrId, modrNm
        """
        payload = dict(self._base_payload())
        payload.update(customer_data)
        result = self._post(VSDC_PATHS['branch_customers'], payload)
        self._check_result(result)
        return result

    # ─── 4. Item Composition ─────────────────────────────────────────────────

    def save_item_composition(self, composition_data: dict):
        """POST /items/saveItemsComposition"""
        payload = dict(self._base_payload())
        payload.update(composition_data)
        result = self._post(VSDC_PATHS['save_item_composition'], payload)
        self._check_result(result)
        return result

    # ─── 5. Import Item ──────────────────────────────────────────────────────

    def get_imports(self, last_req_dt=None):
        """GET /imports/selectImportItems — fetch imported items from RRA customs."""
        payload = dict(self._base_payload())
        payload['lastReqDt'] = last_req_dt or '20000101000000'
        return self._get(VSDC_PATHS['get_imports'], payload)

    def update_import_item(self, import_data: dict):
        """
        POST /imports/updateImportItems — approve or reject an imported item.
        import_data must include imptItemSttsCd: '3' (Approve) or '4' (Reject).
        """
        payload = dict(self._base_payload())
        payload.update(import_data)
        result = self._post(VSDC_PATHS['update_imports'], payload)
        self._check_result(result)
        return result

    # ─── Helpers ─────────────────────────────────────────────────────────────

    @staticmethod
    def _check_result(result):
        if not result:
            raise EBMAPIError("Empty response from VSDC.")
        rc = str(result.get('resultCd', ''))
        if rc != '000':
            msg = result.get('resultMsg', EBM_RESPONSE_CODES.get(rc, 'Unknown error'))
            raise EBMAPIError(f"EBM error [{rc}]: {msg}")

    @staticmethod
    def now_dt():
        return datetime.now(_RW_TZ).strftime('%Y%m%d%H%M%S')

    @staticmethod
    def format_date(d):
        """Convert a Python date/datetime to YYYYMMDD string."""
        if hasattr(d, 'strftime'):
            return d.strftime('%Y%m%d')
        return str(d).replace('-', '')[:8]


class EBMConnectionError(Exception):
    pass


class EBMAPIError(Exception):
    pass