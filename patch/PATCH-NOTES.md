# 上游覆盖文件

| 文件 | 职责 |
| --- | --- |
| `batch_tts.py` | 切分、停顿、单稿入口 |
| `manuscripts.py` | 发现文稿和按集号筛选 |
| `make_book.py` | 一次加载模型，逐集拼接与断点续跑 |
| `run.sh` | 将 Bash 配置转成合成参数 |
| `scan_silence.py` | WAV 静音与完整性检测 |
| `run_all.sh` · `export_part.sh` | 兼容上游工作副本中的入口，转到仓库脚本 |

安装脚本把这些文件复制进数据根目录的上游工作副本。更新本仓库后重跑安装脚本以同步。正式运行与验收见 [使用手册](../docs/README.md)。
