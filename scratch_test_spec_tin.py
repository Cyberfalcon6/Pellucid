import requests
import json

BASE_URL = "http://vsdc_bridge:8080/vsdc"
path = "/trnsPurchase/selectTrnsPurchaseSales"
payload = {
    "tin": "999991130", # Spec TIN
    "bhfId": "00",
    "lastReqDt": "20240101000000"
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
