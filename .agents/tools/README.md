# 管理员工具扩展

只在此目录放管理员审核过的 Python 模块；不扫描上传目录或技能资源。扩展代码与应用代码拥有相同的本机权限，不属于可执行不可信代码的隔离环境。默认不附带额外可执行扩展。

模块提供 `TOOL` 字典（name、description、parameters）及 `execute(context, args)`。参数 schema 必须为严格 object，`additionalProperties` 为 false。context 包含当前 productId、deviceId、idempotencyKey。返回值必须可序列化为 JSON 且不超过 32 KiB。全局、产品和当前任务白名单仍会裁剪可见性。

重名或非法扩展在启动时明确指出文件并拒绝加载；增加扩展后重启网关。扩展的副作用需要自行落实权限及幂等，禁止从扩展绕过设备命令台账或审批流程。不要在此存放凭据、数据库或业务数据。
