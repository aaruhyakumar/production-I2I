lines = open('frontend/index.html', encoding='utf-8').readlines()
for i, l in enumerate(lines):
    if 'class="scr' in l or "class='scr" in l:
        print(f'{i+1}: {l.strip()[:100]}')
