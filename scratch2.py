import requests

session = requests.Session()
headers = {'Host': 'localhost'}

try:
    resp = session.post("http://vsdc_bridge:8080/vsdc/trnsSales/saveSales", json={}, headers=headers)
    print("STATUS:", resp.status_code)
    print("BODY:", resp.text)
except Exception as e:
    print("ERR:", type(e), e)
