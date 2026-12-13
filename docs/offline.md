# P1 离线计划

CLI 的 run 读取版本 1 的 UTF-8 JSON，最多 256 KiB、32 步。脚本固定每一轮的动作，运行时决定能否执行。单次 read 保留 P1a 的内存快捷方式，持久任务请用 run。

```json
{
  "version": 1,
  "goal": "inspect",
  "steps": [
    {"tool": "read", "path": "calc.py", "start": 3, "end": 4},
    {"tool": "recall", "turn": 1, "start": 1, "lines": 2}
  ]
}
```

以上示例以 examples/mini 为根。inspect 需要至少一次读取，不能编辑；repair 要有原版本失败、新版本同组测试通过、版本发生变化的证据。模板只运行 unittest，发现错误、空套件、跳过或超时不能替代失败对照。测试目录使用 Python 标准 discover 规则。

| tool | 可填字段 | 约束 |
|---|---|---|
| read | path、start、end | 行号从 1 起，最多 80 行 |
| edit | path、old、new | 指定 --allow-edit；先读当前版本，锚点唯一，禁止改 test 开头文件及 tests 目录 |
| test | expected: pass 或 fail | 指定 --allow-test；固定命令，无自由 Shell；每次从当前副本生成临时测试目录，30 秒上限 |
| recall | turn、start、lines | 只读同一运行已提交工件，指定工具输出内的页；原始日志另用 evidence 回查 |

副本限制：与只读工具相同的文件后缀，每文件 256 KiB，共 512 文件或 8 MiB。排除隐藏目录、依赖和构建目录，拒绝链接。适用小型自包含项目；不会复制完整运行环境或自动安装样例依赖。测试脚本运行于本机，授权前应检查测试及拟修改内容。

## 恢复规则

每一轮的 R05、R06、R07 分别保存预留、响应和结算。T03 保存动作哈希、修改前后指纹；T04 修改后若崩溃，恢复时根据内容判明是否已应用。T05 核验工件，T06 提交回执。测试若有启动意图但没有完整结果，封存 unknown_test_effect，不自动重发。

手动暂停保留下一节点和固定额度。若状态为 running 且原进程意外退出，可以继续 resume；有活跃写者时返回 run_busy。失败或 partial 已封存，先根据 status、trace、evidence 查原因，再显式启动新任务。
