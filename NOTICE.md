# 许可与使用边界（重要，请先读完再动手）

本项目包含三类东西，许可各不相同，**不要混为一谈**。

---

## 1. 代码（本仓库的 patch/、scripts/）

本仓库对 [breeze-tts](https://github.com/breezeblue-ai/breeze-tts) 的修改文件、以及自己写的脚本，
采用 **Apache License 2.0**（见 `LICENSE`），与上游代码许可一致。可自由用于商业项目。

## 2. 模型权重与生成结果（Breeze TTS 2）

这一条是**限制最严**的，原样引用上游 README：

> Source code is licensed under Apache 2.0.
> **Breeze TTS 2 model weights, derivative models, and self-hosted outputs are for research and non-commercial use only.**

含义拆开说：

| 用途 | 是否允许 |
|---|---|
| 自己听、个人播客、免费分享、学习研究 | ✅ 允许 |
| 接广告、付费订阅、企业内训分发、商业课程 | ❌ **超出许可范围**，需先取得 BreezeBlue 商业授权 |
| 把权重或微调后的模型再分发 | ❌ 不允许 |

> 如果你的播客准备商业化，请先联系 BreezeBlue 取得授权，或换用许可允许商用的 TTS。
> 这条不是本仓库加的，是上游定的，我们只是照抄一遍免得你不知道。

## 3. 内容（samples/、catalog/、Release 里的音频）

- `samples/` 里的 3 篇文稿：作者原创，随仓库提供，**仅授权用于验证本流水线**，不得转售或另行出版。
- `catalog/66篇清单.csv`：只是标题列表，不含正文。
- Release 里的 66 篇成品音频：同样受第 2 条约束（因为是模型输出）。

## 4. 音色（voice/）

- `voice/ref.SAMPLE.wav` 来自上游 demo，不含任何真实个人身份，可自由使用。
- **换成你自己的 `ref.wav` 时，请注意：使用他人声音做克隆需要本人授权**。用你自己的声音没有这个问题；
  但请勿用本流水线合成他人声音的"发言"，这既侵权也可能违法。

---

有任何一条不清楚，先别用，来 issue 里问。
