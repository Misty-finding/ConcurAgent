# M4 泛化验收：Maven 盘点、前端代理与 JDK profile

`GenericMavenAdapter` 直接读取根 POM 和声明的本地模块，记录 Java/编译器属性、Spring Boot parent 和疑似启动入口。以下两个真实 Maven 根工程适用同一盘点逻辑，另有普通单模块 Spring Boot 样例覆盖根模块本身就是启动模块的情况。

| Maven 根工程 | 启动模块 | 疑似启动入口 |
| --- | --- | --- |
| `group-buy-market` | `group-buy-market-app` | `src/main/java/cn/bugstack/Application.java`（模块内） |
| `s-pay-mall-ddd` | `s-pay-mall-ddd-app` | `src/main/java/cn/bugstack/Application.java`（模块内） |

`s-pay-mall-ddd` 根 POM 声明 `java.version=1.8`、编译目标 8 和 Spring Boot parent `2.7.12`。这些是 POM 声明；盘点不运行 Maven、不求解 effective POM，不跟随链接，也拒绝 POM 的 DTD 和自定义实体。父级/外部属性、Maven profiles、非标准源码目录和多入口需要另行核实。通用 adapter 的场景目录为空，构建、依赖环境和试验统一记为 `dynamic_analysis_unsupported`。

| Profile | 编译 JDK | 目标字节码 / class major | 运行 JDK | Java 8 运行证据口径 |
| --- | ---: | --- | ---: | --- |
| `jdk17-bytecode8` | 17 | 8 / 52 | 17 | 此 profile 不能提供 Java 8 运行证据 |
| `jdk8-runtime` | 8 | 8 / 52 | 8 | 只有观测到真实的 JDK 8 执行才可作为证据 |

两者的工具 JDK 均为 21，RAPID JDK 均为 `17/21`。`jdk8-runtime` profile 的 `java8_runtime_evidence=true` 表示具备产出该证据的资格；`preflight_jdk` 的结果始终为 `false`。本次没有执行 JDK 8 试验。

`group-buy-web` 声明 Vue `^3.5.13`、Vite `^6.2.2`，是套件前端（`not_concuragent_ui=true`）。`inspect_web_unit` 只从 Vite 的 `server.proxy` 读取静态字面量，再按已知套件端点与传入的后端单元关联：

| 代理前缀 | 配置目标 | 后端单元 |
| --- | --- | --- |
| `/market-api` | `http://127.0.0.1:8091` | `group-buy-market` |
| `/mall-api` | `http://127.0.0.1:8080` | `s-pay-mall-ddd` |

未匹配的目标记录 `unknown_proxy_backend`。动态代理配置不求值；代理转发、重写效果、后端可达性与动态 E2E 均未验证（`dynamic_e2e_supported=false`）。真实套件用例对盘点输入做前后摘要比对；本机没有 `D:/develop/group-buy-suite` 时跳过该用例。
