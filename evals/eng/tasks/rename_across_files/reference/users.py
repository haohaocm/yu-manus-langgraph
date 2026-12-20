"""用户数据访问。"""

_USERS = {
    1: {"id": 1, "name": "Alice"},
    2: {"id": 2, "name": "Bob"},
    3: {"id": 3, "name": "Carol"},
}


def get_user(user_id):
    """按 id 返回用户字典；不存在时抛 KeyError。"""
    return dict(_USERS[user_id])
