import requests
import json

BASE_URL = "http://vsdc_bridge:8080/vsdc"
path = "/trnsSales/saveSales"
payload = {
    "tin": "999969260", 
    "bhfId": "00"
}
# We don't need a full payload just to see if we get a 404 vs 910
headers = {"Host": "localhost"}
url = BASE_URL + path
print(f"POST {url}")
try:
    resp = requests.post(url, json=payload, headers=headers, timeout=5)
    print(f"STATUS: {resp.status_code}")
    print(f"BODY: {resp.text}")
except Exception as e:
    print(f"ERROR: {e}")
