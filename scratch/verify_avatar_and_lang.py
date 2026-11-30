import requests
import re

session = requests.Session()
login_res = session.post('http://127.0.0.1:5001/login', data={
    'email': 'demo@invoiceai.com',
    'password': 'demo123'
}, allow_redirects=True)

print("Login status:", login_res.status_code)

res = session.get('http://127.0.0.1:5001/seller')
html = res.text

# Check Profile Trigger
m_prof = re.search(r'<button\s+class="premium-profile-trigger"[^>]*>(.*?)</button>', html, re.DOTALL)
if m_prof:
    print("Found premium-profile-trigger:")
    prof_content = m_prof.group(1).strip()
    print("Content:", repr(prof_content))
    assert 'premium-profile-text-container' not in prof_content, "Name container should NOT be in trigger"
    assert 'account-avatar-circle' in prof_content, "Avatar circle should be in trigger"
else:
    print("ERROR: premium-profile-trigger NOT found")

# Check Lang Trigger & Menu
m_lang = re.search(r'<button\s+class="custom-lang-trigger"[^>]*>(.*?)</button>', html, re.DOTALL)
if m_lang:
    print("Found custom-lang-trigger:")
    print("Content:", repr(m_lang.group(1).strip()))
    assert 'lang-code-badge' in m_lang.group(1), "lang-code-badge should be in trigger"
    assert '🇬🇧' not in m_lang.group(1) and '🇮🇳' not in m_lang.group(1), "No country flags in trigger"

# Check language items
items = re.findall(r'<div\s+class="custom-lang-item"\s+data-value="([^"]+)">(.*?)</div>', html, re.DOTALL)
print(f"Found {len(items)} language items:")
for val, content in items:
    badge_m = re.search(r'class="lang-code-badge">([^<]+)<', content)
    name_m = re.search(r'class="lang-name">([^<]+)<', content)
    badge = badge_m.group(1).strip() if badge_m else "N/A"
    name = name_m.group(1).strip() if name_m else "N/A"
    print(f"  - [{badge}] {name} (value: {val})")

print("All assertions passed successfully!")

