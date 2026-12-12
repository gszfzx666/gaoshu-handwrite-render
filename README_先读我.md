# 手写数学作业渲染器 · 交接包（v30 MakeMeAHanzi 真笔画 + Augraphy 镜头光学 + AI 解题手写自动化 v16 Word/PDF 本地教材库版）

> 版本 v30 / AI v16 · 更新时间 2026-12-10 · 新增 Word（`.doc`/`.docx`）单文件与文件夹无损转 PDF（WPS/Word COM）+ 按习题节号（如 `习题4-3`）自动定位 + 无损公式传图

---

## 一、这是什么

把一段**带公式的纯文本数学解答**，渲染成**看起来像真人手写在实拍笔记本纸上的照片**。

输入是一段文本（Markdown 化的数学式，用 `^(...)` `_(...)` 表示上下标），输出是 PNG 页面数组 + PDF。

现有成品在 `samples/`：三页 A4 比例手写稿，纸是实拍照片（带书脊、桌面、光照、透视倾斜），
字是逐字渲染的手写体，公式里的 ∫ Σ √ π 都是手写字形，不是印刷符号。

**判断质量的唯一标准**：把图放大 200%，看不出「这是程序生成的」。

---

## 二、环境

```
Python 3.11+
pip install pillow numpy scipy scikit-image opencv-python
```

实测在 Windows + Python 3.13 下正常。字体和纸张图已随包附带，不需要联网。

---

## 三、目录

```
src/
  handwrite_local.py       ← 全部逻辑，1445 行，单文件（已兼容 PyInstaller 打包）
  ai_client.py             AI 解题客户端（DeepSeek/OpenAI/通义千问/Qwen-VL/智谱/GLM-4V/Gemini + 多图识图 + 自动翻书解题）
  textbook_lib.py          本地教材库解析（作业清单页码拆解、PDF 健康/扫描版检测、按页切图与偏移校对）
  ai_solver_gui.py         AI 解题手写自动化 v14 桌面 GUI 与 CLI 入口
  fonts/                   ← 九个内置字体（含 3 款 SIL OFL 1.1 真人手写开源字库）
    official_recon.ttf            汉字经典压感体
    JasonHandwriting2-Regular.ttf 清松手写体 2（真人原子笔·清秀笔记，v24 默认）
    JasonHandwriting5p-Regular.ttf 清松手写体 5p（原子笔行楷连笔）
    Yozai-Regular.ttf             悠哉字体（全简体清爽硬笔）
    NanumPenScript_400Regular.ttf ASCII/数学符号主线 + ∫/Σ 字形之一
    Kalam_400Regular.ttf          ∫/∑ 字形之一（粗壮短钩）
    PatrickHand_400Regular.ttf    ∫/∑ 字形之一（挺直圆勾）+ 小号数字
    MaShanZheng_400Regular.ttf    FONT_ACCENT 之一（个别汉字/标点换形）
    LongCang_400Regular.ttf       FONT_ACCENT 之一（缺它会静默变字形）
  paper_src/
    line_green.png          实拍纸：线圈本绿横线
    line_red.png            实拍纸：米黄纸红横线
    spiral_real_left1.png   真实实拍空白活页底纸（左装订·1200×1200）
    spiral_real_right1.png  真实实拍空白活页底纸（右装订·1200×1200）
    spiral_real_left2.png   真实实拍空白活页底纸（左装订2·1200×1200）
    desk_scene_1~4.png      真实实拍宿舍桌面活页本全场景底纸（4套·1600×900）
    a4_real_1~2.png         真实实拍单张竖版 A4 白纸底纸（2套·1240×1754）

assets/
  app_icon.ico             Windows 多尺寸桌面图标

dist/
  手写数学渲染器_v30.exe    v30 纯渲染器单文件绿色版（集成 MakeMeAHanzi 真笔画手写体 + Augraphy MIT 实拍镜头光学）
  AI解题手写自动化_v16.exe  独立 AI 自动解题 + 手写渲染一体化程序 v16.0（支持 PDF/Word .doc/.docx 与习题节号自动查题）

build_exe.py               纯渲染器 PyInstaller 打包脚本
build_ai_exe.py            AI 解题手写自动化程序 PyInstaller 打包脚本

scripts/
  clean_single_page_templates.py 裁剪清理线圈本与桌面活页本为纯净单页（移除旁页字迹）
  verify_v23.py                  v23 综合验收：纯净单页线圈/桌面/信纸全底纸出图验收
  verify_v22.py             v22 综合验收：实拍真值同句 200% 直比 + DARK_RATIO/SHARP_RATIO 校验
  verify_v21.py             v21 综合验收：稳健自然手写体与新实拍图 200% 直比 + 单笔一致度
  verify_v20.py             v20 综合验收：人手力度动态跨度 + 单笔一致度 + 与实拍图 200% 直比
  verify_v19.py             v19 综合验收：7类字符同笔墨度/粗细一致度 + 与实拍图同题 200% 直比
  verify_v18.py             v18 综合验收：SHARP_RATIO/ink_L_p05 光学取证对比 + 4套底纸定稿 + 200% 对比图
  verify_v17.py             v17 综合验收：实拍红线信纸 + 同一支笔指标 + 4 页定稿 + 2.0× 放大图
  verify_v16.py             v16 综合验收：单人均匀度与自然倾斜 + 同一支笔指标 + 3 页 A4 定稿 + 2.0× 放大图
  build_a4_templates.py          生成 2 套 1240×1754 实拍单张 A4 白纸底纸
  build_desk_templates.py        从实拍桌面照片提取 4 套 1600×900 空白全场景底纸
  build_real_paper_templates.py  从实拍照片提取无字空白活页底纸模板
  verify_v16.py             v16 综合验收：8 类字符同一支笔量化校准 + 3 页 A4 定稿 + 2.0× 放大图
  verify_v14.py             v14 综合验收：实拍桌面 3D 透视 + 光学/笔画量化指标 + 6 页定稿 + 2.0× 放大图
  verify_v13.py             v13 综合验收：真实实拍底纸 + 光学/笔画量化指标 + 4 页定稿 + 2.0× 放大图
  verify_v12.py             v12 综合验收：空白活页本 + 2D 分式/极限/分段大括号 + 2.0× 放大图
  verify_v11.py             v11 综合验收：∫/Σ 池指标 + 回归测试 + 三页定稿 + 2.5× 放大图
  render_v9.py              渲染三页 → PNG + PDF（改 SRC/OUT 两个路径就能跑）
  measure_ink.py            量 ∫ 与汉字的墨色分布（peak/mean/p50/solid/edge）
  t_variants.py             出一排 30 个 ∫ 看个体差异，同时统计浓度离散度
  crop_ink.py               裁页面某几行放大 2 倍，肉眼验收墨色
  scan_int_ink.py           扫 (k, gamma, peak) 找最贴合汉字的组合

samples/
  v9_第1~3页.png            成品
  v9_实拍纸定稿.pdf         成品 PDF（300dpi）
  整齐度对比.png            v8（∫ 全同模）vs v10（∫ 各不相同），上下四分栏
  浓度对比_v8_v9.png        ∫ 墨色改前改后
  t_variants.png            30 个 ∫ 变体一览
  t_font_int.png            各字体 ∫ 字形对比（三个 tofu 方块已标出）
  公式版_源文本.txt         渲染用的输入文本
```

---

## 四、三行跑起来

```python
import sys
sys.path.insert(0, r"...\src")
from handwrite_local import render_pages

text = open("samples/公式版_源文本.txt", encoding="utf-8").read()
pages = render_pages(text, realism=1.0, seed=20261208, paper="spiral_blank", layout="natural")
for i, png_bytes in enumerate(pages):
    open(f"out_{i+1}.png", "wb").write(png_bytes)   # 注意：返回的是 PNG bytes，不是 PIL Image
```

`paper` 取值：`'spiral_blank'` 空白活页线圈本（推荐默认）/ `'line_green'` 绿线本 / `'line_red'` 米黄红线纸 / `'auto'` 绿红交替。
`layout` 取值：`'natural'`（2D 竖式公式 + 智能双栏排版）/ `'single'`（传统逐行横线模式）。

或者直接跑现成脚本（路径全部相对脚本自身，不需要改）：

```
python scripts/verify_v12.py    # 一键出 v12 空白活页本定稿 PNG + PDF + 局部放大图
python scripts/verify_v11.py    # v11 量化指标 + 横线本回归测试
python scripts/render_v9.py     # 出三页横线本 PNG + PDF 到 out/
python scripts/measure_ink.py   # 量墨色，打印四项指标
python scripts/t_variants.py    # 出 30 个 ∫ 变体图 + 浓度离散度
python scripts/crop_ink.py      # 裁页面几行放大 2 倍，肉眼验收
```

### 独立 EXE 版（免安装直接运行）

已打包单文件便携版 `dist/手写数学渲染器_v12.exe`（约 126 MB，内嵌全部字体、实拍纸底图、示例文本与依赖库），拷贝到任意 Windows 电脑即可双击使用：

- **双击启动桌面端 GUI**：支持导入 `.txt`/`.md`、一键加载内置示例、快捷插入 `lim(x→0)` / `d/dx` / `π/2` / `f(x)={...}` / `∫₀^(π/2)` / `√(...)` 等数学符号、切换空白活页线圈本或绿/红横线纸、切换自然作业排版/单栏模式、调节手写真实度与随机种子、实时翻页预览、导出 PNG 与 300dpi PDF。
- **命令行模式**：
  ```powershell
  # 批量无界面渲染（v12 空白活页本 + 2D 公式自然排版）
  .\dist\手写数学渲染器_v12.exe --input samples\公式版_源文本.txt --output out_cli --paper spiral_blank --layout natural --seed 20261208

  # 环境与渲染自检（输出 JSON 报告）
  .\dist\手写数学渲染器_v12.exe --self-test --self-test-out selftest.json
  ```
- **重新打包 EXE**：
  ```powershell
  python build_exe.py
  ```

### 环境自检

同一 Python + Pillow 版本下，`paper='spiral_blank', layout='natural', realism=1.0, seed=20261208` 的 v12 两页定稿输出应当是确定的。
在本机实测的 v12 MD5 前 10 位：

```
第1页 3e86ebdaf6
第2页 46af4958bb
```

对不上先别急着改代码，**按这个顺序查**（这是打包时踩过的真实坑）：

1. **`src/fonts/` 里的六个字体是不是都在**。`FONT_ACCENT` 会随机抽 MaShanZheng
   或 LongCang 做同字异形，少一个字体不会报错，只会静默 fallback 到默认字体——
   输出看着正常，哈希全变。我第一次打包就漏了 LongCang，三页 md5 全对不上。
2. Pillow / numpy / scipy / OpenCV 版本不同，抗锯齿结果可能差几级灰度。
3. Windows 与 Linux 的字体栅格化路径不同，也可能有细微差异。

第 2、3 种情况不影响观感，只要 `measure_ink.py` 的四项指标还落在验收区间里就行。

---

## 五、当前状态

### 已经解决的（不要再改回去）

| 问题 | 状态 |
|---|---|
| 官网引擎吞掉 ∫ √ π ∞ Σ | 改本地渲染，符号取字体原生字形 + 距离场重描 |
| 积分号粗细不匀（2~9px 跳变） | 绝对宽度基准 R0 + 距离场域内 INTER_AREA 缩小 |
| 积分号颜色比汉字深一档 | 峰值/中位/实心度/过渡带四项逐像素对齐（详见技术文档 §4） |
| 积分号太细、边缘发虚 | thick=1.38 让有效墨迹宽 2.14→2.66px，配 σ=0.55 平滑 |
| 积分号太整齐（十几个一个模子） | 三字形池 + 逐次笔压曲线 + 按最终像素倒推的几何变形 |
| √ 只有斜钩没有顶横 | 完全手绘，四点分段 + 端点抖动衰减保尖角 |
| 句号被抬到字腰变成「°」 | 非汉字改基线对齐（`oy = -(bb[3]-bb[1])`） |
| `e^(x²)` 渲染成 `e(x²)`、`e^t` 变 `et` | 加 `'u'` token 做多字符上标括号匹配 |
| 行末涂改变成孤立圆圈 | 行末 2.2 字保护 + 圆圈权重降到 8%（`weights=[54, 28, 8, 10]`） |
| ∫ / \| 上下限与本体偏挤 | 按旋转后实际墨迹右边缘 + 离屏紧致 bbox 动态让位，并返回实际推进宽度 |
| 个别 ∫ 峰值偏低（~0.88） | 横向缩放进距离场域 + `σ=0.40` + `INT_ALPHA` 校准，实测全样本峰值 ≥ 0.933（均值 0.997~0.998） |
| Σ 太整齐无个体差异 | `SIG_POOL` 三字形池（Nanum `Σ` / Kalam `∑` / PatrickHand `∑`）+ `_sig_press` + 温和几何变形 |
| √ 顶横硬编码盖不满长被开方数 | 递归 `_tokenize_line` 识别 `√(...)`/`√x` + 动态测宽顶横 + 含上标自动抬高 + 4× 超采样圆笔 |
| 首字符为 `∫`/`\|`/`Σ` 时 `UnboundLocalError` | 修正 `seen_ch` 判空条件不再依赖裸变量 `ch` |

### 已知残留（v11 已全部解决）

v10 交接时列出的 4 项已知残留均已在 v11 完成修复并通过量化与 2.5× 放大图双步验收。

---

## 六、想改什么，动哪里

全部可调常量集中在 `handwrite_local.py` 第 60~130 行，改完直接重跑，不需要动算法。

| 想改 | 改这个 | 当前值 |
|---|---|---|
| ∫ / Σ 墨色深浅 | `INT_ALPHA['gamma']` | 1.72（调大更淡） |
| ∫ / Σ 边缘软硬 | `INT_ALPHA['k']` | 4.32（调大更软更淡） |
| ∫ 粗细 | `INT_POOL` 里各字体的 thick | 1.37 / 0.93 / 1.18 |
| Σ 粗细 | `SIG_POOL` 里各字体的 thick | 1.12 / 1.17 / 1.12 |
| ∫ 大小 | `INT_H_RATIO` | 1.56 |
| ∫ 各字体的出镜率 | `INT_POOL` 第 4 个权重 | 0.34 / 0.40 / 0.26 |
| Σ 各字体的出镜率 | `SIG_POOL` 第 5 个权重 | 0.40 / 0.35 / 0.25 |
| ∫ 上下限字号 | `LIMIT_RATIO` | 0.88 |
| 墨色基色 | `INK_BASE` | (32, 36, 44) |
| 整体「手写感」强弱 | `render_pages(realism=)` | 1.0（0 = 印刷体） |
| 涂改频率 | `render_pages` 里 `0.010 * realism` | 0.010 |

---

## 七、改完必须做的两步验收

**第一步：量。** 跑 `python scripts/measure_ink.py`，看 ∫ 的四项指标是否还咬得住汉字：

```
目标（汉字）  peak=1.000  mean=0.452  p50=0.436  solid=9.5%  edge=50.0%
达标（∫）     peak≥0.98   mean 0.46~0.50  p50 0.45~0.48  solid 9~12%  edge 46~52%
```

**第二步：看。** 跑 `python scripts/crop_ink.py` 出放大图，肉眼确认：
∫ 与同行汉字浓淡一致、没有颗粒状毛边、没有局部淡斑、不断笔。

任何参数改动如果只做第二步不做第一步，很容易「看起来还行」但实际偏了一档——
这个项目最深的坑就在这里，详见技术文档 §7。
