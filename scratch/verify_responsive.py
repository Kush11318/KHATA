import requests
import re

BASE_URL = "http://127.0.0.1:5001"
session = requests.Session()

# Login
login_res = session.post(f"{BASE_URL}/login", data={
    "email": "demo@invoiceai.com",
    "password": "demo123"
}, allow_redirects=True)

print(f"Login status: {login_res.status_code}, current url: {login_res.url}")

# Find an invoice ID from /seller/invoices
invoices_res = session.get(f"{BASE_URL}/seller/invoices")
match = re.search(r'href="(/invoice/[^"]+)"', invoices_res.text) or re.search(r'data-view-url="(/invoice/[^"]+)"', invoices_res.text)
invoice_view_path = match.group(1) if match else "/seller/invoices"
print(f"Found invoice view path: {invoice_view_path}")

# Test pages
pages = [
    ("/seller", "Total Customers", "clamp(36px, 8vw, 56px)"),
    ("/seller/products", "Products", "overflow-x-auto"),
    ("/seller/customers", "Customers", "overflow-x-auto"),
    ("/seller/invoices", "Invoices", "overflow-x-auto"),
    ("/seller/products/DP001", "DP001", "overflow-x-auto"),
    (invoice_view_path, "overflow-x-auto", "@media (max-width: 640px)")
]

all_passed = True
for path, expected_text, expected_responsive_snip in pages:
    r = session.get(f"{BASE_URL}{path}")
    print(f"\nTesting {path}: Status={r.status_code}")
    if r.status_code != 200:
        print(f"  FAILED: Status {r.status_code}")
        all_passed = False
        continue
    
    if expected_text in r.text:
        print(f"  OK: Contains '{expected_text}'")
    else:
        print(f"  WARN: Missing '{expected_text}'")
        all_passed = False

    if expected_responsive_snip in r.text:
        print(f"  OK: Contains responsive element '{expected_responsive_snip}'")
    else:
        print(f"  WARN: Missing responsive element '{expected_responsive_snip}'")
        all_passed = False

print(f"\nFinal Result: {'ALL PASSED' if all_passed else 'SOME FAILED'}")
