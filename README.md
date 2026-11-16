# breeze-tts-podcast-pipeline

把一部几十篇的中文文稿，在一次 GPU 租期内稳定做成**可以直接上传播客平台**的 mp3 包。

> 实测：13 章 / 66 篇 / 22.6 万字 → 14.5 小时音频 / 388 MB mp3，
> 在 AutoDL 一张 **RTX 3090 24G** 上跑 **约 10 小时，花费约 ¥16**。

这个仓库同时是一个 **WorkBuddy / Claude 技能**：clone 到 skills 目录就能被智能体直接调用。

---

## 30 秒看懂

| 你想要的 | 去哪 |
|---|---|
| 直接听成品（66 篇 14.5 小时） | [Releases](../../releases) 下载 mp3 包 |
| 自己跑一遍（3 篇样例，约 1.5 小时、¥2） | 往下看「最快上手」 |
| 搞明白为什么会截断 / 为什么会突然静音 | [`references/03_坑位手册.md`](references/03_坑位手册.md) |
| 租哪张卡、多少钱 | [`references/05_云端机清单.md`](references/05_云端机清单.md) |
| 改了文稿只想重做一集 | [`SKILL.md`](SKILL.md) 第 2 节决策树 |

---

## 最快上手（3 篇样例，约 ¥2）

```bash
# 1) 装成技能（顺便就是 clone）
git clone https://github.com/2190330758-rgb/breeze-tts-podcast-pipeline.git \
  ~/.workbuddy/skills/breeze-tts-podcast

# 2) 在 AutoDL 开一台 RTX 3090 24G（镜像选 PyTorch 2.6 + CUDA 12.4，数据盘 50G）
#    然后把它 clone 到数据盘
cd /root/autodl-tmp
git clone https://github.com/2190330758-rgb/breeze-tts-podcast-pipeline.git

# 3) 装环境（拉上游代码 + 覆盖 patch + 依赖 + 权重 + 校验，约 20 分钟）
bash breeze-tts-podcast-pipeline/scripts/00_setup_autodl.sh

# 4) 做音色锚点（见 voice/README-怎么换成你自己的音色.md，约 3 分钟）
#    没有自己的录音也可以先用样本跑通：
cp breeze-tts-podcast-pipeline/voice/ref.SAMPLE.wav voice/ref.wav
cp breeze-tts-podcast-pipeline/voice/ref.SAMPLE.txt voice/ref.txt

# 5) 放样例文稿
cp -r breeze-tts-podcast-pipeline/samples manuscript

# 6) 试跑 200 字，先听音色（30 秒）
bash breeze-tts-podcast-pipeline/scripts/01_smoke_test.sh

# 7) 正式跑 3 篇（约 40 分钟）
nohup bash breeze-tts-podcast-pipeline/scripts/02_run_book.sh > run_all.log 2>&1 &

# 8) 出包 + 验收
python breeze-tts-podcast-pipeline/scripts/03_export_delivery.py
python breeze-tts-podcast-pipeline/scripts/09_verify_delivery.py
```

跑完在 `/root/autodl-tmp/` 下得到 `audio_mp3_<日期>.zip` 和 `音频清单.csv`。

---

## 它解决的具体问题（不是"调个 TTS 接口"那么简单）

批量长文本 TTS 有四个坑，每一个都会让成品听起来像机器或直接废掉：

| 坑 | 症状 | 本仓库的解法 |
|---|---|---|
| 窗口溢出 | 每篇只出 6 分钟，结尾话说一半 | 跨段合并成 240 字单元，只在句末断 |
| 单元长度算错 | 每单元固定 16.96 秒，**时长自检全正常** | 修掉元组解包 bug（`for t, _ in group`） |
| 自回归退化 | 某处 32 秒无声，**不是纯零所以查不出** | 三层静音防线 + 换种子重做 |
| 旧产物混包 | 重跑了但包里还是旧版 | 清孤儿文件 + 交付级 CRC/篇数校验 |

还有 14 个环境、跨平台、标签相关的坑，全部写在 [`references/03_坑位手册.md`](references/03_坑位手册.md)，
每条都是「症状 → 根因 → 修法 → 怎么验证修好了」。

---

## 目录

```
SKILL.md            技能入口：5 条硬约束 + 决策树 + 12 步流程
references/         7 篇细节文档（坑位手册、云端机清单、参数、校验…）
scripts/            7 个可执行脚本（装环境 / 试跑 / 全量 / 出包 / 验收 / 扫描 / 分章导出）
patch/              对上游 breeze-tts 的 6 个改动文件 + PATCH-NOTES
config/             voice.env（语气参数）book.env（专辑信息）upstream.lock（版本锁定）
samples/            3 篇样例文稿
voice/              音色锚点说明 + 占位样本
catalog/            66 篇成品清单（章/集号/标题/时长/大小，无正文）
docs/               3 篇长篇操作手册
```

---

## 音色

`voice/ref.wav`（10~15 秒、24 kHz 单声道、一句连贯的话）+ `voice/ref.txt`（与音频**逐字对应**的文本），
这一对决定"这是谁在说话"和"怎么说话"。

仓库里的 `ref.SAMPLE.wav` 是上游 demo 音，**只用于验证流程能跑通**：它的逐字文本我们没有，
配对不准会导致效果下降。正式使用请换成你自己的录音，见 [`voice/README-怎么换成你自己的音色.md`](voice/README-怎么换成你自己的音色.md)。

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
| RTX 3090 24G | ¥1.39~1.50 | ≈ ¥16 |
| RTX 4090 24G | ¥1.65~2.15 | ≈ ¥22 |
| A100 / H100 | ¥5.9~9.8 | 不推荐，TTS 吃不满算力 |

选型细节和"为什么不推荐大厂云"见 [`references/05_云端机清单.md`](references/05_云端机清单.md)。

---

## 许可

- 代码：Apache 2.0
- **模型权重与生成结果：仅限研究与非商业用途**（上游规定）
- 样例文稿：仅授权用于验证本流水线

详见 [`NOTICE.md`](NOTICE.md)。**准备把播客商业化之前，请先把这一节读完。**

---

## 常见问题

**Q：能直接跑中文书之外的内容吗？**
能。任何 UTF-8 纯文本，按 `<章目录>/<集号>_<标题>.txt` 放好即可。字数越多越要注意 240 字单元。

**Q：为什么不能一次合成一整篇？**
单次生成窗口 2048 token，正文加输出音频一起算，一篇 4000 字超窗口 9 倍。硬切会被截断，且截断发生在句中被听出来。

**Q：跑一半断了怎么办？**
原命令重跑即可。已完成的篇和单元命中缓存，只会补没做完的部分。

**Q：能不能不用 GPU？**
可以但没意义：CPU 的 RTF ≈ 20，66 篇要 12 天。

**Q：生成的音频可以直接商用吗？**
不可以，除非取得 BreezeBlue 授权。见 [`NOTICE.md`](NOTICE.md)。
