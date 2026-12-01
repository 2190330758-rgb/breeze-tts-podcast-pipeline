# Breeze TTS 播客流水线

把一批中文文稿做成可逐集审听、单集返工和批量交付的音频。输入文稿和参考音色后，流程完成切分、合成、静音检查、降噪和 MP3 打包，并生成逐集清单与质检报告。适合同一音色的离线播客、有声书、课程朗读和短句口播。

**项目案例**　《产品与运营那些事》原版共 **13 章、66 集、约 22.6 万字**。一次历史运行共生成 **14.5 小时音频**，MP3 包约 **388 MiB**，在 AutoDL RTX 3090 24 GB 上约 **10 小时、¥16**。 [成品 Release](../../releases/tag/v1.0) · [66 集清单](catalog/66篇清单.csv) · [文稿样例](samples/)

## 设计取舍

| 批量生产中的问题 | 流水线如何处理 |
| --- | --- |
| 量产后才发现音色不合适 | 先出几段短试听，选定音色，再用实际文稿确认跨段衔接 |
| 长音频要连贯，单次生成有长度限制 | 长播客按段合并，短句口播按句处理，长无标点文本有切分上限 |
| 生成失败或改稿带来批量返工 | 逐集核对文稿和配置，复用有效生成单元，支持按集号重跑 |
| 篇数对得上，成品仍可能有问题 | 检查长静音、时长异常与噪底，再验收 ZIP、篇目、媒体流和 ID3 |

## 先用样例跑通

合成需要 Linux、CUDA NVIDIA GPU、Python 3.10+、CUDA 版 PyTorch 和匹配的 torchaudio，以及 Git、FFmpeg（含 ffprobe）和 util-linux 的 flock。安装脚本使用锁定的 [Breeze TTS 推理代码](https://github.com/breezeblue-ai/breeze-tts) 和 [官方权重](https://huggingface.co/BreezeBlue/Breeze-TTS-2)。 [环境与安装](references/01_环境与镜像.md)

```bash
export ROOT=/root/autodl-tmp
mkdir -p "$ROOT"
cd "$ROOT"
git clone https://github.com/2190330758-rgb/breeze-tts-podcast-pipeline.git
cd breeze-tts-podcast-pipeline
cp config/presets/podcast_long.env config/session.env
cp config/book.env.example config/book.env
bash scripts/00_setup_autodl.sh
bash scripts/01_smoke_test.sh --use-sample
```

试听文件位于 `$ROOT/audio_smoke/第00章_试跑/00_试跑.wav`。正式使用时，把有权使用的单人音频和逐字稿放到 `$ROOT/voice/ref.wav` 与 `$ROOT/voice/ref.txt`，或 [设计候选音色](references/08_音色设计.md)。把正式稿放进 `$ROOT/manuscript/`，用实际文稿再试听一次，然后运行：

```bash
# 批量合成、质检、打包和验收。中断后重跑同一命令。
bash scripts/02_run_book.sh

# 按集号返工并试听原始 WAV
ONLY=03.01 bash scripts/02_run_book.sh

# 返工后重出整包并验收
python scripts/03_export_delivery.py --root "$ROOT" --qc
python scripts/09_verify_delivery.py --root "$ROOT"
```

文稿可以平铺为 `03.01_标题.txt`，也可以按 `第03章_章标题/03.01_标题.txt` 存放。全量入口输出 `audio_mp3.zip`、`audio_wav.zip`、`音频清单.csv`、`交付说明.md` 和 `qc_report.md`。

## 复用与验证

| 入口 | 内容 |
| --- | --- |
| [使用手册](docs/) | 文稿格式、配置、单集返工和交付 |
| [场景预设](config/presets/) | 长播客、有声书、课程、短句和分角色制作 |
| [运行脚本](scripts/) · [上游补丁](patch/) | 安装、合成、质检、打包和验收 |
| [故障定位](references/06_故障排查速查.md) | 权重、文稿、静音、缓存和交付问题 |
| [Agent 入口](SKILL.md) | 需求收集、试听确认与交付 |
| [测试说明](docs/testing.md) | 自动化覆盖范围和真实 GPU 验收 |

安装 NumPy、SoundFile、FFmpeg 与 ffprobe 后，运行 `python -m unittest discover -s tests -v` 即可验证切分、续跑、静音和交付等行为。音色一致性、咬字和跨段自然度还需要人工试听。一次生成使用一个参考音色，多角色内容按角色分批制作。

代码按 Apache-2.0 授权。Breeze TTS 2 权重与自托管生成结果适用上游研究与非商业许可。文稿和成品的使用范围见 [NOTICE](NOTICE.md)。
