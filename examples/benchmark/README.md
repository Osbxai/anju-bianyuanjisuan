# 带标签视频测试集

来源：Ekram Alam 等，GMDCSA24: A Dataset for Human Fall Detection in Videos (2024)。
作者仓库：https://github.com/ekramalam/GMDCSA24-A-Dataset-for-Human-Fall-Detection-in-Videos
数据引用与许可：https://doi.org/10.5281/zenodo.12921216 ，数据集为 CC BY 4.0（https://creativecommons.org/licenses/by/4.0/）。
原始视频未经修改；人工遮挡仅在评测时对内存帧加固定黑色矩形。引用时请保留作者、来源和修改说明。

## 数据和标签

- 固定作者提交 `5abac7693229900cf80f722e878fbb119211fc1c`，`gmd-source-tree.json` 保存对应 Git blob 哈希。
- `gmd-labels/` 保留 4 名受试者的 8 份原始标签 CSV，下载时逐份校验。原文格式和笔误不擅自更改。
- `manifest.json` 是本项目的评测清单：每人 6 段日常活动、6 段跌倒，共 48 段原始视频；另有 16 个与原片配对的合成遮挡案例。
- 日常活动按作者描述先选 2 段躺卧、2 段捡物/弯腰、2 段其他日常活动；跌倒按作者文件顺序等间隔选 6 段。选择不依据模型效果；这是初始测试子集，不代表全部场景的随机抽样。
- `targetFall` 来自作者 ADL/Fall 文件夹，动作标签从作者描述派生；不是本项目重新逐帧标注。捡物不一定全身弯腰，“躺下”也包括躺卧后坐起，需结合 description 理解。
- `partial_visibility` 指作者注明的身体未完整入镜，不能一概称为真实物体遮挡。`synthetic_occlusion` 是固定黑块压力测试，不能和真实原片混合计算总体成绩。
- 合成案例与原片共用 sourceClipId；以后训练必须按受试者划分，原片和变体不可跨训练/测试集合。

## 获取及复现

在项目根目录、已安装基础依赖及 ultralytics 的 Python 环境运行（例如 `.venv-vision/bin/python`）：

```sh
python scripts/benchmark_videos.py prepare
python scripts/benchmark_videos.py evaluate --output evidence/video-benchmark-local
```

`prepare` 下载约数百 MB 至 `datasets/gmdcsa24/`，逐文件校验固定 Git blob 并记录 SHA256；失败可重跑，复用已校验文件。下载地址失败时可以回退作者同源地址，但仍必须匹配固定提交哈希。哈希不匹配直接报错，不接受来源发生变化的文件。源码包保留标签、清单、脚本和实测证据，原始测试视频单独存放。

`evaluate` 不访问网络；使用本地 `models/yolo11n-pose.pt`、CPU BrowserVision、640px 宽 JPEG（质量 75）、约 10 次/秒采样、原有连续姿态与 1 秒事件确认规则。每段重置追踪器和事件库，按视频时间推进状态，不延长结尾，不为了提高分数调整阈值。每份结果保存模型、规则和清单哈希。缺文件、哈希变化或截断解码均报错，不能默默剔除失败视频。

输出包括 `summary.json`（混淆矩阵、precision/recall/F1、误报率、漏报率、未知比例）、`results.csv`（逐视频结果）、`clips/*.json`（逐采样姿态和告警时间）。评测过程中不额外保存原始帧或人体关键点；公开原始视频作为测试素材保留。

## 计分口径

一个视频内至少打开一次确认后的跌倒事件，就算预测阳性。TP/FP/TN/FN 按视频计算；另外报告每分钟非跌倒视频的误告警事件次数，多次事件不能当作多个独立视频。作者跌倒起点、起点前告警另留供审计，片段级 TP 不等于精准定位跌倒瞬间。

无法判断不是安全。没有告警的阳性视频仍计漏报 FN；阴性视频计 TN 仅代表“未发跌倒告警”，必须同时看 unknownSampleFraction 和 fullyUnknownClips。没有分母时指标为 null，不能写作 100%。

这是冻结当前实验性姿态规则的离线基线，不能证明真实部署准确率、实时吞吐、MQTT链路或实体设备效果，也不能用来声称已训练出专用跌倒模型。若根据这些结果改算法，本清单应改称开发/回归集，另留其他受试者或新数据做独立测试。
