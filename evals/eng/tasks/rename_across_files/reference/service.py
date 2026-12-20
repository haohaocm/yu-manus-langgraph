"""业务服务：问候语。"""

from users import get_user


def greeting(user_id):
    """返回 'Hello, <name>!'。"""
    user = get_user(user_id)
    return f"Hello, {user['name']}!"
