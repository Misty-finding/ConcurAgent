# 共享中间件实验室

在仓库根目录执行。需要 Linux 容器和 Docker Compose v2+。只使用独立的 concuragent-lab 内网，不映射宿主端口，不接管其他项目。

```powershell
uv run python scripts/lab.py up
uv run python scripts/lab.py check
uv run python scripts/lab.py smoke
uv run python scripts/lab.py bindings --project configs/projects/orders.toml --run run1 --trial seed17
```

up 按需启动 8 个长期服务，初始化 MySQL GTID 主从复制、Redis 三主分片（无副本）、RabbitMQ 三节点成员。首次凭据写在本地 .concuragent/lab.env，和持久卷一同保留。stop 只停止本实验室，不删除卷。单机功能环境不提供生产高可用保证。服务容器只供受信的本地项目使用，不能把命名空间当权限沙箱。

项目用 TOML 引用逻辑服务。bindings 给出网络内 DNS 和项目 / 运行 / 试验范围，不输出密码，不负责建表。两份示例在 configs/projects 下。Redis 客户端要支持 Cluster 和键前缀，不使用 SELECT。业务终态以 MySQL 主库为准，副本读取单独等待 GTID。消息隔离采用独立 vhost。禁止整库清理、把管理凭据放入模型上下文或把普通 JVM 实验连上此网络。

smoke 只为新生成的两个作用域建立同名表、同名逻辑键和同名队列。写主库、读副本，跨 Redis 节点读取并从另一 MQ 节点列队列，结束销毁本次样例。P4 再对真实业务接入限定身份、SQL fixture、后台组件开关和异常回收。
