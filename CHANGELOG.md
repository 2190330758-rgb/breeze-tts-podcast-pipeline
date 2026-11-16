# CHANGELOG

## v2.0 — 2026-11-16（架构重构：从"一套定稿"到"按需设计"）

v1 的问题：把音色、语气、切分全部写死成一套，只能做"产品运营播客"这一种东西。
v2 把它拆成**先问、先听、再全量**的流程，任何场景都能用。

**新增：音色设计链路**
- `scripts/10_voice_design.py`：5~10 秒 demo 生成器，三条路径（文字描述 / 模仿样例 / 已有锚点微调）
- `scripts/11_anchor_freeze.sh`：锚点固化 + **自举复检**（防"音色慢慢漂"）
- `references/08_音色设计.md`：改词映射表（用户说"太尖"→ 改什么）、迭代纪律、一致性检查表
- `references/09_场景与切分.md`：五种场景 → 参数映射（长播客 240 字 / 短句逐句）
- `config/presets/`：podcast_long / audiobook / course / short_line / multi_role 五套现成参数

**新增：质检**
- `scripts/12_qc_report.py`：四类自动检查（截断时长异常 / 超长静音 / 底噪 SNR / 可选 ASR 漏字）
- `patch/run_all.sh` 阶段 2.5：降噪后按 SNR 自动对偏弱的篇升到强降噪档

**改造**
- `SKILL.md` 重写为八阶段状态机（0 探测 → 8 归档），每阶段有红线
- `references/00_分步执行协议.md`：新增，含每阶段话术与异常处置
- `references/10_空白AI自检.md`：新增，8 种任务变体走查 + 12 个自查问题 + 3 个已知缺口
- `config/` 拆分：`quality.env`（阈值/降噪两档）+ `voice.env`（预设）+ `session.env`（用户答案）
- 参数加载顺序：quality → voice → session → book
- `TONE` / `INTRO_TONE` 不再硬编码兜底，来自 `session.env`
- 坑位手册 18 → 24 条（新增 P19 自举漂移 / P20 锚点文本不匹配 / P21 切分粒度 / P22 底噪 / P23 数字英文 / P24 demo 与全量不一致）
- `references/05_云端机清单.md` 新增 §6 从注册到开机的完整流程、§6.5 比价方法（总成本 = 时价 × 该卡所需小时数）
- `run.sh` 支持 `SEED=` 换种子、`FORCE=1` 改了文稿强制重做、`UNIT_CHARS=0` 转 `--no-cross-para`
- `.gitignore` 排除 `session.env`、`voice/candidates|verify|prev`

**降噪**
- 两档：`DENOISE_STD`（轻，`afftdn nr=6`）、`DENOISE_STRONG`（加强，多一级 `anlmdn` 时域非局部均值）
- 策略：全量先走轻档，阶段 2.5 只对 SNR < 32dB 的篇升档，兼顾速度与干净度
- `alimiter=limit=0.95:level=0` 的 `level=0` 必须保留（否则全书响度忽大忽小）

**已知缺口**（见 `references/10_空白AI自检.md` §3）
- 无文本清洗脚本（PDF/网页转文本后的页眉页脚、断行）
- 无"一条一文件"的独立短音频导出
- 多角色只能分批+拼接，无拆分/拼接脚本
- `MIX_EN`（英文读法）目前只是记录，未注入合成流程

**未在真机验证**
- `00_setup_autodl.sh` 仅语法与逻辑走查
- `DENOISE_STRONG` 的 `anlmdn` 参数为经验值，未做 A/B 听感对比
- `10_voice_design.py` / `12_qc_report.py` 未在 GPU 机器上实跑


## v1.0 — 2026-11-16

首个版本。对应一次完整生产：13 章 / 66 篇 / 22.6 万字 → 14.50 小时音频 / 388 MB mp3，
在 AutoDL RTX 3090 24G 上跑约 10 小时，花费约 ¥16。

**包含**
- `SKILL.md`：技能入口（5 条硬约束 / 决策树 / 12 步流程）
- `references/`：7 篇文档，含 18 条坑位手册（症状 / 根因 / 修法 / 验证）
- `scripts/`：8 个可执行脚本（装环境 / 试跑 / 全量 / 出包 / 验收 / 静音扫描 / 分章导出 / 改标签）
- `patch/`：对上游 6 个文件的改动 + PATCH-NOTES
- `config/`：语气参数、专辑信息、上游版本锁定
- `samples/`：3 篇样例文稿
- `catalog/`：66 篇成品清单（标题/时长/大小，无正文）

**修复的关键问题**
- P2 `mt` 元组解包：每单元被削在 16.96 秒（时长自检完全正常，最阴的一个）
- P3 `--unit-chars` 不生效：按段落切分永远到不了阈值，改为跨段合并到 240 字
- P4 自回归退化 32 秒静音：-56dBFS 近静音，长度与零值检测都查不出，靠三层防线 + 换种子重做
- P5 孤儿文件：`--fix` 只删 `audio_final`，旧降噪/转码件会让坏版本混进包，加阶段 1.6 清理

**已知限制**
- 模型权重与输出仅限非商业用途（上游规定，见 `NOTICE.md`）
- `voice/ref.SAMPLE.wav` 是上游 demo 音，其文本为推测，只用于验证流程能通
- 未在 16G 显存卡上实测（推测需 `BATCH=4`，速度慢约 40%）
