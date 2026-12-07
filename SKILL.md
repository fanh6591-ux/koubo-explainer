---
name: koubo-explainer
description: 把一条竖屏口播视频（可带逐字稿）一键做成"档案笔记风"的图解视频——横线笔记纸资料卡逐行写出、红色印章、删除线和红叉、2×2 词块、数字滚动、趋势曲线、联网找的史料图（自动署名）、人缩进拍立得小窗、顶部分幕进度条、关键词高亮字幕、自动去停顿跳切、iPhone HDR 正确转 SDR，并保证音画逐帧同步。用户说"剪口播""口播视频做成图解""加笔记纸资料卡/史料图""像 xxx 那样的知识口播""逐字稿+视频一键出片"时使用。边界：专注单一「档案笔记纸资料卡」风格的竖屏口播图解；若用户需要把纯逐字稿做成带旁白的动画视频、多种动画风格融合穿插或生成互动 HTML 网页，请转用 koubo-skill-fusion。
---

# 口播 → 图解视频

整套流程只有一步需要 AI 动脑：**把逐字稿拆成分镜（beats.json）**。其余都是确定性脚本：转写、切停顿、调色、找图、渲染、校验。

```
口播视频 ─► prepare.py ─► transcript.txt ─► 【AI 写 beats.json】 ─► fetch_images.py ─► render.py --still（看样张）─► render.py ─► verify.py
            SDR/转写/切停顿/调色参数        拆解 + 选模板 + 找图词            Wikimedia 下载+署名                         8 路并行   同步+抽帧
```

脚本在 `~/.claude/skills/koubo-explainer/scripts/`（下文记作 `$K`）。工作目录建议放在视频旁边，比如 `~/Downloads/<名字>_explainer/`。

## 步骤

0. **长视频先挑精华（可选）**：先对整片跑 `prepare.py <video> <wd>/full`，再按原话写 `pick.json`：`[[起始原话, 结束原话], ...]`，用 ASR 原文。然后运行：

   ```bash
   python3 $K/cut_highlights.py <wd> pick.json --cut
   ```

   - 会生成 `highlights.mov` 和 `hl_words.json`，之后对 `highlights.mov` 走第 1 步（`--words hl_words.json`，输出到 `<wd>/hl`）。
   - 按帧号切画面、按采样切声音，并补偿音轨的起点偏移。**不要用 `trim=秒,fps=30`**：它会悄悄丢帧，后半段声音会比画面早 1–3 帧。
   - 默认按时间顺序挑段。如果开头没有人脸，可以把一段有脸的话放到最前面当冷开场，脚本允许这一段乱序。
   - 相邻两段有重叠时要合并。
   - 切完跑 `python3 $K/check_cut.py <wd> <wd>/highlights.mov`，逐段对比原片的声音，并核对帧数。`verify.py` 只对比 highlights 和成片，查不出剪辑这一步的偏差。
   - 注意：check_cut 只适合对比 highlights.mov。成片经过切停顿，时间轴已经变了，不能拿成片来比。

1. **准备**

   ```bash
   python3 -W ignore $K/prepare.py <video> <wd> [--words words.json]
   ```

   - HDR（iPhone HLG）会自动用 macOS `avconvert` 转成 SDR。不要直接用 ffmpeg 截断，那样会发灰、偏黄，这是旧版"色调怪"的根源。
   - 横屏素材会自动转成竖屏（见"已知限制"）。
   - 转写走本机讯飞听见的 MCP（`~/.claude.json` 里的 `iflyrec`，需要先打开讯飞听见桌面端）。已有逐字稿 JSON 时用 `--words` 传入。
   - 产出 `plan.json`（逐帧对齐的跳切段落 + 白平衡/曝光参数）和 `transcript.txt`（按新时间轴排好的整句稿）。
2. **写 beats.json**：先读 `references/beats.md`，这是拆解方法和字段说明，必读。然后通读 `transcript.txt`，按方法写出 `<wd>/beats.json`。用户说"视频里的她是女生"之类的话，写进 `scoped_fixes`。
3. **找图**

   ```bash
   python3 -W ignore $K/fetch_images.py <wd> --list    # 看候选
   python3 -W ignore $K/fetch_images.py <wd>           # 下载
   ```

   下载后用 Read 看一遍 `assets/*.jpg`，不合适就换。
4. **出样张**：先跑 `render.py <wd> --beats`，确认每个锚点都解析成功、每页时长合理（4–25 秒）。再跑：

   ```bash
   render.py <wd> --still <每个 beat 结束前 1 秒的时间点…>
   ```

   读 `preview/sheet.jpg`，检查文字溢出、遮脸、空白页。有问题改 beats.json，再重出样张。另外至少挑 2 个"全屏 ↔ 拍立得"的切换点，在 beat 开始后 +0.2 到 +0.4 秒处出几帧样张，确认过渡动画没问题。
5. **全片渲染**

   ```bash
   python3 -W ignore $K/render.py <wd> --out <out.mp4> --jobs 8
   ```

   10 分钟的视频在 M 系列芯片上大约需要 3–5 分钟。
6. **校验**

   ```bash
   python3 -W ignore $K/verify.py <wd> <out.mp4>
   ```

   必须输出 `SYNC OK`：音频偏差在 20ms 以内，画面偏差不超过 1 帧。再读一遍 `preview/final_sheet.jpg`。给用户交付时，把"已验证 / 未看完整片"分开说清楚。

## 设计约定（render.py 已经实现）

- **画布**：1080×1920，30fps。全屏模式下人整体往下沉 `dy=200`，上方 30% 放卡片。小窗模式下人缩进右侧拍立得（贴胶带，倾斜 3°）。
- **配色**：米色纸 `#EFE9DB`，墨色 `#1E1C1A`，印章红 `#C42622`，字幕关键词黄 `#FFD454`，背景近黑暖灰。
- **动画**：卡片下落淡入。每行字左到右擦出，像在写字。删除线和红叉一笔画出。印章从 1.9 倍砸到 1 倍。数字 1.2 秒滚到目标值。史料图慢推 6%。
- **同步**：画面按源帧号取帧，音频按"帧号 × 1600 采样"切。不要按段落分别编码再拼接，那样每段会差几毫秒，越往后越不同步（旧版的问题）。

## 已知限制

- 竖屏直接用。**横屏或方形素材保持原画幅**：整幅画面按宽度 1080 放进竖屏（例如 3:2 → 1080×720），不裁成正方形，也不做上下模糊延伸（Isaac 定的规则）。画面放在偏下的位置，上方放卡片，下方放字幕，其余是纯深色底。调色只统计视频这一块。人脸位置由 prepare 自动检测写进 `layout_hint`，不准时用 `layout.face` 手动指定。
- 音轨起点和画面起点不一致时（Photo Booth、重新编码过的文件常见，差 30–80ms），prepare 会记下 `audio_offset`，转写、切停顿、拼音频都按这个差值对齐。注意：讯飞每次转写的结果不完全一样，重新转写后要先跑 `render.py --beats` 检查锚点。
- 字体用 macOS 自带的冬青黑体（Hiragino Sans GB），编码用 `h264_videotoolbox`，所以只能在 macOS 上跑。
- 找图只接 Wikimedia Commons（授权清晰）。商业图库、新闻图需要用户自己提供，放进 `assets/<key>.jpg` 即可。
- 还没做的模板：环形占比图、多张小图带"淘汰"章（参考样片里有）、背景音乐。
