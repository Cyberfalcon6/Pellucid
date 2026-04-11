import requests
import json

BASE_URL = "http://vsdc_bridge:8080/vsdc"
path = "/trnsPurchase/savePurchases"
payload = {
    "tin": "999969260", "bhfId": "00", "invcNo": 35, "orgInvcNo": 0, 
    "spplrTin": "999999999", "spplrNm": "LARESQRIVE WINE SHOP", "spplrBhfId": "00", 
    "regTyCd": "M", "pchsTyCd": "N", "rcptTyCd": "P", "pmtTyCd": "01", "pchsSttsCd": "02", 
    "cfmDt": "20260410211740", "pchsDt": "20260409", "totItemCnt": 1, 
    "taxblAmtA": 0, "taxblAmtB": 312000, "taxblAmtC": 0, "taxblAmtD": 0, 
    "taxRtA": 0, "taxRtB": 18, "taxRtC": 0, "taxRtD": 0, 
    "taxAmtA": 0, "taxAmtB": 56160, "taxAmtC": 0, "taxAmtD": 0, 
    "totTaxblAmt": 312000, "totTaxAmt": 56160, "totAmt": 368160, 
    "remark": "", "regrId": "info@terrassawines.c", "regrNm": "Administrator", 
    "modrId": "info@terrassawines.c", "modrNm": "Administrator", 
    "itemList": [{
        "itemSeq": 1, "itemCd": "CALVE08", "itemClsCd": "50202203", "itemNm": "Calvet Merlot 75Cl", "bcd": "", 
        "pkgUnitCd": "NT", "pkg": 1, "qtyUnitCd": "U", "qty": 13, "prc": 24000, "splyAmt": 312000, 
        "dcRt": 0, "dcAmt": 0, # Changed from -56160 to 0
        "taxblAmt": 312000, "taxTyCd": "B", "taxAmt": 56160, "totAmt": 368160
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
