import re
html = open('frontend/index.html', encoding='utf-8').read()
screens = set()
for m in re.finditer(r'<div[^>]+>', html):
    tag = m.group(0)
    if 'class=' in tag and 'scr' in tag:
        m_id = re.search(r'id=["\']([^"\']+)["\']', tag)
        if m_id:
            screens.add(m_id.group(1))
print("Found screens:", sorted(list(screens)))
