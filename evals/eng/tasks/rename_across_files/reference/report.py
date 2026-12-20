"""报表：批量取用户名。"""

import users


def names_report(user_ids):
    """返回用户名列表，顺序与 user_ids 一致。"""
    return [users.get_user(uid)["name"] for uid in user_ids]
