import requests

payload = {"tin": "999999999", "bhfId": "00", "invcNo": "INV/2026/00001", "orgInvcNo": "", "cfmDt": "20260409153207", "salesDt": "20260409", "stockRlsDt": "20260409", "rcptTyCd": "S", "salesTyCd": "N", "pmtTyCd": "01", "custTin": "", "custNm": "Walk-in Customer", "custBhfId": "00", "prchrAcptcYn": "N", "totItemCnt": 1, "taxblAmtA": 0.0, "taxRtA": 0, "taxAmtA": 0.0, "taxblAmtB": 100000.0, "taxRtB": 18, "taxAmtB": 18000.0, "taxblAmtC": 0.0, "taxRtC": 0, "taxAmtC": 0.0, "taxblAmtD": 0.0, "taxRtD": 0, "taxAmtD": 0.0, "totTaxblAmt": 100000.0, "totTaxAmt": 18000.0, "totAmt": 118000.0, "remark": "", "regrId": "info@terrassawines.com", "regrNm": "Administrator", "modrId": "info@terrassawines.com", "modrNm": "Administrator", "itemList": [{"itemSeq": 1, "itemCd": "123456", "itemClsCd": "12345678", "itemNm": "Calvet Merlot 75Cl", "bcd": "", "pkgUnitCd": "NT", "pkg": 1, "qtyUnitCd": "U", "qty": 2.0, "prc": 50000.0, "splyAmt": 100000.0, "dcRt": 0.0, "dcAmt": 0.0, "taxblAmt": 100000.0, "taxTyCd": "B", "taxAmt": 18000.0, "totAmt": 118000.0, "itemExprDt": ""}]}

session = requests.Session()
resp = session.post("http://vsdc_bridge:8080/vsdc/trnsSales/saveSales", json=payload, headers={"Host": "localhost"})
print("STATUS:", resp.status_code)
print("BODY:", resp.text)
