"""本地手写稿渲染器 v10 · 实拍纸 + 真实笔迹感

纸张：**官网实拍纸**（paper_src/ 下从 autohanding 拉的整页实拍图，带书脊、桌面、光照、透视）
      横线由颜色检测 + 周期拟合得到，文字逐行压在真实横线上，天然跟着拍摄倾斜
汉字：official_recon（官网字体，笔画带压感）
ASCII/标点/数学符号：NanumPenScript（真人圆珠笔手写字库，原生含 ∫ ∑ √ ∞ π ∂ ≤ ≥ → ∈）
符号：∫ Σ 取手写字库原生字形，走「骨架 + 符号距离场 + 笔压重描」重建粗细，
      不再直接贴字形（v7 及以前的手绘 S 曲线拼接感重，已废弃）。
      ∫ 从三个字体的原生 ∫ 里随机抽（Nanum / Kalam / PatrickHand），
      配逐次随机的笔压曲线 + 弓形/梯形几何变形 → 每页十几个 ∫ 各不相同。
      ∫ 的墨色（峰值/中位/实心度/过渡带）逐像素对齐汉字，放大看是同一支笔。
笔迹：逐字字号/旋转/基线抖动、墨色浓淡、随机涂改（划杠/涂黑/圈划/打叉）

用法：
    from handwrite_local import render_pages
    pages = render_pages(text, realism=1.0, paper='line_green')

依赖：Pillow、numpy、scipy、scikit-image、opencv-python
"""
import contextlib
import gzip
import io
import json
import math
import os
import random
import struct
import sys
import threading

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
    BASE = sys._MEIPASS
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
FONTS_DIR = os.path.join(BASE, 'fonts')
PAPER_SRC = os.path.join(BASE, 'paper_src')
DATA_DIR = os.path.join(BASE, 'data')
HANZI_MEDIANS_GZ = os.path.join(DATA_DIR, 'hanzi_medians.json.gz')

try:
    from third_party.augraphy_lite.augmentations.depthsimulatedblur import DepthSimulatedBlur as _AugDepthBlur
    from third_party.augraphy_lite.augmentations.inkshifter import InkShifter as _AugInkShifter
    from third_party.augraphy_lite.augmentations.inkmottling import InkMottling as _AugInkMottling
    from third_party.augraphy_lite.augmentations.reflectedlight import ReflectedLight as _AugReflectedLight
    from third_party.augraphy_lite.augmentations.lowlightnoise import LowLightNoise as _AugLowLightNoise
    _AUGRAPHY_OK = True
    _AUGRAPHY_ERR = None
except Exception as _e_aug:
    _AUGRAPHY_OK = False
    _AUGRAPHY_ERR = str(_e_aug)

_HANZI_MEDIANS_CACHE = None


def _load_hanzi_medians():
    """懒加载并缓存 MakeMeAHanzi 9,574 汉字逐笔 medians 轨迹。"""
    global _HANZI_MEDIANS_CACHE
    if _HANZI_MEDIANS_CACHE is not None:
        return _HANZI_MEDIANS_CACHE
    if not os.path.isfile(HANZI_MEDIANS_GZ):
        _HANZI_MEDIANS_CACHE = {}
        return _HANZI_MEDIANS_CACHE
    try:
        with gzip.open(HANZI_MEDIANS_GZ, 'rb') as gz:
            _HANZI_MEDIANS_CACHE = json.loads(gz.read().decode('utf-8'))
    except Exception:
        _HANZI_MEDIANS_CACHE = {}
    return _HANZI_MEDIANS_CACHE

# 实拍纸规格：原图坐标下的横线参数（period/phi 由检测拟合），x0/x1/y0/y1 是纸面占比
PAPER_SPECS = {
    'line_green': {      # 线圈笔记本，绿横线（范本同款）
        'file': 'line_green.png',
        'period': 45.508, 'phi': 146.8, 'k': 0.0,
        'x0': 0.104, 'x1': 0.912, 'y0': 0.085, 'y1': 0.895,
        'fs_ratio': 0.60,
    },
    'line_red': {        # 米黄纸，红横线，右下角带「共 页 第 页」印刷页脚
        'file': 'line_red.png',
        'period': 57.523, 'phi': 885.2 - 57.523 * 16, 'k': 0.010,
        'x0': 0.082, 'x1': 0.916, 'y0': 0.075, 'y1': 0.912,
        'fs_ratio': 0.63,
    },
    'a4_photo': {        # 单张竖版实拍 A4 白纸（1240×1754）
        'file': None,
        'fs': 30,
    },
    'desk_photo': {      # v14 实拍宿舍桌面活页本全场景（1600×900 3D 透视投影 + 景深 + 实拍光照）
        'file': None,
        'fs': 32,
    },
    'spiral_blank': {    # 空白活页线圈本（v13 真实实拍底纸 1200×1200）
        'file': None,
        'x0_left': 0.236, 'x1_left': 0.940,
        'x0_right': 0.088, 'x1_right': 0.720,
        'y0': 0.036, 'y1': 0.962,
        'fs': 28,
    },
    'custom_paper': {    # 用户自定义本地纸张图片（自动检测书写区与横线）
        'file': None,
        'fs': 34,
    },
}
A4_W, A4_H = 1240, 1754
A4_REAL_TEMPLATES = ['a4_real_1.png', 'a4_real_2.png']
DESK_W, DESK_H = 1200, 960
DESK_SCENE_TEMPLATES = [
    {
        'file': 'desk_scene_1.png',
        'paper_poly': [(0.068, 0.020), (0.630, 0.015), (0.809, 0.992), (0.028, 0.996)],
        'write_quad': [(0.095, 0.036), (0.605, 0.034), (0.774, 0.968), (0.060, 0.972)],
        'log_w': 840, 'log_h': 1120,
    },
    {
        'file': 'desk_scene_2.png',
        'paper_poly': [(0.039, 0.056), (0.867, 0.044), (0.944, 1.000), (0.000, 1.000)],
        'write_quad': [(0.077, 0.078), (0.840, 0.064), (0.913, 0.955), (0.031, 0.968)],
        'log_w': 1040, 'log_h': 880,
    },
    {
        'file': 'desk_scene_3.png',
        'paper_poly': [(0.077, 0.000), (0.841, 0.000), (0.960, 0.978), (0.001, 0.988)],
        'write_quad': [(0.113, 0.024), (0.817, 0.022), (0.928, 0.948), (0.044, 0.958)],
        'log_w': 1000, 'log_h': 900,
    },
    {
        'file': 'desk_scene_4.png',
        'paper_poly': [(0.056, 0.000), (0.853, 0.000), (0.935, 0.916), (0.005, 0.940)],
        'write_quad': [(0.085, 0.022), (0.829, 0.022), (0.906, 0.892), (0.039, 0.905)],
        'log_w': 1080, 'log_h': 820,
    },
]
SPIRAL_W, SPIRAL_H = 1000, 1240
SPIRAL_REAL_TEMPLATES = [
    {
        'file': 'spiral_real_left1.png',
        'side': 'left',
        'x0_top': 0.145, 'x0_bot': 0.115,
        'x1_top': 0.955, 'x1_bot': 0.955,
        'y0': 0.032, 'y1': 0.962,
        'page_tilt': -0.004,
        'poly': [(0.110, 0.0), (1.000, 0.0), (1.000, 1.0), (0.080, 1.0)],
    },
    {
        'file': 'spiral_real_right1.png',
        'side': 'right',
        'x0_top': 0.060, 'x0_bot': 0.045,
        'x1_top': 0.865, 'x1_bot': 0.900,
        'y0': 0.028, 'y1': 0.962,
        'page_tilt': -0.014,
        'poly': [(0.020, 0.0), (0.885, 0.0), (0.925, 1.0), (0.000, 1.0)],
    },
    {
        'file': 'spiral_real_left2.png',
        'side': 'left',
        'x0_top': 0.170, 'x0_bot': 0.115,
        'x1_top': 0.955, 'x1_bot': 0.960,
        'y0': 0.028, 'y1': 0.962,
        'page_tilt': 0.004,
        'poly': [(0.135, 0.0), (1.000, 0.0), (1.000, 1.0), (0.085, 1.0)],
    },
]
PAPER_ORDER = ['line_green', 'line_red']
TARGET_W = 1240          # 统一输出宽度（两种横线纸宽高比一致，缩放后同尺寸）

# 汉字主线：官网重建字体，笔画带压感（粗细变化），最接近真人手写
FONT_MAIN = os.path.join(FONTS_DIR, 'official_recon.ttf')
# 数学符号/数字/拉丁：NanumPenScript 是真人圆珠笔手写字库，原生含 ∫ ∑ √ ∞ π ∂ ≤ ≥ → ∈
# 及全 ASCII。积分号直接取字形而不是手绘——同一支笔画的字，粗细天生一致。
FONT_SYM = os.path.join(FONTS_DIR, 'NanumPenScript_400Regular.ttf')
# ASCII/拉丁字母：同上（比例宽度正常；official_recon 全角等宽会把字距炸开）
FONT_LATIN = FONT_SYM
# 备选汉字手写体，少量切换制造同字异形
FONT_ACCENT = [
    os.path.join(FONTS_DIR, 'official_recon.ttf'),
    os.path.join(FONTS_DIR, 'MaShanZheng_400Regular.ttf'),
    os.path.join(FONTS_DIR, 'LongCang_400Regular.ttf'),
]
FONT_LONG_CANG = os.path.join(FONTS_DIR, 'LongCang_400Regular.ttf')
FONT_JASON2 = os.path.join(FONTS_DIR, 'JasonHandwriting2-Regular.ttf')
FONT_JASON5P = os.path.join(FONTS_DIR, 'JasonHandwriting5p-Regular.ttf')
FONT_YOZAI = os.path.join(FONTS_DIR, 'Yozai-Regular.ttf')
# 数学符号与上下限全部走同一手写字体，保证笔画粗细、倾角、墨色一致
FONT_MATH = FONT_SYM
# 上下限专属：PatrickHand —— 数字/字母笔画宽度最均匀（23px 下 0=2.13 1=2.21 2=2.36），
# 且自带 π，不会出现「数字细、希腊字母粗」的拼接感；再叠一层 bold 补到正文墨量
FONT_LIMIT = os.path.join(FONTS_DIR, 'PatrickHand_400Regular.ttf')
# 大学生手写中性笔主线（Kalam：更贴近 0.5mm 黑色中性笔写的数字/拉丁字母）
# 注意：Kalam 的 ∴ ∵ ∈ ′ → 是豆腐块，这几个字符走 NanumPenScript。
FONT_MATH_SCRIPT = os.path.join(FONTS_DIR, 'Kalam_400Regular.ttf')
_KALAM_FALLBACK = set('∴∵∈′→ξαβ·…')
_CJK_PUNCT = set('（）：；，。、？！《》【】“”‘’')
# 官网字体里草写会误读的个别汉字，改用笔形清楚的中文字体（NanumPen 的汉字是韩式写法，不能用于此）
FONT_CJK_ALT = os.path.join(FONTS_DIR, 'MaShanZheng_400Regular.ttf')
# official_recon 的标点全是「缩小版、悬在字腰」：实测「。」y=-12 h=12（应坐在基线上）、
# 「？」h=9（正常 21）、「：」h=17（正常 12→偏小）。这几个最刺眼，换 MaShanZheng
# 的标准标点位置（「。」y=-7 h=7 正好坐在基线，「？」h=21）。
# 「，、；」两字体只差 1px，不动。
CJK_OVERRIDE = {'即': FONT_CJK_ALT, '巳': FONT_CJK_ALT, '曰': FONT_CJK_ALT,
                '。': FONT_CJK_ALT, '？': FONT_CJK_ALT, '：': FONT_CJK_ALT}
CJK_OVERRIDE_GEL = {'即': FONT_LONG_CANG, '巳': FONT_LONG_CANG, '曰': FONT_LONG_CANG}

# 0.5mm 黑色中性笔基色（实拍桌面环境光照下正片叠底落地 L_p10≈32, L_mean≈78）
INK_BASE_GEL = (26, 28, 32)

# ∫ 字形在 NanumPenScript 里的实测度量（字号 100 时 h=82、w=51、基线到顶 -71）
SYM_INT_H = 0.82          # 字形高 / em
SYM_INT_W = 0.51          # 字形宽 / em
SYM_SIG_H = 0.72
SYM_SIG_W = 0.66
INT_H_RATIO = 1.56        # 积分号目标高 / 正文字号
INT_H_RATIO_GEL = 1.74    # 中性笔高数笔记里的瘦高 ∫ 比例
SIG_H_RATIO = 1.06        # 求和号目标高 / 正文字号
LIMIT_RATIO = 0.88        # 上下限字号 / 正文字号（太小会细成一根线，在缩略图里看不见）

MATH_CHARS = set('∫√π∞→≤≥ξαβΣ')
# 上标/下标分开：上标抬高，下标压低，别混成一个位置
SUP = set('⁰¹²³⁴⁵⁶⁷⁸⁹ⁿˣʸᵗᵃᵇᶜᵏᵐᵉ⁺⁻ⁱʲᵈᶠᵍʰˡᵒᵖʳˢᵘᵛʷᶻ')
SUB = set('₀₁₂₃₄₅₆₇₈₉ₐₑₒₓₕₖₗₘₙₚₛₜᵢⱼᵣᵤᵥ₊₋')
SUBSUP = SUP | SUB
SUB_FALLBACK = set('₀')
# 官网字体里全部上下标数字都是空字形（¹ ² ₀ ₁ 全空），一律映射成普通数字缩小补
SUP_MAP = {'⁰': '0', '¹': '1', '²': '2', '³': '3', '⁴': '4',
           '⁵': '5', '⁶': '6', '⁷': '7', '⁸': '8', '⁹': '9', 'ⁿ': 'n',
           'ˣ': 'x', 'ʸ': 'y', 'ᵗ': 't', 'ᵃ': 'a', 'ᵇ': 'b', 'ᶜ': 'c', 'ᵏ': 'k', 'ᵐ': 'm', 'ᵉ': 'e',
           '⁺': '+', '⁻': '-', 'ⁱ': 'i', 'ʲ': 'j', 'ᵈ': 'd', 'ᶠ': 'f', 'ᵍ': 'g', 'ʰ': 'h',
           'ˡ': 'l', 'ᵒ': 'o', 'ᵖ': 'p', 'ʳ': 'r', 'ˢ': 's', 'ᵘ': 'u', 'ᵛ': 'v', 'ʷ': 'w', 'ᶻ': 'z'}
SUB_MAP = {'₀': '0', '₁': '1', '₂': '2', '₃': '3', '₄': '4',
           '₅': '5', '₆': '6', '₇': '7', '₈': '8', '₉': '9',
           'ₐ': 'a', 'ₑ': 'e', 'ₒ': 'o', 'ₓ': 'x', 'ₕ': 'h', 'ₖ': 'k', 'ₗ': 'l', 'ₘ': 'm', 'ₙ': 'n',
           'ₚ': 'p', 'ₛ': 's', 'ₜ': 't', 'ᵢ': 'i', 'ⱼ': 'j', 'ᵣ': 'r', 'ᵤ': 'u', 'ᵥ': 'v',
           '₊': '+', '₋': '-'}
# 不绘制的字符：LaTeX 式的 ^ 在真人手写里不存在，直接跳过
SKIP_CHARS = set('^')
_NO_LINE_HEAD = set('。，、；：？！）】》”’%．.,;:?!)]}')
# 涂改只落在「可能写错的推导字」上；题干/结构字一概不划，否则每条题号都带一道杠，太刻意
_NO_SCRIBBLE = set('解答证题答案解证明列求义理式')

# 积分号上下限解析表
_SUB2N = dict(SUB_MAP)
_SUP2N = dict(SUP_MAP)

PAGE_W, PAGE_H = 1240, 1754
MARGIN_L, MARGIN_T = 82, 74
MARGIN_R, MARGIN_B = 62, 70
RULE_COLOR = (214, 220, 228)
INK_BASE = (32, 36, 44)
RED_LINE = (212, 126, 126)

# 距离场重建符号（∫/Σ）的 alpha 映射参数，见 _pen_glyph_layer 末尾说明。
# k    = 过渡带宽度（单位 px，距离场单位），越大边缘越缓
# gamma= 中间调 gamma，只压半透明区，不动峰值
# peak = 峰值覆盖率（汉字实测 1.00，必须齐平，否则看起来是另一支淡笔）
INT_ALPHA = {'k': 4.32, 'gamma': 1.72, 'peak': 1.00,
             'top': 1.00, 'top_lo': 0.74, 'top_hi': 0.86}
INT_ALPHA_GEL = {'k': 2.35, 'gamma': 1.45, 'peak': 0.99,
                 'top': 0.35, 'top_lo': 0.65, 'top_hi': 0.86}
# ∫ 的字库字形半宽只有 1.2px（正文汉字单笔画约 2.7px），按原样重描会显得细一档、
# 边缘发虚。加粗 37% 让「有效墨迹宽」（alpha>0.5 的面积／骨架长）落到 2.7px，
# 与汉字齐平；过渡带同时留在 ±2.1px，半透明边缘的比例仍与字体抗锯齿一致。
INT_THICK = 1.37

# ── ∫ 字形池 ────────────────────────────────────────────────────────────
# 字库里只有一个 ∫，整页十几个就全是一个模子。本地三个字体各有一个真 ∫ 字形，
# 钩形、弯度、笔画天性完全不同：
#   NanumPenScript  细长、弯度大、上下钩收得很紧（偏文艺）
#   Kalam           粗壮、右倾、钩短而钝，最像课本笔记里的写法
#   PatrickHand     挺直、上下钩是小圆勾、等宽，像写得很快的学生
# 每个字形自带 ratio_h（字形高/em）和 thick（各自要加粗多少才能与正文同宽），
# 权重按「学生笔记里出现的概率」给。
INT_POOL = [
    (os.path.join(FONTS_DIR, 'NanumPenScript_400Regular.ttf'), 0.825, 1.37, 0.34),
    (os.path.join(FONTS_DIR, 'Kalam_400Regular.ttf'), 0.912, 0.93, 0.40),
    (os.path.join(FONTS_DIR, 'PatrickHand_400Regular.ttf'), 1.020, 1.18, 0.26),
]


def _pick_int_font(rng):
    """按权重抽一个 ∫ 字形。整页共用同一个抽样器，但每次调用都独立抽。"""
    r = rng.random()
    acc = 0.0
    for item in INT_POOL:
        acc += item[3]
        if r <= acc:
            return item[:3]
    return INT_POOL[0][:3]


# ── Σ 字形池 ────────────────────────────────────────────────────────────
# 注意：Kalam 的 U+03A3('Σ') 是豆腐块、PatrickHand 的 U+03A3 为空，
# 两者的真手写求和号都在 U+2211('∑')，而 NanumPenScript 的 'Σ' 形状最自然。
# 项格式：(字体路径, 实际绘制字符, 字形高/em, 各自校准后的 thick, 权重)
SIG_POOL = [
    (os.path.join(FONTS_DIR, 'NanumPenScript_400Regular.ttf'), 'Σ', 0.715, 1.12, 0.40),
    (os.path.join(FONTS_DIR, 'Kalam_400Regular.ttf'), '∑', 0.735, 1.17, 0.35),
    (os.path.join(FONTS_DIR, 'PatrickHand_400Regular.ttf'), '∑', 0.665, 1.12, 0.25),
]


def _pick_sig_font(rng):
    """按权重抽一个 Σ/∑ 字形。"""
    r = rng.random()
    acc = 0.0
    for item in SIG_POOL:
        acc += item[4]
        if r <= acc:
            return item[:4]
    return SIG_POOL[0][:4]

_FONT_CACHE = {}
_FONT_CMAP_CACHE = {}
_CUSTOM_PROFILE_CACHE = {}
_CJK_TL = threading.local()

CJK_FONT_STYLES = {
    'zx': ('zx 专属笔迹（男生高数·随性涂改）', [FONT_LONG_CANG, FONT_JASON5P, FONT_JASON2, FONT_MAIN]),
    'stroke_pen': ('真笔画手写体（MakeMeAHanzi·一笔一画）', [FONT_LONG_CANG, FONT_JASON2, FONT_MAIN]),
    'jason_note': ('清松手写·清秀笔记（原子笔·推荐）', [FONT_JASON2, FONT_YOZAI, FONT_MAIN]),
    'jason_xingkai': ('清松手写·行楷连笔', [FONT_JASON5P, FONT_JASON2, FONT_YOZAI, FONT_MAIN]),
    'yozai_pen': ('悠哉硬笔·全简体', [FONT_YOZAI, FONT_JASON2, FONT_MAIN]),
    'official_classic': ('经典压感体（原版）', [FONT_MAIN, FONT_YOZAI]),
}

_CJK_FONT_PROFILES = {
    FONT_MAIN: {
        'size_mul': 1.12, 'adv_mul': 0.80, 'alpha_gamma': 0.45,
        'target_h_ratio': 0.84, 'use_gel_override': True,
    },
    FONT_LONG_CANG: {
        'size_mul': 0.96, 'adv_mul': 0.84, 'alpha_gamma': 0.45,
        'target_h_ratio': 0.84, 'use_gel_override': False,
    },
    FONT_JASON2: {
        'size_mul': 1.04, 'adv_mul': 0.84, 'alpha_gamma': 0.85,
        'target_h_ratio': 0.86, 'use_gel_override': False,
    },
    FONT_JASON5P: {
        'size_mul': 1.08, 'adv_mul': 0.86, 'alpha_gamma': 0.85,
        'target_h_ratio': 0.86, 'use_gel_override': False,
    },
    FONT_YOZAI: {
        'size_mul': 1.02, 'adv_mul': 0.84, 'alpha_gamma': 0.88,
        'target_h_ratio': 0.85, 'use_gel_override': False,
    },
}


def _read_ttf_cmap(path):
    """纯 Python 解析 TTF/OTF/TTC cmap（format 4 与 format 12），杜绝缺字豆腐块。"""
    if path in _FONT_CMAP_CACHE:
        return _FONT_CMAP_CACHE[path]
    try:
        with open(path, 'rb') as f:
            data = f.read()
        if len(data) < 12:
            _FONT_CMAP_CACHE[path] = None
            return None
        sfnt_off = 0
        tag0 = data[:4]
        if tag0 == b'ttcf':
            if len(data) < 16:
                _FONT_CMAP_CACHE[path] = None
                return None
            sfnt_off = struct.unpack('>I', data[12:16])[0]
        elif tag0 not in (b'\x00\x01\x00\x00', b'OTTO', b'true'):
            _FONT_CMAP_CACHE[path] = None
            return None

        num_tables = struct.unpack('>H', data[sfnt_off + 4:sfnt_off + 6])[0]
        cmap_off = None
        for i in range(num_tables):
            t_off = sfnt_off + 12 + i * 16
            if t_off + 16 > len(data):
                break
            if data[t_off:t_off + 4] == b'cmap':
                cmap_off = struct.unpack('>I', data[t_off + 8:t_off + 12])[0]
                break
        if cmap_off is None or cmap_off + 4 > len(data):
            _FONT_CMAP_CACHE[path] = None
            return None

        num_sub = struct.unpack('>H', data[cmap_off + 2:cmap_off + 4])[0]
        subtables = []
        for i in range(num_sub):
            rec_off = cmap_off + 4 + i * 8
            if rec_off + 8 > len(data):
                break
            pid, eid, rel = struct.unpack('>HHI', data[rec_off:rec_off + 8])
            if pid in (0, 3):
                subtables.append((pid, eid, cmap_off + rel))

        cps = set()
        for _pid, _eid, off in subtables:
            if off + 4 > len(data):
                continue
            fmt = struct.unpack('>H', data[off:off + 2])[0]
            if fmt == 4 and off + 14 <= len(data):
                seg_count = struct.unpack('>H', data[off + 6:off + 8])[0] // 2
                end_pos = off + 14
                start_pos = end_pos + 2 * seg_count + 2
                delta_pos = start_pos + 2 * seg_count
                iro_pos = delta_pos + 2 * seg_count
                if iro_pos + 2 * seg_count > len(data):
                    continue
                for s_idx in range(seg_count):
                    ec = struct.unpack('>H', data[end_pos + 2 * s_idx:end_pos + 2 * s_idx + 2])[0]
                    sc = struct.unpack('>H', data[start_pos + 2 * s_idx:start_pos + 2 * s_idx + 2])[0]
                    if sc == 0xFFFF and ec == 0xFFFF:
                        break
                    delta = struct.unpack('>h', data[delta_pos + 2 * s_idx:delta_pos + 2 * s_idx + 2])[0]
                    iro = struct.unpack('>H', data[iro_pos + 2 * s_idx:iro_pos + 2 * s_idx + 2])[0]
                    if iro == 0:
                        for cp in range(sc, ec + 1):
                            if ((cp + delta) & 0xFFFF) != 0:
                                cps.add(cp)
                    else:
                        cur_iro = iro_pos + 2 * s_idx
                        for cp in range(sc, ec + 1):
                            g_addr = cur_iro + iro + 2 * (cp - sc)
                            if g_addr + 2 <= len(data):
                                gid = struct.unpack('>H', data[g_addr:g_addr + 2])[0]
                                if gid != 0 and ((gid + delta) & 0xFFFF) != 0:
                                    cps.add(cp)
            elif fmt == 12 and off + 16 <= len(data):
                n_grp = struct.unpack('>I', data[off + 12:off + 16])[0]
                grp_pos = off + 16
                for g_idx in range(n_grp):
                    g_off = grp_pos + g_idx * 12
                    if g_off + 12 > len(data):
                        break
                    sc, ec, sgid = struct.unpack('>III', data[g_off:g_off + 12])
                    ec_lim = min(ec, 0x10FFFF)
                    for cp in range(sc, ec_lim + 1):
                        if sgid + (cp - sc) != 0:
                            cps.add(cp)
        res = cps if cps else None
    except Exception:
        res = None
    _FONT_CMAP_CACHE[path] = res
    return res


def _font_has_char(path, ch):
    if not path or not os.path.isfile(path):
        return False
    cps = _read_ttf_cmap(path)
    if cps is None:
        return True
    return ord(ch) in cps


def _calibrate_custom_font(font_path):
    """自动测算用户导入自定义字体的字高与有效笔画粗细，对齐 0.5mm 中性笔基准。"""
    if font_path in _CUSTOM_PROFILE_CACHE:
        return _CUSTOM_PROFILE_CACHE[font_path]
    prof = {
        'size_mul': 1.04, 'adv_mul': 0.84, 'alpha_gamma': 0.85,
        'target_h_ratio': 0.86, 'use_gel_override': False,
    }
    try:
        f = ImageFont.truetype(font_path, 34)
        sample = [ch for ch in '的是解为数微' if _font_has_char(font_path, ch)] or ['的', '数']
        hs, sws = [], []
        for ch in sample:
            bb = f.getbbox(ch)
            if not bb:
                continue
            hs.append(max(1, bb[3] - bb[1]))
            gw, gh = max(4, bb[2] - bb[0] + 8), max(4, bb[3] - bb[1] + 8)
            im_t = Image.new('L', (gw, gh), 0)
            ImageDraw.Draw(im_t).text((4 - bb[0], 4 - bb[1]), ch, font=f, fill=255)
            if _PEN_OK:
                mask = _np.array(im_t) >= 128
                area = float(mask.sum())
                if area > 4:
                    er = _binary_erosion(mask)
                    perim = float(max(1, int(mask.sum()) - int(er.sum())))
                    sws.append(2.0 * area / perim)
        if hs:
            hs.sort()
            med_h = float(hs[len(hs) // 2])
            prof['size_mul'] = max(0.78, min(1.30, 30.0 / max(12.0, med_h)))
        if sws:
            sws.sort()
            sw50 = float(sws[len(sws) // 2])
            prof['alpha_gamma'] = max(0.42, min(1.65, (sw50 / 2.05) ** 1.25))
    except Exception:
        pass
    _CUSTOM_PROFILE_CACHE[font_path] = prof
    return prof


def _get_cjk_profile(font_path):
    if _is_zx_style():
        if font_path == FONT_LONG_CANG:
            return {'size_mul': 1.02, 'adv_mul': 0.80, 'alpha_gamma': 1.18, 'target_h_ratio': 0.84, 'use_gel_override': False}
        if font_path == FONT_JASON5P:
            return {'size_mul': 1.04, 'adv_mul': 0.82, 'alpha_gamma': 1.12, 'target_h_ratio': 0.84, 'use_gel_override': False}
        if font_path == FONT_MAIN:
            return {'size_mul': 1.08, 'adv_mul': 0.78, 'alpha_gamma': 0.72, 'target_h_ratio': 0.84, 'use_gel_override': False}
    if not font_path:
        return _CJK_FONT_PROFILES[FONT_MAIN]
    if font_path in _CJK_FONT_PROFILES:
        return _CJK_FONT_PROFILES[font_path]
    return _calibrate_custom_font(font_path)


def _get_cjk_ctx():
    ctx = getattr(_CJK_TL, 'ctx', None)
    if ctx is None:
        chain = [p for p in CJK_FONT_STYLES['zx'][1] if os.path.isfile(p)] or [FONT_MAIN]
        return {
            'style': 'zx', 'chain': chain, 'seen_cjk': {},
            'ink_physics': True, 'scribble_mode': 'auto', 'camera_fx': 'standard',
            'scribble_count': 0, 'lines_since_scribble': 0,
        }
    return ctx


def _is_zx_style():
    return _get_cjk_ctx().get('style') == 'zx'


def _effective_scribble_level():
    ctx = _get_cjk_ctx()
    sm = (ctx.get('scribble_mode') or 'auto').lower()
    if sm == 'off':
        return 0
    if sm == 'low':
        return 1
    if sm == 'high':
        return 2
    return 2 if ctx.get('style') in ('zx', 'stroke_pen') else 1


@contextlib.contextmanager
def _use_cjk_font_context(font_style='zx', custom_font=None, ink_physics=True, scribble_mode='auto', camera_fx='standard'):
    prev = getattr(_CJK_TL, 'ctx', None)
    style = font_style or 'zx'
    if style == 'custom' and custom_font and os.path.isfile(custom_font):
        chain = [custom_font, FONT_JASON2, FONT_YOZAI, FONT_MAIN]
    elif style in CJK_FONT_STYLES:
        chain = list(CJK_FONT_STYLES[style][1])
    else:
        chain = list(CJK_FONT_STYLES['zx'][1])
    chain = [p for p in chain if p and os.path.isfile(p)] or [FONT_MAIN]
    _CJK_TL.ctx = {
        'style': style,
        'chain': chain,
        'seen_cjk': {},
        'ink_physics': bool(ink_physics),
        'scribble_mode': scribble_mode or 'auto',
        'camera_fx': camera_fx or 'standard',
        'scribble_count': 0,
        'lines_since_scribble': 0,
    }
    try:
        yield
    finally:
        _CJK_TL.ctx = prev


def _resolve_cjk_font(ch, ctx=None):
    c = ctx or _get_cjk_ctx()
    for p in c['chain']:
        if _font_has_char(p, ch):
            return p
    return FONT_MAIN


def _font(path, size):
    key = (path, size)
    if key not in _FONT_CACHE:
        try:
            _FONT_CACHE[key] = ImageFont.truetype(path, size)
        except Exception:
            _FONT_CACHE[key] = ImageFont.truetype(FONT_MAIN, size)
    return _FONT_CACHE[key]


def _is_cjk(ch):
    """只认 CJK 统一表意文字为汉字；标点、全角符号、拉丁一律走龙藏体。"""
    return 0x4E00 <= ord(ch) <= 0x9FFF


_SLIM_GEL_CHARS = set('liscontuedfr')


_GLYPH_FALLBACK_CACHE = {}


def _ensure_glyph_font(fp, ch):
    """确保所选字体确实包含 ch 字形；若缺失则按序回退到其它内置手写字体，杜绝豆腐块。"""
    if not ch or ch in (' ', '\u3000', '\n', '\r', '\t') or ch in SKIP_CHARS:
        return fp
    # 上下标映射字符实际用映射后的普通字符绘制
    probe = SUP_MAP.get(ch) or SUB_MAP.get(ch) or ch
    key = (fp, probe)
    if key in _GLYPH_FALLBACK_CACHE:
        return _GLYPH_FALLBACK_CACHE[key]
    if fp and _font_has_char(fp, probe):
        _GLYPH_FALLBACK_CACHE[key] = fp
        return fp
    for cand in (FONT_SYM, FONT_MATH_SCRIPT, FONT_LIMIT, FONT_JASON2, FONT_YOZAI, FONT_MAIN):
        if cand and os.path.isfile(cand) and _font_has_char(cand, probe):
            _GLYPH_FALLBACK_CACHE[key] = cand
            return cand
    _GLYPH_FALLBACK_CACHE[key] = fp
    return fp


def _pick_font(ch, rng, size, gel_style=False):
    """单人手写一致性：汉字主用当前选定手写字库（支持 cmap 回退防豆腐块），拉丁/数字主用 Kalam。"""
    if gel_style:
        if ch in ('（', '）'):
            return _ensure_glyph_font(FONT_MATH_SCRIPT, ch)
        if ch in _KALAM_FALLBACK:
            return _ensure_glyph_font(FONT_SYM, ch)
        if ch in _CJK_PUNCT:
            return _ensure_glyph_font(FONT_SYM, ch)
        if _is_cjk(ch):
            ctx = _get_cjk_ctx()
            main_p = ctx['chain'][0] if ctx['chain'] else FONT_MAIN
            if _get_cjk_profile(main_p).get('use_gel_override') and ch in CJK_OVERRIDE_GEL:
                return CJK_OVERRIDE_GEL[ch]
            return _resolve_cjk_font(ch, ctx)
        if ch in SUB_FALLBACK:
            return _ensure_glyph_font(FONT_SYM if _is_zx_style() else FONT_MATH_SCRIPT, ch)
        if ord(ch) < 128 or ch in MATH_CHARS or ch in SUBSUP or ch in '−±×÷≤≥∞π√∫∑':
            return _ensure_glyph_font(FONT_SYM if _is_zx_style() else FONT_MATH_SCRIPT, ch)
        return _ensure_glyph_font(FONT_SYM, ch)
    if ch in MATH_CHARS or ch in SUBSUP:
        return _ensure_glyph_font(FONT_MATH, ch)
    if ch in SUB_FALLBACK:
        return _ensure_glyph_font(FONT_MAIN, ch)
    if ch in CJK_OVERRIDE:
        return CJK_OVERRIDE[ch]
    if _is_cjk(ch):
        ctx = _get_cjk_ctx()
        return _resolve_cjk_font(ch, ctx)
    return _ensure_glyph_font(FONT_LATIN, ch)


# 手绘中性笔基元字符集（告别千篇一律的字体复制）
_GEL_HAND_WIDTHS = {
    'x': 0.50, '=': 0.66, '+': 0.66, '-': 0.58, '−': 0.58, '–': 0.58,
    '<': 0.56, '>': 0.56, '≤': 0.62, '≥': 0.62, '→': 0.72,
    '∴': 0.64, '∵': 0.64,
    '(': 0.34, ')': 0.34, '（': 0.34, '）': 0.34,
    '[': 0.36, ']': 0.36, '{': 0.40, '}': 0.40,
    '.': 0.22, ',': 0.28, '。': 0.34, '，': 0.36, ':': 0.28, '：': 0.36, '·': 0.30,
}


def _char_w(ch, font, size, gel_style=False):
    if gel_style:
        if ch in SKIP_CHARS:
            return size * 0.02
        if _is_zx_style() and ch in _NOTE_PATHS:
            return size * _NOTE_PATHS[ch][0]
        if ch in _GEL_HAND_WIDTHS:
            return size * _GEL_HAND_WIDTHS[ch]
        if ch in SUBSUP:
            s2 = max(10, int(size * 0.64))
            g2 = SUP_MAP.get(ch) or SUB_MAP.get(ch) or ch
            f2 = _font(FONT_SYM if g2 in _KALAM_FALLBACK else FONT_MATH_SCRIPT, s2)
            return max(f2.getlength(g2) * 0.96, s2 * 0.28)
        if ch in SUB_FALLBACK:
            return size * 0.44
        if ch == ' ':
            return size * 0.28
        if ch == '\u3000':
            return size * 0.80
        f = _font(font, size) if isinstance(font, str) else font
        w = f.getlength(ch)
        if _is_cjk(ch):
            # 汉字紧致排版，按各字库实测字宽系数自适应
            mul = _get_cjk_profile(font)['adv_mul'] if isinstance(font, str) else 0.84
            return max(w * mul, size * 0.66)
        if ch in _CJK_PUNCT:
            return max(w * 0.68, size * 0.34)
        return max(w * 0.96, size * 0.24)
    if ch in SKIP_CHARS:
        return size * 0.02
    if ch in SUBSUP:
        # 上下标实际只画 0.62~0.70 倍字号，但 advance 按全角算 → e 和 ⁰ 之间空出 8px，
        # 视觉上变成「e °」两个独立符号。按缩小后的真实宽度给。
        s2 = max(9, int(size * 0.66))
        g2 = SUP_MAP.get(ch) or SUB_MAP.get(ch) or ch
        return _font(FONT_LATIN, s2).getlength(g2) * 1.02
    if ch in SUB_FALLBACK:
        return size * 0.48
    # official_recon 全角等宽且部分标点空字形，非汉字必须用龙藏体量真实宽度
    if not _is_cjk(ch) and ch not in MATH_CHARS and ch not in SUBSUP:
        font = _font(FONT_LATIN, size)
    elif isinstance(font, str):
        font = _font(font, size)
    w = font.getlength(ch)
    if ch in MATH_CHARS:
        w = min(w, size * 0.72)
        if w <= 0:
            w = size * 0.55
    elif ch in SUBSUP:
        w = min(w, size * 0.34)
    return max(w, size * 0.28)


def _shear_rgba(layer, shear):
    """对 RGBA 图层施加自然右倾斜切（正值顶部向右倾，底部锚定不偏移）。"""
    if abs(shear) < 1e-3:
        return layer, 0.0
    w, h = layer.size
    extra = int(math.ceil(abs(shear) * h))
    new_w = w + extra
    c = -shear * h if shear > 0 else 0.0
    out = layer.transform(
        (new_w, h),
        Image.Transform.AFFINE,
        (1.0, shear, c, 0.0, 1.0, 0.0),
        resample=Image.BICUBIC,
    )
    return out, (0.0 if shear > 0 else float(extra))


def _inline_char_w(ch, font, size):
    """按实际传入字体（如 FONT_LIMIT）精确测量上下限字符宽度。"""
    if ch in SKIP_CHARS:
        return size * 0.02
    if ch in SUP_MAP or ch in SUB_MAP:
        s2 = max(8, int(size * 0.78))
        g2 = SUP_MAP.get(ch) or SUB_MAP.get(ch) or ch
        f2 = _font(FONT_LIMIT, s2)
        return max(f2.getlength(g2), s2 * 0.24)
    if isinstance(font, str):
        font = _font(font, size)
    return max(font.getlength(ch), size * 0.24)


# ---------------------------------------------------------------- 积分号手绘
# 真人手写 ∫ 的骨架：顶钩在右上（起笔顿点）→ 大弧左弯 → 中段略斜下行
# → 底部大弧左弯 → 左下收笔（尖）。全程平滑无折角，靠 28% 顶弧 + 22% 底弧撑出 S 形。
# 关键点 (t: 0=顶 1=底, x_norm: 0~1 相对摆幅)
_INT_CURVE = [
    (0.0000, 0.97), (0.0350, 0.93), (0.0750, 0.85), (0.1200, 0.73),
    (0.1700, 0.58), (0.2200, 0.45), (0.2800, 0.34), (0.3500, 0.30),
    (0.4300, 0.31), (0.5100, 0.35), (0.5900, 0.40), (0.6700, 0.46),
    (0.7400, 0.51), (0.8000, 0.53), (0.8550, 0.48), (0.9000, 0.38),
    (0.9400, 0.26), (0.9700, 0.14), (1.0000, 0.03),
]


def _smooth(u):
    return u * u * (3.0 - 2.0 * u)


def _int_x(t):
    ks = _INT_CURVE
    if t <= ks[0][0]:
        return ks[0][1]
    for i in range(len(ks) - 1):
        t0, x0 = ks[i]
        t1, x1 = ks[i + 1]
        if t <= t1:
            u = (t - t0) / max(1e-6, t1 - t0)
            return x0 + (x1 - x0) * _smooth(u)
    return ks[-1][1]


def _int_half(t):
    """笔画半宽（相对字号）：起笔略细 → 中段最粗 → 收笔渐细。
    全程 0.020~0.028，粗细比 1.4 以内，避免出现马克笔式的突变。"""
    if t < 0.5:
        return 0.020 + 0.008 * _smooth(t / 0.5)
    return 0.028 - 0.007 * _smooth((t - 0.5) / 0.5)


def _read_group(s, i):
    """s[i] 是 '(' 或 '['，返回 (括号内内容, 结束后的下标)。"""
    open_ch = s[i]
    close_ch = ')' if open_ch == '(' else ']'
    depth = 0
    buf = []
    j = i
    while j < len(s):
        c = s[j]
        if c == open_ch:
            depth += 1
            if depth > 1:
                buf.append(c)
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return ''.join(buf), j + 1
            buf.append(c)
        else:
            buf.append(c)
        j += 1
    return ''.join(buf), len(s)


def _parse_integral(s, i):
    """s[i] == '∫'。解析出 (下限, 上限, 新下标)。

    支持写法：
        ∫₀¹        上下标连写
        ∫₀^x       下标 + ^ 上限
        ∫₀^(x²)    ^ 后括号组
        ∫_(−1)²    下括组 + 上标
        ∫[e,e²]    区间方括号（逗号分隔）
    """
    n = len(s)
    j = i + 1
    lo = hi = ''

    if j < n and s[j] == '_':
        j += 1
        if j < n and s[j] in '([':
            lo, j = _read_group(s, j)
        elif j < n:
            lo, j = s[j], j + 1
        if j < n and s[j] in _SUP2N:      # ∫_(−1)²
            hi = _SUP2N[s[j]]
            return lo.strip(), hi, j + 1
    elif j < n and s[j] == '[':
        inner, j = _read_group(s, j)
        a, _, b = inner.partition(',')
        return a.strip(), b.strip(), j
    elif j < n and s[j] in _SUB2N:
        lo_buf = []
        while j < n and s[j] in _SUB2N:
            lo_buf.append(_SUB2N[s[j]])
            j += 1
        lo = ''.join(lo_buf)
        if j < n and s[j] in _SUP2N:      # ∫₀¹ / ∫₁² / ∫₋₁² / ∫ₐᵇ
            hi_buf = []
            while j < n and s[j] in _SUP2N:
                hi_buf.append(_SUP2N[s[j]])
                j += 1
            return lo, ''.join(hi_buf), j

    if j < n and s[j] == '^':
        j += 1
        if j < n and s[j] in '([':
            hi, j = _read_group(s, j)
        elif j < n and s[j] in _SUP2N:
            hi_buf = []
            while j < n and s[j] in _SUP2N:
                hi_buf.append(_SUP2N[s[j]])
                j += 1
            hi = ''.join(hi_buf)
        elif j < n:
            hi, j = s[j], j + 1
    if not lo and j < n and s[j] == '_':
        j += 1
        if j < n and s[j] in '([':
            lo, j = _read_group(s, j)
        elif j < n and s[j] in _SUB2N:
            lo_buf = []
            while j < n and s[j] in _SUB2N:
                lo_buf.append(_SUB2N[s[j]])
                j += 1
            lo = ''.join(lo_buf)
        elif j < n:
            lo, j = s[j], j + 1
    return lo.strip(), hi.strip(), j


def _limit_w(s, size):
    """上下限占宽（按实际 FONT_LIMIT 字体度量）。"""
    if not s:
        return 0.0
    sb = max(14, int(size * LIMIT_RATIO))
    f = _font(FONT_LIMIT, sb)
    w = 0.0
    for ch in s:
        if ch in '−-–':          # 负号是手绘短横，实际占 0.52sb，后面还要留 0.28sb 空隙
            w += sb * 0.80
            continue
        w += _inline_char_w(ch, f, sb) + sb * 0.07
    return w


def _sup_group_w(size, inner):
    """上标组占宽（`e^(x²)`、`x^(1/2)` 这类多字符上标）。"""
    sb = max(9, int(round(size * 0.72)))
    w = 0.0
    for ch in inner:
        g = SUP_MAP.get(ch, ch)
        f = _pick_font(g, random.Random(0), sb)
        w += _char_w(g, f, sb) + sb * 0.04
    return w


def _integral_width(size, lo, hi):
    """积分号 token 总占宽（含上下限横向空间）。实测 ∫ 宽高比 0.50。"""
    gw = size * INT_H_RATIO * 0.50
    return gw * 1.45 + max(_limit_w(lo, size), _limit_w(hi, size)) + size * 0.14


def _paste_glyph_sized(im, ch, x, top, target_h, font_path, ratio_h, rng, realism, ink):
    """把一个字形按「目标像素高度」贴到 (x, top)：字号一次给足，避免位图放大糊边。

    返回 (实际宽, 实际高)。
    """
    size_px = max(12, int(round(target_h / ratio_h)))
    f = _font(font_path, size_px)
    bb = f.getbbox(ch)                      # 默认 'la' 框：以图层左上角为原点贴图
    gw, gh = max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1])
    pad = 12
    layer = Image.new('RGBA', (gw + pad * 2, gh + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((pad - bb[0], pad - bb[1]), ch, font=f, fill=ink + (255,))

    sc = target_h / float(gh)
    if abs(sc - 1.0) > 0.008:
        layer = layer.resize((max(1, int(round(layer.width * sc))),
                              max(1, int(round(layer.height * sc)))), Image.BICUBIC)
    if realism > 0:
        ang = rng.uniform(-2.4, 2.4) * realism          # 真人写的积分号都带一点右倾
        if abs(ang) > 0.4:
            layer = layer.rotate(ang, resample=Image.BICUBIC, expand=True)
    pw, ph = layer.width, layer.height
    im.paste(layer, (int(round(x - pad * sc)), int(round(top - pad * sc))), layer)
    return gw * sc, gh * sc


# ============ 笔画重描：字库骨架 + 真人笔压 ============
# 直接用字体字形的问题是：它的端头是平切的、粗细全程等宽——那是排版字形，不是笔迹。
# 这里把字形细化成中轴骨架（弧度是字体设计师画的，形状天然正确），再沿骨架按
# 笔压曲线重新铺一遍椭圆：起笔收尖、中段轻扫、收笔顿住变粗。粗细变化是平滑单调的，
# 不会出现忽粗忽细的拼接感。
try:
    import numpy as _np
    from scipy.ndimage import distance_transform_edt as _edt, map_coordinates
    from scipy.ndimage import gaussian_filter as _gauss
    from skimage.morphology import skeletonize as _skeletonize
    _PEN_OK = True
    _PEN_ERR = None
except Exception as _e:                            # 环境缺库就退回直接贴字形
    _PEN_OK = False
    _PEN_ERR = str(_e)

_PEN_SKEL_CACHE = {}

# 笔压曲线：(弧长位置, 相对基准宽度的系数)。0=起笔（上端），1=收笔（下端）
#
# 圆珠笔写 ∫ 不是毛笔——笔压只在起收笔有一点点提按，主体段宽度必须稳。
# 老版本给到 0.46 → 1.20（2.6 倍波动），于是同一根笔画上最粗 9px、最细 2px，
# 肉眼就是「忽粗忽细」。现在压到 0.90~1.06（1.18 倍），只留自然提按的量。
_PEN_PRESS = ((0.00, 0.94), (0.06, 1.00), (0.16, 1.025), (0.45, 1.00),
              (0.70, 1.00), (0.88, 1.02), (0.96, 1.025), (1.00, 0.96))
# 求和号：横画起笔顿、折角略提、底横收尾稍顿，同样只留小幅
_PEN_PRESS_SIGMA = ((0.00, 0.98), (0.10, 1.015), (0.30, 0.995), (0.55, 1.00),
                    (0.78, 1.00), (0.92, 1.015), (1.00, 0.975))


def _glyph_alpha_arr(ch, font_path, work_h, ratio_h):
    """把字形渲染成固定高度的 alpha 数组（float 0~1）。"""
    size_px = max(40, int(round(work_h / ratio_h)))
    f = _font(font_path, size_px)
    bb = f.getbbox(ch)
    pad = 40
    lay = Image.new('L', (bb[2] - bb[0] + pad * 2, bb[3] - bb[1] + pad * 2), 0)
    ImageDraw.Draw(lay).text((pad - bb[0], pad - bb[1]), ch, font=f, fill=255)
    a = _np.array(lay, dtype=_np.float32) / 255.0
    ys, xs = _np.nonzero(a > 0.1)
    a = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    sc = work_h / a.shape[0]
    W = max(3, int(round(a.shape[1] * sc)))
    im = Image.fromarray((a * 255).astype(_np.uint8)).resize((W, work_h), Image.LANCZOS)
    return _np.array(im, dtype=_np.float32) / 255.0


def _skel_longest_path(sk):
    """骨架图上的最长路径（≈ 直径）。返回有序 (y, x) 序列。"""
    from collections import deque
    S = set(map(tuple, _np.argwhere(sk)))

    def nbrs(p):
        y, x = p
        return [(y + dy, x + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                if not (dy == 0 and dx == 0) and (y + dy, x + dx) in S]

    def bfs(start):
        prev = {start: None}
        dq = deque([start])
        last = start
        while dq:
            p = dq.popleft()
            last = p
            for q in nbrs(p):
                if q not in prev:
                    prev[q] = p
                    dq.append(q)
        return last, prev

    ends = [p for p in S if len(nbrs(p)) == 1]
    start = ends[0] if ends else next(iter(S))
    a, _ = bfs(start)
    b, prev = bfs(a)
    path = []
    cur = b
    while cur is not None:
        path.append(cur)
        cur = prev[cur]
    return _np.array(path, dtype=_np.float32)


def _resample_path(P, N):
    d = _np.sqrt(((P[1:] - P[:-1]) ** 2).sum(1))
    if d.sum() <= 0:
        return P[:, 0], P[:, 1], 1.0
    s = _np.concatenate([[0.0], _np.cumsum(d)])
    u = _np.linspace(0, s[-1], N)
    return _np.interp(u, s, P[:, 0]), _np.interp(u, s, P[:, 1]), float(s[-1])


def _smooth1d(v, k):
    if k <= 1 or len(v) < k:
        return v
    ker = _np.ones(k) / k
    vp = _np.pad(v, (k // 2, k - 1 - k // 2), mode='edge')
    return _np.convolve(vp, ker, mode='valid')


def _pen_skeleton(ch, font_path, ratio_h, work_h=340, seg=300):
    """取字形骨架、按弧长等距重采样、读回字体原本的笔画半宽。结果缓存。"""
    key = (ch, font_path, round(ratio_h, 3), work_h, seg)
    hit = _PEN_SKEL_CACHE.get(key)
    if hit is not None:
        return hit
    A = _glyph_alpha_arr(ch, font_path, work_h, ratio_h)
    sk = _skeletonize(A > 0.5)
    if sk.sum() < 20:
        sk = _skeletonize(A > 0.25)
    y, x, L = _resample_path(_skel_longest_path(sk), seg)
    k = max(3, seg // 45)
    y, x = _smooth1d(y, k), _smooth1d(x, k)
    D = _edt(A > 0.5)
    r0 = _np.array([D[min(D.shape[0] - 1, max(0, int(round(a)))),
                       min(D.shape[1] - 1, max(0, int(round(b))))]
                    for a, b in zip(y, x)], dtype=_np.float32)
    r0 = _smooth1d(r0, max(3, seg // 60))
    r0 = _np.maximum(r0, 1.2)
    if y[0] > y[-1]:                       # 统一方向：t=0 在上端（起笔）
        y, x, r0 = y[::-1], x[::-1], r0[::-1]
    out = (y.copy(), x.copy(), r0.copy())
    _PEN_SKEL_CACHE[key] = out
    return out


def _mesh_warp(alpha, rng, sigma=7.0, rows=4, cols=4, smooth=1.4, border_value=0.0,
               interp='linear'):
    """字符级网格变形：低分辨率随机位移场 → 双三次升采样 → remap。

    抄自 SnapWrite_Lab 的 MeshWarp：4×4 个控制点、高斯随机位移、先模糊再插值，
    所以变形是连续平滑的（像纸被轻轻揉过），不是逐点抖动。

    border_value：作用对象可以是 alpha（场外 0）或距离场（场外给大负数）。
    距离场必须给 -50 之类，否则边框会被当成「边界线」而长出一圈半透明晕边。
    """
    if sigma <= 0:
        return alpha
    g = _np.random.default_rng(int(rng.randrange(1 << 30)))
    dx = g.normal(0, sigma, (rows, cols)).astype(_np.float32)
    dy = g.normal(0, sigma, (rows, cols)).astype(_np.float32)
    import cv2
    if smooth > 0:
        dx = cv2.GaussianBlur(dx, (3, 3), smooth)
        dy = cv2.GaussianBlur(dy, (3, 3), smooth)
    h, w = alpha.shape
    dxd = cv2.resize(dx, (w, h), interpolation=cv2.INTER_CUBIC)
    dyd = cv2.resize(dy, (w, h), interpolation=cv2.INTER_CUBIC)
    gx, gy = _np.meshgrid(_np.arange(w, dtype=_np.float32),
                          _np.arange(h, dtype=_np.float32))
    itp = cv2.INTER_CUBIC if interp == 'cubic' else cv2.INTER_LINEAR
    return cv2.remap(alpha.astype(_np.float32), gx + dxd, gy + dyd,
                     interpolation=itp,
                     borderMode=cv2.BORDER_CONSTANT, borderValue=float(border_value))


def _pen_glyph_layer(ch, font_path, ratio_h, target_h, rng, realism, ink,
                     press=None, SS=3, work_h=340, thick=1.0, shape_jitter=False, sx=1.0, gel_style=False):
    """按笔压重描字形：保留字形轮廓（钩尖、笔形），只改粗细分布 + 轻微摆动。

    做法是 signed-distance 重构：
      1. 字形轮廓 → 有符号距离场 SD，内部为正；
      2. 骨架 → 每一像素的最近骨架点 → 该点的弧长比例 t 与该笔画原始半宽 r0；
      3. 目标半宽 r = r0 * press(t)，把 SD 按 r 重新切一刀：
         alpha = clip((SD - r)/soft + 0.5)  —— 笔画就按新的粗细长出来了；
      4. 整幅做低频横向位移，笔画像被手带着微微摆。
    这样端头不会变成圆球（轮廓是字形的），粗细却是按人手压出来的。
    """
    press = press or _PEN_PRESS
    A = _glyph_alpha_arr(ch, font_path, work_h, ratio_h)
    mask = A > 0.5
    D_in = _edt(mask)
    D_out = _edt(~mask)
    SD = _np.where(mask, D_in - 0.5, 0.5 - D_out).astype(_np.float32)

    sk = _skeletonize(mask)
    if sk.sum() < 20:
        sk = _skeletonize(A > 0.25)
    P = _skel_longest_path(sk)
    dd = _np.sqrt(((P[1:] - P[:-1]) ** 2).sum(1))
    ss = _np.concatenate([[0.0], _np.cumsum(dd)])
    if ss[-1] <= 0:
        ss[-1] = 1.0
    tp = ss / ss[-1]
    sk_t = _np.zeros(SD.shape, _np.float32)
    for (yy, xx), tv in zip(P.astype(int), tp):
        sk_t[yy, xx] = tv

    near = _edt(~sk, return_distances=False, return_indices=True)
    tmap = sk_t[near[0], near[1]]
    r0map = D_in[near[0], near[1]]

    px = _np.array([p[0] for p in press], _np.float32)
    py = _np.array([p[1] for p in press], _np.float32)

    # ── 绝对宽度重描（治「粗细不均匀」的第一层） ──────────────────────────
    # 旧写法 r_new = r0map * press(t)，r0map 是「每像素最近骨架点的 edt 距离」：
    #   · 骨架在拐角、钩尖处会缩进，r0map 随之偏小 → 该处笔画被削细
    #   · 骨架两像素宽时取到的是边缘距离，又偏大 → 该处笔画鼓包
    # 于是同一根 ∫ 上宽度在 2~9px 之间跳，加上 press 本身 2.6 倍波动，雪上加霜。
    # 新写法：先取该字形的**代表半宽 R0**（骨架处 D_in 的中位数，抗噪），
    # 目标半宽 = R0 * press(t) —— 宽度只由「写到哪一段」决定，不再受骨架噪声影响；
    # 原字形的 ±12% 空间差异只保留 35%（≈±4%），保住笔形手感但不会忽粗忽细。
    r_sk = D_in[sk]
    r_sk = r_sk[r_sk > 0.5]
    R0 = float(_np.median(r_sk)) if len(r_sk) else 2.0
    pf = _np.interp(tmap, px, py) * rng.uniform(0.99, 1.02)
    r_dev = _np.clip(r0map - R0, -0.10 * R0, 0.10 * R0) * 0.25
    r_new = (R0 * pf * thick) + r_dev

    # 目标笔画的符号距离场。**后面所有变形都在这条平滑场上做，不再碰 alpha**
    # —— 在 0/1 掩膜上变形会切出锯齿，再缩小就成了宽度抖动。
    S = SD - R0 + r_new

    # 低频横向摆动：整条笔画被手带着晃，不是每个字单独抖
    H, W = S.shape
    tt = _np.linspace(0, 1, H, dtype=_np.float32)
    kn = 5
    amp = rng.uniform(0.003, 0.007) * W * realism      # 原来 0.006~0.014，会把细笔画拉出波浪
    dxs = _np.interp(tt, _np.linspace(0, 1, kn),
                     [rng.uniform(-1, 1) for _ in range(kn)]) * amp
    if abs(dxs).max() > 0.3:
        xs_i = _np.arange(W, dtype=_np.float32)[None, :].repeat(H, 0)
        ys_i = _np.arange(H, dtype=_np.float32)[:, None].repeat(W, 1)
        S = map_coordinates(S, [ys_i, xs_i - dxs[:, None]],
                            order=3, mode='constant', cval=-50.0)

    # ── 几何个体差异（治「太整齐」） ──────────────────────────────────────
    # 网格变形只能做出「歪」，但每个 ∫ 的骨架拓扑仍完全一样：同样的上下钩、
    # 同样的中段弧度、同样的粗细峰位置。真人写十个 ∫，差异在这三处：
    #   ① 中段弓不弓（有的像被压弯，有的挺直）—— 低频单向位移，符号随机；
    #   ② 上钩大还是下钩大 —— 沿高度的线性梯形缩放（每行的宽度只跟高度有关，
    #      所以不会改笔画的法向宽度，只改上下开度）；
    #   ③ 上下半段的长短比例 —— 沿高度的非线性 y 映射，sin 一个周期。
    # 这三样都是「整体变形」，不是逐像素噪声，所以不会切出淡斑。
    if shape_jitter:
        Hs, Ws = S.shape
        yy = _np.arange(Hs, dtype=_np.float32)[:, None].repeat(Ws, 1)
        xx = _np.arange(Ws, dtype=_np.float32)[None, :].repeat(Hs, 0)
        ty = yy / max(1.0, Hs - 1.0)                      # 0 顶端 → 1 底端
        if shape_jitter == 'sigma':
            # Σ 的几何变形更克制：顶底横长度差、中段轻弓、折角上下位置微调
            bow = rng.choice((-1.0, 1.0)) * rng.uniform(0.015, 0.045) * Ws * realism
            dx_bow = bow * _np.clip(_np.sin(_np.pi * ty), 0.0, None) ** rng.uniform(1.1, 1.8)
            taper = rng.uniform(-0.14, 0.14) * realism
            xc = Ws * 0.5
            x_src = xc + (xx - xc) / (1.0 + taper * (ty - 0.5) * 2.0)
            seg = rng.uniform(-0.04, 0.04) * Hs * realism
            y_src = yy + seg * _np.sin(2.0 * _np.pi * ty)
        else:
            # 幅度必须按「最终像素」倒推：这里画布高约 340px，最终符号只有 42px，
            # 缩比 sc≈0.13。想要最终偏移 1.5px，这里就得挪 12px。
            # ① 弓：sin^p 保证两端为零，中段整体偏向一侧（有的像被压弯，有的挺直）
            bow = rng.choice((-1.0, 1.0)) * rng.uniform(0.025, 0.075) * Ws
            dx_bow = bow * _np.clip(_np.sin(_np.pi * ty), 0.0, None) ** rng.uniform(1.1, 2.0)
            # ② 梯形：taper>0 上窄下宽，<0 上宽下窄（上下钩大小反差）
            taper = rng.uniform(-0.20, 0.20) * realism
            xc = Ws * 0.5
            x_src = xc + (xx - xc) / (1.0 + taper * (ty - 0.5) * 2.0)
            # ③ 上下段比例：sin 一个周期，上半压缩下半拉伸（或反之）
            seg = rng.uniform(-0.045, 0.045) * Hs * realism
            y_src = yy + seg * _np.sin(2.0 * _np.pi * ty)
        S = map_coordinates(S, [y_src, x_src - dx_bow],
                            order=3, mode='constant', cval=-50.0)

    # 字符级网格变形：每个 ∫ 都长不一样。
    # 位移量必须远小于笔画半宽，否则等于把笔画局部拉细/拉粗 —— 这也是「不均匀」的来源。
    # 对 ∫（半宽约 24px @work_h=340）给到 0.006*H ≈ 2px、4×4 网格，形状会歪但宽度不变。
    # 过渡带 k=3.8 之后 alpha 对距离场极其敏感（sd 变 1px → alpha 变 0.26），
    # 所以这里不能再给大位移，否则局部会出现一块淡斑。
    S = _mesh_warp(S, rng, sigma=0.006 * H * rng.uniform(0.85, 1.15),
                   rows=4, cols=4, border_value=-50.0, interp='cubic')

    ys_i, xs_i = _np.nonzero(S > -3.0)
    if len(ys_i) == 0:
        return Image.new('RGBA', (2, 2), (0, 0, 0, 0))
    y0, y1 = ys_i.min(), ys_i.max() + 1
    x0, x1 = xs_i.min(), xs_i.max() + 1

    # ── 距离场域内缩小（治「粗细不均匀」的第二层） ─────────────────────────
    # 旧流程是「340px 高重描 → alpha 缩到 42px」。Lanczos 缩小 8 倍会在细笔画
    # 两侧振铃（overshoot），3px 的笔画被撑成 4px，且不同位置振铃强弱不同，
    # 于是又出现一层 ±30% 的宽度抖动。
    # 现在把**平滑的距离场**直接缩到目标分辨率、距离同步乘 sc，最后才切 alpha：
    # 边缘只有一次抗锯齿，宽度是精确的 R0*press(t)*sc。
    core_h = float(y1 - y0)
    sc = target_h / core_h
    w = max(2, int(round((x1 - x0) * sc * sx)))
    h = max(2, int(round(target_h)))
    import cv2
    # INTER_AREA = 面积平均，缩小 8 倍时每个目标像素吃到全部源像素；
    # 用 INTER_LINEAR 只采一个点会漏采样，边缘出毛刺。
    sd_small = cv2.resize(S[y0:y1, x0:x1] * sc, (w, h), interpolation=cv2.INTER_AREA)
    # 笔尖有宽度，墨迹边缘不会有 0.1px 级的锯齿。过渡带 k=4.3 会把网格变形
    # 留下的毫米级起伏放大成颗粒状毛边，所以先按 0.4px 平滑一次再切 alpha（同时保住细笔画中心峰值）。
    sd_small = _gauss(sd_small, 0.40)
    # ── 浓度对齐正文 ────────────────────────────────────────────────
    # 实测（measure_ink.py，size=27）：
    #   汉字  peak 1.000 / 中位 0.44 / 实心 10% / 过渡带 50%
    #   ∫    peak 0.925 / 中位 0.66 / 实心 37% / 过渡带 34%
    # 差在两处，不是「整体偏黑」：
    #   ① 峰值 0.925 —— 汉字有压到底的死黑点，∫ 没有 → 放大看像灰笔；
    #   ② 中位 0.66、实心 37% —— 笔画中心一大片满不透，而字体只有最中心
    #      一两像素满、两侧各 1px 线性衰减。∫ 半宽仅 1.2px，过渡带太窄
    #      （1.60 对应 ±0.8px）就整根饱和，看着「一片实心的灰」。
    # 解法：过渡带拉到 ±1.0px（k=3.0，正好一个像素的线性斜坡，和字体
    # 抗锯齿同形），再用 gamma 把中位从 0.55 压到 0.46，最后补一条
    # 「笔尖压到底」的顶部拉伸：只把 0.85 以上的死黑区顶到 1.00，
    # 中调一个像素都不动。这样 ∫ 和汉字一样有实心黑点、也有同样的
    # 大片半透明边，放大看是同一支笔。参数集中在 INT_ALPHA，便于再校。
    ia = INT_ALPHA_GEL if gel_style else INT_ALPHA
    alpha = _np.clip(sd_small / ia['k'] + 0.5, 0.0, 1.0)
    alpha = (alpha ** ia['gamma']) * ia['peak']
    if ia.get('top', 0.0) > 0:
        lo, hi = ia['top_lo'], ia['top_hi']
        lift = _np.clip((alpha - lo) / max(1e-6, hi - lo), 0.0, 1.0)
        alpha = alpha + (1.0 - alpha) * lift * ia['top']

    a_img = Image.fromarray((alpha * 255).astype(_np.uint8))
    layer = Image.new('RGBA', (w, h), ink + (0,))
    layer.putalpha(a_img)
    if not gel_style:
        # 淡描第二遍：传统横线模式保留微厚叠墨；中性笔模式保持与正文完全一致的锐度与粗细
        g = Image.new('RGBA', (w, h), ink + (0,))
        g.putalpha(a_img.point(lambda v: int(v * 0.09)))
        g = g.filter(ImageFilter.GaussianBlur(0.6))
        layer = Image.alpha_composite(layer, g)
    return layer


def _int_press(rng, realism=1.0):
    """每个 ∫ 一件笔：最粗处的位置、起收笔的收细程度、中段饱满度都不同。

    字库里只有一个 ∫，模板感就来自「所有 ∫ 的粗细曲线一模一样」。
    真人写的时候，最用力的一下可能落在上半钩（写得急）也可能落在中段
    （写得稳），起笔收笔有时虚有时实。这里按弧长比例随机生成一条，
    幅度控制在 ±12% 内 —— 再大就会在 k=3.8 的过渡带下切出淡斑。
    """
    if realism <= 0:
        return _PEN_PRESS
    c = rng.uniform(0.34, 0.66)                 # 最粗处（弧长比例）
    w = rng.uniform(1.00, 1.09)                 # 中段饱满度
    a0 = rng.uniform(0.92, 0.99)                # 起笔（上钩尖）
    a1 = rng.uniform(0.90, 0.99)                # 收笔（下钩尖）
    return ((0.00, a0), (0.07, a0 + 0.07), (max(0.10, c - 0.08), w * 0.97),
            (c, w), (min(0.88, c + 0.11), w * 0.98),
            (0.93, a1 + 0.06), (1.00, a1))


def _cubic_bezier_pts(p0, p1, p2, p3, steps):
    pts = []
    for k in range(steps + 1):
        t = k / steps
        u = 1.0 - t
        x = (u ** 3) * p0[0] + 3 * (u ** 2) * t * p1[0] + 3 * u * (t ** 2) * p2[0] + (t ** 3) * p3[0]
        y = (u ** 3) * p0[1] + 3 * (u ** 2) * t * p1[1] + 3 * u * (t ** 2) * p2[1] + (t ** 3) * p3[1]
        pts.append((x, y))
    return pts


def _draw_gel_integral_layer(size, target_h, rng, realism, ink, press=1.0):
    """用与 x/=/+/− 完全相同的 0.5mm 中性笔圆笔绘制稳健修长 ∫（无刻意扭曲）。"""
    h = float(target_h)
    arch = rng.choices([0, 1, 2], weights=[50, 30, 20])[0]
    j = min(1.0, max(0.0, realism))
    sl_x = h * rng.uniform(0.035, 0.060) * j
    if arch == 0:
        w = h * rng.uniform(0.35, 0.41) + sl_x
        p_top_end = (w * rng.uniform(0.84, 0.96) + sl_x * 0.4, h * rng.uniform(0.09, 0.14))
        p_top_peak = (w * rng.uniform(0.64, 0.74) + sl_x * 0.4, h * rng.uniform(0.01, 0.04))
        p_mid_hi = (w * rng.uniform(0.51, 0.59) + sl_x * 0.2, h * rng.uniform(0.24, 0.30))
        p_mid_lo = (w * rng.uniform(0.34, 0.42) - sl_x * 0.1, h * rng.uniform(0.70, 0.78))
        p_bot_peak = (w * rng.uniform(0.18, 0.28) - sl_x * 0.3, h * rng.uniform(0.95, 0.99))
        p_bot_end = (w * rng.uniform(0.02, 0.11) - sl_x * 0.3, h * rng.uniform(0.87, 0.93))
    elif arch == 1:
        w = h * rng.uniform(0.31, 0.37) + sl_x
        p_top_end = (w * rng.uniform(0.80, 0.92) + sl_x * 0.4, h * rng.uniform(0.06, 0.11))
        p_top_peak = (w * rng.uniform(0.60, 0.70) + sl_x * 0.4, h * rng.uniform(0.01, 0.03))
        p_mid_hi = (w * rng.uniform(0.49, 0.56) + sl_x * 0.2, h * rng.uniform(0.24, 0.30))
        p_mid_lo = (w * rng.uniform(0.36, 0.43) - sl_x * 0.1, h * rng.uniform(0.70, 0.78))
        p_bot_peak = (w * rng.uniform(0.20, 0.29) - sl_x * 0.3, h * rng.uniform(0.95, 0.99))
        p_bot_end = (w * rng.uniform(0.04, 0.13) - sl_x * 0.3, h * rng.uniform(0.90, 0.95))
    else:
        w = h * rng.uniform(0.37, 0.43) + sl_x
        p_top_end = (w * rng.uniform(0.86, 0.97) + sl_x * 0.4, h * rng.uniform(0.11, 0.16))
        p_top_peak = (w * rng.uniform(0.62, 0.74) + sl_x * 0.4, h * rng.uniform(0.01, 0.04))
        p_mid_hi = (w * rng.uniform(0.49, 0.57) + sl_x * 0.2, h * rng.uniform(0.26, 0.33))
        p_mid_lo = (w * rng.uniform(0.33, 0.41) - sl_x * 0.1, h * rng.uniform(0.68, 0.76))
        p_bot_peak = (w * rng.uniform(0.16, 0.26) - sl_x * 0.3, h * rng.uniform(0.95, 0.99))
        p_bot_end = (w * rng.uniform(0.02, 0.09) - sl_x * 0.3, h * rng.uniform(0.85, 0.91))

    if _is_zx_style() and j:
        # 上钩和下钩各自收放，中段随手腕偏斜。
        lean = w * rng.uniform(-0.12, 0.14) * j
        p_mid_hi = (p_mid_hi[0] + lean, p_mid_hi[1])
        p_mid_lo = (p_mid_lo[0] - lean * 0.55, p_mid_lo[1])
        p_bot_end = (p_bot_end[0] - w * rng.uniform(-0.04, 0.17) * j,
                     p_bot_end[1] + h * rng.uniform(-0.02, 0.08) * j)
        p_top_end = (p_top_end[0], p_top_end[1] + h * rng.uniform(-0.06, 0.04) * j)
    # 3 段连续光滑贝塞尔样条拼接
    pts_top = _cubic_bezier_pts(
        p_top_end,
        (p_top_peak[0] + w * 0.12, p_top_peak[1] - h * 0.01),
        (p_top_peak[0] - w * 0.08, p_top_peak[1] + h * 0.03),
        p_mid_hi,
        10,
    )
    bow = rng.uniform(-0.02, 0.02) * w * j
    pts_mid = _cubic_bezier_pts(
        p_mid_hi,
        (p_mid_hi[0] - w * 0.03 + bow, h * 0.42),
        (p_mid_lo[0] + w * 0.03 + bow, h * 0.58),
        p_mid_lo,
        14,
    )
    pts_bot = _cubic_bezier_pts(
        p_mid_lo,
        (p_bot_peak[0] + w * 0.08, p_bot_peak[1] - h * 0.03),
        (p_bot_peak[0] - w * 0.10, p_bot_peak[1] + h * 0.01),
        p_bot_end,
        10,
    )
    pts = pts_top + pts_mid[1:] + pts_bot[1:]
    r_mul = 0.0265 if _is_zx_style() else 0.0328
    lay, pad = _render_gel_poly_strokes([(pts, 0.88, 0.85, None)], w, h, size, rng, realism, ink, base_r_mul=r_mul, press=press)
    return lay, pad


def _draw_integral(im, x, y, size, rng, realism, ink, lo='', hi='', gel_style=False, flow=None):
    """积分号：gel_style 下用同一支 0.5mm 中性笔圆笔手绘；传统模式走字库笔压重描。"""
    h_ratio = INT_H_RATIO_GEL if gel_style else INT_H_RATIO
    target_h = size * h_ratio * rng.uniform(0.92, 1.09)   # 每个 ∫ 高矮不同
    top = y - size * (1.34 if gel_style else 1.28)
    if gel_style:
        cur_press = flow['press'] if flow is not None else rng.uniform(0.90, 1.08)
        lay, pad = _draw_gel_integral_layer(size, target_h, rng, realism, ink, press=cur_press)
        px0, py0 = int(round(x - pad * 0.5)), int(round(top - pad))
        _paste_ink_multiply(im, lay, (px0, py0))
        gw = float(lay.width - pad * 2)
        a_mask = _np.array(lay)[:, :, 3] > 20
        if _np.any(a_mask):
            ys_m, xs_m = _np.nonzero(a_mask)
            y_min, y_max = int(ys_m.min()), int(ys_m.max())
            ink_h = max(1, y_max - y_min)
            glyph_right_x = px0 + float(xs_m.max()) + 1.0
            top_m = ys_m <= y_min + 0.42 * ink_h
            bot_m = ys_m >= y_min + 0.58 * ink_h
            top_right_x = (px0 + float(xs_m[top_m].max()) + 1.0) if _np.any(top_m) else glyph_right_x
            bot_right_x = (px0 + float(xs_m[bot_m].max()) + 1.0) if _np.any(bot_m) else glyph_right_x
        else:
            glyph_right_x = x + gw
            top_right_x = x + gw * 1.10
            bot_right_x = x + gw * 0.85
    elif _PEN_OK:
        if rng.random() < 0.14:
            ang = rng.uniform(1.5, 4.0) * min(1.0, realism)
        else:
            ang = rng.uniform(5.0, 15.0) * min(1.0, realism)
        _f, _rh, _th = _pick_int_font(rng)
        sx = rng.uniform(0.95, 1.10) if realism > 0 else 1.0
        lay = _pen_glyph_layer('∫', _f, _rh, target_h, rng, realism, ink,
                               press=_int_press(rng, realism), thick=_th,
                               shape_jitter=True, sx=sx, gel_style=False)
        lw0, lh0 = lay.width, lay.height
        if abs(ang) > 0.4:
            lay = lay.rotate(-ang, resample=Image.BICUBIC, expand=True)
        ox, oy = (lay.width - lw0) * 0.5, (lay.height - lh0) * 0.5
        px0, py0 = int(round(x - ox)), int(round(top - oy))
        im.paste(lay, (px0, py0), lay)
        gw = float(lw0)
        a_mask = _np.array(lay)[:, :, 3] > 20
        if _np.any(a_mask):
            ys_m, xs_m = _np.nonzero(a_mask)
            y_min, y_max = int(ys_m.min()), int(ys_m.max())
            ink_h = max(1, y_max - y_min)
            glyph_right_x = px0 + float(xs_m.max()) + 1.0
            top_m = ys_m <= y_min + 0.42 * ink_h
            bot_m = ys_m >= y_min + 0.58 * ink_h
            top_right_x = (px0 + float(xs_m[top_m].max()) + 1.0) if _np.any(top_m) else glyph_right_x
            bot_right_x = (px0 + float(xs_m[bot_m].max()) + 1.0) if _np.any(bot_m) else glyph_right_x
        else:
            glyph_right_x = x + gw
            top_right_x = x + gw * 1.10
            bot_right_x = x + gw * 0.85
    else:
        gw, gh = _paste_glyph_sized(im, '∫', x, top, target_h, FONT_SYM, SYM_INT_H,
                                    rng, realism, ink)
        glyph_right_x = x + gw
        top_right_x = x + gw * 1.10
        bot_right_x = x + gw * 0.85

    sb = max(12 if gel_style else 14, int(size * (0.76 if gel_style else LIMIT_RATIO)))
    lim_ink = ink if gel_style else tuple(min(255, c + 2) for c in INK_BASE)
    hi_right = 0.0
    lo_right = 0.0
    if hi:      # 上限：严格置于顶钩实测右边缘外侧
        hi_lay, hi_w, hi_base = _render_inline_layer(hi, sb, rng, realism, lim_ink, gel_style=gel_style)
        hx = top_right_x + max(2.0, size * (0.08 if gel_style else 0.11)) + rng.uniform(-0.6, 1.0) * realism
        if hi_lay is not None:
            _paste_fn = _paste_ink_multiply if gel_style else (lambda dst, src, pos: dst.paste(src, pos, src))
            _paste_fn(im, hi_lay, (int(round(hx)), int(round(top + size * 0.36 - hi_base))))
            hi_right = hx + hi_w
    if lo:      # 下限：严格置于底段实测右边缘外侧
        lo_lay, lo_w, lo_base = _render_inline_layer(lo, sb, rng, realism, lim_ink, gel_style=gel_style)
        lx = bot_right_x + max(2.0, size * (0.07 if gel_style else 0.10)) + rng.uniform(-0.6, 1.0) * realism
        if lo_lay is not None:
            _paste_fn = _paste_ink_multiply if gel_style else (lambda dst, src, pos: dst.paste(src, pos, src))
            _paste_fn(im, lo_lay, (int(round(lx)), int(round(top + target_h + size * 0.04 - lo_base))))
            lo_right = lx + lo_w
    actual_right = max(glyph_right_x, hi_right, lo_right)
    return max(gw, actual_right - x) + size * 0.06


def _bar_width(size, lo, hi):
    W = size * 0.26
    return W + size * 0.20 + max(_limit_w(lo, size), _limit_w(hi, size)) + size * 0.04


def _draw_bar(im, x, y, size, rng, realism, ink, lo='', hi='', gel_style=False):
    """手绘求值竖线 |（带上下限）：细长、略右倾、中间饱满的竖画。"""
    W = size * 0.26
    H = size * (1.62 if gel_style else 1.50)
    top = y - size * (1.38 if gel_style else 1.34)
    SS = 4
    pad = 10
    lw = int(W * SS) + pad * 2
    lh = int(H * SS) + pad * 2
    layer = Image.new('RGBA', (lw, lh), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    seg = 160
    r_mul = 0.82 if gel_style else 1.0
    for k in range(seg + 1):
        t = k / seg
        px = pad + (0.5 + (t - 0.5) * 0.12 + rng.uniform(-0.004, 0.004) * realism) * W * SS
        py = pad + t * H * SS
        r = max(1.0, (0.022 + 0.010 * (1 - abs(2 * t - 1))) * size * SS * r_mul)
        ld.ellipse([px - r, py - r, px + r, py + r], fill=ink + (255,))

    layer = layer.resize((max(1, lw // SS), max(1, lh // SS)), Image.LANCZOS)
    ang = rng.uniform(2.5, 6.0) * (1.0 if realism > 0 else 0.0)
    if abs(ang) > 0.3:
        layer = layer.rotate(-ang, resample=Image.BICUBIC, expand=True)
    cx = x + W * 0.50
    cy = top + H * 0.50
    bx0, by0 = int(cx - layer.width / 2), int(cy - layer.height / 2)
    im.paste(layer, (bx0, by0), layer)

    if _PEN_OK:
        b_mask = _np.array(layer)[:, :, 3] > 20
        if _np.any(b_mask):
            bys, bxs = _np.nonzero(b_mask)
            by_min, by_max = int(bys.min()), int(bys.max())
            bh = max(1, by_max - by_min)
            top_m = bys <= by_min + 0.35 * bh
            bot_m = bys >= by_min + 0.65 * bh
            bar_top_r = (bx0 + float(bxs[top_m].max()) + 1.0) if _np.any(top_m) else (x + W)
            bar_bot_r = (bx0 + float(bxs[bot_m].max()) + 1.0) if _np.any(bot_m) else (x + W)
            bar_r = bx0 + float(bxs.max()) + 1.0
        else:
            bar_top_r = bar_bot_r = bar_r = x + W
    else:
        bar_top_r = bar_bot_r = bar_r = x + W

    sb = max(12 if gel_style else 14, int(size * (0.76 if gel_style else 0.86)))
    base_rgb = INK_BASE_GEL if gel_style else INK_BASE
    lim_ink = tuple(max(0, c - 4) for c in base_rgb)
    gap = max(2.0, size * 0.11)
    hi_right = 0.0
    lo_right = 0.0
    if hi:
        hi_lay, hi_w, hi_base = _render_inline_layer(hi, sb, rng, realism, lim_ink, gel_style=gel_style)
        hx = bar_top_r + gap
        if hi_lay is not None:
            im.paste(hi_lay, (int(round(hx)), int(round(top + sb * 0.92 - hi_base))), hi_lay)
            hi_right = hx + hi_w
    if lo:
        lo_lay, lo_w, lo_base = _render_inline_layer(lo, sb, rng, realism, lim_ink, gel_style=gel_style)
        lx = bar_bot_r + gap
        if lo_lay is not None:
            im.paste(lo_lay, (int(round(lx)), int(round(top + H - sb * 0.16 - lo_base))), lo_lay)
            lo_right = lx + lo_w
    return max(W + size * 0.20, max(bar_r, hi_right, lo_right) - x) + size * 0.05


def _sig_press(rng, realism=1.0):
    """每个 Σ 逐次随机的笔压曲线（安全区间 0.94~1.08，保留顶/底横与斜折顿笔变化）。"""
    if realism <= 0:
        return _PEN_PRESS_SIGMA
    c = rng.uniform(0.36, 0.64)
    w = rng.uniform(0.98, 1.08)
    a0 = rng.uniform(0.94, 1.02)
    a1 = rng.uniform(0.94, 1.02)
    return ((0.00, a0), (0.10, min(1.06, a0 + 0.04)), (max(0.14, c - 0.10), w * 0.98),
            (c, w), (min(0.86, c + 0.10), w * 0.99),
            (0.91, min(1.06, a1 + 0.04)), (1.00, a1))


def _draw_sigma(im, x, y, size, rng, realism, ink, gel_style=False):
    """求和号 Σ：三字体池 + 逐次笔压 + 温和几何变形，与 ∫ 同笔同味且各不相同。"""
    target_h = size * SIG_H_RATIO * (rng.uniform(0.94, 1.07) if realism > 0 else 1.0)
    top = y - size * 0.94
    if _PEN_OK:
        _f, _ch, _rh, _th = _pick_sig_font(rng)
        if gel_style:
            _th *= 0.60
        sx = rng.uniform(0.93, 1.08) if realism > 0 else 1.0
        lay = _pen_glyph_layer(_ch, _f, _rh, target_h, rng, realism, ink,
                               press=_sig_press(rng, realism), thick=_th,
                               shape_jitter='sigma', sx=sx, gel_style=gel_style)
        lw0, lh0 = lay.width, lay.height
        ang = rng.uniform(-3.5, 4.5) * min(1.0, realism)
        if abs(ang) > 0.4:
            lay = lay.rotate(-ang, resample=Image.BICUBIC, expand=True)
        ox, oy = (lay.width - lw0) * 0.5, (lay.height - lh0) * 0.5
        if gel_style:
            _paste_ink_multiply(im, lay, (int(round(x - ox)), int(round(top - oy))))
        else:
            im.paste(lay, (int(round(x - ox)), int(round(top - oy))), lay)
    else:
        _paste_glyph_sized(im, 'Σ', x, top, target_h, FONT_SYM, SYM_SIG_H, rng, realism, ink)


def _draw_minus(im, x, y, size, rng, realism, ink, gel_style=False):
    """手绘减号：笔画比数字略细，左右留白，中性笔下带自然右上扛肩微斜。"""
    L = size * (0.40 if gel_style else 0.52)
    cy = y - size * 0.40
    tilt = (rng.uniform(-0.024, -0.002) if gel_style else rng.uniform(-0.05, 0.03)) * realism
    SS = 4
    lw = int(L * SS) + 16
    lh = int(size * 0.30 * SS) + 16
    layer = Image.new('RGBA', (lw, lh), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    n = 70
    r_coef = 0.029 if gel_style else 0.033
    for k in range(n + 1):
        u = k / n
        px = 8 + u * L * SS
        py = lh / 2 + (u - 0.5) * tilt * size * SS
        r = max(1.1 if gel_style else 1.4, size * r_coef * SS * (0.92 + 0.16 * rng.random()))
        ld.ellipse([px - r, py - r, px + r, py + r], fill=ink + (255,))
    layer = layer.resize((max(1, lw // SS), max(1, lh // SS)), Image.LANCZOS)
    im.paste(layer, (int(x + size * (0.09 if gel_style else 0.05)), int(cy - layer.height / 2)), layer)


def _draw_inline(im, s, x, base_y, size, rng, realism, ink, gel_style=False):
    """一排小字（积分上下限）。内部上/下标只做轻微位移，不再二次缩小抬飞。返回实际前进宽度。"""
    cx = x
    sub = realism * 0.25          # 小字禁不起大抖动，否则糊成一团
    for ch in s:
        if ch in SUP_MAP:
            g, s2, dy = SUP_MAP[ch], int(size * 0.78), -size * 0.24
        elif ch in SUB_MAP:
            g, s2, dy = SUB_MAP[ch], int(size * 0.78), size * 0.16
        elif ch in ('−', '-', '–'):
            _draw_minus(im, cx, base_y, size, rng, sub, ink, gel_style=gel_style)
            cx += size * (0.68 if gel_style else 0.80)
            continue
        else:
            g, s2, dy = ch, size, 0.0
        if gel_style:
            fp = _ensure_glyph_font(FONT_SYM if g in _KALAM_FALLBACK else FONT_MATH_SCRIPT, g)
            f = _font(fp, max(8, s2))
            _draw_glyph(im, g, cx, base_y + dy, s2, f, rng, sub, ink, bold=0.0, gel_style=True)
            cx += max(f.getlength(g) * 0.84, s2 * 0.22) + size * 0.04
        else:
            # 上下限整体只用一支笔（PatrickHand），遇缺字自动回退
            fp = _ensure_glyph_font(FONT_LIMIT, g)
            f = _font(fp, max(8, s2))
            _draw_glyph(im, g, cx, base_y + dy, s2, f, rng, sub, ink, bold=0.34)
            cx += _inline_char_w(g, f, s2) + size * 0.07
    return max(0.0, cx - x)


def _render_inline_layer(s, size, rng, realism, ink, gel_style=False):
    """把上下限先渲染到离屏透明图层，裁剪出紧致墨迹框，返回 (layer, width, base_offset_y)。"""
    if not s:
        return None, 0, 0.0
    if gel_style and '/' in s:
        # 积分上下限或指数中的紧凑竖式分式（如 π/2、1/2、3/2）
        lim_fs = max(12, int(round(size * 0.96)))
        toks = _tokenize_line_2d(s, lim_fs, rng, gel_style=True, compact_frac=True)
        tw, tasc, tdesc = _measure_tokens_2d(toks, lim_fs)
        cw = max(60, int(round(tw + 40)))
        ch = max(60, int(round(tasc + tdesc + 40)))
        base_y_local = int(round(20 + tasc))
        canvas = Image.new('RGBA', (cw, ch), (0, 0, 0, 0))
        _draw_tokens_2d(canvas, toks, 16.0, float(base_y_local), lim_fs, rng, realism * 0.35,
                        0.0, slope=0.0, fixed_ink=ink, gel_style=True)
        alpha = canvas.split()[3]
        bb = alpha.point(lambda v: 255 if v > 12 else 0).getbbox()
        if bb is None:
            return None, 0, 0.0
        cropped = canvas.crop(bb)
        return cropped, cropped.width, float(base_y_local - bb[1])
    est_w = sum(size * 0.85 if c in '−-–' else _inline_char_w(c, FONT_MATH_SCRIPT if gel_style else FONT_LIMIT, size) + size * 0.07 for c in s)
    cw = max(80, int(round(est_w * 2.0 + 80)))
    ch = max(80, int(round(size * 3.2)))
    base_y_local = int(round(ch * 0.65))
    x_local = 24.0
    canvas = Image.new('RGBA', (cw, ch), (0, 0, 0, 0))
    _draw_inline(canvas, s, x_local, base_y_local, size, rng, realism, ink, gel_style=gel_style)
    alpha = canvas.split()[3]
    bb = alpha.point(lambda v: 255 if v > 12 else 0).getbbox()
    if bb is None:
        return None, 0, 0.0
    cropped = canvas.crop(bb)
    return cropped, cropped.width, float(base_y_local - bb[1])


# ---------------------------------------------------------------- 纸张
_PAPER_CACHE = {}


def _load_paper(key):
    """加载实拍纸，返回 (缩放后的图, 该页横线 y 列表(缩放后坐标), 斜率k, 文字区x范围, 字号)。"""
    if key in _PAPER_CACHE:
        im0, spec = _PAPER_CACHE[key]
    else:
        spec = PAPER_SPECS[key]
        im0 = Image.open(os.path.join(PAPER_SRC, spec['file'])).convert('RGB')
        _PAPER_CACHE[key] = (im0, spec)
    sy = TARGET_W / im0.width
    im = im0.resize((TARGET_W, int(round(im0.height * sy))), Image.LANCZOS)
    H = im.height
    lines, i = [], 0
    while True:
        y = spec['phi'] + i * spec['period']
        yy = y * sy
        if yy > H:
            break
        if spec['y0'] * H <= yy <= spec['y1'] * H:
            lines.append(yy)
        i += 1
    x0 = int(TARGET_W * spec['x0'])
    x1 = int(TARGET_W * spec['x1'])
    gap = spec['period'] * sy
    fs = max(18, int(gap * spec['fs_ratio']))
    return im, lines, spec['k'], (x0, x1), fs


def _paper(line_h, rng):
    """无实拍纸时的兜底：合成横线纸（保持旧接口可用）。"""
    im = Image.new('RGB', (PAGE_W, PAGE_H), (253, 252, 248))
    d = ImageDraw.Draw(im)
    y = MARGIN_T
    while y < PAGE_H - MARGIN_B:
        pts = [(x, y + rng.uniform(-0.6, 0.6)) for x in range(MARGIN_L - 26, PAGE_W - MARGIN_R + 16, 26)]
        d.line(pts, fill=RULE_COLOR, width=1)
        y += line_h
    pts = [(MARGIN_L - 10 + rng.uniform(-0.7, 0.7), yy) for yy in range(26, PAGE_H - 26, 22)]
    d.line(pts, fill=RED_LINE, width=2)
    return im


def _ink(rng, realism, base=0.0, gel_style=False):
    """墨色：base 是整行的笔压基准，逐字只叠很小的抖动，避免一行里忽深忽浅。"""
    base_rgb = INK_BASE_GEL if gel_style else INK_BASE
    if realism <= 0:
        return base_rgb
    a = base + rng.gauss(0, 4.5 * realism)
    a = max(-16, min(24, a))
    return tuple(max(0, min(255, int(c + a))) for c in base_rgb)


def _draw_radical(im, x, y, size, rng, realism, ink, sub_tokens=None, slope=0.0, ink_line=0.0, gel_style=False):
    """手绘根号：起笔左下 → 尖底 → 右上顶点 → 动态长度顶端横线（4× 超采样抗锯齿圆笔）。

    有被开方数 sub_tokens 时先绘制被开方数并量取实际右端，再拉出刚好罩住整串的顶横；
    含上标或嵌套分式时自动抬高顶横避免压字。
    三个关键点 A/B/C/D 端点抖动严格为 0，保住尖角与顶折；长横采用低频弯曲而非逐点毛刺。
    """
    w = size * 0.78
    hook_w = w * 0.62
    rx = x + hook_w + (size * 0.07 if gel_style else 0.0)
    rx_end = rx
    has_sup = False
    sub_asc = 0.0
    if sub_tokens:
        if gel_style:
            _sw, sub_asc, _sd = _measure_tokens_2d(sub_tokens, size)
            adv_total = _draw_tokens_2d(im, sub_tokens, rx, y, size, rng, realism, ink_line, slope=slope, gel_style=True)
            rx_end = rx + adv_total
        else:
            for st in sub_tokens:
                ry = y + slope * (rx - x) + rng.uniform(-0.7, 0.7) * realism
                if st[0] == 'u' or (st[0] == 'c' and st[1] in SUP):
                    has_sup = True
                adv = _draw_token(im, st, rx, ry, size, rng, realism, ink_line, slope=slope)
                rx_end = rx + adv
                rx += adv + size * 0.036 * rng.uniform(0.85, 1.20)

    if gel_style:
        h = max(size * 0.98, sub_asc + size * 0.16)
    else:
        h = size * (1.14 if has_sup else 1.00)
    top = y - h
    bot = y - size * 0.04
    A = (x + w * 0.02, y - size * 0.56)      # 起笔：左侧中部
    B = (x + w * 0.17, bot)                  # 尖底
    C = (x + w * 0.46, top)                  # 右上顶点
    bar_end_x = (rx_end + size * 0.06) if sub_tokens else (x + w * 1.14)
    bar_len = max(w * 0.68, bar_end_x - C[0])
    bar_tilt = slope * bar_len + rng.uniform(-0.015, 0.025) * min(bar_len, size * 2.5) * realism
    D = (C[0] + bar_len, top + bar_tilt)

    pad = max(12, int(round(size * 0.35)))
    x0 = min(A[0], B[0], C[0], D[0]) - pad
    y0 = min(A[1], B[1], C[1], D[1]) - pad
    x1 = max(A[0], B[0], C[0], D[0]) + pad
    y1 = max(A[1], B[1], C[1], D[1]) + pad
    lw0 = max(4, int(round(x1 - x0)))
    lh0 = max(4, int(round(y1 - y0)))
    SS = 4
    layer = Image.new('RGBA', (lw0 * SS, lh0 * SS), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    base_r = max(1.0 if gel_style else 1.4, size * ((0.0255 if _is_zx_style() else 0.029) if gel_style else 0.042) * SS)

    segs = (
        (A, B, 0.88, 1.00, 0.45),
        (B, C, 1.02, 1.04, 0.55),
        (C, D, 1.00, 0.88, 0.85),
    )
    for p0, p1, r0_mul, r1_mul, bow_amp in segs:
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        seg_len = max(1.0, (dx * dx + dy * dy) ** 0.5)
        nx, ny = -dy / seg_len, dx / seg_len
        kn = 5 if seg_len > size * 1.2 else 4
        knots_u = [k / (kn - 1) for k in range(kn)]
        knots_v = [0.0] + [rng.uniform(-bow_amp, bow_amp) * realism for _ in range(kn - 2)] + [0.0]
        steps = max(12, int(round(seg_len * 2.5)))
        for k in range(steps + 1):
            u = k / steps
            # 线性插值低频手抖（端点严格为 0，保住 B/C 尖角）
            idx_f = u * (kn - 1)
            k0 = min(kn - 2, int(idx_f))
            frac = idx_f - k0
            off = knots_v[k0] + (knots_v[k0 + 1] - knots_v[k0]) * frac
            px = (p0[0] - x0 + dx * u + nx * off) * SS
            py = (p0[1] - y0 + dy * u + ny * off) * SS
            r = base_r * (r0_mul + (r1_mul - r0_mul) * u) * (0.95 + 0.10 * rng.random())
            ld.ellipse([px - r, py - r, px + r, py + r], fill=ink + (255,))

    layer = layer.resize((lw0, lh0), Image.LANCZOS)
    if gel_style:
        a = layer.split()[3].point(lambda v: min(255, int(255 * ((v / 255.0) ** 1.38))) if v > 0 else 0)
        layer.putalpha(a)
        _paste_ink_multiply(im, layer, (int(round(x0)), int(round(y0))))
    else:
        im.paste(layer, (int(round(x0)), int(round(y0))), layer)
    return (D[0] - x) + size * 0.05


def _paste_ink_multiply(dst_rgba, src_rgba, pos):
    """把新笔画以物理交叠加深（正片叠底式 alpha/RGB 累积）合入透明墨迹层。"""
    px, py = int(pos[0]), int(pos[1])
    dw, dh = dst_rgba.size
    sw, sh = src_rgba.size
    x0 = max(0, px)
    y0 = max(0, py)
    x1 = min(dw, px + sw)
    y1 = min(dh, py + sh)
    if x1 <= x0 or y1 <= y0:
        return
    sx0, sy0 = x0 - px, y0 - py
    sx1, sy1 = sx0 + (x1 - x0), sy0 + (y1 - y0)
    if not _PEN_OK:
        dst_rgba.paste(src_rgba, (px, py), src_rgba)
        return
    d_crop = _np.array(dst_rgba.crop((x0, y0, x1, y1)), dtype=_np.float32)
    s_crop = _np.array(src_rgba.crop((sx0, sy0, sx1, sy1)), dtype=_np.float32)
    da = d_crop[:, :, 3:4] / 255.0
    sa = s_crop[:, :, 3:4] / 255.0
    # 交叉处 alpha 叠浓，RGB 向更深一侧略微收敛（模拟中性笔重复走笔积墨）
    out_a = 1.0 - (1.0 - da) * (1.0 - sa)
    overlap = da * sa
    base_rgb = (d_crop[:, :, :3] * da * (1.0 - sa) + s_crop[:, :, :3] * sa) / _np.maximum(out_a, 1e-5)
    dark_rgb = _np.minimum(d_crop[:, :, :3], s_crop[:, :, :3]) * 0.88
    out_rgb = base_rgb * (1.0 - overlap * 0.45) + dark_rgb * (overlap * 0.45)
    res = _np.concatenate([_np.clip(out_rgb, 0, 255), _np.clip(out_a * 255.0, 0, 255)], axis=-1).astype(_np.uint8)
    dst_rgba.paste(Image.fromarray(res, 'RGBA'), (x0, y0))


def _render_gel_poly_strokes(strokes, w, h, size, rng, realism, ink, base_r_mul=0.032, press=1.0, pen_motion=False):
    """用 4× 超采样圆笔沿多条控制点曲线绘制带人手力度不均（粗细+浓淡双变化）的 0.5mm 中性笔图层。"""
    SS = 4
    pad = 8
    lw = max(8, int(round(w)) + pad * 2)
    lh = max(8, int(round(h)) + pad * 2)
    layer = Image.new('RGBA', (lw * SS, lh * SS), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    base_r = max(1.0, size * base_r_mul * 0.86 * SS)
    j = min(1.0, max(0.0, realism))
    variable = _is_zx_style() and j > 0
    for pts, r_start, r_end, closed_dot in strokes:
        if closed_dot is not None:
            cx, cy, rr = closed_dot
            px = (pad + cx) * SS
            py = (pad + cy) * SS
            pr = max(1.2, rr * (0.90 + 0.14 * press) * SS)
            a_dot = int(max(165, min(255, 255 * (0.80 + 0.20 * press))))
            ld.ellipse([px - pr, py - pr, px + pr, py + pr], fill=ink + (a_dot,))
            continue
        if len(pts) < 2:
            continue
        # 4 节点力度剖面
        if variable:
            # 笔尖着纸、行进、收笔时的受力不同，收笔不强制断墨。
            p_knots = [max(0.63, min(1.42, press * k)) for k in
                       (rng.uniform(0.84, 1.26), rng.uniform(0.82, 1.14),
                        rng.uniform(0.86, 1.21), rng.uniform(0.68, 1.05))]
        else:
            p_knots = [max(0.80, min(1.14, press * rng.uniform(0.86, 1.10))) for _ in range(4)]
        dense = []
        for idx in range(len(pts) - 1):
            p0, p1 = pts[idx], pts[idx + 1]
            dist = max(1.0, math.hypot(p1[0] - p0[0], p1[1] - p0[1]))
            steps = max(4, int(round(dist * 2.2)))
            for k in range(steps + (1 if idx == len(pts) - 2 else 0)):
                u = k / steps
                dense.append((p0[0] + (p1[0] - p0[0]) * u, p0[1] + (p1[1] - p0[1]) * u))
        n_d = max(1, len(dense) - 1)
        if pen_motion:
            # 用落笔前后约一支笔尖宽度的方向变化近似减速，转折加压，出锋提笔。
            reach = max(2, round(size * 0.13))
        for idx, (px0, py0) in enumerate(dense):
            u = idx / n_d
            kf = u * 3.0
            k0 = min(2, int(kf))
            p_u = p_knots[k0] + (p_knots[k0 + 1] - p_knots[k0]) * (kf - k0)
            p_eff = 1.0 + (p_u - 1.0) * j
            r_mid = r_start + (r_end - r_start) * u + 0.06 * math.sin(math.pi * u)
            r = base_r * r_mid * (0.94 + 0.10 * p_eff) * (0.96 + 0.08 * rng.random() * j)
            if pen_motion and j and n_d > 5:
                x0, y0 = dense[max(0, idx - reach)]
                x1, y1 = dense[min(n_d, idx + reach)]
                ax, ay, bx, by = px0 - x0, py0 - y0, x1 - px0, y1 - py0
                length = math.hypot(ax, ay) * math.hypot(bx, by)
                turn = (1 - (ax * bx + ay * by) / length) if length > 0.01 else 0
                down = (y1 - y0) / max(0.1, math.hypot(x1 - x0, y1 - y0))
                taper = max(0, (u - 0.79) / 0.21) ** 2
                r *= 1 + j * (0.13 * down + 0.17 * min(turn, 1.3) - 0.43 * taper)
            if variable:
                r *= 1.0 + (p_eff - 1.0) * (0.36 if size < 19 else 0.55)
                a_st = int(max(180, min(255, 253 + 150 * (p_eff - 1.0))))
            else:
                a_st = int(max(168, min(255, 255 * (0.80 + 0.22 * p_eff))))
            px = (pad + px0) * SS
            py = (pad + py0) * SS
            ld.ellipse([px - r, py - r, px + r, py + r], fill=ink + (a_st,))
    out_lay = layer.resize((lw, lh), Image.LANCZOS)
    a = out_lay.split()[3].point(lambda v: min(255, int(255 * ((v / 255.0) ** 1.38))) if v > 0 else 0)
    out_lay.putalpha(a)
    return out_lay, pad


# 速记字形。横向 0..10 对应字宽，纵向 0..10 对应大写字高，每条路径独立提笔。
_NOTE_PATHS = {
    '0': (0.45, [[(6,0),(2,2),(1,7),(3,10),(7,9),(9,4),(8,1),(5,0)]]),
    '1': (0.30, [[(4,0),(5,5),(5,10)]]),
    '2': (0.45, [[(0,2),(5,0),(8,1),(7,4),(1,10),(6,9),(10,9)]]),
    '3': (0.44, [[(0,1),(8,0),(4,4),(9,5),(8,8),(4,10),(0,9)]]),
    '4': (0.48, [[(5,0),(0,6),(10,6)],[(7,2),(7,10)]]),
    '5': (0.45, [[(9,0),(2,1),(1,5),(6,4),(9,6),(6,9),(1,10)]]),
    '6': (0.46, [[(8,0),(3,3),(1,8),(4,10),(8,9),(9,6),(6,5),(2,7)]]),
    '7': (0.46, [[(0,1),(9,0),(6,4),(3,10)]]),
    '8': (0.44, [[(6,0),(1,2),(8,7),(7,10),(2,10),(1,8),(9,2),(7,0),(5,0)]]),
    '9': (0.44, [[(8,1),(4,0),(1,3),(2,5),(6,5),(9,1),(8,5),(5,10)]]),
    'n': (0.50, [[(1,4),(1,10),(4,6),(8,4),(9,9),(10,10)]]),
    'm': (0.68, [[(0,4),(0,10),(4,4),(4,10),(8,4),(9,9),(10,10)]]),
    'u': (0.50, [[(1,4),(1,9),(4,10),(8,5),(8,9),(10,10)]]),
    'd': (0.56, [[(7,6),(4,5),(1,8),(2,10),(6,8),(9,0),(8,6),(8,10)]]),
    'x': (0.64, [[(0,4),(4,5),(7,7),(8,10)],[(10,2),(6,5),(-1,11)]]),
    'e': (0.48, [[(1,7),(5,7),(9,5),(7,3),(2,5),(1,9),(4,10),(10,8)]]),
    'y': (0.51, [[(0,3),(3,8),(7,7),(10,3),(6,11),(2,14),(-1,13)]]),
    'v': (0.46, [[(0,3),(3,10),(9,3)]]),
    'I': (0.42, [[(1,1),(9,0)],[(5,1),(4,10)],[(0,10),(9,10)]]),
    'A': (0.61, [[(0,10),(6,0),(9,10)],[(1,7),(9,6)]]),
    'B': (0.59, [[(1,1),(2,10)],[(1,2),(6,0),(8,2),(3,5),(8,5),(9,7),(5,9),(2,10)]]),
    'D': (0.60, [[(1,1),(2,10)],[(1,1),(6,1),(9,4),(7,8),(2,10)]]),
    'R': (0.59, [[(1,1),(2,10)],[(0,2),(5,0),(9,2),(6,5),(3,5),(10,10)]]),
    'f': (0.44, [[(10,2),(7,0),(4,2),(3,10),(1,13),(-1,12)],[(0,6),(10,5)]]),
    'i': (0.24, [[(4,4),(4,9),(7,10)],[(5,1),(6,1.5)]]),
    'l': (0.27, [[(5,-1),(4,6),(4,10),(8,9)]]),
    's': (0.40, [[(9,4),(4,4),(1,6),(8,8),(7,10),(0,10)]]),
    'c': (0.40, [[(9,5),(6,4),(1,6),(1,9),(5,10),(10,8)]]),
    'o': (0.42, [[(6,4),(1,6),(1,9),(5,10),(9,7),(8,4),(4,5)]]),
    'a': (0.46, [[(8,5),(5,4),(1,7),(1,10),(5,9),(9,4),(8,9),(10,10)]]),
    'r': (0.39, [[(1,4),(1,10),(4,6),(8,4),(10,5)]]),
    't': (0.38, [[(5,1),(4,8),(6,10),(10,9)],[(0,5),(10,4)]]),
    'C': (0.56, [[(10,2),(7,0),(2,2),(0,7),(3,10),(10,8)]]),
    'N': (0.62, [[(0,10),(1,0),(4,5),(8,10),(9,0)]]),
}


# 同一人快写时的省笔与回锋。坐标同 _NOTE_PATHS，变体沿用原有字宽。
_NOTE_ALTERNATES = {
    'x': (
        [[(-1,4),(3,4.6),(6,6),(7,10.5)],[(10,2.4),(7,4),(-1,11)]],
        [[(0,3.5),(4,5),(8,10)],[(10,3),(6,5),(2,9),(-1,10)]],
        [[(0,4),(4,5),(6,8),(9,9.5)],[(9,2),(6,5),(1,11.5)]]),
    'd': ([[(8,5),(4,5),(1,8),(2,10),(6,8),(10,-1),(7,6),(7,10),(10,9)]],),
    's': ([[(9,3),(3,4),(1,5.6),(7,8.8),(4,10),(0,10)]],),
    'n': ([[(0,4),(1,9.8),(3,6),(7,4),(9,5),(8,9),(10,10)]],),
    'a': ([[(9,4),(4,5),(1,9),(3,10),(8,6),(8,10),(11,9)]],),
    '2': ([[(0,2),(5,0),(8,2),(6,5),(0,9.6),(4,9),(10,10)]],),
    '3': ([[(0,1),(8,0),(3,4),(8,5),(7,8),(2,10)]],),
    '1': ([[(0,2),(6,0),(5,10)]],),
    'e': ([[(0,8),(6,6),(9,4),(6,3),(1,6),(2,10),(9,9)]],),
    'C': ([[(9,1),(6,0),(1,5),(2,9),(6,10),(10,8)]],),
}


def _draw_note_letter(im, ch, x, y, size, rng, realism, ink, flow):
    width, paths = _NOTE_PATHS[ch]
    r = min(1.0, realism)
    # 连写字母共享字高与倾角，微分项保留 d 的高出头。
    run = flow.get('letter_run')
    sc, sh, dy = run or (flow['sc'], flow['sh_lat'] + rng.uniform(0.01, 0.185),
                         flow['phrase_y'] + flow['y_drift'])
    scale = 1 + (sc - 1) * r
    w = size * width * min(1.06, scale) * (0.93 + rng.uniform(-0.07, 0.07) * r)
    spread = 0.055 if run else 0.115
    h = size * 0.81 * scale * (1 + rng.uniform(-spread, spread) * r)
    slant = (sh + rng.uniform(-0.035, 0.035)) * r
    baseline = y + (dy * min(1, size / 28) + rng.uniform(-0.72, 0.72)) * r
    if ch in _NOTE_ALTERNATES and rng.random() < (0.76 if ch == 'x' else 0.38) * r:
        paths = rng.choice(_NOTE_ALTERNATES[ch])
    strokes = []
    for path in paths:
        pts = []
        for px, py in path:
            u = w * (px / 10 + rng.uniform(-0.065, 0.065) * r)
            v = h * (py / 10 + rng.uniform(-0.038, 0.038) * r)
            pts.append((u + (0.7 * h - v) * slant, v))
        strokes.append((_catmull_rom_pts(pts, 4), rng.uniform(0.86, 1.16),
                        rng.uniform(0.53, 0.92), None))
    # 快写 in、an 等组合时，偶尔从上一笔末端轻提至下一笔起点。
    tail = flow.pop('exit_point', None)
    if run and ch in 'nmr' and tail and size >= 20:
        ex, ey = tail[0] - x, tail[1] - baseline + h
        tx, ty = strokes[0][0][0]
        if 0 < tx - ex < min(7, size * 0.32) and 0 < ey - ty < size * 0.65 and rng.random() < 0.53 * r:
            bridge = [(ex, ey), (tx, ey * 0.7 + ty * 0.3), (tx, ty)]
            strokes.insert(0, (_catmull_rom_pts(bridge, 4), 0.40, 0.30, None))
    if run and ch in 'iau':
        ex, ey = strokes[0][0][-1]
        flow['exit_point'] = (x + ex, baseline - h + ey)
    # 小号分母也要维持同一支笔的线宽。
    radius = max(0.76, size * 0.031) * (1 + 0.18 * (flow['press'] - 1) * r)
    layer, pad = _render_gel_poly_strokes(strokes, w, h * 1.4, size, rng, r, ink,
                                         base_r_mul=radius / size, press=flow['press'], pen_motion=True)
    _paste_ink_multiply(im, layer, (x - pad, baseline - h - pad))



def _draw_gel_hand_symbol(im, ch, x, y, size, rng, realism, ink, flow=None):
    """在 gel_style 下手绘高频数学字母 x 与运算符/标点，与 Kalam 原生 ~10° 前倾自然对齐。"""
    s = float(size)
    j = min(1.0, max(0.0, realism))
    sh_raw = (flow['sh_lat'] if flow is not None else 0.03)
    sh_cur = sh_raw + 0.14 * j
    cur_press = (flow['press'] if flow is not None else 1.0)
    is_zx = _is_zx_style()
    r_sym = 0.0265 if is_zx else 0.032
    # 坐标系：x=0 为左起笔附近，y=0 为顶部，基线位于 bh - desc_pad
    if ch == 'x':
        if is_zx:
            # zx 标志性瘦高锋利手写 x：长斜撇 + 利落反交叉穿腰
            w = s * 0.44
            h = s * 0.72
            strokes = []
            cx, cy = w * 0.50, h * 0.46
            if rng.random() < 0.65:
                p1 = [
                    (cx - s * rng.uniform(0.11, 0.16), h * rng.uniform(0.06, 0.12)),
                    (cx + rng.uniform(-0.8, 0.8), cy),
                    (cx + s * rng.uniform(0.12, 0.18), h * rng.uniform(0.88, 0.97)),
                ]
                p2 = [
                    (cx + s * rng.uniform(0.13, 0.19), h * rng.uniform(0.04, 0.10)),
                    (cx + rng.uniform(-0.8, 0.8), cy),
                    (cx - s * rng.uniform(0.12, 0.18), h * rng.uniform(0.90, 0.98)),
                ]
            else:
                p1 = [
                    (cx - s * 0.13, h * 0.08),
                    (cx - s * 0.01, cy),
                    (cx - s * 0.14, h * 0.94),
                ]
                p2 = [
                    (cx + s * 0.16, h * 0.06),
                    (cx - s * 0.02, cy + s * 0.02),
                    (cx + s * 0.15, h * 0.92),
                ]
            strokes.append((p1, 0.86, 0.74, None))
            strokes.append((p2, 0.90, 0.76, None))
            lay, pad = _render_gel_poly_strokes(strokes, w, h, s, rng, j, ink, base_r_mul=r_sym, press=cur_press)
            _paste_ink_multiply(im, lay, (x - pad, y - h * 0.82 - pad))
            return True
        # 真实中国大学生高数手写体 x：清晰交叉腰部 + 与正文一致的右倾
        w = s * 0.50
        h = s * 0.48
        strokes = []
        sl = max(0.04, sh_cur * 0.72) * j
        cx, cy = w * 0.48, h * 0.50
        if rng.random() < 0.62:
            # 交叉微弯体：右上->左下斜撇 + 左上->中腰->右下带轻挑
            p1 = [
                (cx + s * rng.uniform(0.14, 0.20) + sl * h, s * 0.04),
                (cx + rng.uniform(-0.8, 0.8), cy),
                (cx - s * rng.uniform(0.15, 0.21), h * rng.uniform(0.91, 0.98)),
            ]
            p2 = [
                (cx - s * rng.uniform(0.15, 0.21) + sl * h, s * 0.06),
                (cx + rng.uniform(-0.8, 0.8), cy),
                (cx + s * rng.uniform(0.15, 0.22), h * rng.uniform(0.89, 0.97)),
            ]
            if rng.random() < 0.45:
                p2.append((p2[-1][0] + s * 0.04, h * 0.86))
            strokes.append((p1, 0.86, 0.78, None))
            strokes.append((p2, 0.88, 0.78, None))
        else:
            # 紧凑双弧 )(
            x0 = s * rng.uniform(0.07, 0.12)
            xm = s * rng.uniform(0.22, 0.26)
            x1 = s * rng.uniform(0.06, 0.11)
            p1 = [
                (x0 + sl * h, s * 0.04 + rng.uniform(-0.8, 0.8) * j),
                (xm + sl * h * 0.5, h * 0.48),
                (x1, h * rng.uniform(0.90, 0.98)),
            ]
            strokes.append((p1, 0.86, 0.80, None))
            rx0 = s * rng.uniform(0.38, 0.44) + sl * h
            rxm = xm - s * rng.uniform(0.00, 0.02)
            rx1 = s * rng.uniform(0.39, 0.46)
            p2 = [
                (rx0, s * 0.03 + rng.uniform(-0.8, 0.8) * j),
                (rxm, h * rng.uniform(0.47, 0.53)),
                (rx1, h * rng.uniform(0.88, 0.98)),
            ]
            if rng.random() < 0.40:
                p2.append((rx1 + s * 0.04, h * 0.86))
            strokes.append((p2, 0.90, 0.76, None))
        lay, pad = _render_gel_poly_strokes(strokes, w, h, s, rng, j, ink, base_r_mul=r_sym, press=cur_press)
        _paste_ink_multiply(im, lay, (x - pad, y - h * 0.94 - pad))
        return True

    if ch == '=':
        if is_zx:
            s *= 1 + rng.uniform(-0.21, 0.09) * j
            y += rng.uniform(-0.07, 0.09) * s * j
        w = s * 0.62
        h = s * 0.44
        dy1 = h * 0.30 + rng.uniform(-0.6, 0.6) * j
        dy2 = h * 0.68 + rng.uniform(-0.6, 0.6) * j
        t1 = rng.uniform(-2.4, -0.8) * j if is_zx else rng.uniform(-1.1, -0.2) * j
        t2 = rng.uniform(-2.4, -0.8) * j if is_zx else rng.uniform(-1.1, -0.2) * j
        l1 = w * rng.uniform(0.76, 0.90)
        l2 = w * rng.uniform(0.78, 0.92)
        ox2 = rng.uniform(-1.0, 1.4) * j
        strokes = [
            ([(s * 0.05, dy1), (s * 0.05 + l1 * 0.5, dy1 + t1 * 0.4 + rng.uniform(-0.4, 0.4)), (s * 0.05 + l1, dy1 + t1)], 0.90, 0.86, None),
            ([(s * 0.05 + ox2, dy2), (s * 0.05 + ox2 + l2 * 0.5, dy2 + t2 * 0.4 + rng.uniform(-0.4, 0.4)), (s * 0.05 + ox2 + l2, dy2 + t2)], 0.92, 0.85, None),
        ]
        lay, pad = _render_gel_poly_strokes(strokes, w, h, s, rng, j, ink, base_r_mul=r_sym, press=cur_press)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.58 - pad))
        return True

    if ch == '+':
        w = s * 0.64
        h = s * 0.54
        cx = w * 0.55 + rng.uniform(-0.5, 0.6) * j
        cy = h * 0.50 + rng.uniform(-0.5, 0.5) * j
        lh = s * rng.uniform(0.16, 0.20)
        lv = s * rng.uniform(0.19, 0.23)
        strokes = [
            ([(cx - lh, cy + rng.uniform(0.0, 0.6) * j), (cx, cy), (cx + lh, cy + rng.uniform(-0.9, -0.1) * j)], 0.90, 0.86, None),
            ([(cx + sh_cur * lv * 0.5, cy - lv), (cx, cy), (cx - sh_cur * lv * 0.5, cy + lv)], 0.92, 0.84, None),
        ]
        lay, pad = _render_gel_poly_strokes(strokes, w, h, s, rng, j, ink, base_r_mul=0.032, press=cur_press)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.64 - pad))
        return True

    if ch in ('(', '（', ')', '）'):
        is_open = ch in ('(', '（')
        w = s * 0.34
        h = s * 0.90
        bow = s * rng.uniform(0.12, 0.16) * (-1.0 if is_open else 1.0)
        cx = w * (0.72 if is_open else 0.28)
        sl = max(0.05, sh_cur * 0.72) * j
        pts = []
        for k in range(9):
            u = k / 8.0
            px = cx + bow * math.sin(math.pi * u) + sl * h * (1.0 - u)
            py = s * 0.05 + u * (h * 0.88)
            pts.append((px, py))
        lay, pad = _render_gel_poly_strokes([(pts, 0.86, 0.84, None)], w, h, s, rng, j, ink, base_r_mul=0.033)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.84 - pad))
        return True

    if ch in ('[', ']'):
        is_open = (ch == '[')
        w = s * 0.36
        h = s * 0.92
        bx = w * (0.34 if is_open else 0.66)
        hx = w * (0.76 if is_open else 0.24)
        sl = max(0.04, sh_cur * 0.62) * j
        pts = [
            (hx + sl * h, s * 0.05),
            (bx + sl * h, s * 0.06),
            (bx + sl * h * 0.4, h * 0.50),
            (bx, h * 0.93),
            (hx, h * 0.93 + rng.uniform(-0.8, 0.8)),
        ]
        lay, pad = _render_gel_poly_strokes([(pts, 0.90, 0.84, None)], w, h, s, rng, j, ink, base_r_mul=0.033)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.86 - pad))
        return True

    if ch in ('<', '>', '≤', '≥'):
        is_lt = ch in ('<', '≤')
        w = s * 0.56
        h = s * 0.64
        x_tip = w * (0.16 if is_lt else 0.82)
        x_arm = w * (0.82 if is_lt else 0.16)
        ym = h * 0.38
        pts = [
            (x_arm, h * 0.08 + rng.uniform(-1.0, 1.0)),
            (x_tip, ym),
            (x_arm, h * 0.68 + rng.uniform(-1.0, 1.0)),
        ]
        strokes = [(pts, 0.92, 0.84, None)]
        if ch in ('≤', '≥'):
            y_bar = h * 0.86 + rng.uniform(-0.8, 0.8)
            strokes.append(([(w * 0.16, y_bar), (w * 0.84, y_bar + rng.uniform(-1.0, 0.6))], 0.88, 0.84, None))
        lay, pad = _render_gel_poly_strokes(strokes, w, h, s, rng, j, ink, base_r_mul=0.033)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.66 - pad))
        return True

    if ch == '→':
        w = s * 0.70
        h = s * 0.40
        cy = h * 0.50
        tilt = rng.uniform(-1.2, 1.0) * j
        strokes = [
            ([(s * 0.04, cy), (w * 0.5, cy + tilt * 0.4), (w * 0.88, cy + tilt)], 0.90, 0.86, None),
            ([(w * 0.66, cy - h * 0.34), (w * 0.90, cy + tilt), (w * 0.65, cy + h * 0.36)], 0.88, 0.82, None),
        ]
        lay, pad = _render_gel_poly_strokes(strokes, w, h, s, rng, j, ink, base_r_mul=0.031)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.54 - pad))
        return True

    if ch in ('∴', '∵'):
        w = s * 0.60
        h = s * 0.54
        rr = max(1.6, s * 0.048)
        if ch == '∴':
            dots = [(w * 0.48, h * 0.18), (w * 0.22, h * 0.74), (w * 0.74, h * 0.76)]
        else:
            dots = [(w * 0.22, h * 0.22), (w * 0.74, h * 0.20), (w * 0.48, h * 0.76)]
        strokes = [(None, 1.0, 1.0, (dx + rng.uniform(-1, 1) * j, dy + rng.uniform(-1, 1) * j, rr)) for dx, dy in dots]
        lay, pad = _render_gel_poly_strokes(strokes, w, h, s, rng, j, ink)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.62 - pad))
        return True

    if ch in ('.', '·'):
        w = s * 0.26
        h = s * 0.26
        cy = h * 0.65 if ch == '.' else h * 0.45
        rr = max(1.4, s * 0.040)
        cx_d = w * (0.58 if ch == '.' else 0.45)
        lay, pad = _render_gel_poly_strokes([(None, 1.0, 1.0, (cx_d, cy, rr))], w, h, s, rng, j, ink)
        oy = -s * 0.22 if ch == '.' else -s * 0.48
        _paste_ink_multiply(im, lay, (x - pad, y + oy - pad))
        return True

    if ch == '。':
        # 真人手写句号：精致空心小圆圈（绝不画成粘在数字旁的实心黑点）
        w = s * 0.34
        h = s * 0.34
        cx, cy = w * 0.54, h * 0.54
        r0 = s * rng.uniform(0.072, 0.092)
        pts = [(cx + r0 * math.cos(a), cy + r0 * math.sin(a)) for a in [0.0, 1.05, 2.1, 3.15, 4.2, 5.25, 6.2]]
        lay, pad = _render_gel_poly_strokes([(pts, 0.84, 0.80, None)], w, h, s, rng, j, ink, base_r_mul=0.025)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.27 - pad))
        return True

    if ch in (',', '，'):
        w = s * 0.34
        h = s * 0.36
        cx, cy = w * 0.44, h * 0.32
        pts = [(cx, cy), (cx - s * 0.02, cy + s * 0.09), (cx - s * 0.08, cy + s * 0.17)]
        lay, pad = _render_gel_poly_strokes([(pts, 1.05, 0.65, None)], w, h, s, rng, j, ink, base_r_mul=0.034)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.24 - pad))
        return True

    if ch in (':', '：'):
        w = s * 0.34
        h = s * 0.56
        rr = max(1.6, s * 0.044)
        strokes = [
            (None, 1.0, 1.0, (w * 0.46 + rng.uniform(-0.8, 0.8), h * 0.26, rr)),
            (None, 1.0, 1.0, (w * 0.44 + rng.uniform(-0.8, 0.8), h * 0.72, rr)),
        ]
        lay, pad = _render_gel_poly_strokes(strokes, w, h, s, rng, j, ink)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.54 - pad))
        return True

    if ch in ('{', '}'):
        is_open = (ch == '{')
        w = s * 0.40
        h = s * 0.96
        sgn = -1.0 if is_open else 1.0
        mx = w * 0.50
        pts = [
            (mx - sgn * s * 0.10, s * 0.05),
            (mx, h * 0.22),
            (mx + sgn * s * 0.12, h * 0.50),
            (mx, h * 0.78),
            (mx - sgn * s * 0.10, h * 0.95),
        ]
        lay, pad = _render_gel_poly_strokes([(pts, 0.88, 0.84, None)], w, h, s, rng, j, ink, base_r_mul=0.033)
        _paste_ink_multiply(im, lay, (x - pad, y - s * 0.86 - pad))
        return True

    return False


_FLAT_CJK = set('一二三之工土上十丁厂七八九人入')
_SPARSE_CJK = set('一二三四五六七八九十人入八力几了厂又口土士大女子小山工己已干广弓之不中元公内分心手文方日木水火王生用田白目石禾立上上下')


def _new_hand_flow(rng, realism=1.0):
    """创建稳健连贯的手写运动流（AR(1) 自相关：克制自然的倾角与扛肩 + 真实墨色压感起伏）。"""
    r = min(1.0, max(0.0, realism))
    if _is_zx_style():
        return {
            'sc': rng.uniform(0.90, 1.12),
            'ang_cjk': rng.uniform(0.5, 6.8) * r,
            'ang_lat': rng.uniform(-2.5, 3.5) * r,
            'sh_cjk': rng.uniform(0.060, 0.135) * r,
            'sh_lat': rng.uniform(0.005, 0.080) * r,
            'y_drift': rng.uniform(-2.6, 2.6) * r,
            'phrase_y': rng.uniform(-2.2, 2.2) * r,
            'phrase_ttl': rng.randint(3, 6),
            'ink_drift': 0.0,
            'press': rng.uniform(0.84, 1.10),
        }
    return {
        'sc': rng.uniform(0.985, 1.015),
        'ang_cjk': rng.uniform(1.6, 2.8) * r,
        'ang_lat': rng.uniform(-0.3, 0.9) * r,
        'sh_cjk': rng.uniform(0.058, 0.085) * r,
        'sh_lat': rng.uniform(0.015, 0.045) * r,
        'y_drift': 0.0,
        'phrase_y': 0.0,
        'phrase_ttl': 99,
        'ink_drift': 0.0,
        'press': rng.uniform(0.92, 1.06),
    }


def _step_hand_flow(flow, rng, realism=1.0):
    """按 AR(1) 平滑推进手写运动流：保持稳健工整底色，通过纯墨色浓淡体现自然手写力度。"""
    if flow is None or realism <= 0:
        return flow
    r = min(1.0, max(0.0, realism))
    if _is_zx_style():
        a = 0.72
        b = 1.0 - a
        flow['sc'] = max(0.82, min(1.22, a * flow['sc'] + b * rng.uniform(0.77, 1.28)))
        flow['ang_cjk'] = max(-1.5 * r, min(9.0 * r, a * flow['ang_cjk'] + b * rng.uniform(-1.5, 9.0) * r))
        flow['ang_lat'] = max(-4.5 * r, min(5.5 * r, a * flow['ang_lat'] + b * rng.uniform(-4.5, 5.5) * r))
        flow['sh_cjk'] = max(0.050 * r, min(0.155 * r, a * flow['sh_cjk'] + b * rng.uniform(0.050, 0.155) * r))
        flow['sh_lat'] = max(0.0, min(0.100 * r, a * flow['sh_lat'] + b * rng.uniform(0.002, 0.092) * r))
        flow['y_drift'] = max(-4.2 * r, min(4.2 * r, a * flow['y_drift'] + b * rng.uniform(-4.2, 4.2) * r))
        ttl = flow.get('phrase_ttl', 4) - 1
        if ttl <= 0:
            flow['phrase_target'] = rng.uniform(-5.2, 5.2) * r
            flow['phrase_ttl'] = rng.randint(3, 6)
        else:
            flow['phrase_ttl'] = ttl
        flow['phrase_y'] += 0.38 * (flow.get('phrase_target', flow['phrase_y']) - flow['phrase_y'])
        flow['ink_drift'] = max(-16.0 * r, min(16.0 * r, a * flow['ink_drift'] + b * rng.uniform(-14.0, 14.0) * r))
        # 以几笔为一组渐渐压实或提轻，避免逐字闪烁。
        if flow.get('press_left', 0) <= 0:
            flow['press_left'] = rng.randint(2, 5)
            flow['press_goal'] = rng.triangular(0.68, 1.36, 1.02)
        flow['press_left'] -= 1
        flow['press'] += 0.54 * (flow['press_goal'] - flow['press']) + rng.uniform(-0.046, 0.046)
        flow['press'] = max(0.72, min(1.30, flow['press']))
        return flow
    a = 0.72
    b = 1.0 - a
    flow['sc'] = max(0.96, min(1.04, a * flow['sc'] + b * rng.uniform(0.965, 1.035)))
    flow['ang_cjk'] = max(0.8 * r, min(3.6 * r, a * flow['ang_cjk'] + b * rng.uniform(1.4, 3.0) * r))
    flow['ang_lat'] = max(-1.0 * r, min(1.6 * r, a * flow['ang_lat'] + b * rng.uniform(-0.5, 1.1) * r))
    flow['sh_cjk'] = max(0.040 * r, min(0.105 * r, a * flow['sh_cjk'] + b * rng.uniform(0.052, 0.092) * r))
    flow['sh_lat'] = max(0.0, min(0.068 * r, a * flow['sh_lat'] + b * rng.uniform(0.010, 0.052) * r))
    flow['y_drift'] = max(-0.8 * r, min(0.8 * r, a * flow['y_drift'] + b * rng.uniform(-0.65, 0.65) * r))
    flow['ink_drift'] = max(-13.0 * r, min(13.0 * r, a * flow['ink_drift'] + b * rng.uniform(-11.0, 11.0) * r))
    rc = rng.random()
    if rc < 0.10:
        p_tgt = rng.uniform(0.76, 0.86)
    elif rc > 0.90:
        p_tgt = rng.uniform(1.08, 1.14)
    else:
        p_tgt = rng.uniform(0.80, 1.12)
    flow['press'] = max(0.78, min(1.14, a * flow['press'] + b * p_tgt))
    return flow


def _apply_glyph_hand_pressure(layer, rng, realism, press=1.0, is_cjk=False):
    """纯粹通过墨色浓淡（无膨胀、无歪扭）体现人手力度轻重变化与纸齿微质感。"""
    if realism <= 0 or not _PEN_OK:
        return layer
    r = min(1.0, max(0.0, realism))
    if press < 0.94:
        a = layer.split()[3]
        g_thin = 1.0 + (0.95 - press) * 0.85 * r
        layer.putalpha(a.point(lambda v: min(255, int(255 * ((v / 255.0) ** g_thin))) if v > 0 else 0))

    arr = _np.array(layer, dtype=_np.float32)
    h, w = arr.shape[:2]
    if h < 4 or w < 4:
        return layer
    yy = _np.linspace(-1.0, 1.0, h, dtype=_np.float32)[:, None]
    xx = _np.linspace(-1.0, 1.0, w, dtype=_np.float32)[None, :]
    gx = rng.uniform(-0.15, 0.12)
    gy = rng.uniform(-0.10, 0.16)
    q = rng.uniform(-0.06, 0.06)
    rs = _np.random.default_rng(rng.randrange(1 << 30))
    noise = rs.normal(0.0, 0.045, (h, w)).astype(_np.float32)
    field = _np.clip(press * (1.0 + (gx * xx + gy * yy + q * xx * yy) * r) + noise * r, 0.72, 1.16)
    if _is_zx_style():
        # 字库笔画同样响应局部压力，保持细小部件的通透性。
        alpha = arr[:, :, 3] / 255.0
        delta = _np.clip(field + 0.6 * (press - 1) * r - 1, -0.32, 0.32)
        arr[:, :, 3] = 255 * _np.clip(alpha + 1.75 * delta * alpha * (1 - alpha), 0, 1)
    arr[:, :, 3] = _np.clip(arr[:, :, 3] * field, 0.0, 255.0)
    arr[:, :, :3] = _np.clip(arr[:, :, :3] + (1.0 - field[:, :, None]) * 16.0, 0.0, 255.0)
    return Image.fromarray(arr.astype(_np.uint8), 'RGBA')


def _catmull_rom_pts(pts, seg_samples=5):
    """Catmull-Rom 样条平滑折线，把稀疏笔画轨迹插值为自然手写弧线。"""
    if len(pts) < 2:
        return pts
    if len(pts) == 2:
        p0, p1 = pts[0], pts[1]
        mid = (0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]))
        return [p0, mid, p1]
    ext = [pts[0]] + list(pts) + [pts[-1]]
    out = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for k in range(seg_samples):
            t = k / float(seg_samples)
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2.0 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2.0 * p0[0] - 5.0 * p1[0] + 4.0 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3.0 * p1[0] - 3.0 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2.0 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2.0 * p0[1] - 5.0 * p1[1] + 4.0 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3.0 * p1[1] - 3.0 * p2[1] + p3[1]) * t3
            )
            out.append((x, y))
    out.append(pts[-1])
    return out


def _draw_hanzi_stroke_glyph(im, ch, x, y, size, rng, realism, ink, flow=None):
    """基于 MakeMeAHanzi 9,574 字逐笔轨迹的真笔画手写引擎：
    每笔独立微扰 + Catmull-Rom 样条平滑 + 扛肩 + 回锋牵丝连笔 + 0.42mm 圆笔光栅化。
    """
    med_map = _load_hanzi_medians()
    raw_strokes = med_map.get(ch)
    if not raw_strokes:
        return False

    j = min(1.0, max(0.0, realism))
    fl = flow or _new_hand_flow(rng, realism)
    s_eff = float(size) * (0.90 if ch in _SPARSE_CJK and ch not in _FLAT_CJK else 1.0) * fl['sc'] * rng.uniform(0.95, 1.05)
    box_w = s_eff * 0.88 * rng.uniform(0.94, 1.04)
    box_h = s_eff * 0.96 * rng.uniform(0.95, 1.05)

    poly_strokes = []
    lig_strokes = []
    prev_end_px = None
    prev_end_1024 = None

    for st in raw_strokes:
        if not st or len(st) < 2:
            continue
        # 逐笔独立微扰（平移/微旋转/长度伸缩），保证同页重复字结构各异
        dx_st = rng.uniform(-16.0, 16.0) * j
        dy_st = rng.uniform(-16.0, 16.0) * j
        rot_st = math.radians(rng.uniform(-2.4, 2.4) * j)
        sc_st = rng.uniform(0.94, 1.06) if j > 0 else 1.0
        cx_st = sum(p[0] for p in st) / len(st)
        cy_st = sum(p[1] for p in st) / len(st)
        cos_r, sin_r = math.cos(rot_st), math.sin(rot_st)

        pts_px = []
        for px, py in st:
            ux = (px - cx_st) * sc_st
            uy = (py - cy_st) * sc_st
            rx = cx_st + ux * cos_r - uy * sin_r + dx_st
            ry = cy_st + ux * sin_r + uy * cos_r + dy_st
            nx = rx / 1024.0
            ny = (900.0 - ry) / 1024.0
            # 自然手写右上抗肩
            ny -= 0.062 * (nx - 0.5)
            pts_px.append((nx * box_w, ny * box_h))

        smooth_pts = _catmull_rom_pts(pts_px, seg_samples=4)
        # 撇捺/收笔自然出锋变细，起笔略顿
        p_dx = pts_px[-1][0] - pts_px[0][0]
        p_dy = pts_px[-1][1] - pts_px[0][1]
        is_sweep = (p_dy > abs(p_dx) * 0.55 and len(st) >= 2)
        r_start = rng.uniform(0.96, 1.12)
        r_end = rng.uniform(0.55, 0.72) if is_sweep else rng.uniform(0.84, 1.02)
        poly_strokes.append((smooth_pts, r_start, r_end, None))

        # 真实牵丝连笔：相邻笔起止距离近时加极细半透游丝
        cur_start_1024 = st[0]
        if prev_end_px is not None and prev_end_1024 is not None and j > 0:
            d1024 = math.hypot(cur_start_1024[0] - prev_end_1024[0], cur_start_1024[1] - prev_end_1024[1])
            if d1024 < 250.0 and rng.random() < 0.48 * j:
                mx = 0.5 * (prev_end_px[0] + pts_px[0][0]) + rng.uniform(-1.2, 1.2)
                my = 0.5 * (prev_end_px[1] + pts_px[0][1]) + rng.uniform(0.4, 2.0)
                lig_pts = _catmull_rom_pts([prev_end_px, (mx, my), pts_px[0]], seg_samples=4)
                lig_strokes.append((lig_pts, 0.70, 0.55, None))

        prev_end_px = pts_px[-1]
        prev_end_1024 = st[-1]

    if not poly_strokes:
        return False

    cur_p = fl['press'] if flow is not None else 1.0
    layer, pad = _render_gel_poly_strokes(
        poly_strokes, box_w, box_h, size, rng, realism, ink,
        base_r_mul=0.030, press=cur_p,
    )
    if lig_strokes:
        lig_lay, _ = _render_gel_poly_strokes(
            lig_strokes, box_w, box_h, size, rng, realism, ink,
            base_r_mul=0.011, press=0.65,
        )
        la = lig_lay.split()[3].point(lambda v: int(v * 0.34))
        lig_lay.putalpha(la)
        layer = Image.alpha_composite(lig_lay, layer)

    ang = fl['ang_cjk'] + rng.gauss(0, 1.1) * j
    sh = max(0.03, fl['sh_cjk'] + rng.gauss(0, 0.012) * j)
    oy = -size * 0.82
    if abs(ang) > 0.35:
        h_pre = layer.height
        layer = layer.rotate(ang, resample=Image.BICUBIC, expand=True)
        oy -= (layer.height - h_pre) * 0.5
    layer, shear_ox = _shear_rgba(layer, sh)
    layer = _apply_glyph_hand_pressure(layer, rng, realism, press=cur_p, is_cjk=True)
    fl_y = (fl['y_drift'] + fl.get('phrase_y', 0.0)) if flow is not None else 0.0
    jx = int(round(rng.uniform(-0.45, 0.45) * realism - shear_ox))
    jy = int(round((fl_y + rng.uniform(-0.35, 0.35)) * realism))
    _paste_ink_multiply(im, layer, (int(x - pad) + jx, int(y + oy - pad) + jy))
    return True


def _shape_pen_mask(layer, ink, size, sx, sy, ang, shear, rng, realism, cjk):
    """以实际字框中心为锚点，合并仿射与局部运笔变化，只插值一次。"""
    import cv2
    mask = _np.asarray(layer.getchannel('A'))
    # 原字框左上留 7px，右下留 15px。输出改为对称留白。
    w, h = layer.width - 22, layer.height - 22
    theta = math.radians(ang)
    c, sn = math.cos(theta), math.sin(theta)
    pad = 5 + math.ceil((abs(sn) + abs(shear)) * max(w * sx, h * sy))
    W, H = round(w * sx) + 2 * pad, round(h * sy) + 2 * pad
    x = _np.arange(W, dtype=_np.float32)[None, :] - (W - 1) / 2
    y = _np.arange(H, dtype=_np.float32)[:, None] - (H - 1) / 2
    # 同一笔附近的位移连续，限制小字、上下标和扁平字的变形。
    gen = _np.random.default_rng(rng.randrange(1 << 30))
    amp = min(1.5, size * (0.042 if cjk else 0.021), min(w, h) * 0.055)
    grid = gen.uniform(-1.6, 1.6, (4, 4, 3)).astype(_np.float32)
    grid -= grid.mean(axis=(0, 1))
    field = cv2.resize(grid, (W, H), interpolation=cv2.INTER_CUBIC)
    r = min(1.0, realism)
    v = y + field[:, :, 1] * (amp * r)
    u = x + shear * v + field[:, :, 0] * (amp * r)
    mx = (c * u - sn * v) / sx + (w - 1) / 2 + 7
    my = (sn * u + c * v) / sy + (h - 1) / 2 + 7
    a = cv2.remap(mask, mx, my, cv2.INTER_CUBIC).astype(_np.float32)
    # 只调整笔锋边缘，保留实心笔画与字内空隙。
    pressure = _np.clip(field[:, :, 2], -1.5, 1.5) * (0.44 * r)
    a += pressure * a * (1.0 - a / 255.0)
    out = Image.new('RGBA', (W, H), ink + (255,))
    out.putalpha(Image.fromarray(a.astype(_np.uint8)))
    return out, pad


def _draw_glyph(im, ch, x, y, size, font, rng, realism, ink, bold=0.0, gel_style=False, flow=None):
    if ch in SKIP_CHARS:
        return
    if ch == '√':
        _draw_radical(im, x, y, size, rng, realism, ink, gel_style=gel_style)
        return
    if gel_style and _is_cjk(ch) and _get_cjk_ctx().get('style') == 'stroke_pen':
        if _draw_hanzi_stroke_glyph(im, ch, x, y, size, rng, realism, ink, flow=flow):
            return
    if gel_style and _is_zx_style() and ch in SUBSUP:
        small = SUP_MAP.get(ch) or SUB_MAP.get(ch)
        if small in _NOTE_PATHS:
            # 上标跟随主字的提笔方向，留出交叉笔画上方的空白。
            dy = -0.54 if ch in SUP else 0.23
            _draw_note_letter(im, small, x, y + dy * size, max(9, size * 0.53),
                              rng, realism, ink, flow or _new_hand_flow(rng, realism))
            return
    if gel_style and _is_zx_style() and ch in _NOTE_PATHS:
        _draw_note_letter(im, ch, x, y, size, rng, realism, ink, flow or _new_hand_flow(rng, realism))
        return
    if gel_style and ch in _GEL_HAND_WIDTHS and ch not in ('−', '-', '–'):
        if _draw_gel_hand_symbol(im, ch, x, y, size, rng, realism, ink, flow=flow):
            return
    is_sub_or_sup = False
    if ch in SUB_FALLBACK:
        s = max(8, int(size * rng.uniform(0.56, 0.64)))
        g_sub = SUB_MAP.get(ch, '0')
        f = _font((FONT_SYM if g_sub in _KALAM_FALLBACK else FONT_MATH_SCRIPT) if gel_style else FONT_LATIN, s)
        glyph, oy = g_sub, -size * 0.30
        is_sub_or_sup = True
    elif ch in SUP:      # 上标：缩到 0.66，抬到字头，略右偏避免贴前字符
        s = max(9, int(size * rng.uniform(0.62, 0.68)))
        g_sup = SUP_MAP.get(ch, ch)
        f = _font((FONT_SYM if g_sup in _KALAM_FALLBACK else FONT_MATH_SCRIPT) if gel_style else FONT_LATIN, s)
        glyph, oy = g_sup, -size * 0.96
        if gel_style:
            x += size * 0.05
        is_sub_or_sup = True
    elif ch in SUB:      # 下标：缩到 0.66，压到基线下方
        s = max(9, int(size * rng.uniform(0.62, 0.68)))
        g_sub = SUB_MAP.get(ch, ch)
        f = _font((FONT_SYM if g_sub in _KALAM_FALLBACK else FONT_MATH_SCRIPT) if gel_style else FONT_LATIN, s)
        glyph, oy = g_sub, -size * 0.30
        is_sub_or_sup = True
    else:
        s = size
        font_path_cjk = font if isinstance(font, str) else None
        cjk_prof = _get_cjk_profile(font_path_cjk) if _is_cjk(ch) else None
        if gel_style and _is_cjk(ch) and cjk_prof is not None:
            f = _font(font_path_cjk or FONT_MAIN, max(10, int(round(size * cjk_prof['size_mul']))))
        elif gel_style and _is_zx_style() and isinstance(font, str) and font == FONT_SYM and ch not in _CJK_PUNCT:
            f = _font(font, max(8, int(round(size * 1.08))))
        else:
            f = _font(font, max(8, int(round(size)))) if isinstance(font, str) else font
        if gel_style and ch == '（':
            glyph = '('
        elif gel_style and ch == '）':
            glyph = ')'
        else:
            glyph = ch
        _bb0 = f.getbbox(glyph)
        if _is_cjk(ch):
            oy = -size * (0.82 if gel_style else 0.86)
        elif gel_style:
            # 使用真实排版基线 anchor='ls' 对齐（修复 y/g/p/q 下探脚部被顶到基线上的错位）
            try:
                _bbls = f.getbbox(glyph, anchor='ls')
                oy = float(_bbls[1])
            except Exception:
                oy = -float(_bb0[3] - _bb0[1])
        else:
            oy = -(_bb0[3] - _bb0[1])

    bb = f.getbbox(glyph)
    if bb is None:
        return
    gw, gh = max(1, bb[2] - bb[0] + 8), max(1, bb[3] - bb[1] + 8)
    layer = Image.new('RGBA', (gw + 14, gh + 14), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    ld.text((7 - bb[0], 7 - bb[1]), glyph, font=f, fill=ink + (255,))

    shear_ox = 0.0
    amp_p = 1.0 if gel_style else 2.0
    gamma_var = 1.0
    if realism > 0:
        if gel_style:
            fl = flow or _new_hand_flow(rng, realism)
            if _is_cjk(ch):
                ctx_cjk = _get_cjk_ctx()
                seen_map = ctx_cjk['seen_cjk']
                occ = seen_map.get(ch, 0)
                seen_map[ch] = occ + 1
                prof_h = _get_cjk_profile(font if isinstance(font, str) else None)['target_h_ratio']
                if ch in _FLAT_CJK:
                    norm = 1.0
                else:
                    target_h = size * prof_h * (0.90 if ch in _SPARSE_CJK else 1.0)
                    cur_h = max(1, bb[3] - bb[1])
                    norm = max(0.90, min(1.06, target_h / cur_h))
                sc = norm * fl['sc'] * rng.uniform(0.975, 1.025)
                sx = sc * rng.uniform(0.975, 1.025)
                sy = sc * rng.uniform(0.975, 1.025)
                if _is_zx_style():
                    sx *= 0.88 * rng.uniform(0.89, 1.11)
                    sy *= 1.12 * rng.uniform(0.90, 1.13)
                    ang = fl['ang_cjk'] + rng.gauss(0, 3.6) * realism
                else:
                    ang = fl['ang_cjk'] + rng.gauss(0, 0.45) * realism
                sh = max(0.03, fl['sh_cjk'] + rng.gauss(0, 0.008) * realism)
                if occ >= 1:
                    sx *= rng.uniform(0.955, 1.045)
                    sy *= rng.uniform(0.955, 1.045)
                    ang += rng.gauss(0, 0.50) * realism
                    sh = max(0.03, sh + rng.gauss(0, 0.009) * realism)
                    gamma_var = rng.uniform(0.88, 1.14)
            else:
                norm = 1.0
                sc = fl['sc'] * rng.uniform(0.978, 1.022)
                sx = sc * rng.uniform(0.978, 1.022)
                sy = sc * rng.uniform(0.978, 1.022)
                if _is_zx_style():
                    sx *= 0.88 * rng.uniform(0.92, 1.08)
                    sy *= 1.06 * rng.uniform(0.92, 1.08)
                    ang = fl['ang_lat'] + rng.gauss(0, 1.5) * realism
                else:
                    ang = fl['ang_lat'] + rng.gauss(0, 0.40) * realism
                sh = max(0.0, fl['sh_lat'] + rng.gauss(0, 0.008) * realism)
            if _PEN_OK and _is_zx_style():
                layer, pad = _shape_pen_mask(layer, ink, size, sx, sy, ang, sh, rng, realism, _is_cjk(ch))
                # 抵消粘贴时的固定边距，中文在原有前进宽度内居中。
                x += 7 - pad
                if _is_cjk(ch):
                    advance = _char_w(ch, font, size, gel_style=True)
                    x += (advance - layer.width + 2 * pad) * 0.5
                    oy = 7 - size * 0.42 - layer.height * 0.5
                else:
                    oy = (oy if is_sub_or_sup else oy * sy) + 7 - pad
            else:
                h_before = layer.height
                layer = layer.resize((max(1, int(layer.width * sx)), max(1, int(layer.height * sy))), Image.BICUBIC)
                if _is_cjk(ch):
                    # 汉字沿视觉中线居中（避免 一/二/之 这类扁平字悬在字头顶）
                    oy = -size * 0.42 - (layer.height - 14 * sy) * 0.5
                elif not is_sub_or_sup:
                    # 拉丁/数字随 sy 微调基线锚点
                    oy *= sy
                if abs(ang) > 0.35:
                    h_pre = layer.height
                    layer = layer.rotate(ang, resample=Image.BICUBIC, expand=True)
                    oy -= (layer.height - h_pre) * 0.5
                layer, shear_ox = _shear_rgba(layer, sh)
                if _PEN_OK and layer.width >= 8 and layer.height >= 8:
                    arr_l = _np.array(layer)
                    a_w = _mesh_warp(arr_l[:, :, 3], rng, sigma=min(0.26, max(0.14, size * 0.008)) * realism,
                                     rows=2, cols=2, smooth=1.0, border_value=0.0, interp='linear')
                    arr_l[:, :, 3] = _np.clip(a_w, 0, 255).astype(_np.uint8)
                    layer = Image.fromarray(arr_l, 'RGBA')
        else:
            if _is_cjk(ch):
                target_h = size * 0.92
                cur_h = max(1, bb[3] - bb[1])
                norm = max(0.84, min(1.16, target_h / cur_h))
                rough, amp_a, amp_p = (1.0, 4.6, 2.6)
            else:
                norm = 1.0
                rough, amp_a, amp_p = (0.5, 2.2, 1.6)
            sc = norm * rng.uniform(1 - 0.06 * rough, 1 + 0.062 * rough)
            sx = sc * rng.uniform(1 - 0.055 * rough, 1 + 0.055 * rough)
            sy = sc * rng.uniform(1 - 0.055 * rough, 1 + 0.055 * rough)
            ang = rng.uniform(-amp_a, amp_a) * realism
            layer = layer.resize((max(1, int(layer.width * sx)), max(1, int(layer.height * sy))), Image.BICUBIC)
            if abs(ang) > 0.4:
                layer = layer.rotate(ang, resample=Image.BICUBIC, expand=True)

    # v20 统一 0.5mm 中性笔基线后叠加人手力度不均与原始微噪
    if gel_style:
        if _is_cjk(ch):
            base_g = _get_cjk_profile(font if isinstance(font, str) else None)['alpha_gamma']
            eff_g = max(0.35, min(1.75, base_g * gamma_var))
            a = layer.split()[3]
            a = a.point(lambda v, g=eff_g: min(255, int(255 * ((v / 255.0) ** g))) if v > 0 else 0)
            layer.putalpha(a)
        elif isinstance(font, str) and font == FONT_MATH_SCRIPT:
            a = layer.split()[3]
            a = a.point(lambda v: min(255, int(255 * ((v / 255.0) ** 1.56))) if v > 0 else 0)
            layer.putalpha(a)
        elif _is_zx_style() and isinstance(font, str) and font == FONT_SYM:
            a = layer.split()[3]
            a = a.point(lambda v: min(255, int(255 * ((v / 255.0) ** 1.05))) if v > 0 else 0)
            layer.putalpha(a)
        elif bold > 0:
            a = layer.split()[3]
            a = Image.blend(a, a.filter(ImageFilter.MaxFilter(3)), min(1.0, bold))
            layer.putalpha(a)
        cur_p = (flow['press'] if flow is not None else 1.0)
        layer = _apply_glyph_hand_pressure(layer, rng, realism, press=cur_p, is_cjk=_is_cjk(ch))
    elif bold > 0:
        a = layer.split()[3]
        a = Image.blend(a, a.filter(ImageFilter.MaxFilter(3)), min(1.0, bold))
        layer.putalpha(a.filter(ImageFilter.GaussianBlur(0.30)))

    if gel_style:
        fl_y = (flow['y_drift'] + flow.get('phrase_y', 0.0)) if flow is not None else 0.0
        jx = int(round(rng.uniform(-0.45, 0.45) * realism - shear_ox))
        jy = int(round((fl_y + rng.uniform(-0.35, 0.35)) * realism))
        _paste_ink_multiply(im, layer, (int(x - 7) + jx, int(y + oy - 7) + jy))
    else:
        jx = int(round(rng.uniform(-2.6, 2.6) * realism - shear_ox))
        jy = int(round(rng.uniform(-amp_p if realism > 0 else 2.0, amp_p if realism > 0 else 2.0) * realism))
        im.paste(layer, (int(x - 7) + jx, int(y + oy - 7) + jy), layer)


def _wobbly_line(d, p0, p1, fill, width, rng, amp=1.2):
    """手画直线：分段点加微抖，避免尺子味。"""
    n = max(4, int(((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2) ** 0.5 / 12))
    pts = []
    for i in range(n + 1):
        u = i / n
        x = p0[0] + (p1[0] - p0[0]) * u
        y = p0[1] + (p1[1] - p0[1]) * u + rng.uniform(-amp, amp)
        pts.append((x, y))
    d.line(pts, fill=fill, width=width, joint='curve')


def _cross_note_slip(im, x, y, w, h, fs, rng, realism, ink):
    """短误笔用回环，长词用来回横划。"""
    width = max(w + 0.12 * fs, 0.56 * fs)
    height = max(h, fs * 0.54)
    strokes = []
    if width < fs or rng.random() < 0.52:
        loops = rng.randint(2, 3) if width < fs else rng.randint(3, 4)
        pts = []
        for k in range(loops * 9 + 1):
            t = k / (loops * 9)
            a = t * loops * math.tau
            v = 0.51 + math.sin(a) * rng.uniform(0.31, 0.49)
            u = 0.19 + 0.62 * t + 0.18 * math.cos(a) - 0.23 * (v - 0.5)
            pts.append((u * width, v * height))
        strokes.append((_catmull_rom_pts(pts, 3), 1.03, 0.72, None))
    else:
        pts = [(0,0.55),(0.49,0.43),(1,0.36),(0.85,0.56),(0.08,0.66),(0.34,0.45),(0.95,0.54)]
        strokes.append((_catmull_rom_pts([(u * width, (v + rng.uniform(-0.08,0.08)) * height)
                                           for u,v in pts], 5), 0.91, 0.78, None))
    strokes.append(([(0, height * 0.78), (width * 0.48, height * 0.55),
                     (width, height * rng.uniform(0.10,0.38))], 1.04, 0.68, None))
    lay, pad = _render_gel_poly_strokes(strokes, width, height, fs, rng, realism, ink,
                                         base_r_mul=0.031, press=1.13)
    _paste_ink_multiply(im, lay, (x + (w-width)/2 - pad, y + (h-height)/2 - pad))


def _draw_gel_scribble_overlay(im, x, y, w, size, rng, realism, ink, compact=False):
    """在误笔上方用同一支 0.4–0.5mm 中性笔叠加利落真实的男生划掉笔触。"""
    s = float(size)
    j = min(1.0, max(0.0, realism))
    r_mul = (0.029 if compact else 0.032) if _is_zx_style() else 0.032
    s_ink = tuple(max(10, c - 4) for c in ink[:3])
    if compact:
        style = rng.choices(
            ['double_slash', 'fast_x', 'bold_strike', 'compact_tangle'],
            weights=[34, 28, 26, 12],
        )[0]
    else:
        style = rng.choices(
            ['bold_strike', 'double_slash', 'fast_x', 'compact_tangle'],
            weights=[30, 26, 22, 22],
        )[0]
    ext_l = s * rng.uniform(0.08, 0.14)
    ext_r = s * rng.uniform(0.10, 0.16)
    bw = max(s * 0.65, float(w) + ext_l + ext_r)
    bh = s * 0.94
    strokes = []
    if style == 'double_slash':
        n = rng.randint(2, 3) if compact else rng.randint(3, 5)
        step = (bw - s * 0.12) / max(1, n - 1) if n > 1 else bw * 0.5
        for k in range(n):
            px = s * 0.06 + k * step + rng.uniform(-1.2, 1.2) * j
            p0 = (px + s * 0.10, bh * rng.uniform(0.16, 0.26))
            p1 = (px - s * 0.12, bh * rng.uniform(0.74, 0.86))
            strokes.append(([p0, (0.5 * (p0[0] + p1[0]) + rng.uniform(-1.2, 1.2), 0.5 * (p0[1] + p1[1])), p1], 0.92, 0.84, None))
        if not compact:
            strokes.append(([(s * 0.02, bh * 0.52), (bw * 0.5, bh * 0.48), (bw - s * 0.02, bh * 0.43)], 0.96, 0.86, None))
    elif style == 'bold_strike':
        n = rng.randint(2, 3) if compact else rng.randint(3, 4)
        for k in range(n):
            yy = bh * (0.32 + k * (0.36 / max(1, n - 1))) + rng.uniform(-1.6, 1.6) * j
            tilt = rng.uniform(-s * 0.14, s * 0.06) * j
            p0 = (s * 0.02 + rng.uniform(-1.5, 1.5), yy - tilt * 0.4)
            p1 = (bw - s * 0.02 + rng.uniform(-1.5, 1.5), yy + tilt * 0.6)
            strokes.append(([p0, (0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]) + rng.uniform(-1.5, 1.5)), p1], 0.96, 0.86, None))
    elif style == 'fast_x':
        strokes.append(([(s * 0.04, bh * 0.18), (bw * 0.50, bh * 0.50), (bw - s * 0.04, bh * 0.82)], 0.94, 0.86, None))
        strokes.append(([(bw - s * 0.04, bh * 0.16), (bw * 0.50, bh * 0.50), (s * 0.04, bh * 0.84)], 0.94, 0.84, None))
        strokes.append(([(s * 0.02, bh * 0.50), (bw - s * 0.02, bh * 0.46)], 0.95, 0.86, None))
    else:
        pts = []
        steps = rng.randint(7, 10)
        for k in range(steps + 1):
            px = s * 0.04 + (bw - s * 0.08) * (k / steps) + rng.uniform(-2.0, 2.0) * j
            py = bh * (0.24 if k % 2 == 0 else 0.78) + rng.uniform(-2.0, 2.0) * j
            pts.append((px, py))
        strokes.append((pts, 0.92, 0.85, None))
        strokes.append(([(s * 0.02, bh * 0.52), (bw - s * 0.02, bh * 0.44)], 0.95, 0.86, None))

    lay, pad = _render_gel_poly_strokes(strokes, bw, bh, s, rng, j, s_ink, base_r_mul=r_mul, press=1.08 if compact else 1.15)
    _paste_ink_multiply(im, lay, (x - ext_l - pad, y - s * 0.80 - pad))


def _scribble(im, x, y, w, size, rng, realism=1.0, gel_style=False):
    """涂改：划杠 / 双杠 / 涂黑 / 圈掉 / 打叉，随机取一种。"""
    d = ImageDraw.Draw(im)
    col = ((22, 24, 28, 255) if gel_style else (26, 30, 38)) if rng.random() < 0.7 else ((54, 58, 66, 255) if gel_style else (74, 80, 92))
    cy = y - size * 0.32                       # 字身中部
    x0, x1 = x - size * 0.06, x + w + size * 0.06
    if gel_style:
        style = rng.choices(['strike1', 'strike2', 'cross_x', 'loop_scribble'], weights=[42, 26, 14, 18])[0]
    else:
        style = rng.choices(['bar', 'bar2', 'circle', 'cross'], weights=[54, 28, 8, 10])[0]
    if style in ('bar', 'bar2', 'strike1', 'strike2'):
        n = 2 if style in ('bar2', 'strike2') else 1
        for i in range(n):
            dy = (i - (n - 1) / 2) * size * 0.20 + rng.uniform(-1.5, 1.5)
            tilt = rng.uniform(-size * 0.16, size * 0.14) if gel_style else rng.uniform(-size * 0.1, size * 0.1)
            _wobbly_line(d, (x0, cy + dy - tilt * 0.5),
                         (x1, cy + dy + tilt * 0.5),
                         col, rng.choice([2, 2, 3]), rng)
    elif style == 'cross_x':
        _wobbly_line(d, (x0, cy - size * 0.28), (x1, cy + size * 0.28), col, 2, rng)
        _wobbly_line(d, (x0, cy + size * 0.26), (x1, cy - size * 0.26), col, 2, rng)
    elif style == 'loop_scribble':
        # 0.5mm 中性笔紧密绕圈涂改（绝不涂成实心大黑块）
        pts = []
        steps = rng.randint(7, 11)
        for k in range(steps + 1):
            px = x0 + (x1 - x0) * (k / steps) + rng.uniform(-2.0, 2.0)
            py = cy + ((-1 if k % 2 == 0 else 1) * size * rng.uniform(0.18, 0.34))
            pts.append((px, py))
        d.line(pts, fill=col, width=2, joint='curve')
    elif style == 'circle':
        # 圈掉：略不闭合的椭圆
        pad = size * 0.08
        d.arc([x0 - pad, cy - size * 0.42, x1 + pad, cy + size * 0.38],
              start=rng.uniform(-25, 20), end=rng.uniform(320, 400), fill=col, width=2)
    else:
        _wobbly_line(d, (x0, cy - size * 0.36), (x1, cy + size * 0.32), col, 2, rng)
        _wobbly_line(d, (x0, cy + size * 0.34), (x1, cy - size * 0.34), col, 2, rng)


def _tokenize_line(s, fs, rng):
    """将一行数学文本解析成 token 列表（支持嵌套 √(...)、∫、Σ/∑、^ 上标、| 竖线）。"""
    row = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == '∫':
            lo, hi, j = _parse_integral(s, i)
            row.append(('i', (lo, hi), None, _integral_width(fs, lo, hi)))
            i = j
            continue
        if ch == '√':
            if i + 1 < n and s[i + 1] == '(':
                inner, j = _read_group(s, i + 1)
                sub_tokens = _tokenize_line(inner, fs, rng) if inner else []
                i = j
            elif i + 1 < n and (s[i + 1].isalnum() or s[i + 1] in 'π∞αβγδεθλμξρσφψω'):
                k = i + 2
                while k < n and s[k] in SUBSUP:
                    k += 1
                if k < n and s[k] == '^':
                    if k + 1 < n and s[k + 1] == '(':
                        _, k = _read_group(s, k + 1)
                    elif k + 1 < n:
                        k += 2
                sub_tokens = _tokenize_line(s[i + 1:k], fs, rng)
                i = k
            else:
                sub_tokens = []
                i += 1
            sub_w = sum((t[3] + fs * 0.042) * 1.04 for t in sub_tokens) if sub_tokens else fs * 0.42
            total_w = fs * 0.48 + sub_w + fs * 0.14
            row.append(('r', sub_tokens, None, total_w))
            continue
        if ch in ('−', '–'):
            row.append(('m', None, None, fs * 0.56))
            i += 1
            continue
        if ch in ('Σ', '∑'):
            row.append(('s', None, None, fs * 0.99))
            i += 1
            continue
        if ch == '^' and i + 1 < n and s[i + 1] != '(':
            # 单字符上标：`e^t`、`e^x`、`2^n`。以前 ^ 直接丢弃、t 落在基线，
            # 渲染成「et dt」——数学上就变成 e 乘 t 了。
            g1 = s[i + 1]
            row.append(('u', g1, None, _sup_group_w(fs, g1)))
            i += 2
            continue
        if ch == '^' and i + 1 < n and s[i + 1] == '(':
            # 非积分号场景的多字符上标：`e^(x²)`、`e^(−y²)`、`x^(1/2)`。
            # 以前 ^ 在 SKIP_CHARS 里被直接丢掉，括号留在正文，渲染成
            # 「e(x²)」「e(−y²)」——读起来是 e 乘以括号，数学上完全错。
            k, dep = i + 1, 0
            while k < n:
                if s[k] == '(':
                    dep += 1
                elif s[k] == ')':
                    dep -= 1
                    if dep == 0:
                        break
                k += 1
            inner = s[i + 2:k].strip() if k < n else ''
            if inner:
                row.append(('u', inner, None, _sup_group_w(fs, inner)))
                i = k + 1 if k < n else n
                continue
        if ch == '|':
            lo, hi, j = _parse_integral(s, i)
            if lo or hi:
                row.append(('b', (lo, hi), None, _bar_width(fs, lo, hi)))
                i = j
                continue
        f = _pick_font(ch, rng, fs)
        row.append(('c', ch, f, _char_w(ch, f, fs)))
        i += 1
    return row


def _draw_token(im, tok, x, yb, fs, rng, realism, ink_line, slope=0.0, gel_style=False, fixed_ink=None, flow=None):
    """绘制单个 token 并返回实际横向前进量。"""
    kind, payload, f, box = tok
    cw = box[0] if isinstance(box, tuple) else box
    ink = fixed_ink if fixed_ink is not None else _ink(rng, realism, ink_line, gel_style=gel_style)
    adv = cw * (rng.uniform(0.975, 1.02) if gel_style else rng.uniform(0.97, 1.05))
    if kind == 'i':
        lo, hi = payload
        adv = _draw_integral(im, x, yb, fs, rng, realism, ink, lo, hi, gel_style=gel_style, flow=flow)
    elif kind == 'b':
        lo, hi = payload
        adv = _draw_bar(im, x, yb, fs, rng, realism, ink, lo, hi, gel_style=gel_style)
    elif kind == 's':
        _draw_sigma(im, x, yb, fs, rng, realism, ink, gel_style=gel_style)
    elif kind == 'r':
        adv = _draw_radical(im, x, yb, fs, rng, realism, ink,
                            sub_tokens=payload, slope=slope, ink_line=ink_line, gel_style=gel_style)
    elif kind == 'u':
        if gel_style and isinstance(payload, tuple):
            u_fs, u_toks, u_w, u_asc, u_desc = payload
            u_y = yb - fs * 0.48 - max(0.0, u_desc - u_fs * 0.20)
            _draw_tokens_2d(im, u_toks, x, u_y, u_fs, rng, realism * 0.45, ink_line,
                            slope=slope, fixed_ink=fixed_ink, gel_style=True)
            adv = u_w + fs * 0.06
        else:
            # 上标组：字号 0.72、基线抬高 0.30，内部 ² 会再叠一层上标
            _draw_inline(im, payload, x, yb - fs * 0.30,
                         max(9, int(round(fs * 0.72))), rng, realism, ink, gel_style=gel_style)
    elif kind == 'sub':
        s_fs, s_toks, s_w, s_asc, s_desc = payload
        s_y = yb + fs * 0.24
        _draw_tokens_2d(im, s_toks, x, s_y, s_fs, rng, realism * 0.45, ink_line,
                        slope=slope, fixed_ink=fixed_ink, gel_style=gel_style)
        adv = s_w + fs * 0.05
    elif kind == 'm':
        _draw_minus(im, x, yb, fs, rng, realism, ink, gel_style=gel_style)
    elif kind == 'frac':
        adv = _draw_frac_2d(im, payload, x, yb, fs, rng, realism, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style)
    elif kind == 'lim':
        adv = _draw_lim_2d(im, payload, x, yb, fs, rng, realism, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style)
    elif kind == 'cases':
        adv = _draw_cases_2d(im, payload, x, yb, fs, rng, realism, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style)
    elif kind == 'note_slip':
        _, mistaken = payload
        # 隔离误笔，按实际墨迹范围划掉，避免越过相邻运算符。
        scratch = Image.new('RGBA', (math.ceil(cw + fs), math.ceil(fs * 2.5)))
        _draw_tokens_2d(scratch, mistaken, fs * 0.4, fs * 1.55, fs, rng, realism,
                        ink_line, fixed_ink=ink, gel_style=True)
        box = scratch.getbbox()
        if box:
            mark = scratch.crop(box)
            left = x + 0.5 * (cw - mark.width)
            top = yb - fs * 0.34 - mark.height * 0.5
            _paste_ink_multiply(im, mark, (left, top))
            _cross_note_slip(im, left, top, mark.width, mark.height, fs, rng, realism, ink)
        adv = cw
    elif kind == 'scribble':
        _slip_s, sub_toks = payload
        sub_adv = _draw_tokens_2d(im, sub_toks, x, yb, fs, rng, realism, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style, flow=flow)
        _draw_gel_scribble_overlay(im, x, yb, max(sub_adv, cw * 0.85), fs, rng, realism, ink, compact=False)
        adv = max(sub_adv, cw) + fs * (0.28 if _is_zx_style() else 0.18)
    elif kind == 'correct_above':
        wrong_toks, real_toks, sub_fs = payload
        wrong_adv = _draw_tokens_2d(im, wrong_toks, x, yb, fs, rng, realism * 0.75, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style, flow=flow)
        _draw_gel_scribble_overlay(im, x, yb, max(wrong_adv, fs * 0.6), fs, rng, realism, ink, compact=True)
        real_w_sm, _ra, _rd = _measure_tokens_2d(real_toks, sub_fs)
        x_fix = x + max(0.0, (cw - real_w_sm) * 0.42) + rng.uniform(-2.0, 4.0) * realism
        y_fix = yb - fs * 0.76 + rng.uniform(-1.5, 1.5) * realism
        _draw_tokens_2d(im, real_toks, x_fix, y_fix, sub_fs, rng, realism * 0.65, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style, flow=flow)
        adv = max(wrong_adv, cw) + fs * 0.14
    else:
        _draw_glyph(im, payload, x, yb, fs, f, rng, realism, ink, gel_style=gel_style, flow=flow)
    return adv


# ============ 2D 手写数学排版（竖式分式 / lim 下标 / 分段大括号） ============

_FRAC_STOP_CH = set('→←↔⇒⇔=+<>,，。；：≤≥≠·!！?？{}')


def _is_math_func_word(toks):
    s = ''.join(t[1] for t in toks if t[0] == 'c')
    return s in ('sin', 'cos', 'tan', 'cot', 'sec', 'csc', 'ln', 'log', 'exp')


def _strip_outer_parens(raw):
    s = raw.strip()
    while len(s) >= 2 and s[0] == '(' and s[-1] == ')':
        dep = 0
        matched = True
        for k, c in enumerate(s):
            if c == '(':
                dep += 1
            elif c == ')':
                dep -= 1
                if dep == 0 and k < len(s) - 1:
                    matched = False
                    break
        if matched and dep == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


_REL_OPS = set('=≤≥→')


def _measure_tokens_2d(toks, fs):
    """计算 token 序列的总宽、上伸高度 asc、下探深度 desc。"""
    if not toks:
        return 0.0, fs * 0.85, fs * 0.15
    w = 0.0
    asc = fs * 0.72
    desc = fs * 0.14
    gap = fs * 0.026
    for idx, tok in enumerate(toks):
        if idx > 0:
            prev_k = toks[idx - 1][0]
            if tok[0] in ('u', 'r', 'b'):
                w += fs * 0.10
            elif tok[0] == 'c' and tok[1] in SUP:
                w += fs * 0.07
            if tok[0] == 'b' and prev_k in ('frac', 'u'):
                w += fs * 0.14
            if (tok[0] == 'c' and tok[1] in _REL_OPS) or (prev_k == 'c' and toks[idx - 1][1] in _REL_OPS):
                w += fs * 0.055
        box = tok[3]
        tw, ta, td = box if isinstance(box, tuple) else (box, fs * 0.88, fs * 0.16)
        w += tw
        if idx < len(toks) - 1:
            # 紧致连接 sin/cos/tan/ln/dx/dt/du，增强手写连贯感
            nxt = toks[idx + 1]
            if (tok[0] == 'c' and nxt[0] == 'c'
                    and str(tok[1]).isalpha() and ord(str(tok[1])) < 128
                    and str(nxt[1]).isalpha() and ord(str(nxt[1])) < 128):
                w += fs * (0.075 if _is_zx_style() and tok[1] == 'd' else (0.01 if _is_zx_style() else -0.025))
            else:
                w += gap
        if ta > asc:
            asc = ta
        if td > desc:
            desc = td
    return w, asc, desc


def _draw_hand_hline(im, x0, y0, x1, y1, size, rng, realism, ink):
    """4× 超采样手绘分式横线（稳健平直微抬 + 自然弧长压感）。"""
    y1_tilted = y1 - max(1.0, abs(x1 - x0)) * rng.uniform(0.006, 0.016) * min(1.0, realism)
    pad = max(8, int(round(size * 0.35)))
    lx0 = min(x0, x1) - pad
    ly0 = min(y0, y1_tilted) - pad
    lx1 = max(x0, x1) + pad
    ly1 = max(y0, y1_tilted) + pad
    lw0 = max(4, int(round(lx1 - lx0)))
    lh0 = max(4, int(round(ly1 - ly0)))
    SS = 4
    layer = Image.new('RGBA', (lw0 * SS, lh0 * SS), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    dx, dy = x1 - x0, y1_tilted - y0
    seg_len = max(1.0, (dx * dx + dy * dy) ** 0.5)
    nx, ny = -dy / seg_len, dx / seg_len
    bow = rng.uniform(-0.55, 0.55) * realism * (1.65 if _is_zx_style() else 1.0)
    base_r = max(1.0, size * (0.028 if _is_zx_style() else 0.032) * SS)
    p_knots = [rng.uniform(0.86, 1.10) for _ in range(4)]
    steps = max(12, int(round(seg_len * 2.2)))
    for k in range(steps + 1):
        u = k / steps
        kf = u * 3.0
        k0 = min(2, int(kf))
        p_u = p_knots[k0] + (p_knots[k0 + 1] - p_knots[k0]) * (kf - k0)
        arch = math.sin(math.pi * u) * bow
        px = (x0 - lx0 + dx * u + nx * arch) * SS
        py = (y0 - ly0 + dy * u + ny * arch) * SS
        r = base_r * (0.94 + 0.10 * p_u) * (0.96 + 0.08 * rng.random())
        a_st = int(max(168, min(255, 255 * (0.80 + 0.22 * p_u))))
        ld.ellipse([px - r, py - r, px + r, py + r], fill=ink + (a_st,))
    layer = layer.resize((lw0, lh0), Image.LANCZOS)
    im.paste(layer, (int(round(lx0)), int(round(ly0))), layer)


def _draw_hand_brace(im, x, top_y, bot_y, size, rng, realism, ink):
    """4× 超采样手绘左大括号 `{`，带中段左尖折。"""
    H = max(size * 1.4, bot_y - top_y)
    W = size * 0.44
    pad = 10
    lw0 = max(8, int(round(W + pad * 2)))
    lh0 = max(12, int(round(H + pad * 2)))
    SS = 4
    layer = Image.new('RGBA', (lw0 * SS, lh0 * SS), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    base_r = max(1.0, size * 0.034 * SS)

    # 关键控制点（u=0 顶 → 0.5 中尖 → 1.0 底）
    mid_y = H * 0.50 + rng.uniform(-2.0, 2.0) * realism
    pts = []
    n_half = 45
    for k in range(n_half + 1):
        t = k / n_half
        # 上半段：从右上 (0.95W, 0) 弯到中竖 (0.50W, 0.42H) 再尖折到左尖 (0.08W, 0.50H)
        if t < 0.25:
            u = t / 0.25
            px = W * (0.95 - 0.43 * (1 - (1 - u) ** 2))
            py = mid_y * (0.14 * u)
        elif t < 0.80:
            u = (t - 0.25) / 0.55
            px = W * (0.52 - 0.04 * math.sin(math.pi * u))
            py = mid_y * (0.14 + 0.72 * u)
        else:
            u = (t - 0.80) / 0.20
            px = W * (0.50 - 0.42 * (u ** 1.4))
            py = mid_y * (0.86 + 0.14 * u)
        pts.append((px, py))
    for k in range(1, n_half + 1):
        t = k / n_half
        # 下半段：从左尖 (0.08W, 0.50H) 回到中竖再弯到右下 (0.95W, H)
        if t < 0.20:
            u = t / 0.20
            px = W * (0.08 + 0.42 * (1 - (1 - u) ** 1.4))
            py = mid_y + (H - mid_y) * (0.14 * u)
        elif t < 0.75:
            u = (t - 0.20) / 0.55
            px = W * (0.50 + 0.02 * math.sin(math.pi * u))
            py = mid_y + (H - mid_y) * (0.14 + 0.72 * u)
        else:
            u = (t - 0.75) / 0.25
            px = W * (0.52 + 0.43 * (u ** 2))
            py = mid_y + (H - mid_y) * (0.86 + 0.14 * u)
        pts.append((px, py))

    for idx, (px, py) in enumerate(pts):
        u = idx / max(1, len(pts) - 1)
        r = base_r * (0.88 + 0.16 * math.sin(math.pi * u))
        sx = (pad + px) * SS
        sy = (pad + py) * SS
        ld.ellipse([sx - r, sy - r, sx + r, sy + r], fill=ink + (255,))
    layer = layer.resize((lw0, lh0), Image.LANCZOS)
    im.paste(layer, (int(round(x - pad)), int(round(top_y - pad))), layer)
    return W


def _draw_frac_2d(im, payload, x, yb, fs, rng, realism, ink_line, slope=0.0, fixed_ink=None, gel_style=True):
    sub_fs, num_toks, den_toks, nw, nasc, ndesc, dw, dasc, ddesc, w = payload
    bar_y = yb - fs * 0.33
    num_y = bar_y - fs * 0.10 - ndesc
    den_y = bar_y + fs * 0.12 + dasc
    ink = fixed_ink if fixed_ink is not None else _ink(rng, realism, ink_line, gel_style=gel_style)
    is_zx = _is_zx_style()
    tilt = (rng.uniform(-0.048, 0.022) if is_zx else (rng.uniform(-0.022, -0.002) if gel_style else rng.uniform(-0.014, 0.014))) * w * realism
    bar_l = x + fs * (rng.uniform(0.01, 0.07) if is_zx else 0.04)
    bar_r = x + w - fs * (rng.uniform(0.00, 0.08) if is_zx else 0.04)
    if is_zx:
        tilt = max(-fs * 0.18, min(fs * 0.14, tilt * 2.1))
        bar_l -= fs * rng.uniform(-0.05, 0.15) * realism
        bar_r += fs * rng.uniform(-0.09, 0.07) * realism
    start_y = bar_y - tilt / 2 if is_zx else bar_y
    _draw_hand_hline(im, bar_l, start_y, bar_r, start_y + tilt, fs, rng, realism, ink)
    nx = x + (w - nw) * 0.5 + (rng.uniform(-4.5, 4.5) * realism if is_zx else 0.0)
    dx = x + (w - dw) * 0.5 + (rng.uniform(-4.5, 4.5) * realism if is_zx else 0.0)
    _draw_tokens_2d(im, num_toks, nx, num_y, sub_fs, rng, realism * 0.65, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style)
    _draw_tokens_2d(im, den_toks, dx, den_y, sub_fs, rng, realism * 0.65, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style)
    return w + (fs * 0.12 if gel_style and is_zx else 0)


def _draw_lim_2d(im, payload, x, yb, fs, rng, realism, ink_line, slope=0.0, fixed_ink=None, gel_style=True):
    sb, sub_toks, lim_w, sub_w, sub_asc, sub_desc, w = payload
    lim_x = x + (w - lim_w) * 0.5
    cx = lim_x
    is_zx = _is_zx_style()
    lim_font = FONT_SYM if is_zx else FONT_MATH_SCRIPT
    lim_sz = max(10, int(round(fs * (1.08 if is_zx else 1.0))))
    for ch in 'lim':
        f = _font(lim_font, lim_sz)
        ink = fixed_ink if fixed_ink is not None else _ink(rng, realism, ink_line, gel_style=gel_style)
        _draw_glyph(im, ch, cx, yb, fs, f, rng, realism * 0.6, ink, gel_style=gel_style)
        cx += _char_w(ch, f, fs, gel_style=gel_style) + fs * 0.02
    sub_x = x + (w - sub_w) * 0.5
    sub_y = yb + sub_asc + fs * 0.10
    _draw_tokens_2d(im, sub_toks, sub_x, sub_y, sb, rng, realism * 0.45, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style)
    return w


def _draw_cases_2d(im, payload, x, yb, fs, rng, realism, ink_line, slope=0.0, fixed_ink=None, gel_style=True):
    b_fs, branches, box_h, total_w = payload
    center_y = yb - fs * 0.33
    top_y = center_y - box_h * 0.5
    bot_y = center_y + box_h * 0.5
    ink = fixed_ink if fixed_ink is not None else _ink(rng, realism, ink_line, gel_style=gel_style)
    bw_brace = _draw_hand_brace(im, x, top_y, bot_y, fs, rng, realism, ink)
    cur_y = top_y
    line_gap = fs * 0.22
    bx = x + bw_brace + fs * 0.16
    for toks, _bw, basc, bdesc in branches:
        by = cur_y + basc
        _draw_tokens_2d(im, toks, bx, by, b_fs, rng, realism * 0.75, ink_line, slope=slope, fixed_ink=fixed_ink, gel_style=gel_style)
        cur_y += basc + bdesc + line_gap
    return total_w


def _draw_tokens_2d(im, toks, x, y_base, fs, rng, realism, ink_line, slope=0.0, fixed_ink=None, gel_style=True, wave=None, flow=None):
    """按基线（支持倾斜、空白纸微浪与 AR(1) 手写运动流）绘制一排 2D token，返回总前进量。"""
    cx = x
    gap = fs * 0.026
    is_zx = _is_zx_style()
    if flow is None and gel_style:
        flow = _new_hand_flow(rng, realism)
    top_row = (wave is not None)
    zx_dy = (rng.uniform(-8.5, 4.5) if top_row else rng.uniform(-1.2, 1.2)) * realism if (is_zx and realism > 0) else 0.0
    zx_tilt = rng.uniform(-0.008, 0.006) * realism if (is_zx and top_row and realism > 0) else 0.0
    zx_amp = rng.uniform(2.8, 6.3) * realism if (is_zx and top_row and realism > 0) else 0.0
    zx_phase = rng.uniform(0.0, 6.28) if (is_zx and top_row and realism > 0) else 0.0
    # 停顿后重新落笔，短词内逐渐收紧。限制水平累计偏移，保留换行预算。
    notebook = bool(wave and wave.get('notebook') and is_zx)
    if notebook:
        zx_dy *= 0.42
        zx_amp *= 0.56
    run_end = 0
    offset = lift = pace = 0.0
    for idx, tok in enumerate(toks):
        if flow is not None:
            _step_hand_flow(flow, rng, realism)
        if idx > 0:
            prev_k = toks[idx - 1][0]
            if tok[0] in ('u', 'r', 'b'):
                cx += fs * 0.10
            elif tok[0] == 'c' and tok[1] in SUP:
                cx += fs * 0.07
            if tok[0] == 'b' and prev_k in ('frac', 'u'):
                cx += fs * 0.14
            if (tok[0] == 'c' and tok[1] in _REL_OPS) or (prev_k == 'c' and toks[idx - 1][1] in _REL_OPS):
                cx += fs * (rng.uniform(0.05, 0.13) if is_zx else 0.055)
        if wave is not None:
            dx_line = cx - wave['x0']
            amp_eff = max(wave['amp'], zx_amp) if is_zx else wave['amp']
            tilt_eff = wave['tilt'] + zx_tilt
            yb = y_base + zx_dy + tilt_eff * dx_line + amp_eff * math.sin(wave['phase'] + wave['freq'] * dx_line / 300.0) + rng.uniform(-0.35, 0.35) * realism
        else:
            dx_line = cx - x
            yb = y_base + zx_dy + (slope + zx_tilt) * dx_line + zx_amp * math.sin(zx_phase + dx_line / 190.0) + rng.uniform(-0.35, 0.35) * realism
        eff_ink_line = ink_line + (flow['ink_drift'] if flow is not None else 0.0)
        if is_zx and top_row and realism > 0:
            prev = toks[idx-1] if idx else None
            if idx == 0 or (prev[0] == 'c' and prev[1] in '，。,:：； =→'):
                pace = rng.uniform(-0.047, 0.045)
                lift = rng.uniform(-0.14, 0.12)
                if idx:
                    offset += rng.uniform(0.01, 0.16 if notebook else 0.39) * fs
            elif tok[0] == 'c' and tok[1] not in SUBSUP:
                offset += pace * fs if prev[0] == 'c' else 0
                lift = 0.84 * lift + rng.uniform(-0.045, 0.045)
            offset = max(-0.55 * fs, min(1.05 * fs, offset))
            yb += fs * lift * realism * (0.60 if notebook else 1.0)
        if is_zx and flow is not None and realism > 0:
            if idx >= run_end:
                flow.pop('letter_run', None)
                flow.pop('exit_point', None)
                if tok[0] == 'c' and tok[1] in _NOTE_PATHS and tok[1].islower():
                    run_end = idx + 1
                    while run_end < len(toks):
                        tag, letter = toks[run_end][:2]
                        if tag != 'c' or letter not in _NOTE_PATHS or not letter.islower():
                            break
                        run_end += 1
                    if run_end > idx + 1:
                        flow['letter_run'] = (flow['sc'], flow['sh_lat'] + rng.uniform(0.04, 0.18),
                                              flow['phrase_y'] + flow['y_drift'])
            elif tok[1] != 'x' and toks[idx - 1][1] != 'd':
                cx -= fs * 0.024 * min(realism, 1)
        adv = _draw_token(im, tok, cx + offset * realism, yb, fs, rng, realism, eff_ink_line, slope=slope, gel_style=gel_style, fixed_ink=fixed_ink, flow=flow)
        cx += adv
        if idx < len(toks) - 1:
            nxt = toks[idx + 1]
            if (tok[0] == 'c' and str(tok[1]) in ('(', '（')) or (nxt[0] == 'c' and str(nxt[1]) in ('(', '（', ')', '）')):
                cx += fs * 0.032
            elif (tok[0] == 'c' and nxt[0] == 'c'
                    and str(tok[1]).isalpha() and ord(str(tok[1])) < 128
                    and str(nxt[1]).isalpha() and ord(str(nxt[1])) < 128):
                cx += fs * (0.075 if is_zx and tok[1] == 'd' else (0.01 if is_zx else -0.015))
            elif (tok[0] == 'c' and nxt[0] == 'c'
                    and str(tok[1]).isalnum() and ord(str(tok[1])) < 128
                    and str(nxt[1]).isalnum() and ord(str(nxt[1])) < 128):
                cx += fs * 0.012
            else:
                if is_zx and realism > 0:
                    if tok[0] == 'c' and nxt[0] == 'c' and _is_cjk(str(tok[1])) and _is_cjk(str(nxt[1])):
                        cx += rng.uniform(-0.035, 0.060) * fs * realism
                    else:
                        cx += gap * rng.uniform(0.55, 1.85)
                    if tok[0] == 'c' and str(tok[1]) in ('，', ',', '。', '：', ':', '=', '→') and rng.random() < 0.62:
                        cx += rng.uniform(1.0, 4.0 if notebook else 10.0) * realism
                else:
                    cx += gap * (rng.uniform(0.85, 1.15) if realism > 0 else 1.0)
    if flow is not None:
        flow.pop('letter_run', None)
        flow.pop('exit_point', None)
    return cx - x + offset * realism


_CJK_SLIP_PAIRS = {
    '极限': ['导数', '积分'],
    '积分': ['微分', '极限'],
    '微分': ['积分'],
    '原式': ['上式'],
    '法则': ['定理', '公式'],
    '定理': ['公式', '法则'],
    '函数': ['级数'],
    '递增': ['递减'],
    '递减': ['递增'],
    '连续': ['可导'],
    '证明': ['解：'],
    '定义': ['性质'],
    '概念': ['性质'],
    '不等式': ['方程'],
    '洛必达': ['泰勒'],
    '由': ['因'],
    '故': ['则'],
    '所以': ['因为'],
    '此时': ['因此'],
    '存在': ['任意'],
}

_ASCII_SLIP_PAIRS = {
    'sin': ['cos'],
    'cos': ['sin'],
    'tan': ['cot'],
    'cot': ['tan'],
    'ln': ['log'],
    'dx': ['dt'],
    'dt': ['dx'],
    'du': ['dx'],
    'x²': ['x³'],
    'x³': ['x²'],
    '2x': ['3x'],
    '3x': ['2x'],
}


def _find_slip_candidates(row):
    """在一行 token 中查找语义合乎逻辑的可涂改修正位置，返回 [(s_idx, e_idx, wrong_s, real_s, is_preset)]."""
    cands = []
    n = len(row)
    i = 0
    while i < n:
        if row[i][0] != 'c':
            i += 1
            continue
        # 跳过前缀序号
        if i <= 3 and str(row[i][1]) in ('（', '(', '1', '2', '3', '4', '5', '6', '7', '8', '9'):
            i += 1
            continue
        matched = False
        for span in (3, 2, 1):
            if i + span > n:
                continue
            if any(row[k][0] != 'c' for k in range(i, i + span)):
                continue
            seg = ''.join(str(row[k][1]) for k in range(i, i + span))
            if seg in _CJK_SLIP_PAIRS:
                cands.append((i, i + span, _CJK_SLIP_PAIRS[seg], seg, True))
                i += span
                matched = True
                break
            if seg in _ASCII_SLIP_PAIRS:
                cands.append((i, i + span, _ASCII_SLIP_PAIRS[seg], seg, True))
                i += span
                matched = True
                break
        if matched:
            continue
        # 兜底：非标题非标点的 2 字中文短语
        if (i + 2 <= n and row[i][0] == 'c' and row[i + 1][0] == 'c'
                and _is_cjk(str(row[i][1])) and _is_cjk(str(row[i + 1][1]))
                and str(row[i][1]) not in _NO_SCRIBBLE and str(row[i + 1][1]) not in _NO_SCRIBBLE):
            seg2 = str(row[i][1]) + str(row[i + 1][1])
            cands.append((i, i + 2, ['原' + seg2[1], '设' + seg2[1]], seg2, False))
        i += 1
    return cands


def _note_slips(row):
    """只在有明确混淆关系的词、系数或二元运算处模拟误笔。"""
    plain = ''.join(v if k == 'c' else '−' if k == 'm' else ' ' for k, v, *_ in row)
    if len(plain) != len(row):
        return
    if (not plain or _is_header_line(plain) or plain.startswith(('答案', '答：', '结论', '故原式', '综上', '因此', '故得'))
            or plain.replace(' ', '').rstrip('。；.').endswith(('+C', '+c'))):
        return
    # 每一项和原 token 一一对应，复合分式、根号和上下限内部不插笔。
    for i, token in enumerate(row):
        if token[0] not in ('c', 'm'):
            continue
        ch = plain[i]
        left, right = plain[:i].rstrip(), plain[i+1:].lstrip()
        if ch in '+−-' and left and right and left[-1] not in '(（=+−-,' and right[0] not in '）)=':
            if any(t[0] in ('frac', 'i', 'lim') or t[:2] == ('c', '=') for t in row[:i]):
                yield i, '−' if ch == '+' else '+', 4
        if ch in '2345' and i+1 < len(row) and plain[i+1] in 'xtynu' and not plain[i-1:i].isdigit():
            yield i, '2' if ch != '2' else '3', 5
        if ch in 'xtynu' and plain[i+1:i+2] in ('²', '³'):
            yield i, ch + ('²' if plain[i+1] == '³' else '³'), 5
        for word in ('sin', 'cos', 'tan', 'cot', 'dx', 'dt', 'du'):
            if plain.startswith(word, i) and not (i and plain[i-1].isascii() and plain[i-1].isalpha()):
                yield i, _ASCII_SLIP_PAIRS[word][0], 3
        if plain.startswith(('递增', '递减', '极大', '极小', '最大', '最小'), i):
            yield i, plain[i] + {'增':'减','减':'增','大':'小','小':'大'}[plain[i+1]], 2


def _place_note_slips(refs, fs, rng, mode):
    # 只插入被划掉的误笔，正确一项始终沿用原始 token，保持公式归属及字号。
    quota = 1 if mode == 'low' else 2 if mode == 'high' else (
        1 if len(refs) < 12 else 2 if len(refs) >= 24 else rng.choices((1, 2), (0.4, 0.6))[0])
    choices = []
    for setter, row, width, idx in refs:
        if len(row) < 3:
            continue
        room = width - _measure_tokens_2d(row, fs)[0]
        for pos, wrong, weight in _note_slips(row):
            tokens = _tokenize_line_2d(wrong, fs, rng, gel_style=True, compact_frac=True, allow_scribble=False)
            ww, _, _ = _measure_tokens_2d(tokens, fs)
            extra = max(0.62 * fs, ww) + 0.52 * fs
            if extra + fs * (1.4 if width < 20 * fs else 3.6) > room:
                continue
            choices.append((idx, setter, row, pos, wrong, tokens, extra, weight))
    for _ in range(quota):
        if not choices:
            break
        idx, setter, row, pos, wrong, tokens, extra, _weight = rng.choices(
            choices, weights=[item[-1] for item in choices])[0]
        mark = ('note_slip', (wrong, tokens), None, (extra, fs * 0.84, fs * 0.12))
        setter(row[:pos] + [mark] + row[pos:])
        choices = [item for item in choices if abs(item[0] - idx) >= 3 and item[4] != wrong]


def _apply_page_corrections(page_items, fs, rng, full_w, col_w, gel_style=True):
    """按页精准控制 1~2 处真实「写错→涂掉→上方修正 / 行内重写」；off 时严格 0 处。"""
    lvl = _effective_scribble_level()
    if lvl <= 0 or not page_items:
        return

    ctx = _get_cjk_ctx()
    sm = (ctx.get('scribble_mode') or 'auto').lower()

    # 收集可替换行引用: (setter, row, avail_w, global_idx)
    row_refs = []
    for ii, item in enumerate(page_items):
        if item[0] == 'col':
            rows = item[1]
            for ri, r in enumerate(rows):
                def _mk_col_setter(rs=rows, idx=ri):
                    return lambda nr: rs.__setitem__(idx, nr)
                row_refs.append((_mk_col_setter(), r, col_w, len(row_refs)))
        else:
            r = item[1]
            def _mk_full_setter(p_items=page_items, idx=ii, it=item):
                return lambda nr: p_items.__setitem__(idx, (it[0], nr) + it[2:])
            row_refs.append((_mk_full_setter(), r, full_w, len(row_refs)))

    if _is_zx_style():
        _place_note_slips(row_refs, fs, rng, sm)
        return

    # 决定本页涂改配额：low->1, high->2, auto->短页1处 / 常规页1~2处
    if lvl == 1:
        quota = 1
    elif sm == 'high':
        quota = 2
    else:
        if len(row_refs) <= 5:
            quota = 1
        elif _is_zx_style():
            quota = rng.choices([1, 2], weights=[25, 75])[0]
        else:
            quota = rng.choices([1, 2], weights=[45, 55])[0]

    # 筛选有效候选行（跳过第 0 行标题、含“题/习题/练习”的标题行、以及过短行）
    eligible = []
    for setter, row, avail_w, g_idx in row_refs:
        if g_idx == 0:
            continue
        if len(row) < 4:
            continue
        plain = ''.join(str(t[1]) for t in row if t[0] == 'c')
        if any(kw in plain for kw in ('第一题', '第二题', '第三题', '第四题', '习题', '练习')):
            continue
        cands = _find_slip_candidates(row)
        if not cands:
            continue
        preset = [c for c in cands if c[4]]
        use_cands = preset if preset else cands
        eligible.append((setter, row, avail_w, g_idx, use_cands))

    if not eligible:
        return

    rng.shuffle(eligible)
    picked = []
    for cand_row in eligible:
        if all(abs(cand_row[3] - p[3]) >= 2 for p in picked):
            picked.append(cand_row)
            if len(picked) >= quota:
                break
    if not picked:
        picked = [eligible[0]]

    sub_fs = max(12, int(round(fs * 0.76)))
    for slot_i, (setter, row, avail_w, _g_idx, cands) in enumerate(picked):
        s_idx, e_idx, wrong_list, real_s, _is_preset = rng.choice(cands)
        wrong_s = rng.choice(wrong_list)
        wrong_toks = _tokenize_line_2d(wrong_s, fs, rng, gel_style=gel_style, compact_frac=True, allow_scribble=False)
        real_toks_sm = _tokenize_line_2d(real_s, sub_fs, rng, gel_style=gel_style, compact_frac=True, allow_scribble=False)

        row_w, _a, _d = _measure_tokens_2d(row, fs)
        ww, wa, wd = _measure_tokens_2d(wrong_toks, fs)
        rw_sm, _ra, _rd = _measure_tokens_2d(real_toks_sm, sub_fs)

        # 第 1 处优先「划掉错词 + 上方手写修正」；第 2 处若行宽充足用「行内写错划掉+重写」，否则也用「上方修正」
        use_inline = (slot_i >= 1 and row_w + ww + fs * 0.5 < avail_w and rng.random() < 0.65)
        new_row = list(row)
        if use_inline:
            new_row.insert(s_idx, ('scribble', (wrong_s, wrong_toks), None, (ww, wa, wd)))
        else:
            box_w = max(ww, rw_sm) + fs * 0.14
            box_asc = max(wa, fs * 1.42)
            box_desc = wd
            corr_tok = ('correct_above', (wrong_toks, real_toks_sm, sub_fs), None, (box_w, box_asc, box_desc))
            new_row[s_idx:e_idx] = [corr_tok]
        setter(new_row)


def _tokenize_line_2d(s, fs, rng, gel_style=True, compact_frac=False, allow_scribble=True):
    """将一行数学文本解析为带 (w, asc, desc) 盒模型的 2D token 列表。"""
    row = []
    spans = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]

        # 1. 分段大括号 {branch1; branch2}
        if ch == '{':
            inner, j = _read_group(s, i) if False else ('', i)
            # 读大括号 {}
            dep, k = 0, i
            while k < n:
                if s[k] == '{':
                    dep += 1
                elif s[k] == '}':
                    dep -= 1
                    if dep == 0:
                        break
                k += 1
            if k < n and (';' in s[i + 1:k] or '；' in s[i + 1:k]):
                raw_inner = s[i + 1:k]
                parts = [p.strip() for p in raw_inner.replace('；', ';').split(';') if p.strip()]
                if len(parts) >= 2:
                    b_fs = max(13, int(round(fs * 0.86)))
                    branches = []
                    max_bw = 0.0
                    box_h = 0.0
                    line_gap = fs * 0.22
                    for p_str in parts:
                        # 分段函数逗号后保留自然呼吸空隙（如 x,  0≤x≤π/2）
                        p_fmt = p_str.replace(',', ', ').replace('，', '， ')
                        while ',  ' in p_fmt:
                            p_fmt = p_fmt.replace(',  ', ', ')
                        btoks = _tokenize_line_2d(p_fmt, b_fs, rng, gel_style=gel_style, compact_frac=compact_frac, allow_scribble=False)
                        bw, basc, bdesc = _measure_tokens_2d(btoks, b_fs)
                        branches.append((btoks, bw, basc, bdesc))
                        max_bw = max(max_bw, bw)
                        box_h += basc + bdesc
                    box_h += line_gap * (len(branches) - 1)
                    total_w = fs * 0.56 + max_bw + fs * 0.08
                    asc = fs * 0.33 + box_h * 0.5
                    desc = max(fs * 0.20, box_h * 0.5 - fs * 0.33)
                    row.append(('cases', (b_fs, branches, box_h, total_w), None, (total_w, asc, desc)))
                    spans.append((i, k + 1))
                    i = k + 1
                    continue

        # 2. 极限 lim(x→0) / lim_(x→0)
        if s[i:i + 3] == 'lim' and (i == 0 or not s[i - 1].isalpha()):
            j = i + 3
            if j < n and s[j] == '_':
                j += 1
            while j < n and s[j] == ' ':
                j += 1
            if j < n and s[j] == '(':
                inner, j2 = _read_group(s, j)
                sb = max(11, int(round(fs * 0.60)))
                sub_toks = _tokenize_line_2d(inner.strip(), sb, rng, gel_style=gel_style, compact_frac=True)
                sub_w, sub_asc, sub_desc = _measure_tokens_2d(sub_toks, sb)
                f_lim = _font(FONT_MATH_SCRIPT, fs)
                lim_w = sum(_char_w(c, f_lim, fs, gel_style=True) + fs * 0.02 for c in 'lim')
                w = max(lim_w, sub_w) + fs * 0.08
                asc = fs * 0.88
                desc = sub_asc + sub_desc + fs * 0.16
                row.append(('lim', (sb, sub_toks, lim_w, sub_w, sub_asc, sub_desc, w), None, (w, asc, desc)))
                spans.append((i, j2))
                i = j2
                continue

        # 3. 积分号 ∫
        if ch == '∫':
            lo, hi, j = _parse_integral(s, i)
            gw = _integral_width(fs, lo, hi)
            if gel_style:
                gw = max(gw * 0.88, fs * 0.90)
            row.append(('i', (lo, hi), None, (gw, fs * 1.32, fs * 0.38)))
            spans.append((i, j))
            i = j
            continue

        # 4. 根号 √
        if ch == '√':
            if i + 1 < n and s[i + 1] == '(':
                inner, j = _read_group(s, i + 1)
                sub_tokens = _tokenize_line_2d(inner, fs, rng, gel_style=gel_style, compact_frac=compact_frac, allow_scribble=False) if inner else []
                i_next = j
            elif i + 1 < n and (s[i + 1].isalnum() or s[i + 1] in 'π∞αβγδεθλμξρσφψω'):
                k = i + 2
                while k < n and s[k] in SUBSUP:
                    k += 1
                if k < n and s[k] == '^':
                    if k + 1 < n and s[k + 1] == '(':
                        _, k = _read_group(s, k + 1)
                    elif k + 1 < n:
                        k += 2
                sub_tokens = _tokenize_line_2d(s[i + 1:k], fs, rng, gel_style=gel_style, compact_frac=compact_frac, allow_scribble=False)
                i_next = k
            else:
                sub_tokens = []
                i_next = i + 1
            sw, sasc, sdesc = _measure_tokens_2d(sub_tokens, fs) if sub_tokens else (fs * 0.42, fs * 0.88, fs * 0.12)
            total_w = fs * 0.50 + sw + fs * 0.12
            asc = max(fs * 0.98, sasc + fs * 0.16) + fs * 0.06
            row.append(('r', sub_tokens, None, (total_w, asc, max(fs * 0.12, sdesc))))
            spans.append((i, i_next))
            i = i_next
            continue

        # 5. 竖式分式 /
        if ch == '/':
            # 从 row 尾部弹出分子（跳过紧挨着 '/' 的 1 个空格）
            pop_idx = len(row) - 1
            if pop_idx >= 0 and row[pop_idx][0] == 'c' and row[pop_idx][1] == ' ':
                pop_idx -= 1
            num_end_tok = pop_idx
            num_start_tok = pop_idx + 1
            while pop_idx >= 0:
                tk = row[pop_idx]
                # |x−1|/y 整体作分子，而 |1/y−1| 的左竖线留在分式外。
                if tk[0] == 'c' and tk[1] == '|':
                    bars = [k for k in range(pop_idx) if row[k][:2] == ('c', '|')]
                    if len(bars) % 2 == 0:
                        break
                    num_start_tok = bars[-1]
                    pop_idx = num_start_tok - 1
                    continue
                if tk[0] == 'c' and tk[1] in (')', ']'):
                    close_c = tk[1]
                    open_c = '(' if close_c == ')' else '['
                    dep = 1
                    pop_idx -= 1
                    while pop_idx >= 0 and dep > 0:
                        if row[pop_idx][0] == 'c':
                            if row[pop_idx][1] == close_c:
                                dep += 1
                            elif row[pop_idx][1] == open_c:
                                dep -= 1
                        pop_idx -= 1
                    num_start_tok = pop_idx + 1
                    # 若括号前紧跟函数名（如 ln(...) / sin(...)），一并纳入分子
                    if pop_idx >= 0 and row[pop_idx][0] == 'c' and row[pop_idx][1].isalpha():
                        k_fn = pop_idx
                        while k_fn >= 0 and row[k_fn][0] == 'c' and row[k_fn][1].isalpha() and ord(row[k_fn][1]) < 128:
                            k_fn -= 1
                        if _is_math_func_word(row[k_fn + 1:pop_idx + 1]):
                            pop_idx = k_fn
                            num_start_tok = pop_idx + 1
                    continue
                if tk[0] == 'c' and tk[1] == ' ':
                    # 仅当空格前是三角/对数函数名或积分式时继续合并（如 sin t / cos t²）
                    k_prev = pop_idx - 1
                    while k_prev >= 0 and row[k_prev][0] == 'c' and row[k_prev][1].isalpha() and ord(row[k_prev][1]) < 128:
                        k_prev -= 1
                    if _is_math_func_word(row[k_prev + 1:pop_idx]):
                        pop_idx = k_prev
                        num_start_tok = pop_idx + 1
                        continue
                    break
                if tk[0] == 'c' and (tk[1] in _FRAC_STOP_CH or tk[1] in ('(', '[') or _is_cjk(tk[1])):
                    break
                if tk[0] in ('m', 'i'):
                    break
                num_start_tok = pop_idx
                pop_idx -= 1

            # 读取分母
            j = i + 1
            if j < n and s[j] == ' ':
                j += 1
            den_start = j
            den_end = j
            if j < n and s[j] == '(':
                _inner_d, j2 = _read_group(s, j)
                den_end = j2
            elif j < n and s[j] == '∫':
                k = j + 1
                while k < n and s[k] not in '=+,，。；：≤≥':
                    if s[k:k + 2] in ('dt', 'dx', 'du', 'dy'):
                        k += 2
                        break
                    k += 1
                den_end = k
            elif j < n and s[j] == '√':
                if j + 1 < n and s[j + 1] == '(':
                    _, den_end = _read_group(s, j + 1)
                else:
                    den_end = min(n, j + 2)
                    while den_end < n and s[den_end] in SUBSUP:
                        den_end += 1
            else:
                k = j
                while k < n:
                    ck = s[k]
                    if ck in '→←↔⇒⇔=+-−–,，。；：≤≥≠<>)]}·!！?？|' or _is_cjk(ck):
                        break
                    if ck == '(':
                        _, k = _read_group(s, k)
                        continue
                    if ck == ' ':
                        # 允许 cos t² / sin x / tan t 等函数+单参数
                        word_so_far = s[j:k].strip()
                        if word_so_far in ('sin', 'cos', 'tan', 'cot', 'ln', 'log'):
                            k += 1
                            while k < n and s[k] not in '=+-−–,，。；：≤≥≠<>)]}· \t' and not _is_cjk(s[k]):
                                if s[k] == '(':
                                    _, k = _read_group(s, k)
                                    break
                                k += 1
                        break
                    k += 1
                den_end = k

            # 积分式中紧接分母的微分项属于被积式外层。
            if num_start_tok and row[num_start_tok-1][0] == 'i' and den_end - den_start > 2:
                if s[den_end-2:den_end] in ('dx', 'du', 'dt', 'dy', 'dz'):
                    den_end -= 2
            num_raw = _strip_outer_parens(s[spans[num_start_tok][0]:spans[num_end_tok][1]]) if num_start_tok <= num_end_tok else ''
            den_raw = _strip_outer_parens(s[den_start:den_end]) if den_end > den_start else ''
            if (num_raw and den_raw
                    and not any(_is_cjk(c) for c in num_raw)
                    and not any(_is_cjk(c) for c in den_raw)):
                span_start = spans[num_start_tok][0]
                del row[num_start_tok:]
                del spans[num_start_tok:]
                frac_mul = 0.68 if compact_frac else 0.78
                sub_fs = max(11 if compact_frac else 12, int(round(fs * frac_mul)))
                num_toks = _tokenize_line_2d(num_raw, sub_fs, rng, gel_style=gel_style, compact_frac=True)
                den_toks = _tokenize_line_2d(den_raw, sub_fs, rng, gel_style=gel_style, compact_frac=True)
                nw, nasc, ndesc = _measure_tokens_2d(num_toks, sub_fs)
                dw, dasc, ddesc = _measure_tokens_2d(den_toks, sub_fs)
                w = max(nw, dw) + fs * 0.22
                asc = fs * 0.43 + nasc + ndesc
                desc = max(fs * 0.24, dasc + ddesc - fs * 0.21)
                payload = (sub_fs, num_toks, den_toks, nw, nasc, ndesc, dw, dasc, ddesc, w)
                row.append(('frac', payload, None, (w + (fs * 0.12 if gel_style and _is_zx_style() else 0), asc, desc)))
                spans.append((span_start, den_end))
                i = den_end
                continue

        if ch in ('−', '-', '–'):
            row.append(('m', None, None, (fs * (0.70 if gel_style and _is_zx_style() else 0.50), fs * 0.52, fs * 0.05)))
            spans.append((i, i + 1))
            i += 1
            continue
        if ch in ('Σ', '∑'):
            row.append(('s', None, None, (fs * 0.90, fs * 0.95, fs * 0.14)))
            spans.append((i, i + 1))
            i += 1
            continue
        if ch == '^' and i + 1 < n and s[i + 1] != '(':
            g1 = s[i + 1]
            sb = max(10, int(round(fs * 0.68)))
            utoks = _tokenize_line_2d(g1, sb, rng, gel_style=gel_style, compact_frac=True)
            uw, uasc, udesc = _measure_tokens_2d(utoks, sb)
            asc = fs * 0.48 + max(0.0, udesc - sb * 0.20) + uasc
            row.append(('u', (sb, utoks, uw, uasc, udesc), None, (uw + fs * 0.06, asc, fs * 0.05)))
            spans.append((i, i + 2))
            i += 2
            continue
        if ch == '^' and i + 1 < n and s[i + 1] == '(':
            inner, j2 = _read_group(s, i + 1)
            inner = inner.strip()
            if inner:
                sb = max(10, int(round(fs * 0.68)))
                utoks = _tokenize_line_2d(inner, sb, rng, gel_style=gel_style, compact_frac=True)
                uw, uasc, udesc = _measure_tokens_2d(utoks, sb)
                asc = fs * 0.48 + max(0.0, udesc - sb * 0.20) + uasc
                row.append(('u', (sb, utoks, uw, uasc, udesc), None, (uw + fs * 0.06, asc, fs * 0.05)))
                spans.append((i, j2))
                i = j2
                continue
        if ch == '_' and i + 1 < n:
            if s[i + 1] == '(':
                inner, j2 = _read_group(s, i + 1)
                inner = inner.strip()
                j_next = j2
            else:
                inner = s[i + 1]
                j_next = i + 2
            if inner:
                sb = max(10, int(round(fs * 0.66)))
                stoks = _tokenize_line_2d(inner, sb, rng, gel_style=gel_style, compact_frac=True, allow_scribble=False)
                sw, sasc, sdesc = _measure_tokens_2d(stoks, sb)
                row.append(('sub', (sb, stoks, sw, sasc, sdesc), None, (sw + fs * 0.05, fs * 0.48, max(fs * 0.24, sdesc + fs * 0.24))))
                spans.append((i, j_next))
                i = j_next
                continue
        if ch == '|':
            lo, hi, j = _parse_integral(s, i)
            if lo:
                bw = _bar_width(fs, lo, hi) * (0.90 if gel_style else 1.0)
                row.append(('b', (lo, hi), None, (bw, fs * 1.38, fs * 0.30)))
                spans.append((i, j))
                i = j
                continue

        f = _pick_font(ch, rng, fs, gel_style=gel_style)
        cw = _char_w(ch, f, fs, gel_style=gel_style)
        asc = fs * 1.04 if ch in SUP else fs * 0.88
        desc = fs * 0.16
        row.append(('c', ch, f, (cw, asc, desc)))
        spans.append((i, i + 1))
        i += 1
    return row


# ============ 空白活页线圈本 + 透字 + 相机光学合成 ============
_SPIRAL_CACHE = {}


def _make_spiral_paper(side='left', seed=0):
    """生成 1240×1654 实拍质感空白活页线圈本纸页（含打孔、活页环、书脊折影、纤维噪点）。"""
    cache_key = (side, seed)
    if cache_key in _SPIRAL_CACHE:
        return _SPIRAL_CACHE[cache_key].copy()

    import numpy as np
    W, H = TARGET_W, 1654
    rs = np.random.default_rng(1001 + (0 if side == 'left' else 77) + int(seed or 0))

    # 1. 白灰纸底 + 柔和台灯斜向光照 + 书脊弯曲阴影
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    nx = xx / W
    ny = yy / H
    if side == 'left':
        lamp = 10.0 * (1.0 - ((nx - 0.62) ** 2 + (ny - 0.34) ** 2) * 1.4)
        crease_x = 52.0
        spine_dist = np.maximum(0.0, xx - crease_x)
        spine_shade = -32.0 * np.exp(-spine_dist / 68.0)
        adj_mask = xx < crease_x
        outer_shade = -14.0 * np.exp(-np.maximum(0.0, W - xx) / 14.0)
    else:
        lamp = 10.0 * (1.0 - ((nx - 0.38) ** 2 + (ny - 0.34) ** 2) * 1.4)
        crease_x = W - 52.0
        spine_dist = np.maximum(0.0, crease_x - xx)
        spine_shade = -32.0 * np.exp(-spine_dist / 68.0)
        adj_mask = xx > crease_x
        outer_shade = -14.0 * np.exp(-np.maximum(0.0, xx) / 14.0)

    # 双尺度纸纤维颗粒（细微真实纸感，避免低频斑块感）
    low_noise = rs.normal(0.0, 0.9, (H // 16, W // 16)).astype(np.float32)
    import cv2
    low_noise = cv2.resize(low_noise, (W, H), interpolation=cv2.INTER_CUBIC)
    fine_noise = rs.normal(0.0, 1.3, (H, W)).astype(np.float32)

    lum = 229.0 + lamp + spine_shade + outer_shade + low_noise + fine_noise
    img = np.stack([lum + 0.5, lum + 0.2, lum - 2.4], axis=-1)

    # 相邻半页底色 + 中缝深折痕
    img[adj_mask] -= np.array([22.0, 22.0, 20.0], dtype=np.float32)
    crease_band = np.exp(-((xx - crease_x) / 3.2) ** 2) * 58.0
    img -= crease_band[:, :, None]
    img = np.clip(img, 0, 255).astype(np.uint8)
    pil_im = Image.fromarray(img, 'RGB')

    # 2. 活页打孔与深色弯曲活页环（参考图同款上下分组 3D 双线塑料/金属环）
    hole_x = 148 if side == 'left' else W - 148
    ring_x0 = 28 if side == 'left' else W - 154
    ring_x1 = 154 if side == 'left' else W - 28
    hole_ys = list(range(34, H - 24, 47))
    ring_indices = set(range(1, 7)) | set(range(max(8, len(hole_ys) - 7), len(hole_ys) - 1))

    def _ring_arc(rx0, rx1, ry_mid, bow_y, steps=16):
        pts = []
        for k in range(steps + 1):
            u = k / steps
            px = rx0 + (rx1 - rx0) * u
            py = ry_mid + math.sin(math.pi * u) * bow_y
            pts.append((px, py))
        return pts

    # 先画环投影，再画全部打孔，最后画弯曲 3D 活页环本体
    ring_shadow = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    rs_d = ImageDraw.Draw(ring_shadow)
    for idx in ring_indices:
        if 0 <= idx < len(hole_ys):
            hy = hole_ys[idx]
            for dy_r in (-6, 6):
                pts = _ring_arc(ring_x0 + 5, ring_x1 + 3, hy + dy_r + 6, -4.5)
                rs_d.line(pts, fill=(22, 18, 15, 105), width=10, joint='curve')
    ring_shadow = ring_shadow.filter(ImageFilter.GaussianBlur(4.8))
    pil_im = Image.alpha_composite(pil_im.convert('RGBA'), ring_shadow).convert('RGB')

    # 打孔（外圈纸孔微影 + 深灰孔洞）
    hd = ImageDraw.Draw(pil_im, 'RGBA')
    for hy in hole_ys:
        r = 14
        hd.ellipse([hole_x - r - 2, hy - r - 1, hole_x + r + 2, hy + r + 2], fill=(125, 122, 116, 110))
        hd.ellipse([hole_x - r, hy - r, hole_x + r, hy + r], fill=(42, 38, 34, 255))
        hd.arc([hole_x - r, hy - r, hole_x + r, hy + r], start=200, end=340, fill=(88, 82, 74, 180), width=2)

    # 活页环本体（弯曲弧线 + 柱面高光 + 暗边）
    for idx in ring_indices:
        if 0 <= idx < len(hole_ys):
            hy = hole_ys[idx]
            for dy_r in (-6, 6):
                pts = _ring_arc(ring_x0, ring_x1, hy + dy_r, -5.0)
                hd.line(pts, fill=(38, 30, 25, 255), width=10, joint='curve')
                pts_hi = [(px, py - 2.0) for (px, py) in pts[1:-1]]
                hd.line(pts_hi, fill=(116, 104, 94, 220), width=3, joint='curve')
                pts_lo = [(px, py + 2.5) for (px, py) in pts[1:-1]]
                hd.line(pts_lo, fill=(18, 14, 12, 240), width=2, joint='curve')

    out = pil_im.convert('RGB')
    _SPIRAL_CACHE[cache_key] = out.copy()
    return out


_REAL_SPIRAL_CACHE = {}


def _load_real_spiral_paper(page_idx):
    """加载真实实拍空白活页底纸（1200×1200），返回 (RGB Image, meta_dict, poly_mask_float)。"""
    tpl = SPIRAL_REAL_TEMPLATES[page_idx % len(SPIRAL_REAL_TEMPLATES)]
    fname = tpl['file']
    fpath = os.path.join(PAPER_SRC, fname)
    if fname in _REAL_SPIRAL_CACHE:
        im_cached, mask_cached = _REAL_SPIRAL_CACHE[fname]
        return im_cached.copy(), tpl, mask_cached
    if os.path.exists(fpath):
        im = Image.open(fpath).convert('RGB')
        if im.size != (SPIRAL_W, SPIRAL_H):
            im = im.resize((SPIRAL_W, SPIRAL_H), Image.LANCZOS)
        if _PEN_OK:
            import cv2
            pts = _np.array([[int(round(px * SPIRAL_W)), int(round(py * SPIRAL_H))] for px, py in tpl['poly']], dtype=_np.int32)
            m = _np.zeros((SPIRAL_H, SPIRAL_W), dtype=_np.uint8)
            cv2.fillPoly(m, [pts], 255)
            mask = cv2.GaussianBlur(m.astype(_np.float32) / 255.0, (0, 0), 3.0)
        else:
            mask = None
        _REAL_SPIRAL_CACHE[fname] = (im.copy(), mask)
        return im, tpl, mask
    # 兜底：若实拍底纸文件缺失则回退到程序生成纸
    fallback = _make_spiral_paper(side=tpl['side'], seed=page_idx).resize((SPIRAL_W, SPIRAL_H), Image.LANCZOS)
    return fallback, tpl, None


def _apply_augraphy_gel_ink(arr_f, arr_p, rng, realism=1.0):
    """借鉴 Augraphy 的 0.5mm 中性笔微观墨水物理：
    1. 起笔/收笔/拐角/交叉微积墨（Ink Pooling）；
    2. 极细滚珠中段干笔拉丝与轻微断墨（LowInk Railroading）；
    3. 沿真实实拍纸张纤维纹理的毛细微渗与纸谷咬墨（Paper-Valley InkBleed）。
    """
    if realism <= 0 or not _PEN_OK:
        return arr_f
    import numpy as np
    import cv2

    H, W = arr_f.shape[:2]
    a_all = arr_f[:, :, 3]
    ys, xs = np.where(a_all > 4.0)
    if len(ys) < 16:
        return arr_f

    y0 = max(0, int(ys.min()) - 8)
    y1 = min(H, int(ys.max()) + 9)
    x0 = max(0, int(xs.min()) - 8)
    x1 = min(W, int(xs.max()) + 9)
    rh, rw = y1 - y0, x1 - x0
    if rh < 8 or rw < 8:
        return arr_f

    a_roi = arr_f[y0:y1, x0:x1, 3].copy()
    rgb_roi = arr_f[y0:y1, x0:x1, :3].copy()
    p_roi = arr_p[y0:y1, x0:x1]
    rs = np.random.default_rng((rng.randrange(1 << 30) if rng is not None else 73) + 19)

    # ① 骨架端点 / 交叉 / 拐角微积墨
    m = a_roi > 55.0
    if not m.any():
        return arr_f
    sk = _skeletonize(m).astype(np.uint8)
    k_nb = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], dtype=np.float32)
    nb = cv2.filter2D(sk.astype(np.float32), -1, k_nb, borderType=cv2.BORDER_CONSTANT)
    end_pts = (sk == 1) & (nb <= 1.5)
    junc_pts = (sk == 1) & (nb >= 2.5)
    k_x = np.array([[-1, 0, 1], [-1, 0, 1], [-1, 0, 1]], dtype=np.float32)
    k_y = k_x.T
    dx = cv2.filter2D(sk.astype(np.float32), -1, k_x, borderType=cv2.BORDER_CONSTANT)
    dy = cv2.filter2D(sk.astype(np.float32), -1, k_y, borderType=cv2.BORDER_CONSTANT)
    corner_pts = (sk == 1) & (nb >= 1.5) & (nb < 2.5) & ((dx * dx + dy * dy) >= 1.5)

    spot_noise = cv2.GaussianBlur(rs.normal(0.0, 1.0, (rh, rw)).astype(np.float32), (0, 0), 5.0)
    spot_rnd = np.clip(1.0 + (spot_noise / max(1e-4, float(spot_noise.std()))) * 0.24, 0.45, 1.40)

    pool_raw = (
        end_pts.astype(np.float32) * 1.10
        + junc_pts.astype(np.float32) * 0.90
        + corner_pts.astype(np.float32) * 0.70
    ) * spot_rnd
    pool_blur = cv2.GaussianBlur(pool_raw, (0, 0), 1.05)
    pool_map = np.clip(pool_blur * 2.25, 0.0, 1.0)

    a_roi = a_roi + pool_map * (26.0 * realism) * np.clip(a_roi / 115.0, 0.25, 1.0)
    rgb_roi = rgb_roi * (1.0 - pool_map[:, :, None] * (0.26 * realism))

    # ② 极细滚珠干笔拉丝 & 快笔轻微断墨（仅在平滑中段，避开积墨点）
    mid_stroke = ((sk == 1) & (nb >= 1.5) & (nb < 2.5)).astype(np.float32) * (1.0 - corner_pts.astype(np.float32))
    dry_patch = cv2.GaussianBlur(rs.normal(0.0, 1.0, (rh, rw)).astype(np.float32), (0, 0), sigmaX=15.0, sigmaY=4.0)
    dry_norm = dry_patch / max(1e-4, float(dry_patch.std()))
    dry_w = np.clip((dry_norm - 1.25) / 1.45, 0.0, 1.0) * (1.0 - pool_map)

    rail_mask = np.clip(cv2.GaussianBlur(mid_stroke, (0, 0), 0.55) * 2.1, 0.0, 1.0)
    skip_raw = cv2.GaussianBlur(rs.normal(0.0, 1.0, (rh, rw)).astype(np.float32), (0, 0), 1.1)
    skip_tex = np.clip(skip_raw / max(1e-4, float(skip_raw.std())) * 0.5 + 0.5, 0.0, 1.0)

    a_roi = a_roi * (1.0 - (rail_mask * 0.28 + skip_tex * 0.14) * dry_w * realism)
    rgb_roi = rgb_roi + (rail_mask * dry_w * (15.0 * realism))[:, :, None]

    # ③ 沿真实纸张纤维纹理的毛细微渗与纸谷咬墨
    p_blur = cv2.GaussianBlur(p_roi, (0, 0), 2.5)
    g_lum = np.mean(p_roi - p_blur, axis=2)
    g_norm = np.clip(g_lum / max(1e-4, float(g_lum.std())), -2.5, 2.5)

    bleed_blur = cv2.GaussianBlur(a_roi, (0, 0), sigmaX=1.40, sigmaY=1.05)
    fiber_n = cv2.GaussianBlur(rs.normal(0.0, 1.0, (rh, rw)).astype(np.float32), (0, 0), sigmaX=1.6, sigmaY=0.9)
    fiber_n = fiber_n / max(1e-4, float(fiber_n.std()))
    fiber_mod = np.clip(0.68 + 0.34 * fiber_n - 0.18 * g_norm, 0.15, 1.45)

    rim = np.clip(bleed_blur - a_roi, 0.0, 255.0) * (0.105 * realism) * fiber_mod * (0.85 + 0.45 * pool_map)
    edge_w = np.clip((a_roi - 12.0) / 85.0, 0.0, 1.0) * np.clip((242.0 - a_roi) / 85.0, 0.0, 1.0)
    a_roi = a_roi * (1.0 - 0.085 * realism * g_norm * edge_w) + rim

    arr_f[y0:y1, x0:x1, 3] = np.clip(a_roi, 0.0, 255.0)
    arr_f[y0:y1, x0:x1, :3] = np.clip(rgb_roi, 0.0, 255.0)

    # ⑤ 集成官方 Augraphy (MIT) 墨水微观滑移与斑驳吸收
    cam_fx = (_get_cjk_ctx().get('camera_fx') or 'standard').lower()
    if _AUGRAPHY_OK and cam_fx != 'off' and rh >= 24 and rw >= 24:
        try:
            w_shift = 0.28 if cam_fx == 'standard' else 0.15
            a_u8 = np.clip(arr_f[y0:y1, x0:x1, 3], 0, 255).astype(np.uint8)
            a_rgb = np.stack([a_u8, a_u8, a_u8], axis=-1)
            shifter = _AugInkShifter(
                text_shift_scale_range=(1, 1),
                text_shift_factor_range=(1, 2),
                text_fade_range=(0, 1),
                noise_type='perlin',
                p=1.0,
            )
            a_sh = shifter(a_rgb)[:, :, 0].astype(np.float32)
            arr_f[y0:y1, x0:x1, 3] = np.clip(arr_f[y0:y1, x0:x1, 3] * (1.0 - w_shift) + a_sh * w_shift, 0.0, 255.0)

            m_mask = arr_f[y0:y1, x0:x1, 3] > 60.0
            if m_mask.any():
                rgb_u8 = np.clip(arr_f[y0:y1, x0:x1, :3], 0, 255).astype(np.uint8)
                mottler = _AugInkMottling(
                    ink_mottling_alpha_range=(0.08, 0.16),
                    ink_mottling_noise_scale_range=(1, 2),
                    ink_mottling_gaussian_kernel_range=(3, 5),
                    p=1.0,
                )
                rgb_m = mottler(rgb_u8).astype(np.float32)
                w_m = (0.45 if cam_fx == 'standard' else 0.25) * m_mask[:, :, None].astype(np.float32)
                arr_f[y0:y1, x0:x1, :3] = np.clip(arr_f[y0:y1, x0:x1, :3] * (1.0 - w_m) + rgb_m * w_m, 0.0, 255.0)
        except Exception:
            pass
    return arr_f


def _apply_written_ink_physics(paper_rgb, arr_f, back_rgba=None, rng=None, realism=1.0,
                               native_scale=0.64, lens_psf=0.30, poly_mask=None,
                               bleed_strength=0.065, ink_refl_base=0.175,
                               veil_floor=10.5, veil_gain=0.055, grain_pass=0.48,
                               jpeg_q=86, pre_warped_back_alpha=None,
                               fa_boost=1.00, fa_cap=0.88, fa_gamma=1.00,
                               ink_physics=None):
    """v18 物理「写进纸里」光学融合管线：
    1. 多尺度墨水沉积与纸纤维边缘微毛细渗入；
    2. 宿主照片原生相机分辨率 + 光学 PSF 匹配（只作用在墨迹层，绝不糊掉背景）；
    3. 背面透字衰减；
    4. 真实中性笔反射率 + 环境漫反射炫光 + 真实纸纹穿透核心（继承阴影/红线/纸色偏）；
    5. 共享 YCbCr 4:2:0 色度子采样 + 匹配传感器噪点 + 真实 JPEG 纹理。
    """
    import numpy as np
    import cv2

    arr_p = np.array(paper_rgb, dtype=np.float32)
    arr_f = np.array(arr_f, dtype=np.float32)
    H, W = arr_p.shape[:2]

    if realism > 0:
        rs_f = np.random.default_rng((rng.randrange(1 << 30) if rng is not None else 61) + 23)
        a0 = arr_f[:, :, 3]

        # 1. 多尺度墨水沉积：短语级力度轻重变化 + 快写墨迹自然变化 + 纸齿边缘微咬墨（无全图几何扭曲）
        phrase = cv2.GaussianBlur(rs_f.normal(0.0, 1.0, (H, W)).astype(np.float32), (0, 0), 30.0)
        phrase = 1.0 + np.clip(phrase / max(1e-5, float(phrase.std())) * (0.065 * realism), -0.14, 0.08)

        flow_var = cv2.GaussianBlur(rs_f.normal(0.0, 1.0, (H, W)).astype(np.float32), (0, 0), sigmaX=6.0, sigmaY=2.5)
        flow_var = 1.0 + np.clip(flow_var / max(1e-5, float(flow_var.std())) * (0.065 * realism), -0.14, 0.08)

        edge_w = np.clip((a0 - 10.0) / 90.0, 0.0, 1.0) * np.clip((242.0 - a0) / 90.0, 0.0, 1.0)
        tooth = rs_f.normal(0.0, 1.0, (H, W)).astype(np.float32)
        tooth_mod = 1.0 + tooth * (0.14 * realism * edge_w + 0.05 * realism)

        halo = cv2.GaussianBlur(a0, (0, 0), 1.35)
        a_new = a0 * phrase * flow_var * tooth_mod + halo * (0.022 * realism) * (1.0 - np.clip(a0 / 255.0, 0.0, 1.0))
        arr_f[:, :, 3] = np.clip(a_new, 0.0, 255.0)

        use_ink_phys = _get_cjk_ctx().get('ink_physics', True) if ink_physics is None else bool(ink_physics)
        if use_ink_phys:
            arr_f = _apply_augraphy_gel_ink(arr_f, arr_p, rng, realism)

    if poly_mask is not None:
        arr_f[:, :, 3] *= poly_mask

    # 2. 宿主照片原生相机分辨率 + 光学 PSF 匹配（只作用在墨迹层，背景保持原样锐利）
    if _is_zx_style() and realism > 0:
        # 保住细小上标和收笔，避免缩小再放大造成墨边发灰。
        native_scale = max(native_scale, 0.92)
        lens_psf = max(lens_psf, 0.38)
    if realism > 0 and native_scale < 0.99:
        nw = max(32, int(round(W * native_scale)))
        nh = max(32, int(round(H * native_scale)))
        f_small = cv2.resize(arr_f, (nw, nh), interpolation=cv2.INTER_AREA)
        if lens_psf > 0.05:
            f_small = cv2.GaussianBlur(f_small, (0, 0), lens_psf * min(1.0, realism))
        arr_f = np.clip(cv2.resize(f_small, (W, H), interpolation=cv2.INTER_CUBIC), 0.0, 255.0)
    elif realism > 0 and lens_psf > 0.05:
        arr_f = np.clip(cv2.GaussianBlur(arr_f, (0, 0), lens_psf * min(1.0, realism)), 0.0, 255.0)

    if poly_mask is not None:
        arr_f[:, :, 3] *= poly_mask

    # 3. 背面透字衰减
    if realism > 0 and bleed_strength > 0:
        ba = None
        if pre_warped_back_alpha is not None:
            ba = np.clip(pre_warped_back_alpha, 0.0, 1.0)
        elif back_rgba is not None:
            back_flip = back_rgba.transpose(Image.Transpose.FLIP_LEFT_RIGHT).filter(ImageFilter.GaussianBlur(2.4))
            ba = np.array(back_flip, dtype=np.float32)[:, :, 3] / 255.0
        if ba is not None:
            if poly_mask is not None:
                ba = ba * poly_mask
            bleed = ba[:, :, None] * (bleed_strength * realism)
            arr_p = arr_p * (1.0 - bleed * 0.72)

    # 4. 真实中性笔反射率 + 环境炫光抬底 + 纸面物理微纹理穿透墨核
    p_smooth = cv2.GaussianBlur(arr_p, (0, 0), 3.2)
    p_grain = arr_p - p_smooth
    ink_norm = np.clip(arr_f[:, :, :3] / 255.0, 0.0, 1.0)
    refl = ink_refl_base * (0.72 + 2.5 * ink_norm)
    veil = veil_floor + veil_gain * p_smooth
    ink_on_paper = np.clip(p_smooth * refl + veil + p_grain * grain_pass, 0.0, 255.0)

    fa = np.clip((arr_f[:, :, 3:4] / 255.0) * fa_boost, 0.0, 1.0)
    fa_eff = (fa ** fa_gamma) * fa_cap
    out = arr_p * (1.0 - fa_eff) + ink_on_paper * fa_eff

    # 5. 共享手机 ISP：YCbCr 4:2:0 色度子采样 + 匹配传感器噪点 + 真实 JPEG 压缩
    out_u8 = np.clip(out, 0, 255).astype(np.uint8)
    if realism > 0:
        ycrcb = cv2.cvtColor(out_u8, cv2.COLOR_RGB2YCrCb)
        y_ch = ycrcb[:, :, 0]
        cr_sub = cv2.resize(ycrcb[:, :, 1], (max(16, W // 2), max(16, H // 2)), interpolation=cv2.INTER_AREA)
        cb_sub = cv2.resize(ycrcb[:, :, 2], (max(16, W // 2), max(16, H // 2)), interpolation=cv2.INTER_AREA)
        ycrcb[:, :, 1] = cv2.resize(cr_sub, (W, H), interpolation=cv2.INTER_LINEAR)
        ycrcb[:, :, 2] = cv2.resize(cb_sub, (W, H), interpolation=cv2.INTER_LINEAR)
        ycrcb[:, :, 0] = y_ch
        arr_o = cv2.cvtColor(ycrcb, cv2.COLOR_YCrCb2RGB).astype(np.float32)

        rs = np.random.default_rng(rng.randrange(1 << 30) if rng is not None else 42)
        noise_gain = 1.0 + 0.70 * fa_eff
        n_lum = rs.normal(0.0, 1.15 * realism, (H, W, 1)).astype(np.float32) * noise_gain
        n_chr = rs.normal(0.0, 0.38 * realism, (H, W, 3)).astype(np.float32) * noise_gain
        out_u8 = np.clip(arr_o + n_lum + n_chr, 0, 255).astype(np.uint8)

        # 6. 官方 Augraphy (MIT) 实拍镜头景深/环境反光/暗部噪点融合（纸墨同镜）
        cam_fx = (_get_cjk_ctx().get('camera_fx') or 'standard').lower()
        if _AUGRAPHY_OK and cam_fx != 'off' and H >= 64 and W >= 64:
            try:
                is_std = (cam_fx == 'standard')
                # (a) 轻度景深：焦平面保在页面中段，仅对边缘略微柔化
                dblur = _AugDepthBlur(
                    blur_center=(int(W * 0.5), int(H * 0.5)),
                    blur_intensity=0.28 if is_std else 0.16,
                    p=1.0,
                )
                img_db = dblur(out_u8.copy()).astype(np.float32)
                w_db = 0.28 if is_std else 0.16
                base_f = out_u8.astype(np.float32) * (1.0 - w_db) + img_db * w_db

                # (b) 柔和台灯环境反光（低权重融合，绝不产生刺眼假白斑）
                rlight = _AugReflectedLight(
                    reflected_light_smoothness=0.85,
                    reflected_light_internal_radius_range=(0.10, 0.25),
                    reflected_light_external_radius_range=(0.35, 0.65),
                    reflected_light_alpha_range=(0.15, 0.30),
                    p=1.0,
                )
                img_rl = rlight(np.clip(base_f, 0, 255).astype(np.uint8)).astype(np.float32)
                w_rl = 0.09 if is_std else 0.05
                base_f = base_f * (1.0 - w_rl) + img_rl * w_rl

                # (c) 极轻微手机 CMOS 低光颗粒
                lnoise = _AugLowLightNoise(
                    num_photons_range=(120, 180),
                    alpha_range=(0.2, 0.4),
                    beta_range=(5, 15),
                    gamma_range=(1.0, 1.2),
                    p=1.0,
                )
                img_ln = lnoise(np.clip(base_f, 0, 255).astype(np.uint8)).astype(np.float32)
                w_ln = 0.14 if is_std else 0.07
                out_u8 = np.clip(base_f * (1.0 - w_ln) + img_ln * w_ln, 0, 255).astype(np.uint8)
            except Exception:
                pass

        out_im = Image.fromarray(out_u8, 'RGB')
        jbuf = io.BytesIO()
        out_im.save(jbuf, 'JPEG', quality=jpeg_q)
        jbuf.seek(0)
        return Image.open(jbuf).convert('RGB')
    return Image.fromarray(out_u8, 'RGB')


def _composite_photo(paper_rgb, front_rgba, back_rgba=None, rng=None, realism=1.0,
                     poly_mask=None, spine_side='left'):
    """把墨迹物理融入实拍空白活页纸：书脊微曲 + v18 纸墨物理光学融合。"""
    import numpy as np
    arr_f = np.array(front_rgba, dtype=np.float32)
    H, W = paper_rgb.height, paper_rgb.width

    if realism > 0 and _PEN_OK:
        import cv2
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        if spine_side == 'left':
            dist = np.maximum(0.0, xx - W * 0.22)
            curl_dir = -1.0
        else:
            dist = np.maximum(0.0, W * 0.75 - xx)
            curl_dir = 1.0
        spine_w = np.exp(-dist / 135.0)
        map_y = yy - 4.0 * realism * spine_w
        map_x = xx + curl_dir * 3.5 * realism * spine_w
        arr_f = cv2.remap(arr_f, map_x, map_y, interpolation=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)

    return _apply_written_ink_physics(
        paper_rgb, arr_f, back_rgba=back_rgba, rng=rng, realism=realism,
        native_scale=0.66, lens_psf=0.28, poly_mask=poly_mask,
        bleed_strength=0.135, ink_refl_base=0.136, veil_floor=8.5,
        veil_gain=0.045, grain_pass=0.54, jpeg_q=85,
        fa_boost=1.12, fa_cap=0.91, fa_gamma=0.98,
    )


def _wrap_tokens_2d(row, max_w, fs):
    """对 2D token 行按 max_w 智能折行，长推导式优先在 '=' / '≤' / '≥' / '，' 前换行。"""
    if not row:
        return [[]]
    if _is_zx_style():
        max_w = max(140, max_w - (58 if max_w > 460 else 28))
    gap = fs * 0.028
    out_rows = []
    buf = []
    w = 0.0
    for tok in row:
        tw = tok[3][0]
        step = tw + (gap if buf else 0.0)
        if w + step > max_w and buf:
            # 查找最后一次出现的 '=' / '≤' / '≥' / '，'（避开太靠前位置）
            split_at = -1
            for k in range(len(buf) - 1, max(1, len(buf) // 3), -1):
                if buf[k][0] == 'm' or (buf[k][0] == 'c' and buf[k][1] in ('=', '≤', '≥', '→', '+')):
                    split_at = k
                    break
            if split_at > 0:
                out_rows.append(buf[:split_at])
                rem = buf[split_at:]
                buf = [('\u0020', None, None, (fs * 0.4, fs * 0.8, 0.0))] if False else rem
                w = _measure_tokens_2d(buf, fs)[0]
                if w + tw + gap > max_w and buf:
                    out_rows.append(buf)
                    buf = []
                    w = 0.0
            else:
                # 防止在 dx / dt / du / dy 中间拆行
                if (buf and tok[0] == 'c' and str(tok[1]) in ('x', 't', 'u', 'y')
                        and buf[-1][0] == 'c' and str(buf[-1][1]) == 'd'):
                    carried = buf.pop()
                    out_rows.append(buf)
                    buf = [carried]
                    w = _measure_tokens_2d(buf, fs)[0]
                else:
                    out_rows.append(buf)
                    buf = []
                    w = 0.0
        buf.append(tok)
        w += tw + (gap if len(buf) > 1 else 0.0)
    if buf:
        if len(buf) == 1 and buf[0][0] == 'c' and buf[0][1] in _NO_LINE_HEAD and out_rows:
            out_rows[-1].extend(buf)
        else:
            out_rows.append(buf)
    return out_rows


def _is_subproblem_start(line):
    import re
    return re.match(r'^(?:（[0-9]{1,3}）|[(][0-9]{1,3}[)])', line.lstrip()) is not None


def _is_header_line(line):
    s = line.lstrip('\u3000 ').strip()
    return any(s.startswith(p) for p in ('习题', '第', '4-', '1.', '2.', '3.', '4.', '5.')) and not _is_subproblem_start(s)


def _group_homework_blocks(lines_in):
    """将原始输入行按小题切分为逻辑块，保留小题内部的空行不拆散，便于自然分栏排版。"""
    blocks = []
    cur = []
    for ln in lines_in:
        s = ln.strip()
        if not s:
            continue
        if (_is_subproblem_start(s) or _is_header_line(s)) and cur:
            blocks.append(cur)
            cur = [s]
        else:
            cur.append(s)
    if cur:
        blocks.append(cur)
    return blocks


def _notebook_column(rows, col_x, start_y, width, fs, rng, realism):
    """分题确定起笔和缩进。只在行间分配余量，不改变整栏的计划高度。"""
    r = min(1.0, max(0.0, realism)) if _is_zx_style() else 0
    anchor = rng.uniform(-0.08, 0.92) * fs * r
    indent = rng.uniform(-0.08, 0.66) * fs * r
    drift = 0
    cy = start_y
    for i, row in enumerate(rows):
        w, asc, desc = _measure_tokens_2d(row, fs)
        if _is_zx_style():
            drift = 0.64 * drift + rng.uniform(-0.22, 0.22) * fs * r
            inset = anchor + drift + (indent if row and row[0][:2] == ('c', '=') else 0)
            lx = col_x + min(max(-fs * 0.20, inset), max(0, width - w - fs))
        else:
            lx = col_x + _zx_line_indent(row, rng, realism, is_col=True)
        step = max(fs * 1.49, asc + desc + fs * 0.30)
        slack = min(0.24 * fs, (step - asc - desc) * 0.52)
        shift = rng.uniform(-0.32, 0.50) * slack * r if i else 0
        yield row, lx, cy + asc + shift
        cy += step


def _render_spiral_natural(text, font_size, realism, seed):
    """真实实拍空白活页本 + 自然手写作业排版 + 2D 数学公式 + 透字 + 相机光学输出。"""
    rng = random.Random(seed)
    spec = PAPER_SPECS['spiral_blank']
    fs = int(font_size or (26 if _is_zx_style() else spec['fs']))
    W, H = SPIRAL_W, SPIRAL_H

    lines_in = [ln.rstrip() for ln in (text or '').replace('\r\n', '\n').split('\n')]
    blocks = _group_homework_blocks(lines_in)
    # 预先生成每个逻辑块的 token 序列，按当前页实际可写宽度动态折行与双栏排布
    block_toks = []
    for blk in blocks:
        tok_lines = [_tokenize_line_2d(ln, fs, rng, gel_style=True) for ln in blk]
        block_toks.append({
            'is_sub': _is_subproblem_start(blk[0]),
            'is_hdr': _is_header_line(blk[0]),
            'tok_lines': tok_lines,
        })

    def _layout_block_for_width(bt, width):
        rows = []
        for tline in bt['tok_lines']:
            rows.extend(_wrap_tokens_2d(tline, width, fs))
        return rows

    def _rows_height(rows):
        tot = 0.0
        for r in rows:
            _w, asc, desc = _measure_tokens_2d(r, fs)
            tot += max(fs * 1.49, asc + desc + fs * 0.30)
        return tot

    def _new_page_state(p_idx):
        tpl = SPIRAL_REAL_TEMPLATES[p_idx % len(SPIRAL_REAL_TEMPLATES)]
        by0 = int(H * tpl['y0'])
        by1 = int(H * tpl['y1'])
        return {'idx': p_idx, 'tpl': tpl, 'by0': by0, 'by1': by1, 'y': float(by0), 'items': []}

    def _page_bounds(tpl, y_pos):
        t = max(0.0, min(1.0, y_pos / H))
        x0 = W * (tpl['x0_top'] + (tpl['x0_bot'] - tpl['x0_top']) * t)
        x1 = W * (tpl['x1_top'] + (tpl['x1_bot'] - tpl['x1_top']) * t)
        return x0, x1

    pages_plan = []
    pi = 0
    cur_page = _new_page_state(pi)

    bi = 0
    while bi < len(block_toks):
        b1 = block_toks[bi]
        x0_cur, x1_cur = _page_bounds(cur_page['tpl'], cur_page['y'])
        # 用当前页上下余量中最保守的可用宽度判断，避免向下写时触及倾斜孔带
        x0_low, x1_low = _page_bounds(cur_page['tpl'], min(cur_page['by1'], cur_page['y'] + fs * 10))
        safe_x0 = max(x0_cur, x0_low)
        safe_x1 = min(x1_cur, x1_low)
        full_w = max(260, int(safe_x1 - safe_x0))
        cur_page['full_w'] = full_w
        col_gap = max(22, int(fs * 1.1))
        col_w = int((full_w - col_gap) * 0.49)
        cur_page['col_w'] = min(col_w, cur_page.get('col_w', col_w))

        # 检查是否可与下一块并排双栏
        paired = False
        if (bi + 1 < len(block_toks)
                and b1['is_sub'] and block_toks[bi + 1]['is_sub']
                and col_w >= fs * 8.5):
            b2 = block_toks[bi + 1]
            c1 = _layout_block_for_width(b1, col_w)
            c2 = _layout_block_for_width(b2, col_w)
            max_w1 = max((_measure_tokens_2d(r, fs)[0] for r in c1), default=0.0)
            max_w2 = max((_measure_tokens_2d(r, fs)[0] for r in c2), default=0.0)
            if len(c1) <= 11 and len(c2) <= 11 and max_w1 <= col_w * 0.99 and max_w2 <= col_w * 0.99:
                h1 = _rows_height(c1)
                h2 = _rows_height(c2)
                bh = max(h1, h2) + fs * 0.36
                if cur_page['y'] + bh > cur_page['by1'] and cur_page['items']:
                    pages_plan.append(cur_page)
                    pi += 1
                    cur_page = _new_page_state(pi)
                    continue
                x0_p, _ = _page_bounds(cur_page['tpl'], cur_page['y'])
                cur_page['items'].append(('col', c1, x0_p, cur_page['y']))
                cur_page['items'].append(('col', c2, x0_p + col_w + col_gap, cur_page['y'] + rng.uniform(-3.0, 4.0) * realism))
                cur_page['y'] += bh
                bi += 2
                paired = True
        if paired:
            continue

        # 单块通栏放置，必要时跨页逐行流式分页
        rows = _layout_block_for_width(b1, full_w)
        if (b1['is_hdr'] and cur_page['items'] and bi + 1 < len(block_toks)
                and cur_page['y'] + _rows_height(rows) + fs * 3 > cur_page['by1']):
            pages_plan.append(cur_page)
            pi += 1
            cur_page = _new_page_state(pi)
            continue
        if b1['is_hdr'] and cur_page['items']:
            cur_page['y'] += fs * 0.32
        ri = 0
        while ri < len(rows):
            r = rows[ri]
            _w, asc, desc = _measure_tokens_2d(r, fs)
            lh = max(fs * 1.49, asc + desc + fs * 0.30)
            if cur_page['y'] + asc + desc > cur_page['by1'] and cur_page['items']:
                pages_plan.append(cur_page)
                pi += 1
                cur_page = _new_page_state(pi)
                # 换页后按新页宽度重新排剩余行
                x0_n, x1_n = _page_bounds(cur_page['tpl'], cur_page['y'])
                new_w = max(260, int(x1_n - x0_n))
                rows = [part for rr in rows[ri:] for part in _wrap_tokens_2d(rr, new_w, fs)]
                ri = 0
                continue
            x0_r, _ = _page_bounds(cur_page['tpl'], cur_page['y'])
            cur_page['items'].append(('row', r, x0_r, cur_page['y'], asc, desc))
            cur_page['y'] += lh
            ri += 1
        cur_page['y'] += fs * 0.22
        bi += 1

    if cur_page['items'] or not pages_plan:
        pages_plan.append(cur_page)

    # 先把每页正面笔迹全部画在透明 RGBA ink_layer 上，便于生成背面透字并统一相机合成
    ink_layers = []
    for p_info in pages_plan:
        _apply_page_corrections(p_info['items'], fs, rng, p_info.get('full_w', full_w), p_info.get('col_w', col_w), gel_style=True)
        tpl = p_info['tpl']
        ptilt = tpl.get('page_tilt', 0.0)
        ink_im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        for item in p_info['items']:
            if item[0] == 'col':
                _, rows, col_x, start_y = item
                for r, lx, yb in _notebook_column(rows, col_x, start_y, p_info['col_w'], fs, rng, realism):
                    wave = {
                        'x0': lx, 'notebook': True,
                        'tilt': ptilt + rng.uniform(-0.009, 0.009) * realism,
                        'amp': rng.uniform(1.2, 2.8) * realism,
                        'freq': rng.uniform(1.3, 2.2),
                        'phase': rng.uniform(0.0, 6.28),
                    }
                    ink_line = rng.gauss(0, 5.0) * realism
                    _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, ink_line, slope=ptilt, gel_style=True, wave=wave)
                    _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
            else:
                _, r, rx, ry, asc, desc = item
                yb = ry + asc
                inset = _zx_line_indent(r, rng, realism, is_col=False)
                room = p_info.get('full_w', full_w) - _measure_tokens_2d(r, fs)[0]
                lx = rx + min(inset, max(0, room - 1.5 * fs))
                wave = {
                    'x0': lx, 'notebook': True,
                    'tilt': ptilt + rng.uniform(-0.008, 0.008) * realism,
                    'amp': rng.uniform(1.5, 3.4) * realism,
                    'freq': rng.uniform(1.2, 2.0),
                    'phase': rng.uniform(0.0, 6.28),
                }
                ink_line = rng.gauss(0, 5.0) * realism
                _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, ink_line, slope=ptilt, gel_style=True, wave=wave)
                _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
        ink_layers.append(ink_im)

    out_pages = []
    n_pg = len(pages_plan)
    for idx_p, p_info in enumerate(pages_plan):
        paper_im, tpl, poly_mask = _load_real_spiral_paper(idx_p)
        back_im = ink_layers[(idx_p + 1) % n_pg] if n_pg > 1 else ink_layers[0].transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        final_im = _composite_photo(paper_im, ink_layers[idx_p], back_im, rng=rng, realism=realism,
                                    poly_mask=poly_mask, spine_side=tpl['side'])
        out_pages.append(_to_bytes(final_im))
    return out_pages


def _zx_line_indent(row, rng, realism, is_col=False):
    """zx 男生随性左起笔参差偏移（含推导延续行大缩进）。"""
    if not _is_zx_style():
        return (rng.uniform(-4.0, 9.0) if is_col else rng.uniform(-5.0, 12.0)) * realism
    if is_col:
        return rng.uniform(-12.0, 32.0) * realism
    off = rng.uniform(-18.0, 68.0) * realism
    if row and row[0][0] == 'c' and str(row[0][1]) in ('=', '解', '证', '原', '故', '因', '由'):
        if rng.random() < 0.72:
            off += rng.uniform(10.0, 56.0) * realism
    return off


def _maybe_scribble_row(im, row, start_x, yb, fs, rng, realism, gel_style=True):
    if _effective_scribble_level() <= 0 or gel_style:
        return
    if realism <= 0 or len(row) < 6:
        return
    cx = start_x
    gap = fs * 0.026
    last_s = -999.0
    for idx, tok in enumerate(row):
        tw = tok[3][0]
        if (idx >= 5 and idx < len(row) - 2 and tok[0] == 'c'
                and ord(tok[1]) > 127 and tok[1] not in MATH_CHARS
                and tok[1] not in SUBSUP and tok[1] not in _NO_SCRIBBLE
                and cx - last_s > tw * 2.6):
            if rng.random() < 0.012 * realism:
                span_w = tw
                if idx + 1 < len(row) - 2 and row[idx + 1][0] == 'c' and rng.random() < 0.45:
                    span_w += row[idx + 1][3][0]
                _scribble(im, cx, yb, span_w, fs, rng, realism, gel_style=gel_style)
                last_s = cx
        cx += tw + gap


_DESK_SCENE_CACHE = {}


def _load_desk_scene(page_idx):
    """加载 1600×900 实拍宿舍桌面活页本场景底图与纸面掩膜。"""
    tpl = DESK_SCENE_TEMPLATES[page_idx % len(DESK_SCENE_TEMPLATES)]
    fname = tpl['file']
    if fname in _DESK_SCENE_CACHE:
        im_c, mask_c = _DESK_SCENE_CACHE[fname]
        return im_c.copy(), tpl, mask_c
    fpath = os.path.join(PAPER_SRC, fname)
    if os.path.exists(fpath):
        im = Image.open(fpath).convert('RGB')
        if im.size != (DESK_W, DESK_H):
            im = im.resize((DESK_W, DESK_H), Image.LANCZOS)
        if _PEN_OK:
            import cv2
            pts = _np.array([[int(round(px * DESK_W)), int(round(py * DESK_H))] for px, py in tpl['paper_poly']], dtype=_np.int32)
            m = _np.zeros((DESK_H, DESK_W), dtype=_np.uint8)
            cv2.fillPoly(m, [pts], 255)
            mask = cv2.GaussianBlur(m.astype(_np.float32) / 255.0, (0, 0), 2.5)
        else:
            mask = None
        _DESK_SCENE_CACHE[fname] = (im.copy(), mask)
        return im, tpl, mask
    # 兜底回退到实拍空白活页本
    im_s, _, _ = _load_real_spiral_paper(page_idx)
    return im_s.resize((DESK_W, DESK_H), Image.LANCZOS), tpl, None


def _composite_desk_photo(paper_rgb, front_log_rgba, back_log_rgba, tpl, poly_mask=None, rng=None, realism=1.0):
    """将扁平逻辑画布笔迹经书脊微弯 + 3D 单应透视 + 景深 DOF + v18 纸墨物理光学融入实拍桌面照片。"""
    import numpy as np
    import cv2

    log_w, log_h = front_log_rgba.size
    arr_f_log = np.array(front_log_rgba, dtype=np.float32)

    # 1. 逻辑画布上的书脊柱面微弯（左侧靠活页孔区微微下坠内收）
    if realism > 0:
        yy_l, xx_l = np.mgrid[0:log_h, 0:log_w].astype(np.float32)
        spine_w = np.exp(-xx_l / (log_w * 0.16))
        arr_f_log = cv2.remap(arr_f_log, xx_l - 3.0 * realism * spine_w, yy_l - 4.5 * realism * spine_w,
                              interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)

    # 2. 精确 3D 透视单应矩阵：将 (0,0)-(log_w,log_h) 映射到实拍照片的斜拍纸面四边形
    src_pts = np.array([[0.0, 0.0], [float(log_w), 0.0], [float(log_w), float(log_h)], [0.0, float(log_h)]], dtype=np.float32)
    dst_pts = np.array([[px * DESK_W, py * DESK_H] for px, py in tpl['write_quad']], dtype=np.float32)
    H_mat = cv2.getPerspectiveTransform(src_pts, dst_pts)

    front_w = cv2.warpPerspective(arr_f_log, H_mat, (DESK_W, DESK_H), flags=cv2.INTER_CUBIC,
                                  borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
    front_w = np.clip(front_w, 0.0, 255.0)

    # 3. 垂直景深 DOF 渐变：近处底部清晰，远处顶部略微柔焦
    if realism > 0:
        f_sharp = cv2.GaussianBlur(front_w, (0, 0), 0.25)
        f_far = cv2.GaussianBlur(front_w, (0, 0), 0.72)
        ny_grid = np.linspace(0.0, 1.0, DESK_H, dtype=np.float32)[:, None]
        dof_w = (np.clip((0.65 - ny_grid) / 0.65, 0.0, 1.0) ** 1.4)[:, :, None]
        front_w = f_sharp * (1.0 - dof_w) + f_far * dof_w

    # 4. 背面透字也严格走同一 3D 透视单应投影（镜像+散射+微错位）
    pre_back_a = None
    if back_log_rgba is not None and realism > 0:
        back_flip = back_log_rgba.transpose(Image.Transpose.FLIP_LEFT_RIGHT).filter(ImageFilter.GaussianBlur(2.6))
        if back_flip.size != (log_w, log_h):
            back_flip = back_flip.resize((log_w, log_h), Image.BILINEAR)
        arr_b_log = np.array(back_flip, dtype=np.float32)
        src_b = src_pts + np.array([[14.0, -10.0]], dtype=np.float32)
        H_b = cv2.getPerspectiveTransform(src_b, dst_pts)
        back_w = cv2.warpPerspective(arr_b_log, H_b, (DESK_W, DESK_H), flags=cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
        pre_back_a = np.clip(back_w[:, :, 3], 0.0, 255.0) / 255.0

    # 5. 统一 v18 纸墨物理光学融合
    return _apply_written_ink_physics(
        paper_rgb, front_w, back_rgba=None, rng=rng, realism=realism,
        native_scale=0.86, lens_psf=0.16, poly_mask=poly_mask,
        bleed_strength=0.165, ink_refl_base=0.127, veil_floor=6.8,
        veil_gain=0.040, grain_pass=0.48, jpeg_q=86,
        pre_warped_back_alpha=pre_back_a,
        fa_boost=1.14, fa_cap=0.92, fa_gamma=0.98,
    )


def _render_desk_natural(text, font_size, realism, seed):
    """实拍宿舍桌面活页本全场景 + 3D 透视投影 + 2D 数学公式 + 智能双栏排版。"""
    rng = random.Random(seed)
    spec = PAPER_SPECS['desk_photo']
    fs = int(font_size or (28 if _is_zx_style() else spec['fs']))

    lines_in = [ln.rstrip() for ln in (text or '').replace('\r\n', '\n').split('\n')]
    blocks = _group_homework_blocks(lines_in)
    block_toks = []
    for blk in blocks:
        tok_lines = [_tokenize_line_2d(ln, fs, rng, gel_style=True) for ln in blk]
        block_toks.append({
            'is_sub': _is_subproblem_start(blk[0]),
            'is_hdr': _is_header_line(blk[0]),
            'tok_lines': tok_lines,
        })

    def _layout_block_for_width(bt, width):
        rows = []
        for tline in bt['tok_lines']:
            rows.extend(_wrap_tokens_2d(tline, width, fs))
        return rows

    def _rows_height(rows):
        tot = 0.0
        for r in rows:
            _w, asc, desc = _measure_tokens_2d(r, fs)
            tot += max(fs * 1.49, asc + desc + fs * 0.30)
        return tot

    def _new_page_state(p_idx):
        tpl = DESK_SCENE_TEMPLATES[p_idx % len(DESK_SCENE_TEMPLATES)]
        lw, lh = tpl['log_w'], tpl['log_h']
        pad_x = 18.0
        pad_y0 = 16.0
        pad_y1 = lh - 18.0
        return {'idx': p_idx, 'tpl': tpl, 'lw': lw, 'lh': lh,
                'x0': pad_x, 'x1': lw - 16.0, 'by0': pad_y0, 'by1': pad_y1,
                'y': float(pad_y0), 'items': []}

    pages_plan = []
    pi = 0
    cur_page = _new_page_state(pi)

    bi = 0
    while bi < len(block_toks):
        b1 = block_toks[bi]
        full_w = max(260, int(cur_page['x1'] - cur_page['x0']))
        cur_page['full_w'] = full_w
        col_gap = max(22, int(fs * 1.1))
        col_w = int((full_w - col_gap) * 0.49)
        cur_page['col_w'] = min(col_w, cur_page.get('col_w', col_w))

        paired = False
        if (bi + 1 < len(block_toks)
                and b1['is_sub'] and block_toks[bi + 1]['is_sub']
                and col_w >= fs * 8.5):
            b2 = block_toks[bi + 1]
            c1 = _layout_block_for_width(b1, col_w)
            c2 = _layout_block_for_width(b2, col_w)
            max_w1 = max((_measure_tokens_2d(r, fs)[0] for r in c1), default=0.0)
            max_w2 = max((_measure_tokens_2d(r, fs)[0] for r in c2), default=0.0)
            if len(c1) <= 11 and len(c2) <= 11 and max_w1 <= col_w * 0.99 and max_w2 <= col_w * 0.99:
                h1 = _rows_height(c1)
                h2 = _rows_height(c2)
                bh = max(h1, h2) + fs * 0.34
                if cur_page['y'] + bh > cur_page['by1'] and cur_page['items']:
                    pages_plan.append(cur_page)
                    pi += 1
                    cur_page = _new_page_state(pi)
                    continue
                cur_page['items'].append(('col', c1, cur_page['x0'], cur_page['y']))
                cur_page['items'].append(('col', c2, cur_page['x0'] + col_w + col_gap, cur_page['y'] + rng.uniform(-3.0, 4.0) * realism))
                cur_page['y'] += bh
                bi += 2
                paired = True
        if paired:
            continue

        rows = _layout_block_for_width(b1, full_w)
        if (b1['is_hdr'] and cur_page['items'] and bi + 1 < len(block_toks)
                and cur_page['y'] + _rows_height(rows) + fs * 3 > cur_page['by1']):
            pages_plan.append(cur_page)
            pi += 1
            cur_page = _new_page_state(pi)
            continue
        if b1['is_hdr'] and cur_page['items']:
            cur_page['y'] += fs * 0.30
        ri = 0
        while ri < len(rows):
            r = rows[ri]
            _w, asc, desc = _measure_tokens_2d(r, fs)
            lh = max(fs * 1.49, asc + desc + fs * 0.30)
            if cur_page['y'] + asc + desc > cur_page['by1'] and cur_page['items']:
                pages_plan.append(cur_page)
                pi += 1
                cur_page = _new_page_state(pi)
                new_w = max(260, int(cur_page['x1'] - cur_page['x0']))
                rows = [part for rr in rows[ri:] for part in _wrap_tokens_2d(rr, new_w, fs)]
                ri = 0
                continue
            cur_page['items'].append(('row', r, cur_page['x0'], cur_page['y'], asc, desc))
            cur_page['y'] += lh
            ri += 1
        cur_page['y'] += fs * 0.22
        bi += 1

    if cur_page['items'] or not pages_plan:
        pages_plan.append(cur_page)

    # 在每页专属逻辑画布 (lw, lh) 上绘制扁平清晰手写墨迹
    ink_layers = []
    for p_info in pages_plan:
        _apply_page_corrections(p_info['items'], fs, rng, p_info.get('full_w', full_w), p_info.get('col_w', col_w), gel_style=True)
        ink_im = Image.new('RGBA', (p_info['lw'], p_info['lh']), (0, 0, 0, 0))
        for item in p_info['items']:
            if item[0] == 'col':
                _, rows, col_x, start_y = item
                for r, lx, yb in _notebook_column(rows, col_x, start_y, p_info['col_w'], fs, rng, realism):
                    wave = {
                        'x0': lx, 'notebook': True,
                        'tilt': rng.uniform(-0.009, 0.009) * realism,
                        'amp': rng.uniform(1.2, 2.8) * realism,
                        'freq': rng.uniform(1.3, 2.2),
                        'phase': rng.uniform(0.0, 6.28),
                    }
                    ink_line = rng.gauss(0, 5.0) * realism
                    _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, ink_line, slope=0.0, gel_style=True, wave=wave)
                    _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
            else:
                _, r, rx, ry, asc, desc = item
                yb = ry + asc
                inset = _zx_line_indent(r, rng, realism, is_col=False)
                room = p_info.get('full_w', full_w) - _measure_tokens_2d(r, fs)[0]
                lx = rx + min(inset, max(0, room - 1.5 * fs))
                wave = {
                    'x0': lx, 'notebook': True,
                    'tilt': rng.uniform(-0.008, 0.008) * realism,
                    'amp': rng.uniform(1.5, 3.4) * realism,
                    'freq': rng.uniform(1.2, 2.0),
                    'phase': rng.uniform(0.0, 6.28),
                }
                ink_line = rng.gauss(0, 5.0) * realism
                _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, ink_line, slope=0.0, gel_style=True, wave=wave)
                _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
        ink_layers.append(ink_im)

    out_pages = []
    n_pg = len(pages_plan)
    for idx_p, p_info in enumerate(pages_plan):
        paper_im, tpl, poly_mask = _load_desk_scene(idx_p)
        back_im = ink_layers[(idx_p + 1) % n_pg] if n_pg > 1 else ink_layers[0].transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        final_im = _composite_desk_photo(paper_im, ink_layers[idx_p], back_im, tpl,
                                         poly_mask=poly_mask, rng=rng, realism=realism)
        out_pages.append(_to_bytes(final_im))
    return out_pages


_A4_CACHE = {}


def _load_a4_paper(page_idx):
    """加载 1240×1754 实拍单张竖版 A4 白纸底图（带真实纸纹与温和室光渐变）。"""
    fname = A4_REAL_TEMPLATES[page_idx % len(A4_REAL_TEMPLATES)]
    if fname in _A4_CACHE:
        return _A4_CACHE[fname].copy()
    fpath = os.path.join(PAPER_SRC, fname)
    if os.path.exists(fpath):
        im = Image.open(fpath).convert('RGB')
        if im.size != (A4_W, A4_H):
            im = im.resize((A4_W, A4_H), Image.LANCZOS)
        _A4_CACHE[fname] = im.copy()
        return im
    # 兜底：若文件缺失则生成温和实拍白纸
    im_s, _, _ = _load_real_spiral_paper(page_idx)
    crop = im_s.crop((360, 60, 1140, 1140)).resize((A4_W, A4_H), Image.LANCZOS)
    return crop


def _composite_a4_photo(paper_rgb, front_rgba, back_rgba=None, rng=None, realism=1.0):
    """将笔迹经 v22 纸纤维吸墨 + 光学 PSF 匹配 + 纸纹穿透 + 相机光学融入单张实拍 A4 白纸。"""
    return _apply_written_ink_physics(
        paper_rgb, front_rgba, back_rgba=back_rgba, rng=rng, realism=realism,
        native_scale=0.72, lens_psf=0.24, poly_mask=None,
        bleed_strength=0.065, ink_refl_base=0.145, veil_floor=7.5,
        veil_gain=0.042, grain_pass=0.52, jpeg_q=86,
        fa_boost=1.14, fa_cap=0.92, fa_gamma=0.98,
    )


def _render_a4_natural(text, font_size, realism, seed):
    """单张竖版实拍 A4 白纸（1240×1754）+ 统一 0.5mm 中性笔 + 2D 数学公式 + 自然双栏排版。"""
    rng = random.Random(seed)
    spec = PAPER_SPECS['a4_photo']
    fs = int(font_size or spec['fs'])
    W, H = A4_W, A4_H
    x0, x1 = 80.0, W - 80.0
    by0, by1 = 84.0, H - 88.0
    full_w = int(x1 - x0)
    col_gap = 34
    col_w = int((full_w - col_gap) * 0.49)

    lines_in = [ln.rstrip() for ln in (text or '').replace('\r\n', '\n').split('\n')]
    blocks = _group_homework_blocks(lines_in)
    parsed_blocks = []
    for blk in blocks:
        full_rows, col_rows = [], []
        fits_col = _is_subproblem_start(blk[0])
        for ln in blk:
            toks = _tokenize_line_2d(ln, fs, rng, gel_style=True)
            full_rows.extend(_wrap_tokens_2d(toks, full_w, fs))
            if fits_col:
                col_rows.extend(_wrap_tokens_2d(toks, col_w, fs))
        if fits_col:
            max_cw = max((_measure_tokens_2d(r, fs)[0] for r in col_rows), default=0.0)
            if len(col_rows) > 11 or max_cw > col_w * 0.99:
                fits_col = False
        parsed_blocks.append({
            'is_sub': _is_subproblem_start(blk[0]),
            'is_hdr': _is_header_line(blk[0]),
            'fits_col': fits_col,
            'full_rows': full_rows,
            'col_rows': col_rows if fits_col else full_rows,
        })

    def _rows_height(rows):
        tot = 0.0
        for r in rows:
            _w, asc, desc = _measure_tokens_2d(r, fs)
            tot += max(fs * 1.38, asc + desc + fs * 0.24)
        return tot

    pages_plan = []
    cur_page = {'y': float(by0), 'items': []}
    bi = 0
    while bi < len(parsed_blocks):
        b1 = parsed_blocks[bi]
        paired = False
        if bi + 1 < len(parsed_blocks) and b1['fits_col'] and parsed_blocks[bi + 1]['fits_col']:
            b2 = parsed_blocks[bi + 1]
            h1, h2 = _rows_height(b1['col_rows']), _rows_height(b2['col_rows'])
            bh = max(h1, h2) + fs * 0.40
            if cur_page['y'] + bh > by1 and cur_page['items']:
                pages_plan.append(cur_page)
                cur_page = {'y': float(by0), 'items': []}
            cur_page['items'].append(('col', b1['col_rows'], x0, cur_page['y']))
            cur_page['items'].append(('col', b2['col_rows'], x0 + col_w + col_gap, cur_page['y'] + rng.uniform(-3.0, 4.0) * realism))
            cur_page['y'] += bh
            bi += 2
            paired = True
        if paired:
            continue

        rows = b1['full_rows']
        if b1['is_hdr'] and cur_page['items']:
            cur_page['y'] += fs * 0.36
        for r in rows:
            _w, asc, desc = _measure_tokens_2d(r, fs)
            lh = max(fs * 1.38, asc + desc + fs * 0.24)
            if cur_page['y'] + asc + desc > by1 and cur_page['items']:
                pages_plan.append(cur_page)
                cur_page = {'y': float(by0), 'items': []}
            cur_page['items'].append(('row', r, x0, cur_page['y'], asc, desc))
            cur_page['y'] += lh
        cur_page['y'] += fs * 0.24
        bi += 1

    if cur_page['items'] or not pages_plan:
        pages_plan.append(cur_page)

    ink_layers = []
    for p_info in pages_plan:
        _apply_page_corrections(p_info['items'], fs, rng, full_w, col_w, gel_style=True)
        ink_im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        for item in p_info['items']:
            if item[0] == 'col':
                _, rows, col_x, start_y = item
                cy = start_y
                for r in rows:
                    _w, asc, desc = _measure_tokens_2d(r, fs)
                    yb = cy + asc
                    lx = col_x + _zx_line_indent(r, rng, realism, is_col=True)
                    wave = {
                        'x0': lx,
                        'tilt': rng.uniform(-0.008, 0.008) * realism,
                        'amp': rng.uniform(1.2, 2.8) * realism,
                        'freq': rng.uniform(1.3, 2.2),
                        'phase': rng.uniform(0.0, 6.28),
                    }
                    ink_line = rng.gauss(0, 5.0) * realism
                    _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, ink_line, slope=0.0, gel_style=True, wave=wave)
                    _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
                    cy += max(fs * 1.38, asc + desc + fs * 0.24) * (rng.uniform(0.86, 1.22) if _is_zx_style() else 1.0)
            else:
                _, r, rx, ry, asc, desc = item
                yb = ry + asc
                lx = rx + _zx_line_indent(r, rng, realism, is_col=False)
                wave = {
                    'x0': lx,
                    'tilt': rng.uniform(-0.007, 0.007) * realism,
                    'amp': rng.uniform(1.5, 3.4) * realism,
                    'freq': rng.uniform(1.2, 2.0),
                    'phase': rng.uniform(0.0, 6.28),
                }
                ink_line = rng.gauss(0, 5.0) * realism
                _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, ink_line, slope=0.0, gel_style=True, wave=wave)
                _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
        ink_layers.append(ink_im)

    out_pages = []
    n_pg = len(pages_plan)
    for idx_p in range(n_pg):
        paper_im = _load_a4_paper(idx_p)
        back_im = ink_layers[(idx_p + 1) % n_pg] if n_pg > 1 else ink_layers[0].transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        final_im = _composite_a4_photo(paper_im, ink_layers[idx_p], back_im, rng=rng, realism=realism)
        out_pages.append(_to_bytes(final_im))
    return out_pages


_CUSTOM_PAPER_CACHE = {}


def _load_custom_paper(custom_paper_path):
    """加载用户自定义本地纸张图片，自动校正 EXIF 旋转并等比缩放到 TARGET_W。"""
    p = (custom_paper_path or '').strip()
    if not p or not os.path.isfile(p):
        raise FileNotFoundError(f'自定义纸张图片不存在：{p}')
    st = os.stat(p)
    key = (os.path.abspath(p), st.st_mtime_ns, st.st_size)
    if key in _CUSTOM_PAPER_CACHE:
        return _CUSTOM_PAPER_CACHE[key].copy()
    with Image.open(p) as im0:
        im = ImageOps.exif_transpose(im0).convert('RGB')
    nw = TARGET_W
    nh = max(800, min(2200, int(round(im.height * (nw / max(1, im.width))))))
    if im.size != (nw, nh):
        im = im.resize((nw, nh), Image.LANCZOS)
    _CUSTOM_PAPER_CACHE.clear()
    _CUSTOM_PAPER_CACHE[key] = im.copy()
    return im


def _analyze_custom_paper(paper_rgb):
    """自动检测自定义纸张的有效书写区域与水平横线位置。"""
    arr = _np.array(paper_rgb, dtype=_np.float32)
    H, W = arr.shape[:2]
    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]

    # 检测纸面主体边界（避开桌面深色边框）
    p85 = float(_np.percentile(gray, 85))
    bright = gray >= max(110.0, p85 * 0.78)
    col_cov = bright.mean(axis=0)
    row_cov = bright.mean(axis=1)
    xs_ok = _np.where(col_cov > 0.50)[0]
    ys_ok = _np.where(row_cov > 0.50)[0]
    if len(xs_ok) > W * 0.45 and len(ys_ok) > H * 0.45:
        px0, px1 = int(xs_ok[0]), int(xs_ok[-1])
        py0, py1 = int(ys_ok[0]), int(ys_ok[-1])
    else:
        px0, px1, py0, py1 = 0, W - 1, 0, H - 1

    pw = max(200, px1 - px0)
    ph = max(200, py1 - py0)
    x0 = px0 + pw * 0.075
    x1 = px1 - pw * 0.075
    by0 = py0 + ph * 0.075
    by1 = py1 - ph * 0.070

    # 在中心书写区内检测水平横线（对白底黑线、米黄红线、蓝线均有效）
    rx0, rx1 = int(px0 + pw * 0.16), int(px1 - pw * 0.16)
    ry0, ry1 = int(py0 + ph * 0.06), int(py1 - ph * 0.06)
    sub_gray = gray[ry0:ry1, rx0:rx1]
    sub_sat = _np.max(arr[ry0:ry1, rx0:rx1], axis=2) - _np.min(arr[ry0:ry1, rx0:rx1], axis=2)
    row_sig = (255.0 - sub_gray.mean(axis=1)) + 0.65 * sub_sat.mean(axis=1)
    if len(row_sig) > 80:
        from scipy.ndimage import gaussian_filter1d
        bg = gaussian_filter1d(row_sig, sigma=14.0)
        hp = row_sig - bg
        thr = max(1.6, float(_np.std(hp)) * 1.45)
        peaks = []
        for idx in range(2, len(hp) - 2):
            if hp[idx] > thr and hp[idx] >= hp[idx - 1] and hp[idx] >= hp[idx + 1] and hp[idx] >= hp[idx - 2] and hp[idx] >= hp[idx + 2]:
                y_abs = float(ry0 + idx)
                if not peaks or (y_abs - peaks[-1]) >= 28.0:
                    peaks.append(y_abs)
                elif hp[idx] > hp[int(peaks[-1] - ry0)]:
                    peaks[-1] = y_abs
        if len(peaks) >= 8:
            diffs = _np.diff(peaks)
            med = float(_np.median(diffs))
            valid = diffs[(diffs >= med * 0.65) & (diffs <= med * 1.35)]
            if 34.0 <= med <= 110.0 and len(valid) >= 6 and (float(_np.std(valid)) / max(1.0, med)) < 0.16:
                return {
                    'lined': True,
                    'x0': float(x0),
                    'x1': float(x1),
                    'ys': [float(y) for y in peaks],
                    'avg_gap': float(_np.median(valid)),
                }

    return {'lined': False, 'x0': float(x0), 'x1': float(x1), 'by0': float(by0), 'by1': float(by1)}


def _render_custom_paper_natural(text, font_size, realism, seed, custom_paper_path):
    """将手写作业渲染到用户导入的任意自定义本地纸张图片上（自动压线或无格自然排版）。"""
    paper_base = _load_custom_paper(custom_paper_path)
    meta = _analyze_custom_paper(paper_base)
    W, H = paper_base.size
    rng = random.Random(seed)
    x0_base, x1_base = meta['x0'], meta['x1']
    full_w = max(300, int(x1_base - x0_base))
    col_gap = 28
    col_w = int((full_w - col_gap) * 0.49)

    lines_in = [ln.rstrip() for ln in (text or '').replace('\r\n', '\n').split('\n')]
    blocks = _group_homework_blocks(lines_in)

    if meta['lined']:
        ys_lines = meta['ys']
        avg_gap = meta['avg_gap']
        fs = int(font_size or max(22, min(40, int(round(avg_gap * 0.60)))))
        n_lines = len(ys_lines)

        parsed_blocks = []
        for blk in blocks:
            full_rows, col_rows = [], []
            fits_col = _is_subproblem_start(blk[0])
            for ln in blk:
                toks = _tokenize_line_2d(ln, fs, rng, gel_style=True)
                full_rows.extend(_wrap_tokens_2d(toks, full_w, fs))
                if fits_col:
                    col_rows.extend(_wrap_tokens_2d(toks, col_w, fs))
            if fits_col:
                max_cw = max((_measure_tokens_2d(r, fs)[0] for r in col_rows), default=0.0)
                if len(col_rows) > 10 or max_cw > col_w * 0.99:
                    fits_col = False
            parsed_blocks.append({
                'is_sub': _is_subproblem_start(blk[0]),
                'is_hdr': _is_header_line(blk[0]),
                'fits_col': fits_col,
                'full_rows': full_rows,
                'col_rows': col_rows if fits_col else full_rows,
            })

        def _row_line_stride(r):
            _w, asc, desc = _measure_tokens_2d(r, fs)
            return 2 if (asc + desc > avg_gap * 1.15) else 1

        pages_plan = []
        cur_page = {'li': 0, 'items': []}
        bi = 0
        while bi < len(parsed_blocks):
            b1 = parsed_blocks[bi]
            paired = False
            if bi + 1 < len(parsed_blocks) and b1['fits_col'] and parsed_blocks[bi + 1]['fits_col']:
                b2 = parsed_blocks[bi + 1]
                s1 = [_row_line_stride(r) for r in b1['col_rows']]
                s2 = [_row_line_stride(r) for r in b2['col_rows']]
                need = max(sum(s1), sum(s2))
                if cur_page['li'] + need > n_lines and cur_page['items']:
                    pages_plan.append(cur_page)
                    cur_page = {'li': 0, 'items': []}
                cur_page['items'].append(('col', b1['col_rows'], s1, x0_base, cur_page['li']))
                cur_page['items'].append(('col', b2['col_rows'], s2, x0_base + col_w + col_gap, cur_page['li']))
                cur_page['li'] += need + 1
                bi += 2
                paired = True
            if paired:
                continue

            rows = b1['full_rows']
            if b1['is_hdr'] and cur_page['items'] and cur_page['li'] < n_lines:
                cur_page['li'] += 1
            for r in rows:
                st = _row_line_stride(r)
                if cur_page['li'] + st > n_lines and cur_page['items']:
                    pages_plan.append(cur_page)
                    cur_page = {'li': 0, 'items': []}
                cur_page['items'].append(('row', r, x0_base, cur_page['li'], st))
                cur_page['li'] += st
            if cur_page['li'] < n_lines:
                cur_page['li'] += 1
            bi += 1

        if cur_page['items'] or not pages_plan:
            pages_plan.append(cur_page)

        ink_layers = []
        for p_info in pages_plan:
            _apply_page_corrections(p_info['items'], fs, rng, full_w, col_w, gel_style=True)
            ink_im = Image.new('RGBA', (W, H), (0, 0, 0, 0))

            def _line_y(li_idx, stride):
                idx_c = max(0, min(n_lines - 1, int(li_idx)))
                if stride >= 2 and idx_c + 1 < n_lines:
                    yb = ys_lines[idx_c] * 0.35 + ys_lines[idx_c + 1] * 0.65 - 2.0
                else:
                    yb = ys_lines[idx_c] - 3.0
                return yb + rng.uniform(-2.0, 2.0) * realism

            for item in p_info['items']:
                if item[0] == 'col':
                    _, rows, strides, col_x, start_li = item
                    li_c = start_li
                    for r, st in zip(rows, strides):
                        if li_c >= n_lines:
                            break
                        yb = _line_y(li_c, st)
                        lx = col_x + _zx_line_indent(r, rng, realism, is_col=True)
                        wave = {'x0': lx, 'tilt': rng.uniform(-0.008, 0.008) * realism, 'amp': rng.uniform(1.0, 2.5) * realism, 'freq': rng.uniform(1.3, 2.2), 'phase': rng.uniform(0.0, 6.28)}
                        _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, rng.gauss(0, 5.0) * realism, slope=0.0, gel_style=True, wave=wave)
                        _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
                        li_c += st
                else:
                    _, r, rx, li_c, st = item
                    if li_c >= n_lines:
                        continue
                    yb = _line_y(li_c, st)
                    lx = rx + _zx_line_indent(r, rng, realism, is_col=False)
                    wave = {'x0': lx, 'tilt': rng.uniform(-0.007, 0.007) * realism, 'amp': rng.uniform(1.2, 3.0) * realism, 'freq': rng.uniform(1.2, 2.0), 'phase': rng.uniform(0.0, 6.28)}
                    _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, rng.gauss(0, 5.0) * realism, slope=0.0, gel_style=True, wave=wave)
                    _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
            ink_layers.append(ink_im)
    else:
        fs = int(font_size or PAPER_SPECS['custom_paper']['fs'])
        by0, by1 = meta['by0'], meta['by1']
        parsed_blocks = []
        for blk in blocks:
            full_rows, col_rows = [], []
            fits_col = _is_subproblem_start(blk[0])
            for ln in blk:
                toks = _tokenize_line_2d(ln, fs, rng, gel_style=True)
                full_rows.extend(_wrap_tokens_2d(toks, full_w, fs))
                if fits_col:
                    col_rows.extend(_wrap_tokens_2d(toks, col_w, fs))
            if fits_col:
                max_cw = max((_measure_tokens_2d(r, fs)[0] for r in col_rows), default=0.0)
                if len(col_rows) > 11 or max_cw > col_w * 0.99:
                    fits_col = False
            parsed_blocks.append({
                'is_sub': _is_subproblem_start(blk[0]),
                'is_hdr': _is_header_line(blk[0]),
                'fits_col': fits_col,
                'full_rows': full_rows,
                'col_rows': col_rows if fits_col else full_rows,
            })

        def _rows_height(rows):
            return sum(max(fs * 1.38, _measure_tokens_2d(r, fs)[1] + _measure_tokens_2d(r, fs)[2] + fs * 0.24) for r in rows)

        pages_plan = []
        cur_page = {'y': float(by0), 'items': []}
        bi = 0
        while bi < len(parsed_blocks):
            b1 = parsed_blocks[bi]
            paired = False
            if bi + 1 < len(parsed_blocks) and b1['fits_col'] and parsed_blocks[bi + 1]['fits_col']:
                b2 = parsed_blocks[bi + 1]
                bh = max(_rows_height(b1['col_rows']), _rows_height(b2['col_rows'])) + fs * 0.40
                if cur_page['y'] + bh > by1 and cur_page['items']:
                    pages_plan.append(cur_page)
                    cur_page = {'y': float(by0), 'items': []}
                cur_page['items'].append(('col', b1['col_rows'], x0_base, cur_page['y']))
                cur_page['items'].append(('col', b2['col_rows'], x0_base + col_w + col_gap, cur_page['y'] + rng.uniform(-3.0, 4.0) * realism))
                cur_page['y'] += bh
                bi += 2
                paired = True
            if paired:
                continue
            rows = b1['full_rows']
            if b1['is_hdr'] and cur_page['items']:
                cur_page['y'] += fs * 0.36
            for r in rows:
                _w, asc, desc = _measure_tokens_2d(r, fs)
                lh = max(fs * 1.38, asc + desc + fs * 0.24)
                if cur_page['y'] + asc + desc > by1 and cur_page['items']:
                    pages_plan.append(cur_page)
                    cur_page = {'y': float(by0), 'items': []}
                cur_page['items'].append(('row', r, x0_base, cur_page['y'], asc, desc))
                cur_page['y'] += lh
            cur_page['y'] += fs * 0.24
            bi += 1
        if cur_page['items'] or not pages_plan:
            pages_plan.append(cur_page)

        ink_layers = []
        for p_info in pages_plan:
            _apply_page_corrections(p_info['items'], fs, rng, full_w, col_w, gel_style=True)
            ink_im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
            for item in p_info['items']:
                if item[0] == 'col':
                    _, rows, col_x, start_y = item
                    cy = start_y
                    for r in rows:
                        _w, asc, desc = _measure_tokens_2d(r, fs)
                        yb = cy + asc
                        lx = col_x + _zx_line_indent(r, rng, realism, is_col=True)
                        wave = {'x0': lx, 'tilt': rng.uniform(-0.008, 0.008) * realism, 'amp': rng.uniform(1.2, 2.8) * realism, 'freq': rng.uniform(1.3, 2.2), 'phase': rng.uniform(0.0, 6.28)}
                        _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, rng.gauss(0, 5.0) * realism, slope=0.0, gel_style=True, wave=wave)
                        _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
                        cy += max(fs * 1.38, asc + desc + fs * 0.24) * (rng.uniform(0.86, 1.22) if _is_zx_style() else 1.0)
                else:
                    _, r, rx, ry, asc, desc = item
                    yb = ry + asc
                    lx = rx + _zx_line_indent(r, rng, realism, is_col=False)
                    wave = {'x0': lx, 'tilt': rng.uniform(-0.007, 0.007) * realism, 'amp': rng.uniform(1.5, 3.4) * realism, 'freq': rng.uniform(1.2, 2.0), 'phase': rng.uniform(0.0, 6.28)}
                    _draw_tokens_2d(ink_im, r, lx, yb, fs, rng, realism, rng.gauss(0, 5.0) * realism, slope=0.0, gel_style=True, wave=wave)
                    _maybe_scribble_row(ink_im, r, lx, yb, fs, rng, realism, gel_style=True)
            ink_layers.append(ink_im)

    out_pages = []
    n_pg = len(ink_layers)
    for idx_p, front_im in enumerate(ink_layers):
        back_im = ink_layers[(idx_p + 1) % n_pg] if n_pg > 1 else front_im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        final_im = _apply_written_ink_physics(
            paper_base.copy(), front_im, back_rgba=back_im, rng=rng, realism=realism,
            native_scale=0.62, lens_psf=0.34, poly_mask=None,
            bleed_strength=0.065, ink_refl_base=0.145, veil_floor=8.5,
            veil_gain=0.045, grain_pass=0.62, jpeg_q=84,
            fa_boost=1.02, fa_cap=0.90, fa_gamma=1.00,
        )
        out_pages.append(_to_bytes(final_im))
    return out_pages


def render_pages(text, font_size=None, line_h=None, realism=1.0, seed=None, paper='a4_photo', layout=None, font_style='zx', custom_font=None, custom_paper=None, ink_physics=True, scribble_mode='auto', camera_fx='standard'):
    """文本 -> 手写稿 PNG bytes 列表。

    paper:         'a4_photo'（单张实拍 A4 白纸·默认）/ 'desk_photo' / 'spiral_blank' / 'line_green' / 'line_red' / 'auto' / 'custom_paper'
    layout:        'natural'（2D公式+智能双栏）/ 'single'（传统逐行横线模式）
    font_style:    'zx' / 'stroke_pen' / 'jason_note' / 'jason_xingkai' / 'yozai_pen' / 'official_classic' / 'custom'
    ink_physics:   是否启用 Augraphy 微观中性笔物理（起止点微积墨、滚珠微拉丝、纸纤维毛细渗墨）
    scribble_mode: 'auto' / 'high' / 'low' / 'off'
    camera_fx:     'standard' / 'soft' / 'off'（Augraphy 镜头景深/反光/低光噪点）
    """
    text = (text or '').replace('⩽', '≤').replace('⩾', '≥').replace('⇒', '→').replace('⟺', '↔').replace('∛', '³√').replace('∜', '⁴√')
    with _use_cjk_font_context(font_style=font_style, custom_font=custom_font, ink_physics=ink_physics, scribble_mode=scribble_mode, camera_fx=camera_fx):
        return _render_pages_impl(text, font_size=font_size, line_h=line_h, realism=realism, seed=seed, paper=paper, layout=layout, custom_paper=custom_paper)


def _render_pages_impl(text, font_size=None, line_h=None, realism=1.0, seed=None, paper='a4_photo', layout=None, custom_paper=None):
    if layout is None:
        layout = 'natural' if paper in ('a4_photo', 'desk_photo', 'spiral_blank', 'custom_paper') else 'single'

    if paper == 'custom_paper':
        return _render_custom_paper_natural(text, font_size, realism, seed, custom_paper)

    if paper == 'a4_photo':
        return _render_a4_natural(text, font_size, realism, seed)

    if paper == 'desk_photo':
        return _render_desk_natural(text, font_size, realism, seed)

    if paper == 'spiral_blank':
        return _render_spiral_natural(text, font_size, realism, seed)

    rng = random.Random(seed)
    keys = PAPER_ORDER[:] if paper in (None, 'auto') else [paper]
    keys = [k for k in keys if k in PAPER_SPECS and k != 'spiral_blank'] or ['line_green']

    # 字号：默认按第一张纸的行距推（字占行距约 0.62）
    _im, _lines, _k, (_x0, _x1), fs_def = _load_paper(keys[0])
    fs = int(font_size or fs_def)
    # 换行宽度取最窄的纸，保证每页都放得下
    max_w = min(_load_paper(k)[3][1] - _load_paper(k)[3][0] for k in keys)

    use_2d = (layout == 'natural')
    lines_in = [ln.rstrip() for ln in (text or '').replace('\r\n', '\n').split('\n')]
    norm = []
    for ln in lines_in:
        if ln.strip():
            if not norm or norm[-1] == '':
                ln = '\u3000\u3000' + ln.lstrip()
            norm.append(ln)

    if use_2d:
        wrapped = []
        for raw in norm:
            toks = _tokenize_line_2d(raw, fs, rng, gel_style=True)
            wrapped.extend(_wrap_tokens_2d(toks, max_w, fs))
    else:
        tokens = [_tokenize_line(raw, fs, rng) for raw in norm]
        wrapped = []
        for row in tokens:
            if not row:
                wrapped.append([])
                continue
            buf, w = [], 0.0
            for t in row:
                step = (t[3] + fs * 0.042) * 1.085
                if w + step > max_w and buf:
                    wrapped.append(buf)
                    buf, w = [], 0.0
                buf.append(t)
                w += step
            if buf:
                if len(buf) == 1 and buf[0][0] == 'c' and buf[0][1] in _NO_LINE_HEAD:
                    if wrapped:
                        wrapped[-1].extend(buf)
                        continue
                if len(buf) <= 2 and len(wrapped) >= 2 and len(wrapped[-1]) > 4:
                    need = 3 - len(buf)
                    for _ in range(need):
                        if len(wrapped[-1]) > 4 and len(buf) < 4:
                            buf.insert(0, wrapped[-1].pop())
                wrapped.append(buf)

    pages = []
    idx, pi = 0, 0
    if not wrapped:
        wrapped = [[]]
    while idx < len(wrapped):
        key = keys[pi % len(keys)]
        sheet, lines, slope, (bx0, bx1), _fs_p = _load_paper(key)
        im = sheet.copy()
        cap = max(1, len(lines))
        chunk = wrapped[idx:idx + cap]
        for li, row in enumerate(chunk):
            ly = lines[li]
            y_row = ly + rng.uniform(-1.6, 1.6) * realism
            ink_line = rng.gauss(0, 7.0) * realism
            x = bx0 + rng.uniform(-2.0, 12.0) * realism
            if use_2d:
                _draw_tokens_2d(im, row, x, y_row + slope * x, fs, rng, realism, ink_line, slope=slope, gel_style=True)
                continue
            row_w = sum((t[3] + fs * 0.042) * 1.085 for t in row)
            x_end = x + row_w
            last_scrib = -999.0
            head_guard = 9 if li > 0 else 10 ** 6
            seen_ch = 0
            for tok in row:
                kind, payload, f, cw = tok
                yb = y_row + slope * x + rng.uniform(-1.5, 1.5) * realism
                adv = _draw_token(im, tok, x, yb, fs, rng, realism, ink_line, slope=slope)
                if kind == 'c':
                    ch = payload
                    if (realism > 0 and ord(ch) > 127 and ch not in MATH_CHARS
                            and ch not in SUBSUP and ch not in _NO_SCRIBBLE
                            and seen_ch >= head_guard and x - last_scrib > cw * 2.2
                            and x < x_end - fs * 2.2):
                        if rng.random() < 0.010 * realism:
                            _scribble(im, x, yb, cw, fs, rng, realism)
                            last_scrib = x
                if kind != 'c' or (payload != '\u3000' and payload != ' '):
                    seen_ch += 1
                x += adv + fs * 0.042 * rng.uniform(0.85, 1.25)
        pages.append(_to_bytes(im))
        idx += cap
        pi += 1
    return pages


def _to_bytes(im):
    buf = io.BytesIO()
    im.save(buf, 'PNG', optimize=True)
    return buf.getvalue()


if __name__ == '__main__':
    import sys
    src = sys.argv[1] if len(sys.argv) > 1 else 'sample.txt'
    out = sys.argv[2] if len(sys.argv) > 2 else 'handwrite_out.png'
    with open(src, encoding='utf-8') as f:
        pages = render_pages(f.read())
    for i, p in enumerate(pages):
        name = out if len(pages) == 1 else out.replace('.png', '_%d.png' % (i + 1))
        with open(name, 'wb') as f:
            f.write(p)
        print(name, len(p))
