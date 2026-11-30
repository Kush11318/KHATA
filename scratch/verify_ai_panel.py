import requests

BASE_URL = "http://127.0.0.1:5001"

# Check static/css/ai_assistant.css
css_res = requests.get(f"{BASE_URL}/static/css/ai_assistant.css?v=15.0")
print(f"ai_assistant.css status: {css_res.status_code}")

checks = [
    ("calc(100% - 36px)", "AI text bubble expands to fill width cleanly"),
    ("max-width: 100% !important", "AI message width 100%"),
    ("body.ai-panel-open .premium-nav", "Premium nav handles open panel"),
    ("body.ai-panel-open .grid.grid-cols-1", "Dashboard metric cards wrap when panel is open"),
    ("padding-right: 0 !important", "Mobile resets body padding-right when panel is open")
]

all_passed = True
for snip, desc in checks:
    if snip in css_res.text:
        print(f"  OK: {desc}")
    else:
        print(f"  FAIL: Missing {snip} ({desc})")
        all_passed = False

# Check static/js/ai_assistant.js
js_res = requests.get(f"{BASE_URL}/static/js/ai_assistant.js?v=15.0")
print(f"\nai_assistant.js status: {js_res.status_code}")
js_checks = [
    ("window.dispatchEvent(new Event('resize'))", "Triggers window resize on panel open/resize"),
    ("Math.max(window.innerWidth - 320, minWidth)", "Protects minimum page width during drag resize")
]

for snip, desc in js_checks:
    if snip in js_res.text:
        print(f"  OK: {desc}")
    else:
        print(f"  FAIL: Missing {snip} ({desc})")
        all_passed = False

print(f"\nFinal: {'ALL PASSED' if all_passed else 'SOME FAILED'}")
