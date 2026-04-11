import requests
import json

BASE_URL = "http://vsdc_bridge:8080/vsdc"
PATHS = [
    "/trnsPurchase/savePurchases",
    "/trnsPurchase/savePurchase",
    "/trnsPurchase/saveTrnsPurchase",
    "/trnsPurchase/saveTrnsPurchases",
    "/trnsPurchase/insertPurchase",
    "/trnsPurchase/insertPurchases",
    "/trnsPurchase/updateTrnsPurchase",
    "/trnsPurchase/saveTrnsPurchaseConfirm",
]

headers = {"Host": "localhost"}
for p in PATHS:
    url = BASE_URL + p
    try:
        resp = requests.post(url, json={"tin":"999969260","bhfId":"00"}, headers=headers, timeout=2)
        # Check if resultCd is 910 (means route exists on RRA) or 896/404 (route doesn't exist on RRA)
        # or 404 (route doesn't exist on bridge)
        print(f"POST {p} -> {resp.status_code} | {resp.text[:60]}")
    except Exception as e:
        print(f"POST {p} -> FAILED")
