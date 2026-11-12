"""
Markdown 解析器 - 将 Markdown 转换为结构化数据
"""
import re
from dataclasses import dataclass
from typing import List, Optional
import json


@dataclass
class Block:
    """文档块"""
    type: str  # text, h1, h2, h3, bullet, ordered, code, quote
    content: str
    level: int = 0  # 标题层级或列表缩进


class MarkdownParser:
    """Markdown 解析器"""
    
    # 支持的 block type 映射到飞书 API
    BLOCK_TYPES = {
        'text': 2,      # 普通文本
        'h1': 3,        # 标题 1
        'h2': 4,        # 标题 2
        'h3': 5,        # 标题 3
        'bullet': 12,   # 无序列表
        'ordered': 13,  # 有序列表
    }
    
    # 支持的 block type 映射到飞书 API（扩展表格）
    BLOCK_TYPES = {
        'text': 2,
        'h1': 3,
        'h2': 4,
        'h3': 5,
        'bullet': 12,
        'ordered': 13,
        'table': 31,
    }
    
    def __init__(self):
        self.blocks: List[Block] = []
    
    def parse(self, content: str) -> List[Block]:
        """解析 Markdown 内容"""
        self.blocks = []
        lines = content.split('\n')
        i = 0
        
        while i < len(lines):
            line = lines[i]
            
            # 代码块
            if line.startswith('```'):
                i = self._parse_code_block(lines, i)
                continue
            
            # 分隔符 --- 跳过
            if line.strip() == '---':
                i += 1
                continue
            
            # 标题
            if line.startswith('#'):
                self._parse_heading(line)
                i += 1
                continue
            
            # 无序列表（严格匹配 "- " 或 "* " 或 "+ "）
            if re.match(r'^[\s]*[-\*+][\s]', line):
                self._parse_list(line, 'bullet')
                i += 1
                continue
            
            # 有序列表（数字+点+空格）
            if re.match(r'^[\s]*\d+\.[\s]', line):
                self._parse_list(line, 'ordered')
                i += 1
                continue
            
            # 引用
            if line.startswith('>'):
                self._parse_quote(line)
                i += 1
                continue
            
            # 空行
            if not line.strip():
                i += 1
                continue
            
            # 表格行 - 解析为表格
            if line.strip().startswith('|'):
                rows, i = self._parse_table(lines, i)
                if rows:
                    self.blocks.append(Block(type='table', content=json.dumps(rows, ensure_ascii=False)))
                continue
            
            # 普通文本（合并连续行）
            i = self._parse_paragraph(lines, i)
        
        return self.blocks
    
    def _parse_heading(self, line: str):
        """解析标题"""
        match = re.match(r'^(#{1,6})\s+(.+)$', line)
        if match:
            level = len(match.group(1))
            content = match.group(2).strip()
            # 只支持 h1-h3，超出转为 h3
            if level > 3:
                level = 3
            type_map = {1: 'h1', 2: 'h2', 3: 'h3'}
            self.blocks.append(Block(
                type=type_map.get(level, 'h3'),
                content=content,
                level=level
            ))
    
    def _parse_list(self, line: str, list_type: str):
        """解析列表项"""
        # 提取缩进级别和内容
        # 修复 2026-09-10: 原正则 [\-\*+\d.] 是字符集，无法匹配 "1." 这类有序列表序号，
        # 导致 `1. xxx` 被静默丢弃。改为显式分支：-/*/+ 或 数字.
        match = re.match(r'^(\s*)(?:[-*+]|\d+\.)\s+(.+)$', line)
        if match:
            indent = len(match.group(1))
            content = match.group(2).strip()
            level = indent // 2  # 每 2 空格一级
            self.blocks.append(Block(
                type=list_type,
                content=content,
                level=level
            ))
    
    def _parse_quote(self, line: str):
        """解析引用"""
        content = line[1:].strip()
        # 引用转为斜体文本
        self.blocks.append(Block(
            type='text',
            content=f"*{content}*"
        ))
    
    def _parse_paragraph(self, lines: List[str], start: int) -> int:
        """解析段落（合并连续行）"""
        content_lines = []
        i = start
        
        while i < len(lines):
            line = lines[i]
            stripped = line.strip()
            
            # 遇到空行停止
            if not stripped:
                break
            
            # 遇到特殊格式停止
            if line.startswith(('#', '```', '>', '- ', '* ', '+ ')):
                break
            
            # 遇到有序列表停止
            if re.match(r'^\s*\d+\.', line):
                break
            
            # 遇到分隔符停止
            if stripped == '---':
                break
            
            # 遇到表格行停止（单独处理）
            if stripped.startswith('|'):
                break
            
            content_lines.append(line)
            i += 1
        
        if content_lines:
            content = ' '.join(content_lines)
            # 处理行内格式
            content = self._process_inline(content)
            self.blocks.append(Block(
                type='text',
                content=content
            ))
        else:
            # 防止无限循环
            i += 1
        
        return i
    
    def _parse_table(self, lines: List[str], start: int) -> tuple:
        """解析表格，返回 (rows, next_line_index)"""
        rows = []
        i = start
        
        while i < len(lines):
            line = lines[i].strip()
            if not line.startswith('|') or not line.endswith('|'):
                break
            
            # 跳过分隔行（|---|---|）
            if re.match(r'^[\|\-\s:]+$', line):
                i += 1
                continue
            
            # 解析行：| 内容 | 内容 |
            cells = [c.strip() for c in line.strip('|').split('|')]
            rows.append(cells)
            i += 1
        
        return rows, i
    
    def _parse_code_block(self, lines: List[str], start: int) -> int:
        """解析代码块"""
        i = start + 1
        code_lines = []
        
        while i < len(lines):
            if lines[i].startswith('```'):
                i += 1
                break
            code_lines.append(lines[i])
            i += 1
        
        content = '\n'.join(code_lines)
        # 代码块转为等宽文本
        self.blocks.append(Block(
            type='text',
            content=f"```\n{content}\n```"
        ))
        
        return i
    
    def _process_inline(self, text: str) -> str:
        """处理行内格式 — 保留 ** ** 标记以供后续渲染"""
        # 先保护 **粗体**，替换为占位符
        bold_placeholders = {}
        def _protect_bold(m):
            ph = f'\x00BOLD_{len(bold_placeholders)}\x00'
            bold_placeholders[ph] = m.group(0)
            return ph
        text = re.sub(r'\*\*(.+?)\*\*', _protect_bold, text)
        # 斜体 *text* → 保留（非粗体标记，已被占位符保护）
        text = re.sub(r'\*(.+?)\*', r'_\1_', text)
        # 行内代码 `code` → 保留
        text = re.sub(r'`(.+?)`', r'\1', text)
        # 链接 [text](url) → 保留 text
        text = re.sub(r'\[(.+?)\]\((.+?)\)', r'\1 (\2)', text)
        # 恢复粗体占位符
        for ph, original in bold_placeholders.items():
            text = text.replace(ph, original)
        return text
    
    @staticmethod
    def _parse_inline_elements(text: str) -> list:
        """将文本解析为飞书 text_element 列表，支持 **粗体**"""
        elements = []
        # 按 **bold** 和普通文本分段
        parts = re.split(r'(\*\*[^\*]+\*\*)', text)
        for part in parts:
            if not part:
                continue
            bold_match = re.match(r'^\*\*(.+)\*\*$', part)
            if bold_match:
                elements.append({
                    "text_run": {
                        "content": bold_match.group(1),
                        "text_element_style": {"bold": True}
                    }
                })
            else:
                elements.append({"text_run": {"content": part}})
        return elements if elements else [{"text_run": {"content": ""}}]
    
    def _build_text_block(self, block_type: str, content: str) -> dict:
        """构建带 inline 格式的 block"""
        feishu_type = self.BLOCK_TYPES.get(block_type, 2)
        elements = self._parse_inline_elements(content)
        
        if block_type in ('h1', 'h2', 'h3'):
            return {
                "block_type": feishu_type,
                f"heading{self.BLOCK_LEVELS.get(block_type, 1)}": {
                    "elements": elements
                }
            }
        elif block_type in ('bullet', 'ordered'):
            return {
                "block_type": feishu_type,
                f"{block_type}": {
                    "elements": elements
                }
            }
        else:
            return {
                "block_type": feishu_type,
                "text": {
                    "elements": elements
                }
            }
    
    # 标题等级映射
    BLOCK_LEVELS = {
        'h1': 1, 'h2': 2, 'h3': 3,
    }
    
    def to_feishu_blocks(self, blocks: Optional[List[Block]] = None) -> List[dict]:
        """转换为飞书 API block 格式，支持 inline 粗体、层级"""
        if blocks is None:
            blocks = self.blocks
        
        result = []
        for block in blocks:
            if block.type == 'table':
                try:
                    rows = json.loads(block.content)
                except json.JSONDecodeError:
                    rows = []
                
                if rows:
                    col_count = max(len(r) for r in rows) if rows else 1
                    row_count = len(rows)
                    
                    cells = []
                    for row in rows:
                        row_cells = []
                        for cell in row:
                            row_cells.append(self._parse_inline_elements(cell))
                        while len(row_cells) < col_count:
                            row_cells.append([{"text_run": {"content": ""}}])
                        cells.append(row_cells)
                    
                    result.append({
                        "block_type": 31,
                        "table": {
                            "property": {
                                "column_size": col_count,
                                "row_size": row_count,
                                "column_width": [180] * col_count
                            },
                            "cells": cells
                        }
                    })
            else:
                result.append(self._build_text_block(block.type, block.content))
        
        return result


if __name__ == "__main__":
    # 测试解析
    md = """# 标题1

这是普通段落，**粗体**和*斜体*。

## 标题2

- 列表项1
- 列表项2
  - 子项

1. 有序列表
2. 第二项

> 引用内容

```python
print("hello")
```

**加粗行**

| 表格 | 列 |
|------|-----|
| 数据 | 数据 |
"""
    
    parser = MarkdownParser()
    blocks = parser.parse(md)
    
    print("解析结果:")
    for b in blocks:
        print(f"  [{b.type}] {b.content[:50]}...")
    
    print(f"\n共 {len(blocks)} 个 block")
