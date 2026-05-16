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
        """发送 HTTP 请求，带重试机制"""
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
                    # 特定错误处理
                    if code == 403:
                        raise FeishuAPIError(code, "权限不足，请检查 user_token 是否过期")
                    elif code == 400:
                        raise FeishuAPIError(code, f"请求参数错误: {result.get('msg', '')}")
                    elif code == 429:
                        # 限流，等待后重试
                        if attempt < self.MAX_RETRY - 1:
                            time.sleep(self.RETRY_DELAY * (attempt + 1))
                            continue
                    raise FeishuAPIError(code, result.get('msg', 'Unknown error'))
                
                return result
                
            except urllib.error.HTTPError as e:
                if attempt < self.MAX_RETRY - 1:
                    time.sleep(self.RETRY_DELAY * (attempt + 1))
                    continue
                raise FeishuAPIError(e.code, str(e))
            except Exception as e:
                if attempt < self.MAX_RETRY - 1:
                    time.sleep(self.RETRY_DELAY * (attempt + 1))
                    continue
                raise
        
        raise FeishuAPIError(-1, "Max retry exceeded")
    
    def create_wiki_node(self, title: str, parent_node_token: Optional[str] = None) -> str:
        """
        创建 Wiki 节点（必须使用 User Token）
        
        Returns:
            doc_token: 文档 token
        """
        endpoint = f"/wiki/v2/spaces/{self.space_id}/nodes"
        
        data = {
            "obj_type": "docx",
            "node_type": "origin",
            "title": title
        }
        if parent_node_token:
            data["parent_node_token"] = parent_node_token
        
        result = self._request("POST", endpoint, data)
        
        # 提取 doc_token
        node = result.get("data", {}).get("node", {})
        doc_token = node.get("obj_token")
        
        if not doc_token:
            raise FeishuAPIError(-1, "创建文档失败，未返回 doc_token")
        
        return doc_token
    
    def write_content(self, doc_token: str, content: str, append: bool = False) -> bool:
        """
        写入内容到文档
        
        使用飞书 Open API 直接写入 blocks
        """
        # 解析 Markdown
        blocks = self.parser.parse(content)
        
        if not blocks:
            print("警告: 没有可写入的内容")
            return True
        
        # 分批写入（每批最多 50 个 block）
        batch_size = 50
        total = len(blocks)
        
        for i in range(0, total, batch_size):
            batch = blocks[i:i + batch_size]
            success = self._write_batch(doc_token, batch, append and i == 0)
            if not success:
                return False
            
            # 避免限流
            if i + batch_size < total:
                time.sleep(0.5)
        
        return True
    
    def _write_batch(self, doc_token: str, blocks: List, is_append: bool) -> bool:
        """写入一批 blocks"""
        # 构建请求体 - 使用飞书 docx API
        endpoint = f"/docx/v1/documents/{doc_token}/blocks"
        
        # 获取文档的第一个 block 作为 parent
        if is_append:
            # 追加模式：找到文档末尾
            result = self._request("GET", endpoint)
            items = result.get("data", {}).get("items", [])
            if items:
                parent_block_id = items[0].get("block_id")
            else:
                parent_block_id = doc_token
        else:
            parent_block_id = doc_token
        
        # 构建 blocks
        children = self._build_blocks(blocks)
        
        data = {
            "children": children
        }
        
        # 使用 children 端点批量创建
        children_endpoint = f"/docx/v1/documents/{doc_token}/blocks/{parent_block_id}/children"
        
        try:
            result = self._request("POST", children_endpoint, data)
            return result.get("code") == 0
        except FeishuAPIError as e:
            print(f"写入失败: {e}")
            return False
    
    def _build_blocks(self, blocks: List) -> List[dict]:
        """构建飞书 block 格式"""
        result = []
        
        for block in blocks:
            block_type = self.parser.BLOCK_TYPES.get(block.type, 2)
            
            if block.type == 'h1':
                result.append({
                    "block_type": 3,
                    "heading1": {
                        "elements": [{"text_run": {"content": block.content}}]
                    }
                })
            elif block.type == 'h2':
                result.append({
                    "block_type": 4,
                    "heading2": {
                        "elements": [{"text_run": {"content": block.content}}]
                    }
                })
            elif block.type == 'h3':
                result.append({
                    "block_type": 5,
                    "heading3": {
                        "elements": [{"text_run": {"content": block.content}}]
                    }
                })
            elif block.type == 'bullet':
                result.append({
                    "block_type": 12,
                    "bullet": {
                        "elements": [{"text_run": {"content": block.content}}]
                    }
                })
            elif block.type == 'ordered':
                result.append({
                    "block_type": 13,
                    "ordered": {
                        "elements": [{"text_run": {"content": block.content}}]
                    }
                })
            else:
                # 普通文本
                result.append({
                    "block_type": 2,
                    "text": {
                        "elements": [{"text_run": {"content": block.content}}]
                    }
                })
        
        return result
    
    def create_doc(self, title: str, content: str,
                   parent_node_token: Optional[str] = None) -> str:
        """
        创建文档并写入内容

        Args:
            title: 文档标题
            content: 文档内容
            parent_node_token: 父节点 token，不传则使用默认目录

        Returns:
            doc_token: 创建的文档 token
        """
        # 如果没有指定父节点，使用默认目录
        if parent_node_token is None:
            parent_node_token = get_default_parent_node()
            if parent_node_token:
                print(f"使用默认目录: {parent_node_token}")

        print(f"创建文档: {title}")
        doc_token = self.create_wiki_node(title, parent_node_token)
        print(f"文档创建成功: {doc_token}")

        print(f"写入内容 ({len(content)} 字符)...")
        success = self.write_content(doc_token, content)

        if success:
            print("内容写入成功")
        else:
            print("内容写入失败")

        return doc_token
    
    def append_content(self, doc_token: str, content: str) -> bool:
        """追加内容到已有文档"""
        print(f"追加内容到: {doc_token}")
        return self.write_content(doc_token, content, append=True)
    
    def publish_file(self, file_path: str, title: Optional[str] = None,
                     parent_node_token: Optional[str] = None) -> str:
        """
        发布 Markdown 文件到飞书
        
        Args:
            file_path: Markdown 文件路径
            title: 文档标题（默认使用文件名）
            parent_node_token: 父节点 token
        
        Returns:
            doc_token: 创建的文档 token
        """
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"文件不存在: {file_path}")
        
        # 读取内容
        with open(path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # 确定标题
        doc_title = title or path.stem
        
        # 创建并写入
        return self.create_doc(doc_title, content, parent_node_token)


if __name__ == "__main__":
    # 测试
    publisher = FeishuPublisher()
    
    # 测试创建文档
    test_content = """# 测试文档

这是测试内容。

## 二级标题

- 列表项1
- 列表项2

1. 有序1
2. 有序2

普通段落。
"""
    
    try:
        token = publisher.create_doc("测试文档", test_content)
        print(f"创建成功: {token}")
    except Exception as e:
        print(f"错误: {e}")
