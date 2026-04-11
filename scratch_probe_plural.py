import requests
import json

BASE_URL = "http://vsdc_bridge:8080/vsdc"
PATHS = [
    "/trnsPurchase/selectTrnsPurchaseSales",
    "/trnspurchase/selectTrnsPurchaseSales",
    "/purchases/selectPurchases",
    "/trnsPurchases/selectTrnsPurchases",
]

headers = {"Host": "localhost"}
for p in PATHS:
    url = BASE_URL + p
    try:
        resp = requests.post(url, json={"tin":"999969260","bhfId":"00"}, headers=headers, timeout=2)
        print(f"POST {p} -> {resp.status_code} | {resp.text[:50]}")
    except Exception as e:
        print(f"POST {p} -> FAILED")
