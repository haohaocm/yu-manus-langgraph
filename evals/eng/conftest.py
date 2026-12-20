"""题库目录里的隐藏测试/样例仓库测试只在评测工作区里跑，主仓库 pytest 不收集。"""

collect_ignore_glob = ["tasks/*"]
