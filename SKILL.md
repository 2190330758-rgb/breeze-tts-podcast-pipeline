---
name: breeze-tts-podcast
description: 用 Breeze TTS 2 把中文文稿离线合成为播客、有声书、课程朗读或短句口播。支持音色试听、静音检查、单集返工和带 ID3 的交付。
---

# Breeze TTS 播客流水线

1. 确认用途、文稿、参考音色、交付规格及可用 GPU。按 [场景预设](config/presets/) 配置 `config/session.env`，把节目、主播和码率写进 `config/book.env`。
2. 按 [README](README.md) 安装环境。确认文稿范围与参考音色的授权。
3. 按 [音色设计](references/08_音色设计.md) 出试听候选，固化用户选中的音色。用 `scripts/01_smoke_test.sh` 试听正式文稿。
4. 用 `scripts/02_run_book.sh` 批量合成并检查日志。接手已有任务时，先检查运行状态和已完成篇目。
5. 用 `ONLY=完整集号` 返工指定篇。交付前查看 `qc_report.md` 并运行 `scripts/09_verify_delivery.py`。
6. 交付 ZIP、逐集清单和质检报告，写清已验证范围及需试听的片段。

[使用手册](docs/) · [故障定位](references/06_故障排查速查.md) · [许可](NOTICE.md)
