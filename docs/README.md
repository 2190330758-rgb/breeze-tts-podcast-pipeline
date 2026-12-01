# 使用手册

## 文稿、音色与配置

1. 每个 UTF-8 TXT 对应一集。支持平铺或放进一层章节目录。集号建议补零，如 `01`、`03.01`。把评审稿和草稿留在输入目录以外。
2. 用空行分开自然段。段首可写 `【语气：慢一点】`，合成时应用该段语气并剥离标注。
3. 正式音色需要 `$ROOT/voice/ref.wav` 与同名逐字稿。详见 [参考音色](../voice/README-怎么换成你自己的音色.md) 和 [音色设计](../references/08_音色设计.md)。
4. 修改 `config/session.env` 控制音色描述、正文语气、片头片尾和切分。修改 `config/book.env` 控制交付标签和码率。`config/quality.env` 控制静音和降噪。

默认数据根目录为 `/root/autodl-tmp`。制作多个节目时，可以为每个节目设置独立的 `ROOT` 与工作副本。数据根目录中已有的实体配置文件会继续被读取，安装日志会列出这些文件。

## 批量运行与返工

| 操作 | 命令 |
| --- | --- |
| 查看文稿计划 | `python patch/make_book.py "$ROOT/breeze-tts-2" --src "$ROOT/manuscript" --out "$ROOT/audio_final" --dry-run` |
| 试听真实稿 | `bash scripts/01_smoke_test.sh` |
| 全量制作或续跑 | `bash scripts/02_run_book.sh` |
| 多集返工 | `ONLY=03.01,10.04 bash scripts/02_run_book.sh` |
| 同一系列返工 | `ONLY=03. bash scripts/02_run_book.sh`，会选择 03.01、03.02 等子集 |
| 换种子重做 | `SEED=2027 ONLY=03.01 bash scripts/02_run_book.sh` |
| 重出 MP3 包 | `python scripts/03_export_delivery.py --root "$ROOT" --qc` |
| 交付验收 | `python scripts/09_verify_delivery.py --root "$ROOT"` |

文稿、音色和合成参数变化后，相关篇目的完成记录会失效。旧格式完成记录会按新规则重建一次。`FORCE=1` 会重新拼接，允许复用已有的有效生成单元。需重新采样时更换 `SEED`。`ONLY` 返工结果位于 `audio_final/`。需要同步出整包时加 `FULL_PACK=1`，并确认其他集已经生成。

云端长任务可用 `nohup bash scripts/02_run_book.sh > "$ROOT/run_all.log" 2>&1 &` 后台执行。用 `tail -f "$ROOT/run_all.log"` 查看进度。

## 交付与验收

批量生成期间可用 `bash scripts/05_export_part.sh 3` 先导出前 3 章已生成且通过静音检查的篇目。分章 ZIP 位于 `$ROOT`，中间文件位于 `$ROOT/partial/`。

独立导出脚本默认生成带日期的 MP3 ZIP。`--wav-zip` 同时打包降噪 WAV，`--qc` 启用音质检查。验收会逐集探测音轨与标签，并匹配当前文稿列表。旧包和分章包可用 `--expect` 按已知篇数核对。

时长和 SNR 属于规则信号。长片头、停顿较多或中英混读的稿件应结合试听判断。可选 ASR 比对需额外安装 `faster-whisper`，启用后缺少依赖会阻断音质验收。

[故障定位](../references/06_故障排查速查.md) · [测试范围](testing.md) · [历史制作记录](archive/)
