"""业务服务：问候语。"""

from users import get_usr


def greeting(user_id):
    """返回 'Hello, <name>!'。"""
    user = get_usr(user_id)
    return f"Hello, {user['name']}!"
