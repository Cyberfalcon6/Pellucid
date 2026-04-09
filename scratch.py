import requests

url = "http://vsdc_bridge:8080/vsdc/initializer/selectInitInfo"
payload = {
    'tin': '999999999',
    'bhfId': '00',
    'dvcSrlNo': 'DEVICE123',
}
try:
    resp = requests.post(url, json=payload)
    print("STATUS:", resp.status_code)
    print("BODY:", resp.text)
except Exception as e:
    print("ERR:", e)
