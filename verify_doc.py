import sys, json, requests
sys.path.insert(0, '.')
from scripts import config as C

tok = C.get_user_token()
if isinstance(tok, dict):
    tok = tok.get('access_token')
h = {'Authorization': f'Bearer {tok}'}
DOC = 'HGzXdxW62oEIfNxW9MJcjXC9nWe'

r = requests.get(f'https://open.feishu.cn/open-apis/docx/v1/documents/{DOC}/blocks',
                 headers=h, params={'page_size': 500}, timeout=30)
j = r.json()
print("code:", j.get('code'), "msg:", j.get('msg'))
items = (j.get('data') or {}).get('items') or []
print("BLOCK COUNT =", len(items))
acc = []
for b in items:
    bt = b.get('block_type')
    for key in ['text','heading1','heading2','heading3','heading4','bullet','ordered','code','quote','divider']:
        if key in b and b[key] and b[key].get('elements'):
            t = ''.join(e.get('text_run',{}).get('content','') for e in b[key]['elements'])
            if t.strip(): acc.append(t)
            break
full = '\n'.join(acc)
print("TEXT LEN =", len(full))
print("---- 前 30 行 ----")
for l in acc[:30]: print(" ", l[:90])
print("---- 后 8 行 ----")
for l in acc[-8:]: print(" ", l[:90])
for w in ['赌','钱']:
    print(f"红线「{w}」in doc:", full.count(w))
