import requests

s = requests.Session()
s.post('http://127.0.0.1:5001/login', data={'email': 'demo@invoiceai.com', 'password': 'demo123'})
r = s.get('http://127.0.0.1:5001/seller/products/DP001')

print("Product detail status:", r.status_code)
assert 'getBackDestination()' in r.text
assert 'smartGoBack(dest ||' in r.text or 'window.smartGoBack' in r.text
assert 'window.recordBreadcrumb' in r.text or 'recordBreadcrumb' in r.text
print("✓ Product detail has updated back button logic with getBackDestination() fallback!")

r_base = s.get('http://127.0.0.1:5001/seller')
assert 'window.recordBreadcrumb' in r_base.text
print("✓ Base template has window.recordBreadcrumb exposed!")

print("All back button checks passed!")
