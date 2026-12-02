# 最终工作目录

本目录“安居边缘AI”为唯一最终工作目录。环境/API/模型清单见配置与验收清单.md；逐项指南检查见notes/指南逐项验收清单.md；最新实测记录见evidence。旧工程仅作私人GitHub归档。

# 安居 · 边缘 AI 独居老人居家安全照护

边缘计算与 KubeEdge 课程项目。摄像头在本机提取结构化观测，经 MQTT 交给 KubeEdge 软件边缘节点完成风险识别、持久化工作流和设备联动；云端独立 worker 使用 PostgreSQL 队列进行模型复核。控制台提供登录、设备管理、流式对话、工作流、定时、日志、协作与设置。

本项目按教师总指南建议的 **L2行为验收** 实现课程主干；内部代码允许不同，原文依据见 `开发指南/README.md`“三种还原度”一节。本轮自研发布版本按课程验收约定统一为0.5.1，不表示教师原版程序，Python业务核心通过Bun启动适配层运行。源码、平台、原生发布各自验证；具体结果、参考工程差异与未实测范围统一记录在 [验收对照.md](验收对照.md)，不能把测试数量当作296条原工程要求全部通过。构建仅在对应源码验收通过后进行。

## 文件入口

| 位置 | 用途 |
| --- | --- |
| `../开发指南/` | 教师原始资料，保留原件 |
| `验收对照.md` | 逐章完成内容与本地验收结果 |
| `notes/改进与复验.md` | 本轮改进、复验命令与视频结果边界 |
| `notes/标注视频评测.md`、`examples/benchmark/` | 新增带标签视频、计分口径和离线误报/漏报基线 |
| `notes/基线.md` | 本项目实测基线，非教师原版运行记录 |
| `gateway.py`、`device_api.py`、`device_agent/` | 网关、接口及领域模块 |
| 根目录 `mqtt_*.py`、`edge_*.py` 等 | 摄像头、MQTT和边缘执行的运行模块，有实际引用 |
| `apps/`、`demo_frontend/`、`config/`、`.agents/` | Bun入口、控制台、配置契约、可信技能与扩展 |
| `deploy/`、`examples/`、`knowledge/` | 部署定义、虚拟设备模型、照护规则 |
| `scripts/`、`tests/` | 启动、部署、构建和验收；统一验收入口为 `scripts/acceptance.sh` |
| `evidence/followup-validation-20261201.json` | 当前复核版结果；初始问题对照见notes/初始问题逐项复核.md |

`.env`、`.device_agent/`、虚拟环境和`node_modules/`属于本机配置、状态或依赖，保留在本机，不纳入源码包。现有预训练模型随完整源码包提供。旧 `runs/` 已迁入 `.device_agent/`；`dist/` 用于保存本轮重建并校验的发布物，不纳入运行状态。

## 启动

需要 Python ≥ 3.11；使用 Bun 启动入口时另需 Bun ≥ 1.3.0。Python依赖见 `pyproject.toml`，视觉和本机语音依赖见 `requirements-vision.txt`。

```sh
uv sync --python 3.11 --extra feishu
bun install --frozen-lockfile
bun run start --port 3010
# 也可直接启动相同业务核心：
.venv/bin/python gateway.py --port 3010
```

访问 http://127.0.0.1:3010 ，首次访问建立本地账户。模型地址、名称和密钥可在设置页保存，或放入本地 `.env`；环境变量优先。默认状态目录 `.device_agent/` 保存配置、加密密钥、数据库、日志及会话；可用 `DEVICE_AGENT_HOME` / `EDGE_CARE_STATE_DIR` 或 `--db` 更改位置。不要删除数据库的 WAL/SHM 文件。

### 统一演示入口

```sh
# macOS/Linux；Windows把解释器路径换成 .venv\Scripts\python.exe
./.venv/bin/python scripts/demo.py --check
./.venv/bin/python scripts/demo.py
# Broker尚未启动，且Docker可用时：
./.venv/bin/python scripts/demo.py --broker
```

该入口检查依赖与端口，统一启动网关、边缘策略和虚拟执行器，等待就绪后显示网页地址；Ctrl+C只停止本次启动的进程及临时Broker。日志位于状态目录的demo-logs。已有Broker会复用，端口可通过--port及--mqtt-port调整。默认不启动IM通道，现场确需IM时显式加--with-im。可选--video examples/videos/fall-demo.mp4经真实本机姿态推理发布观测，需要先安装视觉依赖；此模式按处理耗时回放，不等于原始视频时间轴。

用户提供的6.5秒测试视频随源码放在examples/videos。媒体时间诊断使用scripts/evaluate_video.py；真实HTTP/MQTT/虚拟回执验证使用scripts/check_video_e2e.py，后者还需安装测试用amqtt。结果与范围见notes/改进与复验.md。

### 带标签视频评测

新增固定来源的 GMDCSA24 初始测试子集，覆盖日常活动、躺卧、捡物/弯腰与跌倒，另以配对合成遮挡做压力测试。标签清单与来源见 [examples/benchmark/README.md](examples/benchmark/README.md)，原始媒体单独保存在 `datasets/gmdcsa24/`。在已安装基础和视觉依赖的环境运行：

```sh
python scripts/benchmark_videos.py prepare
python scripts/benchmark_videos.py evaluate --output evidence/video-benchmark-local
```

计分使用真实本机姿态模型及媒体时间事件确认，统计视频级误报、漏报和无法判断比例；它不是实时部署或设备联动验收。实测结果见 [notes/标注视频评测.md](notes/标注视频评测.md)。新增6项计分和标签解析回归；原来的全链路和跨平台记录保留各自版本范围，新的Python测试结果单独记录在评测环境说明中。

## 验收

```sh
# 离线源码验收，不生成发布包
./scripts/acceptance.sh
# 真实模型、MQTT、KubeEdge、四种SDK、语音及临时PostgreSQL
./scripts/acceptance.sh --cloud --device-protocol --voice --vision --live --mqtt --course
```

默认入口覆盖Python回归与Ruff、Bun网关进程测试、适配层TypeScript检查、Biome、Node流式/音频测试与85个接口请求；使用临时账户、数据库和明确的假模型。当前复核版在macOS复验234项Python、12项Bun、10项Node及85次HTTP请求全部通过。真实Chrome导入用户视频的端到端链路连续三次通过，不使用推理替身，每次产生一次异常事件及4条成功虚拟回执；命令见notes/初始问题逐项复核.md。此前跨平台和完整集成结果保留在旧记录中，不作为新代码已跨平台复验的声明。测试数量不是教师验收条目数量。

完整集成需要Docker、`postgres:17`、专用EMQX端口21885、课程KubeEdge节点、真实模型配置及 `.venv-vision`。云测试自动清理临时容器；课程场景实际等待一分钟定时执行。最后的发布阶段单独检查可执行程序、资源和SHA256。

```sh
# 独立无头Chrome与临时账户，不使用个人浏览器资料
uv run --no-project --with playwright --with paho-mqtt --with python-dotenv --with cryptography --with websockets==15.0.1 --with authlib python scripts/check_console.py
# Linux源码复验，不构建镜像或发布包
.venv/bin/python scripts/check_linux_source.py
```

浏览器验收覆盖选择/主题持久化、密钥脱敏、费率额度保存、审批、节点编辑、SDK下载、定时时区和50条/秒事件负载。Linux脚本只复制源码与演示资源，使用课程Python 3.11容器，不挂载 `.env` 或业务数据；可用 `LINUX_TEST_WHEELS` 指定预先下载的Linux aarch64 Python 3.11依赖目录。Linux和Windows的实际测试版本、通过与跳过项目均单独记录，不用其他平台结果代替；日期与范围见总记录。

## 设备、自动化与权限

命令经DeviceSpec校验、幂等台账、同设备串行投递和关联回执，状态为 `queued → published → succeeded/failed/expired`；发布前断线单独记录，迟到回执不把过期改成成功。期望状态更新不等于物理动作。

全局、产品、通道与任务快照权限取交集，空白名单禁用全部工具。工作流支持六类节点、弃权与步骤记录；定时支持三类调度、时区、停机补偿和有界重试。JSONL会话在工具/技能签名变化时旋转，技能资源限制在可信目录。五类提示词任务只生成待人工检查的草稿，`tools=none`；快捷动作由后端绑定只读权限。

四种SDK（Python、Node.js、Bun、C）已完成真实EMQX遥测、命令回执和审批任务验证。C版本需要libmosquitto、cJSON及CMake。SDK与灯光执行端均为虚拟设备。

DeviceSpec的 `jobs` 包含描述及1–8步已声明命令。示例灯的 `signal_test` 先开启再关闭。`use_device_job` 只提出审批，设置页批准后执行，`query_device_job` 查询进度。失败停止、模型或权限变化使审批失效、重启不自动重放；最多8个同时执行任务及100条待审批。该命令组合适配层不是厂商原生固件升级服务。本地文件/命令工具默认关闭，启用后也必须逐项审批。

配置支持原子保存、版本冲突检查、AES-GCM凭据加密和脱敏。模型/权限下回合生效，通道配置按提示重启。本地额度按已收到的用量检查，费率不填则费用未知；环境变量覆盖设置。并发请求可能在用量回报前同时进入，本地额度不等于服务商硬预算。

## 语音与传输

语音端口默认HTTP端口加一；本机语音使用Whisper tiny、macOS say和ffmpeg，需要启用后重启。PCM为16kHz单声道、60ms帧、四字节大端长度帧头，最长录制30秒，麦克风在点击录音后打开。

只对设备状态查询缓存近期回复，用户、设备状态、授权或模型变化即失效，动作与含糊问题不缓存。识别模型在服务就绪前预加载；明确的设备状态查询直接读取本地授权证据，回复标记为本地只读，不调用远端模型。实测三次未命中缓存的状态查询，首帧均低于1.5秒；识别模型准备时间单列，不混入请求延迟或隐藏。复杂模型问答仍受网络和推理影响，不承诺所有问题均低于1.5秒。语义缓存默认关闭；新增本机BGE中文嵌入服务并完成真实语义命中验证，词法阈值、margin与故障降级另有单测。

HTTP和语音分别支持 `*_TLS_ENABLED=auto|true|false`，证书/私钥由 `HTTP_TLS_CERT_FILE` / `HTTP_TLS_KEY_FILE` 与 `VOICE_TLS_CERT_FILE` / `VOICE_TLS_KEY_FILE` 指定。明确启用却缺证书时拒绝启动；语音未独立配置时继承HTTP证书。HTTPS cookie带Secure，寿命12小时，并检查Host/Origin。文字使用HTTP/SSE，语音使用独立WebSocket；证书私钥不提交。

## 部署与提交边界

KubeEdge使用Docker软件边缘节点，固定在 `edge-docker-01` 的hostPath持久化。迁移前已备份、检查SQLite完整性；Pod重建后逐表计数保留且Agent闭环通过。这是节点本地存储，非跨节点高可用。

教师第4章§4.6明确允许无硬件模拟器验收，实体灯具/NPU不是缺项。用户已在项目网页现场验证麦克风转文字；PCM/Whisper/TTS另有合成输入自动化，证据分开。飞书已由截图、本地台账和平台历史接口核验真实回复。商业provider、私有EMQX开通及H5端属于教师明确排除范围。Windows测试使用用户提供的UTM虚拟机；源码测试与原生可执行程序检查分别记录。

## 视觉上下文与发布形态

文字任务可附加1–3张JPEG/PNG，每张不超过6MiB。图片按登录会话隔离，只在内存中暂存；`inspect_visual_context` 仅在附图回合可见，并受全局/产品/回合工具权限限制。附图回合限制为只读工具，禁止设备动作、写文件及审批任务；必须先成功分析图片才能返回结论。图片会交给设置中的独立视觉模型；未配置时明确报错，不用普通对话模型冒充视觉模型。模型无工具权限，分析结果可进入文字记录，原始图片不写入会话或日志，回合结束后清除。已配置真实DeepSeek `deepseek-flash`视觉模型，并完成随机字符/色块图片的实际HTTP→Agent工具→模型识别→缓冲清理验收；官方能力说明见 https://api-docs.deepseek.com/guides/vision/ 。可执行 `.venv-vision/bin/python scripts/check_live_visual.py` 复验，不拍摄摄像头、不保存原图。

`bun run build` 构建 `dist/device-agent.js` 启动适配层，需要随项目源码及Python环境使用；它不是独立原生程序。`scripts/build_release.py` 构建跨平台便携包 `dist/edge-eldercare.pyz`（已删除旧版 `device-agent.exe`，如需 Windows 原生程序请在 Windows 环境执行 `python scripts/build_release.py --native --core-only`）。网关包含UI、MQTT、Agent、工作流、定时、模型视觉分析、页面视频导入测试、实时语音求助监听（`/api/voice-help`）、独立语音助手页（`/workspace/voice`）与多人姿态追踪（`MultiPersonPostureTracker`）。

本机Whisper需预先缓存官方模型。源码默认缓存为 `models/whisper/`，原生运行默认为状态目录下 `models/whisper/`，可用 `VOICE_MODEL_CACHE_DIR` 或 `voice.modelCache` 指定。缺少可选库/模型时，PCM入口明确显示不可用，网关和浏览器文字/语音入口仍运行，不在冷启动时等待下载。

工作流默认按规则、产品和设备限制最小触发间隔为 10 秒；可通过 `minTriggerIntervalSeconds` 配置非负秒数，0 表示显式关闭。触发时间与运行记录在同一事务保存，重启后继续生效；重复事件仍返回原运行记录。

HTTP对话默认事件为 `started → delta* → complete`；旧客户端可传 `eventFormat: "legacy"` 接收 `status/text_delta`。指南第 5 章的事件格式可传 `eventFormat: "guide"`，返回 `start → thinking → text_block* → complete`。重连请求需继续使用相同的 `eventFormat`。重连沿用同一runId和事件游标，避免重复提交任务。

最终综合入口：`bash tests/e2e.sh`（真实课程Broker和已配置模型，至少等待60秒定时）；Windows原生检查在Windows执行 `python scripts/check_release.py --native`。两个入口使用临时账户与状态，不发送IM消息。发布物和平台manifest见 `dist/`，交付归档见 `release/`。

## 飞书统一启动与本机语义缓存

`uv sync --extra feishu` 安装已锁定的飞书SDK。设置本机 `.env` 中的FEISHU_APP_ID、FEISHU_APP_SECRET与显式聊天/设备绑定后，standalone网关会自动启动长连接；配置错误或单个通道故障不阻断HTTP。停止网关时关闭通道并取消在途模型回合。飞书投递结果与Agent处理状态分开记录；投递失败重试复用已有回复，不重复设备操作。

本机语义缓存服务：`.venv-vision/bin/python scripts/local_embeddings.py --check` 做真实BGE模型验收；去掉 `--check` 则仅监听127.0.0.1:3022。模型使用预先缓存的BAAI/bge-small-zh-v1.5 safetensors，启动不联网下载。对应设置为voice.semanticCacheEnabled、voice.embedding.baseUrl=http://127.0.0.1:3022、voice.embedding.model=bge-small-zh-v1.5；服务不可用时降级为词法缓存与普通只读查询。语义缓存不用于设备动作。

下载模型时仅需config.json、model.safetensors、tokenizer.json、tokenizer_config.json、special_tokens_map.json和vocab.txt，放在models/embeddings/bge-small-zh-v1.5；模型来源与CLS归一化方法见 https://huggingface.co/BAAI/bge-small-zh-v1.5 。完整源码包附带上述模型权重，运行环境与依赖仍需按源码运行说明安装。


## 分平台运行

Windows与macOS/Linux的安装、基础启动、可选功能及排错步骤分别见源码运行说明.md。Windows语音回复使用System.Speech及系统中文语音；macOS使用say与ffmpeg。源码、模型、报告与PPT各保留当前文件，旧截图和历史记录已整理移出工作目录。
