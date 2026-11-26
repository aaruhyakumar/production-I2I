import re
text = open('frontend/index.html', encoding='utf-8').read()
for m in re.finditer(r'id=[\"\'](screen-[^\"\']+)[\"\']', text):
    print(m.group(1))
