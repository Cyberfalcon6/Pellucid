import requests
import json

BASE_URL = "http://vsdc_bridge:8080/vsdc"
path = "/trnsPurchase/savePurchases"
payload = {
    "tin": "999969260", "bhfId": "00", 
    "invcNo": 999128, 
    "orgInvcNo": 0, 
    # spplrTin omitted
    "regTyCd": "M", "pchsTyCd": "N", "rcptTyCd": "P", "pmtTyCd": "01", "pchsSttsCd": "02", 
    "pchsDt": "20260409", "totItemCnt": 1, 
    "taxblAmtA": 0, "taxblAmtB": 100, "taxblAmtC": 0, "taxblAmtD": 0, 
    "taxRtA": 0, "taxRtB": 18, "taxRtC": 0, "taxRtD": 0, 
    "taxAmtA": 0, "taxAmtB": 18, "taxAmtC": 0, "taxAmtD": 0, 
    "totTaxblAmt": 100, "totTaxAmt": 18, "totAmt": 118, 
    "regrId": "admin", "regrNm": "admin", 
    "modrId": "admin", "modrNm": "admin", 
    "itemList": [{
        "itemSeq": 1, "itemCd": "TEST", "itemClsCd": "50202203", "itemNm": "Test", 
        "pkgUnitCd": "NT", "pkg": 1, "qtyUnitCd": "U", "qty": 1, "prc": 100, "splyAmt": 100, 
        "dcRt": 0, "dcAmt": 0, 
        "taxblAmt": 100, "taxTyCd": "B", "taxAmt": 18, "totAmt": 118
    }]
}

headers = {"Host": "localhost"}
url = BASE_URL + path
print(f"POST {url}")
try:
    resp = requests.post(url, json=payload, headers=headers, timeout=5)
    print(f"STATUS: {resp.status_code}")
    print(f"BODY: {resp.text}")
except Exception as e:
    print(f"ERROR: {e}")
