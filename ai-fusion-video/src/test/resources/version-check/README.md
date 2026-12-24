# 版本检查阻塞回归

`pre-fix/VersionCheckService.java` 是 2026-09-29 故障时的冻结旧实现，仅用于阴性对照，不属于应用源码。SHA-256 为 `6a067ded5a328aad5cea7b7b05ef9affacd2ab42af412611d6e3517ae755a1a6`，不要把它随修复更新。

真实 Java 21 测试将虚拟线程 carrier 数量固定为 4，用本机 HTTP 服务阻塞 Docker Hub 检查。旧实现必须复现无关 HTTP 请求无法执行；当前实现必须允许无关请求继续，并验证缓存、强制刷新、404、503、网络超时、整次 10 秒预算和中断，共 31 项检查。测试会重定向所有版本检查请求至本机，不访问 GitHub、Docker Hub 或生产服务。

在项目根目录运行（约 20 秒；需要 Java 21、已有项目 Spring Boot JAR 和 Maven 缓存中的 Lombok）：

```sh
python3 tools/test_version_check_blocking.py \
  --java-home /path/to/jdk-21 \
  --runtime-jar ai-fusion-video/target/ai-fusion-video-1.1.2.jar
```

`--runtime-jar` 只提供依赖和响应 DTO，测试始终编译当前主仓源码及冻结旧源。可使用本地保存的部署 JAR；不要求构建或部署其他在途源码。`--lombok /path/to/lombok.jar` 可替代 Maven 缓存。所有编译产物均写入自动清理的临时目录。
