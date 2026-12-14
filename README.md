# 高数手写渲染（gaoshu-handwrite-render）

把数学解答（或直接把作业清单交给 AI）渲染成**像真人用中性笔写在实拍信纸/作业本上再拍照**的手写作业图片与 PDF。

> 📦 **直接下载安装包（免安装 Python）**：请前往右侧 **[Releases](../../releases)** 下载 `高数手写渲染_v16.zip`，解压后双击 `.exe` 即可使用（内含 `AI解题手写自动化_v16.exe`、`手写数学渲染器_v30.exe` 及使用说明）。

---

## 源码更新 · 连写、笔压与涂改

本次改动在 main 分支源码中。上方 v16 安装包仍是旧版。运行 `python src/app_gui.py`，选择 ZX 笔迹即可试用。

**使用自己的纸张**　两个程序都支持「导入纸张」。选择本地 PNG 或 JPG 空白纸照片后，程序会切换到自定义纸张，并尝试识别横线。清除后恢复普通 A4 白纸。

命令行示例

```powershell
python src/app_gui.py --input "解答.txt" --output "out" --paper custom_paper --custom-paper "纸张.jpg" --font-style zx --scribble auto
```

- 连写时相邻字母共享倾角和字高，笔画转折加重、末端提轻。双栏推导按小题缩进，支持三位数题号。
- 自动涂改优先选择正负号、系数、指数、三角函数和微分项。每页最多两处，缺少合适位置或空间不足时跳过。选择「关闭」可保留干净稿。
- 修正了部分积分微分项、绝对值和极限箭头被误排进分式的问题。

## 核心特性

- **AI 解题手写自动化 v16（`src/ai_solver_gui.py`）**
  - 支持 DeepSeek、通义千问（含 Qwen-VL 识图）、智谱 GLM（含 GLM-4V 识图）、OpenAI 兼容接口与 Google Gemini；
  - **本地教材库自动翻书查题**：原生支持导入 **PDF**、**Word（`.doc`/`.docx`）单文件或文件夹**（调用本机 WPS/Word 无损转 PDF）以及拍照图库文件夹，支持**按习题节号（如 `习题4-3`）**或**印刷页码（如 `P180`）**自动定位，含页码偏移校对、PDF 损坏/错书检测与作业纸条图片 OCR。
- **超逼真手写渲染引擎 v30（`src/handwrite_local.py`）**
  - 集成 **`skishore/makemeahanzi`**（9,574 汉字逐笔轨迹骨架，`stroke_pen` 真笔画手写体）与 **`sparkfish/augraphy`**（MIT 镜头景深、墨水滑移、墨斑、柔和反光与低光噪点）；
  - 内置 `zx` 专属笔迹（男生高数风）、清松手写、悠哉硬笔等多套手写字体与实拍信纸红线信纸、A4 白纸、活页本等实拍纸张，支持每页 1~2 处自然涂改修正。

> 🔒 **隐私与安全**：API Key 仅保存在本机 `%APPDATA%\HandwriteAISolver\config.json`，不会写入源码、仓库或打包程序。

---

## 详细使用说明

请直接查看 [使用说明.md](使用说明.md)（包含 API Key 配置、本地教材库翻书解题、页码偏移校对、公式书写速查及常见问题）。

### 源码运行（Python 3.11+）

```bash
pip install pillow numpy scipy scikit-image opencv-python pymupdf
python src/ai_solver_gui.py   # 启动 AI 解题手写自动化 v16
python src/app_gui.py         # 启动纯手写渲染器 v30
```

### 公式书写格式速查

| 想写 | 输入 |
|---|---|
| 定积分 | `∫₀¹ x² dx`、`∫_(−1)² f(x) dx`、`∫₀^(π/2) sin x dx` |
| 极限 | `lim(x→0) sin x / x` |
| 分式 / 根号 | `1/2`、`(x+1)/(x−1)`、`√(1+x²)` |
| 上标 / 代入上下限 | `x²`、`e^(x²)`、`x^(3/2)`、`(x³/3)|₀¹` |
| 分段函数 | `f(x)={x, 0≤x≤π/2; sin x, π/2<x≤π}` |
