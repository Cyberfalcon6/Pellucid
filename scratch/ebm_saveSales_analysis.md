# EBM trnsSales/saveSales — Analysis

## Raw Logs (unprocessed)

```
odoo_app  | 2026-06-06 09:19:58,152 29 INFO Terrassa_Holdings odoo.addons.rra_ebm_connector.models.ebm_queue: EBM queue: enqueued pos_sale [2611-2-000010] id=543 
odoo_app  | 2026-06-06 09:19:58,162 29 INFO Terrassa_Holdings odoo.addons.rra_ebm_connector.vsdc_client: EBM → POST http://vsdc_bridge:8080/vsdc/trnsSales/saveSales | {"tin": "999969260", "bhfId": "00", "taxprNm": "EBM_Pioneer", "invcNo": 177, "orgInvcNo": 0, "cfmDt": "20260606111958", "salesDt": "20260606", "stockRlsDt": "20260606111958", "salesSttsCd": "02", "rcptTyCd": "S", "salesTyCd": "N", "pmtTyCd": "01", "prcOrdCd": null, "custNm": "Walk-in", "custBhfId": "00", "prchrAcptcYn": "Y", "totItemCnt": 1, "taxblAmtA": 0.0, "taxRtA": 0.0, "taxAmtA": 0.0, "taxblAmtB": 30000.0, "taxRtB": 18.0, "taxAmtB": 4576.27, "taxblAmtC": 0.0, "taxRtC": 0.0, "taxAmtC": 0.0, "taxblAmtD": 0.0, "taxRtD": 0.0, "taxAmtD": 0.0, "totTaxblAmt": 30000.0, "totTaxAmt": 4576.27, "totAmt": 30000.0, "remark": "", "regrId": "info@terrassawines.c", "regrNm": "Administrator", "modrId": "info@terrassawines.c", "modrNm": "Administrator", "itemList": [{"itemSeq": 1, "itemCd": "RW2BVBX0000027", "itemClsCd": "5020220301", "itemNm": "Calvet Merlot 75Cl", "bcd": "6002390100258", "pkgUnitCd": "BV", "pkg": 1, "qtyUnitCd": "BX", "qty": 1.0, "prc": 30000.0, "splyAmt": 30000.0, "dcRt": 0, "dcAmt": 0.0, "taxblAmt": 30000.0, "taxTyCd": "B", "taxAmt": 4576.27, "totAmt": 30000.0, "itemExprDt": ""}], "custTin": null, "receipt": {"rptNo": 177, "trdeNm": "EBM_Pioneer", "adrs": "KN 22 St, Kigali", "topMsg": "EBM_Pioneer\nKN 22 St, Kigali\nTIN: 999969260\nTel: +250791727429", "btmMsg": "", "prchrAcptcYn": "Y", "custTin": null, "custMblNo": null}} 
odoo_app  | 2026-06-06 09:20:00,742 29 INFO Terrassa_Holdings odoo.addons.rra_ebm_connector.vsdc_client: EBM ← http://vsdc_bridge:8080/vsdc/trnsSales/saveSales | {"resultCd": "000", "resultMsg": "It is succeeded", "resultDt": "20260606091959", "data": {"rcptNo": 261, "intrlData": "4KTZQY4RV6KLKGYITFVW6OZPCQ", "rcptSign": "BX5MTMXZNMXUBKG7", "totRcptNo": 261, "vsdcRcptPbctDate": "20260606091959", "sdcId": "SDC010000059", "mrcNo": "STR00000060"}} 
odoo_app  | 2026-06-06 09:20:01,539 29 INFO Terrassa_Holdings odoo.models.unlink: User #2 deleted stock.move.line records with IDs: [574] 
odoo_app  | 2026-06-06 09:20:01,896 29 INFO Terrassa_Holdings odoo.addons.point_of_sale.models.pos_order: PoS synchronisation #29134648 order {'name': '/', 'uuid': 'cfe8b107-3cca-4c6e-b99f-817ca7313bc3'} created pos.order #337 
odoo_app  | 2026-06-06 09:20:01,918 29 INFO Terrassa_Holdings odoo.addons.point_of_sale.models.pos_order: PoS synchronisation #29134648 f
```

---

## Clean Request & Response

**Endpoint:** `POST http://vsdc_bridge:8080/vsdc/trnsSales/saveSales`
**Timestamp:** 2026-06-06 09:19:58

### Request

```json
{
  "tin": "999969260",
  "bhfId": "00",
  "taxprNm": "EBM_Pioneer",
  "invcNo": 177,
  "orgInvcNo": 0,
  "cfmDt": "20260606111958",
  "salesDt": "20260606",
  "stockRlsDt": "20260606111958",
  "salesSttsCd": "02",
  "rcptTyCd": "S",
  "salesTyCd": "N",
  "pmtTyCd": "01",
  "prcOrdCd": null,
  "custNm": "Walk-in",
  "custBhfId": "00",
  "prchrAcptcYn": "Y",
  "totItemCnt": 1,
  "taxblAmtA": 0.0,
  "taxRtA": 0.0,
  "taxAmtA": 0.0,
  "taxblAmtB": 30000.0,
  "taxRtB": 18.0,
  "taxAmtB": 4576.27,
  "taxblAmtC": 0.0,
  "taxRtC": 0.0,
  "taxAmtC": 0.0,
  "taxblAmtD": 0.0,
  "taxRtD": 0.0,
  "taxAmtD": 0.0,
  "totTaxblAmt": 30000.0,
  "totTaxAmt": 4576.27,
  "totAmt": 30000.0,
  "remark": "",
  "regrId": "info@terrassawines.c",
  "regrNm": "Administrator",
  "modrId": "info@terrassawines.c",
  "modrNm": "Administrator",
  "itemList": [
    {
      "itemSeq": 1,
      "itemCd": "RW2BVBX0000027",
      "itemClsCd": "5020220301",
      "itemNm": "Calvet Merlot 75Cl",
      "bcd": "6002390100258",
      "pkgUnitCd": "BV",
      "pkg": 1,
      "qtyUnitCd": "BX",
      "qty": 1.0,
      "prc": 30000.0,
      "splyAmt": 30000.0,
      "dcRt": 0,
      "dcAmt": 0.0,
      "taxblAmt": 30000.0,
      "taxTyCd": "B",
      "taxAmt": 4576.27,
      "totAmt": 30000.0,
      "itemExprDt": ""
    }
  ],
  "custTin": null,
  "receipt": {
    "rptNo": 177,
    "trdeNm": "EBM_Pioneer",
    "adrs": "KN 22 St, Kigali",
    "topMsg": "EBM_Pioneer\nKN 22 St, Kigali\nTIN: 999969260\nTel: +250791727429",
    "btmMsg": "",
    "prchrAcptcYn": "Y",
    "custTin": null,
    "custMblNo": null
  }
}
```

### Response

**Timestamp:** 2026-06-06 09:20:00 (round-trip: ~2.6s)

```json
{
  "resultCd": "000",
  "resultMsg": "It is succeeded",
  "resultDt": "20260606091959",
  "data": {
    "rcptNo": 261,
    "intrlData": "4KTZQY4RV6KLKGYITFVW6OZPCQ",
    "rcptSign": "BX5MTMXZNMXUBKG7",
    "totRcptNo": 261,
    "vsdcRcptPbctDate": "20260606091959",
    "sdcId": "SDC010000059",
    "mrcNo": "STR00000060"
  }
}
```

---

## Transaction 2 — Raw Logs (unprocessed)

```
odoo_app  | 2026-06-06 09:38:23,795 44 INFO Terrassa_Holdings odoo.addons.rra_ebm_connector.vsdc_client: EBM → POST http://vsdc_bridge:8080/vsdc/trnsSales/saveSales | {"tin": "999969260", "bhfId": "00", "taxprNm": "EBM_Pioneer", "invcNo": 178, "orgInvcNo": 0, "cfmDt": "20260606113823", "salesDt": "20260606", "stockRlsDt": "20260606113823", "salesSttsCd": "02", "rcptTyCd": "S", "salesTyCd": "N", "pmtTyCd": "01", "prcOrdCd": null, "custNm": "Walk-in Customer", "custBhfId": "00", "prchrAcptcYn": "Y", "totItemCnt": 1, "taxblAmtA": 0.0, "taxRtA": 0, "taxAmtA": 0.0, "taxblAmtB": 30000.0, "taxRtB": 18, "taxAmtB": 4576.27, "taxblAmtC": 0.0, "taxRtC": 0, "taxAmtC": 0.0, "taxblAmtD": 0.0, "taxRtD": 0, "taxAmtD": 0.0, "totTaxblAmt": 30000.0, "totTaxAmt": 4576.27, "totAmt": 30000.0, "remark": "", "regrId": "info@terrassawines.c", "regrNm": "Administrator", "modrId": "info@terrassawines.c", "modrNm": "Administrator", "itemList": [{"itemSeq": 1, "itemCd": "RW2BVBX0000027", "itemClsCd": "5020220301", "itemNm": "Calvet Merlot 75Cl", "bcd": "6002390100258", "pkgUnitCd": "BV", "pkg": 1, "qtyUnitCd": "BX", "qty": 1.0, "prc": 30000.0, "splyAmt": 30000.0, "dcRt": 0.0, "dcAmt": 0.0, "taxblAmt": 30000.0, "taxTyCd": "B", "taxAmt": 4576.27, "totAmt": 30000.0, "itemExprDt": ""}], "custTin": "791727429", "custMblNo": "+250 791 727 429", "receipt": {"rptNo": 178, "trdeNm": "EBM_Pioneer", "adrs": "KN 22 St, Kigali", "topMsg": "EBM_Pioneer\nKN 22 St, Kigali\nTIN: 999969260\nTel: +250791727429", "btmMsg": "", "prchrAcptcYn": "Y", "custTin": null, "custMblNo": "+250 791 727 429"}}
odoo_app  | 2026-06-06 09:38:26,325 44 INFO Terrassa_Holdings odoo.addons.rra_ebm_connector.vsdc_client: EBM ← http://vsdc_bridge:8080/vsdc/trnsSales/saveSales | {"resultCd": "000", "resultMsg": "It is succeeded", "resultDt": "20260606093825", "data": {"rcptNo": 262, "intrlData": "JFCGUMT3T7LASPF66PRESIWDEE", "rcptSign": "Y4Y75G7YYIAR7FAQ", "totRcptNo": 262, "vsdcRcptPbctDate": "20260606093825", "sdcId": "SDC010000059", "mrcNo": "STR00000060"}}
odoo_app  | 2026-06-06 09:38:26,462 44 INFO Terrassa_Holdings werkzeug: 172.18.0.4 - - [06/Jun/2026 09:38:26] "POST /web/dataset/call_button/ebm.sales.type.wizard/action_send_to_vsdc#ebm.sales.type.wizard.action_send_to_vsdc HTTP/1.1" 200 - 66 0.170 2.944
odoo_app  | 2026-06-06 09:38:26,859 29 INFO Terrassa_Holdings werkzeug: 172.18.0.4 - - [06/Jun/2026 09:38:26] "POST /mail/thread/messages HTTP/1.1" 200 - 30 0.072 0.100
```

---

## Transaction 2 — Clean Request & Response

**Endpoint:** `POST http://vsdc_bridge:8080/vsdc/trnsSales/saveSales`
**Timestamp:** 2026-06-06 09:38:23

### Request

```json
{
  "tin": "999969260",
  "bhfId": "00",
  "taxprNm": "EBM_Pioneer",
  "invcNo": 178,
  "orgInvcNo": 0,
  "cfmDt": "20260606113823",
  "salesDt": "20260606",
  "stockRlsDt": "20260606113823",
  "salesSttsCd": "02",
  "rcptTyCd": "S",
  "salesTyCd": "N",
  "pmtTyCd": "01",
  "prcOrdCd": null,
  "custNm": "Walk-in Customer",
  "custBhfId": "00",
  "prchrAcptcYn": "Y",
  "totItemCnt": 1,
  "taxblAmtA": 0.0,
  "taxRtA": 0,
  "taxAmtA": 0.0,
  "taxblAmtB": 30000.0,
  "taxRtB": 18,
  "taxAmtB": 4576.27,
  "taxblAmtC": 0.0,
  "taxRtC": 0,
  "taxAmtC": 0.0,
  "taxblAmtD": 0.0,
  "taxRtD": 0,
  "taxAmtD": 0.0,
  "totTaxblAmt": 30000.0,
  "totTaxAmt": 4576.27,
  "totAmt": 30000.0,
  "remark": "",
  "regrId": "info@terrassawines.c",
  "regrNm": "Administrator",
  "modrId": "info@terrassawines.c",
  "modrNm": "Administrator",
  "custTin": "791727429",
  "custMblNo": "+250 791 727 429",
  "itemList": [
    {
      "itemSeq": 1,
      "itemCd": "RW2BVBX0000027",
      "itemClsCd": "5020220301",
      "itemNm": "Calvet Merlot 75Cl",
      "bcd": "6002390100258",
      "pkgUnitCd": "BV",
      "pkg": 1,
      "qtyUnitCd": "BX",
      "qty": 1.0,
      "prc": 30000.0,
      "splyAmt": 30000.0,
      "dcRt": 0.0,
      "dcAmt": 0.0,
      "taxblAmt": 30000.0,
      "taxTyCd": "B",
      "taxAmt": 4576.27,
      "totAmt": 30000.0,
      "itemExprDt": ""
    }
  ],
  "receipt": {
    "rptNo": 178,
    "trdeNm": "EBM_Pioneer",
    "adrs": "KN 22 St, Kigali",
    "topMsg": "EBM_Pioneer\nKN 22 St, Kigali\nTIN: 999969260\nTel: +250791727429",
    "btmMsg": "",
    "prchrAcptcYn": "Y",
    "custTin": null,
    "custMblNo": "+250 791 727 429"
  }
}
```

### Response

**Timestamp:** 2026-06-06 09:38:26 (round-trip: ~2.5s)

```json
{
  "resultCd": "000",
  "resultMsg": "It is succeeded",
  "resultDt": "20260606093825",
  "data": {
    "rcptNo": 262,
    "intrlData": "JFCGUMT3T7LASPF66PRESIWDEE",
    "rcptSign": "Y4Y75G7YYIAR7FAQ",
    "totRcptNo": 262,
    "vsdcRcptPbctDate": "20260606093825",
    "sdcId": "SDC010000059",
    "mrcNo": "STR00000060"
  }
}
```