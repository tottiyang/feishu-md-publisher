import sys, json, requests
sys.path.insert(0, '.')
from scripts import config as C
from scripts.publisher import FeishuPublisher

tok = C.get_user_token()
if isinstance(tok, dict): tok = tok.get('access_token')
h = {'Authorization': f'Bearer {tok}', 'Content-Type':'application/json'}
DOC = 'HGzXdxW62oEIfNxW9MJcjXC9nWe'

# 1. 读取现有子块
r = requests.get(f'https://open.feishu.cn/open-apis/docx/v1/documents/{DOC}/blocks',
                 headers=h, params={'page_size': 500}, timeout=30).json()
items = r['data']['items']
children = [b['block_id'] for b in items if b['block_id'] != DOC]
print("现有子块:", len(children))

# 2. 分批删除
for i in range(0, len(children), 50):
    batch = children[i:i+50]
    d = requests.delete(
        f'https://open.feishu.cn/open-apis/docx/v1/documents/{DOC}/blocks/{DOC}/children/batch_delete',
        headers=h, data=json.dumps({'start_index':0,'end_index':len(batch)}), timeout=30).json()
    print("delete:", d.get('code'), d.get('msg'))

# 3. 复查
r2 = requests.get(f'https://open.feishu.cn/open-apis/docx/v1/documents/{DOC}/blocks',
                  headers=h, params={'page_size': 500}, timeout=30).json()
print("删除后剩余块:", len(r2['data']['items']))

# 4. 重新写入
content = open('/tmp/daily_report.md', encoding='utf-8').read()
p = FeishuPublisher()
ok = p.write_content(DOC, content, append=False)
print("write_content:", ok)
