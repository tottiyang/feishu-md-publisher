#!/usr/bin/env python3
"""
Feishu MD Publisher - CLI 入口

将 Markdown 文件发布到飞书 Wiki 知识库
"""
import argparse
import sys
from pathlib import Path

# 添加 scripts 到路径
sys.path.insert(0, str(Path(__file__).parent))

from scripts.publisher import FeishuPublisher, FeishuAPIError


def main():
    parser = argparse.ArgumentParser(
        description="将 Markdown 文件发布到飞书 Wiki",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 创建新文档（使用默认目录）
  python3 publish.py --title "文档标题" --file /path/to/content.md

  # 指定父节点（Wiki 目录）
  python3 publish.py --title "子文档" --file content.md --parent xxxxxx

  # 从字符串创建
  python3 publish.py --title "标题" --content "# 正文\\n\\n内容"

  # 追加到已有文档
  python3 publish.py --append --doc-token xxxxxx --file more_content.md

目录配置:
  默认目录在 config.json 中设置：
  {"wiki": {"default_parent_node": "NODE_TOKEN"}}
        """
    )
    
    parser.add_argument("--title", "-t", help="文档标题")
    parser.add_argument("--file", "-f", help="Markdown 文件路径")
    parser.add_argument("--content", "-c", help="直接传入内容字符串")
    parser.add_argument("--parent", "-p", help="父节点 token（可选）")
    parser.add_argument("--append", "-a", action="store_true", help="追加模式")
    parser.add_argument("--doc-token", help="已有文档 token（追加模式必填）")
    
    args = parser.parse_args()
    
    # 参数校验
    if args.append:
        if not args.doc_token:
            print("错误: 追加模式必须指定 --doc-token")
            sys.exit(1)
        if not args.file and not args.content:
            print("错误: 必须指定 --file 或 --content")
            sys.exit(1)
    else:
        if not args.title:
            print("错误: 创建模式必须指定 --title")
            sys.exit(1)
        if not args.file and not args.content:
            print("错误: 必须指定 --file 或 --content")
            sys.exit(1)
    
    # 读取内容
    content = ""
    if args.file:
        file_path = Path(args.file)
        if not file_path.exists():
            print(f"错误: 文件不存在: {args.file}")
            sys.exit(1)
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        print(f"已读取文件: {args.file} ({len(content)} 字符)")
    else:
        content = args.content
        print(f"使用传入内容 ({len(content)} 字符)")
    
    # 执行发布
    try:
        publisher = FeishuPublisher()
        
        if args.append:
            # 追加模式
            success = publisher.append_content(args.doc_token, content)
            if success:
                print(f"✅ 内容已追加到文档: {args.doc_token}")
            else:
                print("❌ 追加失败")
                sys.exit(1)
        else:
            # 创建模式
            doc_token = publisher.create_doc(
                title=args.title,
                content=content,
                parent_node_token=args.parent
            )
            print(f"✅ 文档创建成功")
            print(f"   Token: {doc_token}")
            print(f"   链接: https://my.feishu.cn/docx/{doc_token}")
            
    except FeishuAPIError as e:
        print(f"❌ 飞书 API 错误: {e}")
        sys.exit(1)
    except FileNotFoundError as e:
        print(f"❌ 文件错误: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"❌ 错误: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
