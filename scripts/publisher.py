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
        # 注意: 列数 > MAX_TABLE_COLS 的表格不会创建 table block,这里也跳过
        split_table_entries = []
        for b in non_table_blocks:
            if isinstance(b, tuple) and b[0] == '__table_placeholder__':
                _, all_rows, col_count = b
                if col_count > self.MAX_TABLE_COLS:
                    continue  # 超列数限制,已作为文本块渲染,跳过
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

        # Phase 2: 填充表格单元格
        if created_table_ids and split_table_entries:
            self._fill_all_tables(doc_token, created_table_ids, split_table_entries)

        return True

    def _fill_all_tables(self, doc_token: str, created_table_ids: List[str],
                         split_table_entries: List) -> None:
        """并发填充所有表格单元格(表级并发+细胞级并发两层)"""
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import threading

        total = len(created_table_ids)
        cells_total = 0
        cells_filled = 0
        fails = 0
        start_time = time.time()

        for _, (rows, col_count) in zip(created_table_ids, split_table_entries):
            cells_total += len(rows) * col_count

        lock = threading.Lock()

        def fill_one_table(tbl_id, rows, col_count, idx):
            nonlocal cells_filled, fails
            try:
                ok, filled = self._fill_table(doc_token, tbl_id, rows, col_count)
                with lock:
                    cells_filled += filled
                    if not ok:
                        fails += 1
                    elapsed = time.time() - start_time
                    status = 'OK' if ok else 'SKIP'
                print(f'    [{idx+1}/{total}] {len(rows)}x{col_count}={len(rows)*col_count}cells {status} ({elapsed:.0f}s)')
                return ok
            except Exception as e:
                with lock:
                    fails += 1
                print(f'    [{idx+1}/{total}] {len(rows)}x{col_count} EXCEPTION: {e}')
                return False

        with ThreadPoolExecutor(max_workers=self.CONCURRENT_TABLE_WORKERS) as ex:
            futs = []
            for idx, (tbl_id, (rows, col_count)) in enumerate(zip(created_table_ids, split_table_entries)):
                futs.append(ex.submit(fill_one_table, tbl_id, rows, col_count, idx))
            for f in as_completed(futs):
                f.result()

        elapsed = time.time() - start_time
        success = total - fails
        print(f"  表格填充完成: {success}/{total} 表格成功, {cells_filled}/{cells_total} 单元格 ({elapsed:.0f}s)")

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

    MAX_TABLE_ROWS = 9     # Feishu API 限制:每张表格最多 9 行
    MAX_TABLE_COLS = 9     # Feishu API 限制:每张表格最多 9 列

    def _table_to_text_blocks(self, rows: list, col_count: int) -> list:
        """将表格行渲染为格式化的文本 blocks（用于列数超过 API 限制的表格）"""
        text_blocks = []
        for row in rows:
            formatted = "   ".join(f"{cell}" for cell in row)
            elements = self.parser._parse_inline_elements(formatted)
            text_blocks.append({
                "block_type": 2,
                "text": {"elements": elements}
            })
        return text_blocks

    def _build_blocks_with_tables(self, blocks: List) -> tuple:
        """构建飞书 block 列表,返回 (children_list, table_entries)

        table_entries: [(rows, col_count), ...] 实际创建的表格数据(分割后)
        
        Feishu API 限制:
        - 每张表格最多 9 行 (需分割)
        - 每张表格最多 9 列 (超出的表格渲染为文本块)
        - 创建表格时必须传 column_width
        """
        children = []
        table_entries = []

        for block in blocks:
            if isinstance(block, tuple) and block[0] == '__table_placeholder__':
                _, all_rows, col_count = block
                total = len(all_rows)
                header = all_rows[0]

                # 列数超过 API 限制，渲染为文本块
                if col_count > self.MAX_TABLE_COLS:
                    # 渲染表头
                    children.append({
                        "block_type": 2,
                        "text": {
                            "elements": self.parser._parse_inline_elements(
                                "  ".join(f"**{h}**" for h in header))
                        }
                    })
                    # 渲染分隔线
                    children.append({
                        "block_type": 2,
                        "text": {"elements": [{"text_run": {"content": "——" * col_count}}]}
                    })
                    # 渲染每行数据
                    for row in all_rows[1:]:
                        formatted = "   ".join(f"{cell}" for cell in row)
                        children.append({
                            "block_type": 2,
                            "text": {"elements": self.parser._parse_inline_elements(formatted)}
                        })
                    # 空行分隔
                    children.append({
                        "block_type": 2,
                        "text": {"elements": [{"text_run": {"content": ""}}]}
                    })
                    continue

                if total <= self.MAX_TABLE_ROWS:
                    # 小表格,直接创建
                    children.append({
                        "block_type": 31,
                        "table": {
                            "property": {
                                "column_size": col_count,
                                "row_size": total,
                                "column_width": [120] * col_count
                            }
                        }
                    })
                    table_entries.append((all_rows, col_count))
                else:
                    # 大表格:分割成多个 MAX_TABLE_ROWS 行(含表头)的子表格
                    data_start = 1
                    while data_start < total:
                        chunk_end = min(data_start + self.MAX_TABLE_ROWS - 1, total)
                        chunk = [header] + all_rows[data_start:chunk_end]
                        children.append({
                            "block_type": 31,
                            "table": {
                                "property": {
                                    "column_size": col_count,
                                    "row_size": len(chunk),
                                    "column_width": [120] * col_count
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

    CONCURRENT_WORKERS = 2  # 单表并发填充单元格的工作线程数(3→2,降低并发减少429限流导致的漏写)
    CONCURRENT_TABLE_WORKERS = 2  # 表级并发数(3→2)
    CONCURRENT_DELAY = 0.0   # 无延迟(并发池内自动排队)

    def _fill_table(self, doc_token: str, table_block_id: str,
                    rows: List[List[str]], col_count: int):
        """
        填充表格单元格内容(并发版 + 验证补漏)

        用 ThreadPoolExecutor 并发 PATCH 单元格。
        每个单元格独立 PATCH，无批量 API。
        限制并发数 + 添加延迟避免 429。

        Phase 1: 并发 PATCH 所有单元格
        Phase 2: GET 回读每个单元格文本,找出仍为空的单元格
        Phase 3: 串行重试空单元格(最多3轮),直到全部填满或重试耗尽

        返回: (ok: bool, filled_count: int)
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import threading

        filled = 0
        try:
            resp = self._request("GET",
                f"/docx/v1/documents/{doc_token}/blocks/{table_block_id}/children?page_size=200")
            cells = resp.get("data", {}).get("items", [])

            # 建立 cell 索引 -> (cell_block_id, text_block_id) 映射
            # 注意: 合并单元格会导致 cells 数量 < rows*col_count,需按行优先对齐
            cell_infos = []  # [(cell_block_id, text_block_id), ...] 按行优先顺序
            for cell in cells:
                cell_children = cell.get("children", [])
                if cell_children:
                    cell_infos.append((cell.get("block_id"), cell_children[0]))

            def patch_cell(text_block_id: str, elements: list) -> bool:
                """PATCH 单个单元格,成功返回 True"""
                try:
                    self._request("PATCH",
                        f"/docx/v1/documents/{doc_token}/blocks/{text_block_id}",
                        {"update_text_elements": {"elements": elements}})
                    return True
                except Exception:
                    return False

            def get_cell_text(cell_block_id: str) -> str:
                """读取单元格当前文本内容"""
                try:
                    r = self._request("GET",
                        f"/docx/v1/documents/{doc_token}/blocks/{cell_block_id}/children?page_size=10")
                    items = r.get("data", {}).get("items", [])
                    if not items:
                        return ""
                    # 收集第一个子块(text)的所有元素文本
                    first = items[0]
                    texts = []
                    for elem in first.get("text", {}).get("elements", []):
                        tr = elem.get("text_run", {})
                        if tr.get("content"):
                            texts.append(tr["content"])
                    return "".join(texts)
                except Exception:
                    return ""

            # 准备所有 PATCH 任务
            patches = []  # [(cell_block_id, text_block_id, cell_content), ...]
            for row_idx, row in enumerate(rows):
                for col_idx, cell_content in enumerate(row):
                    cell_index = row_idx * col_count + col_idx
                    if cell_index >= len(cell_infos):
                        continue
                    cell_block_id, text_block_id = cell_infos[cell_index]
                    cell_elements = self.parser._parse_inline_elements(cell_content)
                    patches.append((cell_block_id, text_block_id, cell_elements))

            if not patches:
                return True, 0

            # Phase 1: 并发 PATCH
            lock = threading.Lock()
            success = 0

            def do_patch(patch):
                nonlocal success
                cell_block_id, text_block_id, elements = patch
                if patch_cell(text_block_id, elements):
                    with lock:
                        success += 1

            with ThreadPoolExecutor(max_workers=self.CONCURRENT_WORKERS) as ex:
                futs = [ex.submit(do_patch, p) for p in patches]
                for f in as_completed(futs):
                    f.result()

            filled = success

            # Phase 2: 验证——找出仍为空的单元格
            empty_patches = []
            for cell_block_id, text_block_id, elements in patches:
                if get_cell_text(cell_block_id).strip() == "":
                    empty_patches.append((cell_block_id, text_block_id, elements))

            # Phase 3: 串行补漏(最多3轮)
            retry_rounds = 3
            round_num = 0
            while empty_patches and round_num < retry_rounds:
                round_num += 1
                still_empty = []
                for cell_block_id, text_block_id, elements in empty_patches:
                    if patch_cell(text_block_id, elements):
                        # 验证
                        if get_cell_text(cell_block_id).strip() != "":
                            filled += 1
                        else:
                            still_empty.append((cell_block_id, text_block_id, elements))
                    else:
                        still_empty.append((cell_block_id, text_block_id, elements))
                    time.sleep(0.1)  # 串行小延迟避免限流
                empty_patches = still_empty

            if empty_patches:
                print(f"  警告: 表格仍有 {len(empty_patches)} 个单元格填充失败")

            return True, filled
        except Exception as e:
            print(f"表格填充失败 ({table_block_id}): {e}")
            return filled > 0, filled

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
