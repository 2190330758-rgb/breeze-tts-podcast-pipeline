# 准备参考音色

准备约 8～15 秒的单人说话录音，建议 24 kHz、单声道。逐字写出录音里的话，包括口头语和重复。将音频与文本分别放到 `$ROOT/voice/ref.wav` 和 `$ROOT/voice/ref.txt`。

```bash
mkdir -p "$ROOT/voice"
ffmpeg -i your_voice.m4a -ar 24000 -ac 1 -c:a pcm_s16le "$ROOT/voice/ref.wav"
# 在同一目录新建 ref.txt 并填入录音逐字稿
bash scripts/01_smoke_test.sh
```

也可以 [生成候选音色](../references/08_音色设计.md)，用 `scripts/11_anchor_freeze.sh` 固化选中的候选，再对比复检音频和原候选。量产前，用实际文稿听一段跨句和跨段的试听。

`01_smoke_test.sh --use-sample` 将仓库内参考样本写到独立的 `voice_smoke/`。使用他人声音前，请取得许可。
