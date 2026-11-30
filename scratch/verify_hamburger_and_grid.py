import requests

BASE_URL = "http://127.0.0.1:5001"
session = requests.Session()

# Login
login_res = session.post(f"{BASE_URL}/login", data={
    "email": "demo@invoiceai.com",
    "password": "demo123"
}, allow_redirects=True)

print(f"Login status: {login_res.status_code}")

# Check seller dashboard for hamburger menu elements
r_dash = session.get(f"{BASE_URL}/seller")
print(f"\n/seller status: {r_dash.status_code}")
assert "premiumHamburgerBtn" in r_dash.text, "Missing premiumHamburgerBtn"
assert "premiumMobileDrawer" in r_dash.text, "Missing premiumMobileDrawer"
assert "mobileDrawerCloseBtn" in r_dash.text, "Missing mobileDrawerCloseBtn"
print("  OK: Hamburger menu and mobile drawer present in header")

# Check products for desktop table + mobile card grid
r_prod = session.get(f"{BASE_URL}/seller/products")
print(f"\n/seller/products status: {r_prod.status_code}")
assert "desktop-table-view" in r_prod.text, "Missing desktop-table-view in products"
assert "mobile-cards-grid" in r_prod.text, "Missing mobile-cards-grid in products"
assert "mobile-product-card" in r_prod.text, "Missing mobile-product-card in products"
print("  OK: Products has both desktop table and vertical mobile card grid")

# Check customers for desktop table + mobile card grid
r_cust = session.get(f"{BASE_URL}/seller/customers")
print(f"\n/seller/customers status: {r_cust.status_code}")
assert "desktop-table-view" in r_cust.text, "Missing desktop-table-view in customers"
assert "mobile-cards-grid" in r_cust.text, "Missing mobile-cards-grid in customers"
assert "mobile-customer-card" in r_cust.text, "Missing mobile-customer-card in customers"
print("  OK: Customers has both desktop table and vertical mobile card grid")

# Check invoices for desktop table + mobile card grid
r_inv = session.get(f"{BASE_URL}/seller/invoices")
print(f"\n/seller/invoices status: {r_inv.status_code}")
assert "desktop-table-view" in r_inv.text, "Missing desktop-table-view in invoices"
assert "mobile-cards-grid" in r_inv.text, "Missing mobile-cards-grid in invoices"
assert "mobile-invoice-card" in r_inv.text, "Missing mobile-invoice-card in invoices"
print("  OK: Invoices has both desktop table and vertical mobile card grid")

# Verify templates directly
with open("templates/seller/invoices.html", "r", encoding="utf-8") as f:
    inv_tpl = f.read()
    assert "mobile-bill-card" in inv_tpl, "Missing mobile-bill-card in template"
    print("  OK: Bills mobile-bill-card present in template")

print("\nALL 5 VERIFICATION CHECKS PASSED PERFECTLY!")
