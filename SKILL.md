---
name: feishu-md-publisher
version: 1.0.0
description: 将 Markdown 文件可靠地写入飞书 Wiki 知识库。解决飞书写入常见的权限、格式、API 限制问题。
metadata:
  openclaw:
    emoji: "📝"
---

# Feishu MD Publisher 📝

将 Markdown 文件可靠地写入飞书 Wiki 知识库。解决飞书写入常见的权限、格式、API 限制问题。

## 核心能力

| 功能 | 说明 |
|------|------|
| **创建 Wiki 文档** | 在指定知识库创建新文档 |
| **写入 Markdown** | 将 .md 文件内容写入飞书文档 |
| **智能分块** | 自动处理超长内容，避免 API 限制 |
| **格式转换** | Markdown → 飞书文档块格式 |
| **错误重试** | 网络/限流问题自动重试 |

## 配置要求

**必须预先配置**（已存在于 `/Users/totti/script/cron/feishu/`）：

```json
// config.json
{
  "wiki": {
    "space_id": "YOUR_SPACE_ID",
    "url": "https://my.feishu.cn/wiki/XXX",
    "default_parent_node": "YOUR_DEFAULT_PARENT_NODE"
  },
  "user": {
    "open_id": "YOUR_OPEN_ID"
  },
  "tokens": {
    "user_token_file": "/Users/totti/script/cron/feishu/tokens/user_token.json"
  }
}
```

**配置说明**：
- `space_id`: 飞书 Wiki 空间 ID
- `url`: Wiki 空间 URL
- `default_parent_node`: 默认父节点 token（不传 `--parent` 时使用）
- `open_id`: 用户 open_id
- `user_token_file`: user_token.json 文件路径

**default_parent_node**: 默认父节点 token，不传 `--parent` 时自动使用此目录

```json
// tokens/user_token.json
{
  "access_token": "u-xxx...",
  "refresh_token": "r-xxx...",
  "expires_at": 1234567890
}
```

## 使用方法

### 命令行

```bash
cd /Users/totti/Totti_Skill/feishu-md-publisher

# 创建新文档（使用默认目录）
python3 publish.py --title "文档标题" --file /path/to/content.md

# 指定 Wiki 目录创建
python3 publish.py --title "文档标题" --file /path/to/content.md --parent <parent_node_token>

# 追加到已有文档
python3 publish.py --append --doc-token <doc_token> --file /path/to/more_content.md

# 从字符串写入
python3 publish.py --title "标题" --content "# 正文\n\n内容..."
```

### Python API

```python
from scripts.publisher import FeishuPublisher

publisher = FeishuPublisher()

# 创建并写入（使用默认目录）
doc_token = publisher.create_doc(
    title="文档标题",
    content="# 正文\n\n内容"
)

# 指定目录创建
doc_token = publisher.create_doc(
    title="文档标题",
    content="# 正文\n\n内容",
    parent_node_token="xxx"  # 指定 Wiki 目录
)

# 追加内容
publisher.append_content(
    doc_token="xxx",
    content="## 新增章节\n\n内容"
)
```

## 技术方案

### 为什么需要这个 Skill？

飞书文档写入常见问题：

| 问题 | 原因 | 解决方案 |
|------|------|----------|
| 403 Forbidden | App token 无法写入用户文档 | 使用 User Access Token |
| 400 Bad Request | Block type 不支持 | 只使用标准 block type (2,3,4,5,12,13) |
| 内容过长 | 单次 API 限制 | 智能分块，分批写入 |
| 格式错乱 | Markdown 解析不一致 | 标准化解析器 |
| 标题层级混乱 | H1/H2/H3 嵌套错误 | 自动修正层级关系 |

### API 策略

**创建 Wiki 节点**（必须用 User Token）：
```
POST /open-apis/wiki/v2/spaces/{space_id}/nodes
Authorization: Bearer {user_access_token}
```

**写入内容**（使用 feishu_doc 工具，底层用 Lark SDK）：
```python
feishu_doc(action="write", doc_token=token, content=markdown)
```

**支持的 Block Type**：
- `2` - 普通文本
- `3` - 标题 1
- `4` - 标题 2  
- `5` - 标题 3
- `12` - 无序列表
- `13` - 有序列表

### 文件结构

```
feishu-md-publisher/
├── SKILL.md              # 本文档
├── publish.py            # CLI 入口
└── scripts/
    ├── __init__.py
    ├── publisher.py      # 核心发布类
    ├── md_parser.py      # Markdown 解析器
    ├── block_builder.py  # 飞书 Block 构建器
    └── config.py         # 配置读取
```

## 错误处理

| 错误码 | 含义 | 处理策略 |
|--------|------|----------|
| 400 | 请求参数错误 | 检查 block type，降级到支持的类型 |
| 403 | 权限不足 | 提示检查 user_token 是否过期 |
| 409 | 文档并发修改 | 自动重试，指数退避 |
| 429 | 限流 | 等待 1s 后重试 |
| 5xx | 服务端错误 | 重试 3 次后报错 |

## 文档存活探测（写前必做）

已发布的 docx **可能被删除或移入回收站**。写入前/复核前必须先探测目标文档是否仍存活，
否则会把「交付物已丢失」误判成「重复触发，无需动作」。

```bash
# 唯一可靠的判活方式：docx documents 接口
GET https://open.feishu.cn/open-apis/docx/v1/documents/{doc_token}
Authorization: Bearer {user_access_token}

# code=0            → 存活
# HTTP 400 code=1770003 msg="resource deleted" → 已删除（在回收站）
```

**判活时的三个坑**：

| 手段 | 是否可用于判活 | 原因 |
|------|--------------|------|
| `docx/v1/documents/{token}` | ✅ 唯一可靠 | 直接反映文档状态 |
| `drive/v1/metas/batch_query` | ❌ | 元数据索引**滞后**，已删除的文档仍会返回标题/url |
| `suite/docs-api/search/object` | ❌ | **不索引用户自有文档**（搜得到的往往是公共模板） |
| `drive/v1/files?folder_token=...` | ⚠️ 辅助 | 只能证明「不在该目录」，不能证明已删除（可能被移走） |

**处置分支**：
- `code=0` 且 blocks ≥ 10 → 文档正常，按需追加或不动。
- `code=1770003 resource deleted` → **交付物缺失，必须重新发布**（不是「重复触发跳过」）。

## 发布后验证（必跑）

```bash
# 1) block 总数与类型分布，必须 >= 10
GET /open-apis/docx/v1/documents/{token}/blocks?page_size=500
# 2) 纯文本全文，用于合规与内容完整性检查
GET /open-apis/docx/v1/documents/{token}/raw_content
```

核验三件套：`blocks >= 10` + 业务合规词命中数为 0 + 关键实体/名单逐名命中。
**换了新 doc_token 后必须重跑核验，老文档的核验结论不可平移。**

## 最佳实践

1. **Token 管理**：使用 refresh_token.sh 定期刷新
2. **内容分块**：单批次不超过 50 个 block
3. **层级规范**：文档内只使用 H2/H3，H1 作为文档标题
4. **图片处理**：本地图片自动上传到飞书云文档
5. **链接处理**：相对路径转换为绝对路径
6. **写前 rm 临时文件**：`rm -f /tmp/xxx.md` 后再写，避免残留旧文件导致工具报 `File has not been read yet`
7. **修补用 append**：内容有缺陷时用 `--append --doc-token` 追加，不新建文档、不改原 doc_token
8. **写前先判活**：见上「文档存活探测」，已删除的文档要重新发布而非跳过

## 依赖

- Python 3.9+
- `lark-oapi`（feishu_doc 工具已内置）
- `markdown` 库

---

*设计日期: 2026-05-16*
