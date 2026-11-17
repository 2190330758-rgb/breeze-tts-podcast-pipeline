# breeze-tts-podcast-pipeline

把一批中文文稿，在一次 GPU 租期内稳定做成**可以直接上传播客平台**的 mp3 包。

> 实测：13 章 / 66 篇 / 22.6 万字 → **14.5 小时音频 / 388 MB mp3**，
> AutoDL **RTX 3090 24G** 上跑 **约 10 小时，约 ¥16**。

同时是一个 **WorkBuddy / Claude 技能**：clone 到 skills 目录就能被智能体直接调用。

---

## 30 秒看懂

| 你想要的 | 去哪 |
|---|---|
| 直接听成品（66 篇 14.5 小时） | [Releases](../../releases) 下载 mp3 包 |
| 想先听听"我的内容用这个声音讲是什么感觉" | [阶段 3：音色 demo](#音色是设计出来的不是配出来的) |
| 自己跑一遍（3 篇样例，约 1.5 小时、¥2） | 往下看「最快上手」 |
| 搞明白为什么会截断 / 为什么会突然静音 | [`references/03_坑位手册.md`](references/03_坑位手册.md)（28 条） |
| 租哪张卡、多少钱、怎么注册开机 | [`references/05_云端机清单.md`](references/05_云端机清单.md) |
| 长播客和短句口播的切法有什么不同 | [`references/09_场景与切分.md`](references/09_场景与切分.md) |

---

## 这个流程跟"直接调 TTS 接口"差在哪

三件事决定成品能不能听，本仓库把三件事都做成了可操作的步骤：

| 决定听感的 | 做法 | 不做会怎样 |
|---|---|---|
| **音色** | 先出 5~10 秒 demo 让你听，迭代到你满意，再固化当锚点 | 音色不满意，10 小时后才发现 |
| **切分** | 长播客按 240 字跨段合并（句间连贯）；短句逐句独立 | 长播客被切成"一句一句念"，短句被连成一大段 |
| **质量** | 三层拦截：单元级换种子 / 篇级静音体检 / 交付级 CRC+篇数 | 带 32 秒静音的版本上线 |

再往下的 28 个坑（窗口溢出、元组解包 bug、-56dBFS 假静音、孤儿文件混包、底噪、音色自举漂移……）
全部写在 [`references/03_坑位手册.md`](references/03_坑位手册.md)，每条都是「症状 → 根因 → 修法 → 怎么验证修好了」。

---

## 最快上手（3 篇样例，约 ¥2）

```bash
# 1) 装成技能（顺便就是 clone）
git clone <本仓库地址> ~/.workbuddy/skills/breeze-tts-podcast

# 2) AutoDL 开一台 RTX 3090 24G
#    镜像 PyTorch 2.6 + CUDA 12.4，数据盘 50G
#    第一次用的话，注册→实名的每一步见 references/05_云端机清单.md §6

cd /root/autodl-tmp
git clone <本仓库地址> breeze-tts-podcast-pipeline

# 3) 装环境：拉上游代码 + 覆盖 patch + 依赖 + 权重 + 校验（约 20 分钟）
bash breeze-tts-podcast-pipeline/scripts/00_setup_autodl.sh

# 4) 进仓库目录（后续命令都用仓库内的相对路径，../breeze-tts-2 才解析得对）
cd breeze-tts-podcast-pipeline

# 5) 选场景（决定切分）+ 生成 session.env
cp config/presets/podcast_long.env config/session.env
cp config/book.env.example config/book.env      # 专辑名/主播名，记得改成你自己的
#    访谈后还要改：VOICE_DESC / TONE / INTRO_LINE

# 6) 准备样例文稿（平铺也认，但放进章节目录更清楚）
mkdir -p ../manuscript/第01章_样例
cp samples/*.txt ../manuscript/第01章_样例/
#    自己的文稿同理：一个 txt = 一集，直接拖进 ../manuscript/ 也可以

# 7) 设计音色：一次出 3 个不同方向，听完再定
python scripts/10_voice_design.py \
  --model ../breeze-tts-2 --mode describe \
  --desc-set "30 岁女声,中低音,语速偏快|30 岁女声,清亮,语速正常|30 岁女声,低沉,语速稍慢" \
  --tone "像跟人聊天，不要播音腔" \
  --from-md ../manuscript/第01章_样例/01_产品与运营怎样解决问题.txt \
  --count 3 --seconds 8

# 8) 满意了就固化（顺带做自举复检，确认音色没漂）
bash scripts/11_anchor_freeze.sh ../voice/candidates/<时间戳>/c02.wav

# 9) 用正式切分跑你的第一篇前 2~3 个单元（约 600 字），听跨单元连贯性
bash scripts/01_smoke_test.sh
#    （想直接跑完整第 01 篇也可：ONLY=01 bash scripts/02_run_book.sh）

# 10) 全量 + 质检 + 出包
nohup bash scripts/02_run_book.sh > ../run_all.log 2>&1 &
python scripts/12_qc_report.py --audio ../wav_clean --manuscript ../manuscript
python scripts/03_export_delivery.py
python scripts/09_verify_delivery.py
```

跑完在 `/root/autodl-tmp/` 下得到 `audio_mp3_<日期>.zip`、`音频清单.csv` 和 `交付说明.md`（专辑名/码率/篇数一页纸）。

> 完整的分阶段协议（含每步话术、红线、异常处置）在
> [`references/00_分步执行协议.md`](references/00_分步执行协议.md)。

---

## 目录

```
SKILL.md            技能入口：6 条铁律 + 十阶段流程 + 场景映射表
references/         11 篇文档
  00_分步执行协议    十阶段细节、话术、红线（开工第一份）
  01_环境与镜像      开机、装依赖、下权重
  02_参数定稿        语气 / 切分 / 气口
  03_坑位手册        28 条，症状→根因→修法→验证
  04_质量校验        三层检查在查什么
  05_云端机清单      选机、注册开机全流程、比价方法
  06_故障排查速查    按报错关键词查
  07_归档与交付      打包、ID3、CRC、改标签
  08_音色设计        demo 迭代方法、改词映射表、自举复检
  09_场景与切分      五种场景的参数映射
  10_空白AI自检      8 种任务变体 + 12 个自查问题
scripts/            11 个可执行脚本
 00_setup_autodl    装环境
 01_smoke_test      小样验证（正式切分跑一篇）
 02_run_book        全量（五阶段流水线）
 03_export_delivery 出包
 04_scan_silence    静音扫描
 05_export_part     分章先导前 N 章
 06_retag_artist    事后改 ID3 标签（不用重新合成）
 09_verify_delivery 交付校验
 10_voice_design    音色 demo 生成
 11_anchor_freeze   锚点固化 + 自举复检
 12_qc_report       四类质检（截断/静音/底噪/漏字）
patch/              对上游 breeze-tts 的 6 个改动 + PATCH-NOTES
config/             quality.env（阈值/降噪两档）voice.env（预设）session.env.example（用户答案）presets/（五套场景）
samples/            3 篇样例文稿
voice/              换音色指南 + 占位样本
catalog/            66 篇成品清单（章/集号/标题/时长/大小，无正文）
docs/               3 篇 v1 时代的长篇叙述（**已过时，仅作排错思路参考**）
```

---

## 音色是设计出来的，不是配出来的

`voice/ref.wav` + `voice/ref.txt` 这一对决定"这是谁在说话"。它可以是：

| 来源 | 怎么做 |
|---|---|
| 你自己的录音 | 录 8~15 秒、单人、无背景音乐，配上逐字文本 |
| **让模型自己生成** | `10_voice_design.py --mode describe`：用文字描述音色，出 3 个候选，你挑 |
| 模仿你喜欢的样例 | `--mode mimic --sample x.wav --sample-text "原文"` |
| 从模型自带说话人池挑 | `make_voice_ref.py --count 6` 然后挑一个 |

挑中之后必须做**自举复检**：用选中的段当锚点再生成一段，连着听是不是同一个声音。
因为锚点本身是模型生成的，二次参照可能放大特征（变尖/变闷）。

细节见 [`references/08_音色设计.md`](references/08_音色设计.md)。

> 用他人的声音做克隆需本人授权；用你自己的声音没有这个问题。

---

## 硬件与成本

| 项 | 要求 |
|---|---|
| 显存 | ≥16 GB，**推荐 24 GB**（BATCH=8 占 9.7 GB） |
| 卡数 | 单卡（生成无法并行切分） |
| 磁盘 | ≥50 GB 数据盘 |
| 系统 | Linux + CUDA 12.x |

| 机型 | 时价 | 66 篇总花费 |
|---|---|---|
| RTX 3090 24G | ¥1.39~1.50 | ≈ ¥15 |
| RTX 4090 24G | ¥1.65~2.15 | ≈ ¥11~22（更快，机时更少） |
| A100 / H100 | ¥5.9~9.8 | 不推荐，TTS 是访存密集型，吃不满算力 |

选型、比价方法（算"总成本 = 时价 × 该卡跑完所需小时数"）见
[`references/05_云端机清单.md`](references/05_云端机清单.md)。

---

## 许可

- 代码：Apache 2.0
- **模型权重与生成结果：仅限研究与非商业用途**（上游规定）
- 样例文稿：仅授权用于验证本流水线

详见 [`NOTICE.md`](NOTICE.md)。**准备商业化之前，先把这一节读完。**

---

## 本流程不支持什么（先说清，省你时间）

| 需求 | 为什么 | 替代 |
|---|---|---|
| 实时 / 流式 TTS | 离线批处理 | 用别的方案 |
| 一句话内多角色切换 | 单次生成只有一个锚点 | 分批 + 拼接 |
| 精细情绪标注（SSML） | 只吃自然语言 instruction | `--tone` 粗调 |
| 歌声 / 音乐 | 语音合成模型 | — |
| 商业分发 | 上游许可 | 取得授权或换模型 |
| CPU 大批量 | RTF≈20 | 租卡 |

---

## 常见问题

**Q：能跑中文书之外的内容吗？**
能。任何 UTF-8 纯文本，按 `<章目录>/<集号>_<标题>.txt` 放好即可。字数越多越要注意 240 字单元。

**Q：为什么不能一次合成一整篇？**
单次窗口 2048 token，正文加输出音频一起算，一篇 4000 字超窗口 9 倍。硬切会在句中被听出来。

**Q：跑一半断了怎么办？**
原命令重跑即可，已完成的篇和单元命中缓存。

**Q：改了文稿重跑，为什么没变化？**
命中了旧缓存。加 `FORCE=1` 重跑，或 `rm -rf ../audio_final/*_cache`。

**Q：底噪有点强怎么办？**
把 `config/quality.env` 的 `DENOISE_MODE` 改成 `strong` 后重跑降噪；`run_all.sh` 阶段 2.5 也会对 SNR 偏低的篇自动升档。

**Q：能不能不用 GPU？**
可以但没意义：CPU 的 RTF ≈ 20，66 篇要 12 天。
