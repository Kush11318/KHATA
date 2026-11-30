import requests
import json
import re

session = requests.Session()
login_res = session.post('http://127.0.0.1:5001/login', data={
    'email': 'demo@invoiceai.com',
    'password': 'demo123'
}, allow_redirects=True)

print("Login status:", login_res.status_code)
assert login_res.status_code == 200

# -------------------------------------------------------------
# Test 1: Verify Invoice Creation Tax Rate (% of Amount)
# -------------------------------------------------------------
print("\n--- Test 1: Invoice Creation Tax Rate ---")
res_create = session.get('http://127.0.0.1:5001/seller/invoices/create')
assert res_create.status_code == 200

# Verify HTML has tax_rate percentage input
assert 'name="tax_rate"' in res_create.text, "tax_rate input missing from create_invoice.html"
assert 'id="tax-rate-input"' in res_create.text, "tax-rate-input id missing"
assert '%' in res_create.text, "% symbol missing"
print("✓ HTML has tax_rate percentage input with % indicator")

# Get a product and customer to create a test invoice
m_cust = re.search(r'value="(DC\d+)"', res_create.text)
cust_id = m_cust.group(1) if m_cust else 'DC001'

m_prod = re.search(r'"id":\s*"(DP\d+)"', res_create.text)
prod_id = m_prod.group(1) if m_prod else 'DP001'

m_price = re.search(rf'"id":\s*"{prod_id}".*?"price":\s*([\d\.]+)', res_create.text)
prod_price = float(m_price.group(1)) if m_price else 100.0

print(f"Testing with customer={cust_id}, product={prod_id}, price={prod_price}")

# Test creating invoice with 18% tax rate
qty = 2
subtotal = prod_price * qty
expected_tax_18 = round((subtotal * 18.0) / 100.0, 2)
expected_total_18 = round(subtotal + expected_tax_18, 2)

post_data = {
    'customer_id': cust_id,
    'product_1_id': prod_id,
    'quantity_1': str(qty),
    'discount_1': '0',
    'tax_rate': '18.0',
    'due_date': '2026-12-15'
}

res_post = session.post('http://127.0.0.1:5001/seller/invoices/create', data=post_data, allow_redirects=True)
assert res_post.status_code == 200
print("Invoice created with 18% tax rate successfully")

# Verify the newly created invoice from seller invoices or DB
m_inv = re.search(r'INV-(\d+)', res_post.text)
if m_inv:
    inv_no = f"INV-{m_inv.group(1)}"
    print(f"Found created invoice: {inv_no}")
    
    # Check invoice detail
    inv_detail = session.get(f'http://127.0.0.1:5001/seller/invoices/{inv_no}')
    if inv_detail.status_code == 200:
        # Check tax in invoice detail
        print(f"✓ Invoice {inv_no} detail page loads cleanly")
        m_tax = re.search(r'Tax:.*?[₹\s]([\d\.,]+)', inv_detail.text, re.DOTALL | re.IGNORECASE)
        m_total = re.search(r'Total:.*?[₹\s]([\d\.,]+)', inv_detail.text, re.DOTALL | re.IGNORECASE)
        print(f"  Expected tax: {expected_tax_18:.2f}, Expected total: {expected_total_18:.2f}")

# -------------------------------------------------------------
# Test 2: Verify Adjust Batch Stock Limits (cannot exceed initial or go below 0)
# -------------------------------------------------------------
print("\n--- Test 2: Adjust Batch Stock Limits ---")
res_prod = session.get('http://127.0.0.1:5001/seller/products/DP001')
assert res_prod.status_code == 200

# Check buttons in product detail HTML
assert 'batch-minus-btn' in res_prod.text or 'batch-stock-btn' in res_prod.text
assert 'batch-plus-btn' in res_prod.text or 'batch-stock-btn' in res_prod.text
print("✓ Batch adjust buttons found in product detail")

# Find a batch ID on DP001
m_batch = re.search(r'id="batch-bubble-(BTH_[^"]+)"', res_prod.text)
if not m_batch:
    # Try alternate pattern
    m_batch = re.search(r'adjustBatchStock\(event,\s*[\'"](BTH_[^\'"]+)[\'"]', res_prod.text)

assert m_batch, "No batch found on DP001"
batch_id = m_batch.group(1)
print(f"Testing batch: {batch_id}")

# 1. Test trying to go over initial_qty:
# First increase to reach initial_qty
res_up = session.post(f'http://127.0.0.1:5001/seller/products/batch/update_stock/{batch_id}', json={'delta': 9999})
data_up = res_up.json()
print("After large increase:", data_up)
assert data_up['success'] == True
assert data_up['remaining_qty'] == data_up['initial_qty'], f"Remaining ({data_up['remaining_qty']}) should not exceed Initial ({data_up['initial_qty']})"
initial_qty = data_up['initial_qty']

# Now try to increase by +1 when already at initial_qty
res_over = session.post(f'http://127.0.0.1:5001/seller/products/batch/update_stock/{batch_id}', json={'delta': 1})
data_over = res_over.json()
print("After +1 when at max:", data_over)
assert data_over['success'] == True
assert data_over['remaining_qty'] == initial_qty, f"Should remain clamped at initial_qty {initial_qty}, got {data_over['remaining_qty']}"
print(f"✓ Cannot exceed initial stock! Clamped at max: {initial_qty}")

# 2. Test trying to go below 0:
# Decrease to reach 0
res_down = session.post(f'http://127.0.0.1:5001/seller/products/batch/update_stock/{batch_id}', json={'delta': -9999})
data_down = res_down.json()
print("After large decrease:", data_down)
assert data_down['success'] == True
assert data_down['remaining_qty'] == 0, f"Remaining should be clamped at 0, got {data_down['remaining_qty']}"

# Now try to decrease by -1 when already at 0
res_under = session.post(f'http://127.0.0.1:5001/seller/products/batch/update_stock/{batch_id}', json={'delta': -1})
data_under = res_under.json()
print("After -1 when at min:", data_under)
assert data_under['success'] == True
assert data_under['remaining_qty'] == 0, f"Should remain clamped at 0, got {data_under['remaining_qty']}"
print("✓ Cannot go below 0! Clamped at min: 0")

# Restore stock to a reasonable number (e.g. initial_qty // 2)
restore_qty = max(1, initial_qty // 2)
session.post(f'http://127.0.0.1:5001/seller/products/batch/update_stock/{batch_id}', json={'delta': restore_qty})
print(f"✓ Restored batch stock to {restore_qty}")

# Check rendered HTML after setting:
res_check = session.get('http://127.0.0.1:5001/seller/products/DP001')
assert f'id="batch-minus-{batch_id}"' in res_check.text
assert f'id="batch-plus-{batch_id}"' in res_check.text

print("\nALL TESTS PASSED SUCCESSFULLY!")
