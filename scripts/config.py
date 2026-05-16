"""
配置读取模块
"""
import json
import os
from pathlib import Path

# 配置路径
CONFIG_DIR = Path.home() / ".qclaw" / "skills-config" / "feishu"
CONFIG_FILE = CONFIG_DIR / "config.json"
TOKEN_FILE = CONFIG_DIR / "tokens" / "user_token.json"


def load_json_file(path: Path) -> dict:
    """加载 JSON 文件"""
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def get_config() -> dict:
    """获取飞书配置"""
    config = load_json_file(CONFIG_FILE)
    # 解析 token 文件路径
    token_path = config.get("tokens", {}).get("user_token_file", "")
    if token_path.startswith("~"):
        token_path = os.path.expanduser(token_path)
    config["_token_path"] = Path(token_path)
    return config


def get_user_token() -> str:
    """获取用户 access_token"""
    config = get_config()
    token_file = config.get("_token_path", TOKEN_FILE)
    token_data = load_json_file(Path(token_file))
    return token_data.get("access_token", "")


def get_space_id() -> str:
    """获取 Wiki space_id"""
    config = get_config()
    return config.get("wiki", {}).get("space_id", "")


def get_user_open_id() -> str:
    """获取用户 open_id"""
    config = get_config()
    return config.get("user", {}).get("open_id", "")


def get_default_parent_node() -> str:
    """获取默认父节点 token"""
    config = get_config()
    return config.get("wiki", {}).get("default_parent_node", "")


if __name__ == "__main__":
    # 测试配置读取
    print(f"Space ID: {get_space_id()}")
    print(f"User Open ID: {get_user_open_id()}")
    print(f"Token: {get_user_token()[:20]}...")
