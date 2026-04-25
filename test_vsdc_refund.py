import requests
import json
import datetime

payload = {
    "invcNo": 1074,
    "orgInvcNo": 1070,
    "cfmDt": datetime.datetime.now().strftime('%Y%m%d%H%M%S'),
    "salesDt": datetime.datetime.now().strftime('%Y%m%d'),
    "stockRlsDt": datetime.datetime.now().strftime('%Y%m%d%H%M%S'),
    "salesSttsCd": "05",
    "rcptTyCd": "R",
    "salesTyCd": "N",
    "pmtTyCd": "01",
    "prcOrdCd": "REFUND",
    "custTin": "",
    "custNm": "Walk-in",
    "custBhfId": "00",
    "prchrAcptcYn": "Y",
    "rfdRsnCd": "04",
    "totItemCnt": 1,
    "taxblAmtA": 0, "taxRtA": 0, "taxAmtA": 0,
    "taxblAmtB": 9300, "taxRtB": 18, "taxAmtB": 1418.64,
    "taxblAmtC": 0, "taxRtC": 0, "taxAmtC": 0,
    "taxblAmtD": 0, "taxRtD": 0, "taxAmtD": 0,
    "totTaxblAmt": 9300,
    "totTaxAmt": 1418.64,
    "totAmt": 9300,
    "remark": "",
    "regrId": "admin",
    "regrNm": "admin",
    "modrId": "admin",
    "modrNm": "admin",
    "itemList": [
        {
            "itemSeq": 1,
            "itemCd": "PRD4561",
            "itemClsCd": "50202200",
            "itemNm": "Test Product",
            "bcd": "",
            "pkgUnitCd": "NT",
            "pkg": 1,
            "qtyUnitCd": "U",
            "qty": 1,
            "prc": 9300,
            "splyAmt": 9300,
            "dcRt": 0,
            "dcAmt": 0,
            "taxblAmt": 9300,
            "taxTyCd": "B",
            "taxAmt": 1418.64,
            "totAmt": 9300,
            "itemExprDt": ""
        }
    ]
}

print("Sending payload...")
try:
    resp = requests.post("http://localhost:8080/trnsSales/saveSales", json=payload)
    print("Status:", resp.status_code)
    print("Response:", resp.text)
except Exception as e:
    print("Error:", e)
