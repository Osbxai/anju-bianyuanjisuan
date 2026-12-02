# 视频验证样例

fall-demo.mp4为用户提供的6.5秒、30fps、1280×720视频，SHA256为05f1d2fc7c3a09d8b62f0feb38e2e2817b18b003b981c28a3db30095bd3bede0。

视频包含户外多人摔倒和另一段室内画面的剪辑切换，用于验证姿态证据、未知状态、事件连续确认及虚拟动作回执。它没有逐人或逐帧标注，不作为准确率、召回率或跨场景泛化评测数据集。原文件保留，测试不另存采集帧。

```sh
python scripts/evaluate_video.py --video examples/videos/fall-demo.mp4 --output evidence/video-diagnostic.json
python scripts/check_video_e2e.py --video examples/videos/fall-demo.mp4 --output evidence/video-e2e.json
```

第一条使用媒体时间重放状态机；第二条经过真实本地HTTP、CPU姿态推理、测试用TCP MQTT Broker与虚拟执行器，按实际处理时间推进。两者的事件打开和解除时刻可能不同，不能混用为同一项时延指标。
