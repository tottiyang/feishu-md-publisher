"""
飞书文档发布器 - 核心发布逻辑
"""
import json
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Optional, List

from .config import get_config, get_user_token, get_space_id, get_default_parent_node
from .md_parser import MarkdownParser


class FeishuAPIError(Exception):
    """飞书 API 错误"""
    def __init__(self, code: int, msg: str):
        self.code = code
        self.msg = msg
        super().__init__(f"Feishu API Error {code}: {msg}")


class FeishuPublisher:
    """飞书文档发布器"""

    BASE_URL = "https://open.feishu.cn/open-apis"
    MAX_RETRY = 3
    RETRY_DELAY = 1

    def __init__(self):
        self.token = get_user_token()
        self.space_id = get_space_id()
        self.parser = MarkdownParser()

    def _request(self, method: str, endpoint: str, data: Optional[dict] = None,
                 headers: Optional[dict] = None) -> dict:
        """发送 HTTP 请求,带重试机制"""
        url = f"{self.BASE_URL}{endpoint}"

        req_headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json"
        }
        if headers:
            req_headers.update(headers)

        body = json.dumps(data).encode('utf-8') if data else None

        for attempt in range(self.MAX_RETRY):
            try:
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers=req_headers,
                    method=method
                )

                with urllib.request.urlopen(req, timeout=30) as resp:
                    result = json.loads(resp.read().decode('utf-8'))

                code = result.get('code', -1)
                if code != 0:
                    if code == 403:
                        raise FeishuAPIError(code, "权限不足,请检查 user_token 是否过期")
                    elif code == 400:
                        raise FeishuAPIError(code, f"请求参数错误: {result.get('msg', '')}")
                    elif code == 429:
                        if attempt < self.MAX_RETRY - 1:
                            time.sleep(self.RETRY_DELAY * (attempt + 1))
                            continue
                    raise FeishuAPIError(code, result.get('msg', 'Unknown error'))

                return result

            except urllib.error.HTTPError as e:
                # 读取 response body 获取飞书 API 具体错误信息
                try:
                    err_body = e.read().decode('utf-8')
                    err_detail = json.loads(err_body)
                    feishu_msg = err_detail.get('msg', '')
                    feishu_code = err_detail.get('code', e.code)
                except Exception:
                    feishu_msg = str(e)
                    feishu_code = e.code

                # 400 是参数错误,进一步打出 body 前 200 字符辅助定位
                if e.code == 400 and data:
                    body_preview = json.dumps(data)[:200]
                    print(f"  [DEBUG] 400 响应 body: {feishu_msg}")
                    print(f"  [DEBUG] 请求 body 前 200: {body_preview}")

                if attempt < self.MAX_RETRY - 1:
                    time.sleep(self.RETRY_DELAY * (attempt + 1))
                    continue
                raise FeishuAPIError(feishu_code, feishu_msg)
            except Exception as e:
                if attempt < self.MAX_RETRY - 1:
                    time.sleep(self.RETRY_DELAY * (attempt + 1))
                    continue
                raise

        raise FeishuAPIError(-1, "Max retry exceeded")

    def create_wiki_node(self, title: str, parent_node_token: Optional[str] = None) -> str:
        """创建 Wiki 节点"""
        endpoint = f"/wiki/v2/spaces/{self.space_id}/nodes"
        data = {
            "obj_type": "docx",
            "node_type": "origin",
            "title": title
        }
        if parent_node_token:
            data["parent_node_token"] = parent_node_token

        result = self._request("POST", endpoint, data)
        node = result.get("data", {}).get("node", {})
        doc_token = node.get("obj_token")
        if not doc_token:
            raise FeishuAPIError(-1, "创建文档失败,未返回 doc_token")
        return doc_token

    def write_content(self, doc_token: str, content: str, append: bool = False) -> bool:
        """
        写入内容到文档(两阶段:先写所有 block,再填充表格单元格)
        Phase 1: 将 Markdown 内容写入文档(表格创建为空占位)
        Phase 2: 通过 PATCH 方式填充每个表格单元格内容
        """
        blocks = self.parser.parse(content)
        if not blocks:
            print("警告: 没有可写入的内容")
            return True

        # 分离表格 block,记录其行列数据
        non_table_blocks = []
        table_entries = []  # [(rows_data, col_count), ...]

        for b in blocks:
            if b.type == 'table':
                try:
                    rows = json.loads(b.content)
                    if rows and len(rows) > 0:
                        col_count = max(len(r) for r in rows)
                        table_entries.append((rows, col_count))
                        # 用空表格占位(正确的行列数由 entry 记录)
                        non_table_blocks.append(('__table_placeholder__', rows, col_count))
                    else:
                        non_table_blocks.append(b)
                except json.JSONDecodeError:
                    non_table_blocks.append(b)
            else:
                non_table_blocks.append(b)

        # Phase 1: 逐批写入 blocks，记录创建出的表格 block ID
        # 分批原则：原始按 raw block 数（batch_size=50）分批
        # 但大表格（>9 行）会被拆成多张子表，实际 children 数可能 > raw block 数
        # 飞书 API 限制单次 POST 的 children 数组 ≤ 50
        # -> children 构建后若超过 50，切分为子批依次写入
        batch_size = 50
        SUB_BATCH_LIMIT = 50
        created_table_ids = []

        for i in range(0, len(non_table_blocks), batch_size):
            batch = non_table_blocks[i:i + batch_size]
            is_first = (i == 0) and not append

            children, _ = self._build_blocks_with_tables(batch)
            if not children:
                continue

            parent_id = doc_token
            if is_first:
                parent_id = doc_token
            elif append:
                parent_id = self._get_last_block_id(doc_token) or doc_token
            else:
                parent_id = doc_token

            # 若 children 数超过 API 上限，切分后依次写入
            # 所有子批使用相同的 parent_id（文档根节点），保持顺序追加
            for sub_start in range(0, len(children), SUB_BATCH_LIMIT):
                sub_children = children[sub_start:sub_start + SUB_BATCH_LIMIT]
                result = self._request("POST",
                    f"/docx/v1/documents/{doc_token}/blocks/{parent_id}/children",
                    {"children": sub_children})
                created = result.get("data", {}).get("children", [])
                for child in created:
                    if child.get("block_type") == 31:
                        created_table_ids.append(child.get("block_id"))

            if i + batch_size < len(non_table_blocks):
                time.sleep(0.5)

        # Phase 1b: 收集分割后的小表格 entries
        split_table_entries = []
        for b in non_table_blocks:
            if isinstance(b, tuple) and b[0] == '__table_placeholder__':
                _, all_rows, col_count = b
                total = len(all_rows)
                header = all_rows[0]
                if total <= self.MAX_TABLE_ROWS:
                    split_table_entries.append((all_rows, col_count))
                else:
                    data_start = 1
                    while data_start < total:
                        chunk_end = min(data_start + self.MAX_TABLE_ROWS - 1, total)
                        chunk = [header] + all_rows[data_start:chunk_end]
                        split_table_entries.append((chunk, col_count))
                        data_start = chunk_end

        # Phase 2: 填充每个表格的单元格(失败时只跳过单个表格,不中断全文)
        if created_table_ids and split_table_entries:
            print(f"  填充 {len(created_table_ids)} 个表格...")
            tbl_failures = 0
            for tbl_id, (rows, col_count) in zip(created_table_ids, split_table_entries):
                try:
                    ok = self._fill_table(doc_token, tbl_id, rows, col_count)
                    if not ok:
                        tbl_failures += 1
                        print(f"  ⚠ 表格 {tbl_id} 填充失败,已跳过")
                except Exception as e:
                    tbl_failures += 1
                    print(f"  ⚠ 表格 {tbl_id} 填充异常(已跳过): {e}")
                time.sleep(0.3)
            print(f"  表格填充完成:{len(created_table_ids) - tbl_failures}/{len(created_table_ids)} 成功")

        return True

    def _get_last_block_id(self, doc_token: str) -> Optional[str]:
        """获取文档的最后一个 block ID"""
        try:
            result = self._request("GET", f"/docx/v1/documents/{doc_token}/blocks")
            items = result.get("data", {}).get("items", [])
            if items:
                return items[0].get("block_id")
        except:
            pass
        return None

    MAX_TABLE_ROWS = 9  # Feishu API 限制:每张表格最多 9 行

    def _build_blocks_with_tables(self, blocks: List) -> tuple:
        """构建飞书 block 列表,返回 (children_list, table_entries)

        table_entries: [(rows, col_count), ...] 实际创建的表格数据(分割后)
        """
        children = []
        table_entries = []

        for block in blocks:
            if isinstance(block, tuple) and block[0] == '__table_placeholder__':
                _, all_rows, col_count = block
                total = len(all_rows)
                header = all_rows[0]

                if total <= self.MAX_TABLE_ROWS:
                    # 小表格,直接创建
                    children.append({
                        "block_type": 31,
                        "table": {
                            "property": {
                                "column_size": col_count,
                                "row_size": total
                            }
                        }
                    })
                    table_entries.append((all_rows, col_count))
                else:
                    # 大表格:分割成多个 9 行(含表头)的子表格
                    data_start = 1
                    while data_start < total:
                        chunk_end = min(data_start + self.MAX_TABLE_ROWS - 1, total)
                        chunk = [header] + all_rows[data_start:chunk_end]
                        children.append({
                            "block_type": 31,
                            "table": {
                                "property": {
                                    "column_size": col_count,
                                    "row_size": len(chunk)
                                }
                            }
                        })
                        table_entries.append((chunk, col_count))
                        data_start = chunk_end
            elif block.type == 'h1':
                elements = self.parser._parse_inline_elements(block.content)
                children.append({
                    "block_type": 3,
                    "heading1": {"elements": elements}
                })
            elif block.type == 'h2':
                elements = self.parser._parse_inline_elements(block.content)
                children.append({
                    "block_type": 4,
                    "heading2": {"elements": elements}
                })
            elif block.type == 'h3':
                elements = self.parser._parse_inline_elements(block.content)
                children.append({
                    "block_type": 5,
                    "heading3": {"elements": elements}
                })
            elif block.type == 'bullet':
                elements = self.parser._parse_inline_elements(block.content)
                children.append({
                    "block_type": 12,
                    "bullet": {"elements": elements}
                })
            elif block.type == 'ordered':
                elements = self.parser._parse_inline_elements(block.content)
                children.append({
                    "block_type": 13,
                    "ordered": {"elements": elements}
                })
            else:
                elements = self.parser._parse_inline_elements(block.content)
                children.append({
                    "block_type": 2,
                    "text": {"elements": elements}
                })

        return children, table_entries

    def _fill_table(self, doc_token: str, table_block_id: str,
                    rows: List[List[str]], col_count: int) -> bool:
        """
        填充表格单元格内容

        Feishu 表格结构:
        - table block (type 31)
          └─ table_cell blocks (type 32), 每个 cell 含 child text block (type 2)
        填充方式:PATCH 每个 text block 的 update_text_elements
        """
        try:
            # 读取表格结构
            resp = self._request("GET",
                f"/docx/v1/documents/{doc_token}/blocks/{table_block_id}/children?page_size=100")
            cells = resp.get("data", {}).get("items", [])

            for row_idx, row in enumerate(rows):
                for col_idx, cell_content in enumerate(row):
                    cell_index = row_idx * col_count + col_idx
                    if cell_index >= len(cells):
                        continue

                    cell = cells[cell_index]
                    cell_children = cell.get("children", [])
                    if not cell_children:
                        continue

                    text_block_id = cell_children[0]
                    cell_elements = self.parser._parse_inline_elements(cell_content)
                    update_data = {
                        "update_text_elements": {
                            "elements": cell_elements
                        }
                    }
                    self._request("PATCH",
                        f"/docx/v1/documents/{doc_token}/blocks/{text_block_id}",
                        update_data)

            return True
        except Exception as e:
            print(f"表格填充失败 ({table_block_id}): {e}")
            return False

    def create_doc(self, title: str, content: str,
                   parent_node_token: Optional[str] = None) -> str:
        """
        创建文档并写入内容

        带降级策略:如果含表格的完整内容写入失败,自动降级为无表格版本重新写入。
        """
        if parent_node_token is None:
            parent_node_token = get_default_parent_node()
            if parent_node_token:
                print(f"使用默认目录: {parent_node_token}")

        print(f"创建文档: {title}")
        doc_token = self.create_wiki_node(title, parent_node_token)
        print(f"文档创建成功: {doc_token}")

        print(f"写入内容 ({len(content)} 字符)...")
        try:
            success = self.write_content(doc_token, content)
            if success:
                print("内容写入成功")
                return doc_token
            print("内容写入失败,尝试降级方案...")
        except Exception as e:
            print(f"内容写入异常 ({type(e).__name__}: {e})")
            print("正在降级重试:去除表格后重新写入...")

        # 降级方案:去除所有 markdown 表格再写入
        import re
        no_table_content = re.sub(r'^\|.*\|$', '', content, flags=re.MULTILINE)
        no_table_content = re.sub(r'\n{3,}', '\n\n', no_table_content).strip()
        print(f"  降级内容 ({len(no_table_content)} 字符, 不含表格)...")

        # 删除刚刚创建的空白文档,重新创建
        try:
            delete_url = f"{self.BASE_URL}/drive/v1/files/{doc_token}?type=docx"
            delete_req = urllib.request.Request(delete_url, method="DELETE",
                headers={"Authorization": f"Bearer {self.token}"})
            urllib.request.urlopen(delete_req, timeout=15)
        except Exception:
            pass  # 删除失败也没关系,继续追加

        doc_token = self.create_wiki_node(title, parent_node_token)
        print(f"  降级文档创建成功: {doc_token}")
        self._write_plain(doc_token, no_table_content)
        print("降级写入成功(无表格版)")
        return doc_token

    def _write_plain(self, doc_token: str, content: str) -> bool:
        """写入纯文本内容(无表格),作为降级方案"""
        blocks = self.parser.parse(content)
        if not blocks:
            return True

        batch_size = 50
        for i in range(0, len(blocks), batch_size):
            batch = blocks[i:i + batch_size]
            children, _ = self._build_blocks_with_tables(batch)
            if not children:
                continue
            parent_id = doc_token if i == 0 else (self._get_last_block_id(doc_token) or doc_token)
            self._request("POST",
                f"/docx/v1/documents/{doc_token}/blocks/{parent_id}/children",
                {"children": children})
            if i + batch_size < len(blocks):
                time.sleep(0.5)
        return True

    def append_content(self, doc_token: str, content: str) -> bool:
        """追加内容到已有文档"""
        print(f"追加内容到: {doc_token}")
        return self.write_content(doc_token, content, append=True)

    def publish_file(self, file_path: str, title: Optional[str] = None,
                     parent_node_token: Optional[str] = None) -> str:
        """发布 Markdown 文件到飞书"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"文件不存在: {file_path}")

        with open(path, 'r', encoding='utf-8') as f:
            content = f.read()

        doc_title = title or path.stem
        return self.create_doc(doc_title, content, parent_node_token)


if __name__ == "__main__":
    publisher = FeishuPublisher()
    test_content = """# 测试文档

这是测试内容。

## 表格测试

| 列1 | 列2 | 列3 |
| --- | --- | --- |
| A1 | B1 | C1 |
| A2 | B2 | C2 |

普通段落。
"""
    try:
        token = publisher.create_doc("测试表格", test_content)
        print(f"创建成功: {token}")
    except Exception as e:
        print(f"错误: {e}")
