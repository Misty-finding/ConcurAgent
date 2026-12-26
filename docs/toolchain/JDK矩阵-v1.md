# JDK 矩阵 v1

M1a 默认 `jdk17-bytecode8`：compile JDK 17、目标字节码 8、class major 52、runtime JDK 17、tool JDK 21、RAPID `17/21`。该 profile 的 `java8_runtime_evidence` 明确为 `false`。

`preflight_jdk` 核对调用方提供的 class major、JVM 参数和 `sha256:<64 hex>` 镜像摘要。默认拒绝 `MaxPermSize` 和 `PrintGCDateStamps`；如果 profile 固定摘要，观测值必须完全匹配。输出 `ok` 或 `blocked`，并附原因和证据声明。此预检不启动 Spring Boot，字节码 8 在 JDK 17 上的验证也不能提供 Java 8 运行时证据。
