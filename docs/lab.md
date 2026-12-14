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

smoke 只为新生成的两个作用域建立同名表、同名逻辑键和同名队列。写主库、读副本，跨 Redis 节点读取并从另一 MQ 节点列队列，结束销毁本次样例。[P4 业务任务](p4.md) 独立申请每轮租约，无需手动 acquire。

业务身份固定为 configs/projects/group-buy.toml。run 是父任务 ID，trial 是串行或并发阶段的 attempt_id。受信控制端在分配前核查同名库、用户、Redis 三节点 ACL 与键、RabbitMQ 用户和 vhost，不接管已有命名空间。连接文件只交给当前应用容器。Redisson 使用前缀映射和限定的锁通道；应用在 MySQL 主库当前 schema、MQ vhost、Redis ready 键、调度与消费者隔离均检查后才可接收试验请求。

Redis 重启后若成员仍记旧 IP，先执行 up。它只按原成员身份修复连接；身份不符时停止排查。不要重置槽或删除卷。租约开通或回收中断时，本地记录可能只有 LAB_PENDING 标志和绑定。先用 trace、作业目录和容器标签核对归属，确认没有活动 worker，再按原 project/run/attempt 执行 release。清理按作用域可重试；清理失败不作有效判定。不得按目录批量删租约。

## 让两个应用复用同一套集群

```powershell
uv run python scripts/lab.py acquire --project configs/projects/orders.toml --run dev --trial a
uv run python scripts/lab.py acquire --project configs/projects/booking.toml --run dev --trial a
```

命令只输出私有 env 文件位置。把该文件作为本地容器的 env_file 并接入 concuragent-lab_default 内网；应用需要显式读取 MYSQL_PRIMARY、MYSQL_DATABASE、MYSQL_USER、MYSQL_PASSWORD，Redis Cluster 节点 / 用户 / 密码 / 前缀，以及 MQ_NODES、MQ_USER、MQ_PASSWORD、MQ_VHOST。具体变量见 bindings 输出和各服务前缀。集群 DNS 只能在该网络中解析。不要把连接文件交给模型或提交到 Git。

相同身份重复申请返回同一个环境。Redis 重启后执行 up 或重新 acquire 恢复 ACL。应用停用后用同样的三个参数调用 release，删除该空间的用户、库、按前缀的普通文本键及 vhost。不要在同一作用域并行申请和回收。管理员权限仍留在受信控制端，网络仅允许受信应用接入；这些本机逻辑边界不能替代生产租户隔离。

```powershell
uv run python scripts/lab.py release --project configs/projects/orders.toml --run dev --trial a
uv run python scripts/lab.py release --project configs/projects/booking.toml --run dev --trial a
```
