# -*- coding: utf-8 -*-
"""AI 解题手写自动化 v16.0 · 支持自定义本地纸张 + PDF / Word(.doc/.docx) / 图库自动查题 + v30 手写引擎。"""
import argparse
import ctypes
import hashlib
import io
import json
import os
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from PIL import Image, ImageFont, ImageTk
import ai_client as AI
import handwrite_local as H
import textbook_lib as TB

REQUIRED_FONTS = [
    'official_recon.ttf',
    'NanumPenScript_400Regular.ttf',
    'Kalam_400Regular.ttf',
    'PatrickHand_400Regular.ttf',
    'MaShanZheng_400Regular.ttf',
    'LongCang_400Regular.ttf',
    'JasonHandwriting2-Regular.ttf',
    'JasonHandwriting5p-Regular.ttf',
    'Yozai-Regular.ttf',
]
REQUIRED_PAPERS = [
    'line_green.png',
    'line_red.png',
    'spiral_real_left1.png',
    'spiral_real_right1.png',
    'spiral_real_left2.png',
    'desk_scene_1.png',
    'desk_scene_2.png',
    'desk_scene_3.png',
    'desk_scene_4.png',
    'a4_real_1.png',
    'a4_real_2.png',
]

PAPER_CHOICES = [
    ('单张实拍 A4 白纸（推荐）', 'a4_photo'),
    ('自定义本地纸张 (.png/.jpg)', 'custom_paper'),
    ('实拍桌面全景活页本（3D透视）', 'desk_photo'),
    ('空白活页线圈本（近景实拍底纸）', 'spiral_blank'),
    ('自动交替（绿线+红线）', 'auto'),
    ('绿横线线圈本', 'line_green'),
    ('米黄红横线纸', 'line_red'),
]

FONT_STYLE_CHOICES = [
    ('zx 专属笔迹（男生高数·随性涂改）', 'zx'),
    ('真笔画手写体（MakeMeAHanzi·一笔一画）', 'stroke_pen'),
    ('清松手写·清秀笔记（原子笔·推荐）', 'jason_note'),
    ('清松手写·行楷连笔', 'jason_xingkai'),
    ('悠哉硬笔·全简体', 'yozai_pen'),
    ('经典压感体（原版）', 'official_classic'),
    ('自定义本地字体 (.ttf/.otf)', 'custom'),
]

SCRIBBLE_CHOICES = [
    ('自动（每页1~2处涂改修正）', 'auto'),
    ('每页2处涂改修正', 'high'),
    ('每页1处涂改修正', 'low'),
    ('关闭（零涂改）', 'off'),
]

CAMERA_FX_CHOICES = [
    ('标准实拍（Augraphy镜头+墨斑）', 'standard'),
    ('柔和实拍', 'soft'),
    ('关闭', 'off'),
]

DEFAULT_QUESTION = (
    "（1）求极限 lim(x→0) [∫₀^x ln(1+2t²)dt] / x³。\n"
    "（2）求定积分 ∫₀^(π/2) √(1−sin x) dx。"
)


def _enable_hidpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _resource_path(rel):
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(_SRC_DIR)
    return os.path.join(base, rel.replace('/', os.sep))


def _default_out_dir():
    if getattr(sys, 'frozen', False):
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(_SRC_DIR)
    return os.path.join(base, 'out_ai')


def _write_json(path, data):
    if not path:
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _run_latex_unit_tests():
    cases = [
        (r'$$ \int_0^{\frac{\pi}{2}} \sqrt{1 - \sin x}\,dx = 2\sqrt{2} - 2 $$', '∫_(0)^(π/2)√(1−sinx)dx=2√(2)−2'),
        (r'\lim_{x \to 0} \frac{\ln(1+2x^2)}{3x^2} = \frac{2}{3}', 'lim(x→0)ln(1+2x²)/3x²=2/3'),
        (r'f(x) = \begin{cases} x, & 0 \le x \le \frac{\pi}{2} \\ \sin x, & \frac{\pi}{2} \le x \le \pi \end{cases}',
         'f(x)={x,0≤x≤π/2;sinx,π/2≤x≤π}'),
        (r'\sum_{k=1}^{n} \frac{1}{n+k}', 'Σ(k=1→n)1/(n+k)'),
        (r'\text{因为 } x \in (0, 1), \mathrm{e}^{-x^2} > 0', '因为x∈(0,1),e^(−x²)>0'),
        (r'\sqrt[3]{2-3x}', '³√(2−3x)'),
        (r'I_n = n I_{n-1}, x_1 + x_2 = \cdots = 0', 'I_n=nI_(n−1),x₁+x₂=…=0'),
        (r'\left. F(x) \right|_{-\pi/2}^{\pi/2}', 'F(x)|_(−π/2)^(π/2)'),
        (r'\Big|_1^{e^2}', '|_1^(e²)'),
        (r'a \leqslant b \geqslant c \implies d \iff e', 'a≤b≥c→d↔e'),
    ]
    for raw, expect in cases:
        got = AI.latex_to_handwrite(raw).replace(' ', '')
        if got != expect:
            return False, f'{got} != {expect}'
    return True, None


def run_self_test(out_json=None):
    fonts_ok = {fn: os.path.isfile(os.path.join(H.FONTS_DIR, fn)) for fn in REQUIRED_FONTS}
    papers_ok = {pn: os.path.isfile(os.path.join(H.PAPER_SRC, pn)) for pn in REQUIRED_PAPERS}
    latex_ok, latex_err = _run_latex_unit_tests()
    tb_ok, tb_info = TB.run_unit_tests()

    sample_ai = (
        r'（1）解：由洛必达法则，原式 = $\lim_{x \to 0} \frac{\ln(1+2x^2)}{3x^2} = \frac{2}{3}$。' + '\n'
        + r'（2）解：$\int_0^{\frac{\pi}{2}} \sqrt{1 - \sin x}\,dx = 2\sqrt{2} - 2$。'
    )
    conv = AI.latex_to_handwrite(sample_ai)
    render_err = None
    page_size = None
    png_bytes = 0
    try:
        pages = H.render_pages(conv, realism=1.0, seed=42, paper='a4_photo', layout='natural', font_style='zx')
        cp_pages = H.render_pages(conv, realism=1.0, seed=42, paper='custom_paper', custom_paper=os.path.join(H.PAPER_SRC, 'line_red.png'), layout='natural', font_style='zx')
        if pages and cp_pages:
            png_bytes = len(pages[0])
            im = Image.open(io.BytesIO(pages[0]))
            page_size = list(im.size)
    except Exception as e:
        render_err = str(e)

    ok = (
        bool(H._PEN_OK)
        and bool(getattr(H, '_AUGRAPHY_OK', False))
        and os.path.isfile(H.HANZI_MEDIANS_GZ)
        and all(fonts_ok.values())
        and all(papers_ok.values())
        and latex_ok
        and bool(TB._PYMUPDF_OK)
        and bool(tb_ok)
        and render_err is None
        and png_bytes > 50000
    )
    report = {
        'ok': ok,
        'pen_ok': bool(H._PEN_OK),
        'pen_err': getattr(H, '_PEN_ERR', None),
        'augraphy_ok': bool(getattr(H, '_AUGRAPHY_OK', False)),
        'augraphy_err': getattr(H, '_AUGRAPHY_ERR', None),
        'hanzi_medians': os.path.isfile(H.HANZI_MEDIANS_GZ),
        'pymupdf_ok': bool(TB._PYMUPDF_OK),
        'pymupdf_err': getattr(TB, '_PYMUPDF_ERR', None),
        'textbook_ok': bool(tb_ok),
        'textbook_info': tb_info,
        'latex_tests_ok': latex_ok,
        'latex_err': latex_err,
        'fonts': fonts_ok,
        'papers': papers_ok,
        'page_size': page_size,
        'png_bytes': png_bytes,
        'render_err': render_err,
    }
    _write_json(out_json, report)
    return 0 if ok else 1


def run_mock_solve(args):
    mock_raw = (
        "（1）求极限 $\\lim_{x \\to 0} \\frac{\\int_0^x \\ln(1+2t^2)dt}{x^3}$。\n"
        "解：由洛必达法则，原式 = $\\lim_{x \\to 0} \\frac{\\ln(1+2x^2)}{3x^2} = \\lim_{x \\to 0} \\frac{2x^2}{3x^2} = \\frac{2}{3}$。\n"
        "（2）求定积分 $\\int_0^{\\frac{\\pi}{2}} \\sqrt{1 - \\sin x}\\,dx$。\n"
        "解：$\\sqrt{1 - \\sin x} = \\cos\\frac{x}{2} - \\sin\\frac{x}{2}$，故原式 = $2\\sqrt{2} - 2$。\n"
        "（3）设 $f(x) = \\begin{cases} x, & 0 \\le x \\le \\frac{\\pi}{2} \\\\ \\sin x, & \\frac{\\pi}{2} \\le x \\le \\pi \\end{cases}$，则 $\\int_0^{\\pi} f(x)\\,dx = \\frac{\\pi^2}{8} + 1$。"
    )
    hw_text = AI.latex_to_handwrite(mock_raw)
    pages = H.render_pages(
        hw_text, realism=args.realism, seed=args.seed, paper=args.paper, layout='natural',
        font_style=args.font_style, custom_font=args.custom_font, custom_paper=args.custom_paper,
        scribble_mode=args.scribble, camera_fx=args.camera_fx,
    )
    os.makedirs(args.output, exist_ok=True)
    png_paths, md5s = [], []
    pil_pages = []
    for i, pb in enumerate(pages, 1):
        out_p = os.path.join(args.output, f'AI手写_第{i}页.png')
        with open(out_p, 'wb') as f:
            f.write(pb)
        png_paths.append(out_p)
        md5s.append(hashlib.md5(pb).hexdigest()[:10])
        pil_pages.append(Image.open(io.BytesIO(pb)).convert('RGB'))
    pdf_p = os.path.join(args.output, 'AI手写稿.pdf')
    pil_pages[0].save(pdf_p, 'PDF', resolution=150.0, save_all=True, append_images=pil_pages[1:])
    _write_json(args.report, {
        'ok': True,
        'pages': len(pages),
        'hw_text': hw_text,
        'png_paths': png_paths,
        'pdf_path': pdf_p,
        'md5s': md5s,
    })
    return 0


class AISolverApp:
    def __init__(self, root):
        self.root = root
        self.root.title('AI 解题手写自动化 v16.0（自定义本地纸张 + Word/PDF 自动查题 + v30 手写引擎）')
        self.root.geometry('1360x880')
        self.root.minsize(1120, 740)
        try:
            ico = _resource_path('assets/app_icon.ico')
            if os.path.exists(ico):
                self.root.iconbitmap(ico)
        except Exception:
            pass

        self.cfg = AI.load_config()
        self.image_path = None
        self.textbook_path = self.cfg.get('textbook_path', '') or ''
        self.textbook_info = None
        self.pages_bytes = []
        self.pil_pages = []
        self.cur_page = 0
        self.zoom_mode = 'fit'
        self._tk_img = None

        self._build_ui()
        if self.textbook_path and os.path.exists(self.textbook_path):
            self.root.after(150, lambda: self._load_textbook_source(self.textbook_path, silent=True))

    def _build_ui(self):
        # 1. 顶部 API 设置区
        top = ttk.LabelFrame(self.root, text='AI 大模型 API 配置（支持 OpenAI 兼容接口与 Gemini）', padding=8)
        top.pack(fill=tk.X, padx=10, pady=(8, 4))

        r1 = ttk.Frame(top)
        r1.pack(fill=tk.X)
        ttk.Label(r1, text='厂商预设:').pack(side=tk.LEFT, padx=(0, 4))
        self.provider_var = tk.StringVar(value=self.cfg.get('provider', 'DeepSeek'))
        prov_cb = ttk.Combobox(r1, textvariable=self.provider_var, values=list(AI.PROVIDERS.keys()), state='readonly', width=20)
        prov_cb.pack(side=tk.LEFT, padx=(0, 10))
        prov_cb.bind('<<ComboboxSelected>>', self._on_provider_change)

        ttk.Label(r1, text='Base URL:').pack(side=tk.LEFT, padx=(0, 4))
        self.url_var = tk.StringVar(value=self.cfg.get('base_url', AI.PROVIDERS['DeepSeek']['base_url']))
        ttk.Entry(r1, textvariable=self.url_var, width=36).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(r1, text='Model:').pack(side=tk.LEFT, padx=(0, 4))
        self.model_var = tk.StringVar(value=self.cfg.get('model', AI.PROVIDERS['DeepSeek']['model']))
        ttk.Entry(r1, textvariable=self.model_var, width=18).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(r1, text='API Key:').pack(side=tk.LEFT, padx=(0, 4))
        self.key_var = tk.StringVar(value=self.cfg.get('api_key', ''))
        self.key_entry = ttk.Entry(r1, textvariable=self.key_var, width=26, show='*')
        self.key_entry.pack(side=tk.LEFT, padx=(0, 4))
        self._show_key = False
        self.toggle_key_btn = ttk.Button(r1, text='显示', width=5, command=self._toggle_key)
        self.toggle_key_btn.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(r1, text='保存配置', command=self._save_cfg).pack(side=tk.LEFT, padx=(0, 6))
        self.test_btn = ttk.Button(r1, text='测试连接', command=self._on_test_api)
        self.test_btn.pack(side=tk.LEFT)

        # 1.5 本地教材库区
        tb_frame = ttk.LabelFrame(self.root, text='本地教材库（发作业清单如「P157页习题4-1」或「习题4-3 1题、4题」即可自动翻书查题）', padding=6)
        tb_frame.pack(fill=tk.X, padx=10, pady=(2, 4))
        tb_r1 = ttk.Frame(tb_frame)
        tb_r1.pack(fill=tk.X)
        ttk.Button(tb_r1, text='导入教材 (PDF/Word)', command=self._import_textbook_pdf).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(tb_r1, text='导入教材/图库文件夹', command=self._import_textbook_dir).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(tb_r1, text='校对页码偏移', command=self._open_offset_dialog).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(tb_r1, text='预览匹配书页', command=self._preview_matched_pages).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(tb_r1, text='清除教材库', command=self._clear_textbook).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(tb_r1, text='页码偏移:').pack(side=tk.LEFT, padx=(0, 4))
        self.tb_offset_var = tk.IntVar(value=int(self.cfg.get('textbook_offset', 0) or 0))
        ttk.Spinbox(tb_r1, from_=-50, to=100, textvariable=self.tb_offset_var, width=5).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(tb_r1, text='跨页附带:').pack(side=tk.LEFT, padx=(0, 4))
        self.tb_extra_var = tk.StringVar(value=self.cfg.get('textbook_extra_pages', '自动') or '自动')
        ttk.Combobox(tb_r1, textvariable=self.tb_extra_var, values=['自动', '+0页', '+1页', '+2页'], state='readonly', width=7).pack(side=tk.LEFT, padx=(0, 10))

        self.tb_status_lbl = ttk.Label(tb_r1, text='未导入教材（仍可直接粘贴题目或上传单题图片）', foreground='#666666')
        self.tb_status_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)

        tb_r2 = ttk.Frame(tb_frame)
        tb_r2.pack(fill=tk.X, pady=(2, 0))
        ttk.Label(
            tb_r2,
            text='提示：扫描版 PDF / 拍照题库请选支持识图的模型（Gemini / GPT-4o / 通义千问 Vision / 智谱 GLM-4V）；文字版 PDF 任意模型可用。',
            foreground='#666666',
        ).pack(side=tk.LEFT)

        # 2. 主体左右分栏
        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)

        left = ttk.Frame(paned, width=540)
        right = ttk.Frame(paned, width=740)
        paned.add(left, weight=4)
        paned.add(right, weight=6)

        # 左侧上半部分：题目输入
        q_frame = ttk.LabelFrame(left, text='第一步：输入题目（文本或拍照截图）', padding=8)
        q_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

        q_bar = ttk.Frame(q_frame)
        q_bar.pack(fill=tk.X, pady=(0, 4))
        ttk.Button(q_bar, text='导入题目(.txt)', command=self._import_question).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(q_bar, text='上传题目/作业条图片', command=self._upload_image).pack(side=tk.LEFT, padx=(0, 6))
        self.ocr_btn = ttk.Button(q_bar, text='识别作业条图片', command=self._on_ocr_note)
        self.ocr_btn.pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(q_bar, text='清除图片', command=self._clear_image).pack(side=tk.LEFT, padx=(0, 8))
        self.img_lbl = ttk.Label(q_bar, text='未附加图片', foreground='#666666')
        self.img_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.q_box = tk.Text(q_frame, height=8, wrap=tk.WORD, font=('Microsoft YaHei UI', 10))
        self.q_box.pack(fill=tk.BOTH, expand=True, pady=(0, 6))
        self.q_box.insert('1.0', DEFAULT_QUESTION)

        act_bar = ttk.Frame(q_frame)
        act_bar.pack(fill=tk.X)
        ttk.Label(act_bar, text='解题风格:').pack(side=tk.LEFT, padx=(0, 4))
        self.style_var = tk.StringVar(value=self.cfg.get('style', '简洁作业版'))
        ttk.Combobox(act_bar, textvariable=self.style_var, values=list(AI.STYLE_PROMPTS.keys()), state='readonly', width=12).pack(side=tk.LEFT, padx=(0, 10))
        self.solve_render_btn = ttk.Button(act_bar, text='🚀 一键 AI 解题并生成手写稿', command=lambda: self._start_ai(auto_render=True))
        self.solve_render_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.solve_only_btn = ttk.Button(act_bar, text='仅 AI 解题', command=lambda: self._start_ai(auto_render=False))
        self.solve_only_btn.pack(side=tk.LEFT)

        # 左侧下半部分：手写格式文本（可手动微调再渲染）
        hw_frame = ttk.LabelFrame(left, text='第二步：AI 生成的手写推导文本（可手动微调）', padding=8)
        hw_frame.pack(fill=tk.BOTH, expand=True)
        self.hw_box = tk.Text(hw_frame, height=11, wrap=tk.WORD, font=('Consolas', 10))
        self.hw_box.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

        hw_bar = ttk.Frame(hw_frame)
        hw_bar.pack(fill=tk.X)
        self.rerender_btn = ttk.Button(hw_bar, text='重新渲染手写稿', command=self._start_render_only)
        self.rerender_btn.pack(side=tk.LEFT)

        # 右侧：纸张参数 + 预览 + 导出
        opt = ttk.LabelFrame(right, text='第三步：纸张与导出', padding=8)
        opt.pack(fill=tk.X, pady=(0, 6))
        o1 = ttk.Frame(opt)
        o1.pack(fill=tk.X)
        ttk.Label(o1, text='纸张:').pack(side=tk.LEFT, padx=(0, 4))
        saved_p_key = self.cfg.get('paper', '') or PAPER_CHOICES[0][1]
        saved_p_lbl = next((lb for lb, k in PAPER_CHOICES if k == saved_p_key), PAPER_CHOICES[0][0])
        self.paper_var = tk.StringVar(value=saved_p_lbl)
        ttk.Combobox(o1, textvariable=self.paper_var, values=[x[0] for x in PAPER_CHOICES], state='readonly', width=28).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(o1, text='真实度:').pack(side=tk.LEFT, padx=(0, 4))
        self.realism_var = tk.DoubleVar(value=1.0)
        ttk.Scale(o1, from_=0.0, to=1.0, variable=self.realism_var, orient=tk.HORIZONTAL, length=90).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(o1, text='种子:').pack(side=tk.LEFT, padx=(0, 4))
        self.seed_var = tk.StringVar(value='42')
        ttk.Entry(o1, textvariable=self.seed_var, width=7).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(o1, text='导出 PNG', command=self._export_pngs).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(o1, text='导出 PDF', command=self._export_pdf).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(o1, text='打开输出目录', command=self._open_out_dir).pack(side=tk.LEFT)

        o2 = ttk.Frame(opt)
        o2.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(o2, text='手写字风:').pack(side=tk.LEFT, padx=(0, 4))
        saved_fs_key = self.cfg.get('font_style', 'zx')
        saved_fs_lbl = next((lb for lb, k in FONT_STYLE_CHOICES if k == saved_fs_key), FONT_STYLE_CHOICES[0][0])
        self.font_style_var = tk.StringVar(value=saved_fs_lbl)
        ttk.Combobox(o2, textvariable=self.font_style_var, values=[x[0] for x in FONT_STYLE_CHOICES], state='readonly', width=26).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(o2, text='涂改:').pack(side=tk.LEFT, padx=(0, 4))
        saved_sc_key = self.cfg.get('scribble_mode', 'auto')
        saved_sc_lbl = next((lb for lb, k in SCRIBBLE_CHOICES if k == saved_sc_key), SCRIBBLE_CHOICES[0][0])
        self.scribble_var = tk.StringVar(value=saved_sc_lbl)
        ttk.Combobox(o2, textvariable=self.scribble_var, values=[x[0] for x in SCRIBBLE_CHOICES], state='readonly', width=20).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(o2, text='镜头:').pack(side=tk.LEFT, padx=(0, 4))
        saved_cfx_key = self.cfg.get('camera_fx', 'standard')
        saved_cfx_lbl = next((lb for lb, k in CAMERA_FX_CHOICES if k == saved_cfx_key), CAMERA_FX_CHOICES[0][0])
        self.camera_fx_var = tk.StringVar(value=saved_cfx_lbl)
        ttk.Combobox(o2, textvariable=self.camera_fx_var, values=[x[0] for x in CAMERA_FX_CHOICES], state='readonly', width=14).pack(side=tk.LEFT, padx=(0, 8))

        self.custom_font_path = self.cfg.get('custom_font', '') or ''
        ttk.Button(o2, text='导入 .ttf...', command=self._browse_custom_font).pack(side=tk.LEFT, padx=(0, 6))
        cf_txt = os.path.basename(self.custom_font_path) if self.custom_font_path and os.path.isfile(self.custom_font_path) else '未导入自定义字体'
        self.custom_font_lbl = ttk.Label(o2, text=cf_txt, foreground='#1155aa' if self.custom_font_path else '#666666')
        self.custom_font_lbl.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(o2, text='清除', width=5, command=self._clear_custom_font).pack(side=tk.LEFT)

        o3 = ttk.Frame(opt)
        o3.pack(fill=tk.X, pady=(6, 0))
        self.custom_paper_path = self.cfg.get('custom_paper', '') or ''
        ttk.Button(o3, text='导入纸张...', command=self._browse_custom_paper).pack(side=tk.LEFT, padx=(0, 6))
        cp_txt = os.path.basename(self.custom_paper_path) if self.custom_paper_path and os.path.isfile(self.custom_paper_path) else '未导入自定义纸张'
        self.custom_paper_lbl = ttk.Label(o3, text=cp_txt, foreground='#1155aa' if self.custom_paper_path else '#666666')
        self.custom_paper_lbl.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(o3, text='清除', width=5, command=self._clear_custom_paper).pack(side=tk.LEFT)

        # 预览区
        pv_frame = ttk.LabelFrame(right, text='手写稿预览', padding=6)
        pv_frame.pack(fill=tk.BOTH, expand=True)
        nav = ttk.Frame(pv_frame)
        nav.pack(fill=tk.X, pady=(0, 4))
        ttk.Button(nav, text='◀ 上一页', command=lambda: self._turn_page(-1)).pack(side=tk.LEFT, padx=(0, 6))
        self.page_lbl = ttk.Label(nav, text='第 0 / 0 页')
        self.page_lbl.pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(nav, text='下一页 ▶', command=lambda: self._turn_page(1)).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Button(nav, text='缩放适应 / 1:1', command=self._toggle_zoom).pack(side=tk.LEFT)

        self.canvas = tk.Canvas(pv_frame, bg='#e6e6e6', highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind('<Configure>', lambda _e: self._draw_preview())

        # 状态栏
        self.status_var = tk.StringVar(value='就绪：填写 API Key 与题目后点击「一键 AI 解题并生成手写稿」')
        ttk.Label(self.root, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W, padding=(8, 4)).pack(fill=tk.X)

    def _on_provider_change(self, _evt=None):
        p = self.provider_var.get()
        info = AI.PROVIDERS.get(p)
        if info:
            if info['base_url']:
                self.url_var.set(info['base_url'])
            if info['model']:
                self.model_var.set(info['model'])

    def _toggle_key(self):
        self._show_key = not self._show_key
        self.key_entry.config(show='' if self._show_key else '*')
        self.toggle_key_btn.config(text='隐藏' if self._show_key else '显示')

    def _current_protocol(self):
        p = self.provider_var.get()
        return AI.PROVIDERS.get(p, {}).get('protocol', 'openai')

    def _save_cfg(self):
        cfg = {
            'provider': self.provider_var.get(),
            'base_url': self.url_var.get().strip(),
            'model': self.model_var.get().strip(),
            'protocol': self._current_protocol(),
            'api_key': self.key_var.get().strip(),
            'style': self.style_var.get(),
            'font_style': self._selected_font_style_key(),
            'scribble_mode': self._selected_scribble_key(),
            'camera_fx': self._selected_camera_fx_key(),
            'custom_font': self.custom_font_path,
            'custom_paper': self.custom_paper_path,
            'paper': self._selected_paper_key(),
            'textbook_path': self.textbook_path,
            'textbook_offset': int(self.tb_offset_var.get() or 0),
            'textbook_extra_pages': self.tb_extra_var.get(),
        }
        AI.save_config(cfg)
        self.status_var.set('API 配置已保存到本地用户目录。')

    def _on_test_api(self):
        self.test_btn.config(state=tk.DISABLED)
        self.status_var.set('正在测试 API 连通性...')
        args = (self.key_var.get(), self.url_var.get(), self.model_var.get(), self._current_protocol())

        def worker():
            try:
                _ok, reply = AI.test_api_connection(*args)
                self.root.after(0, lambda: self._on_test_done(True, reply))
            except Exception as e:
                self.root.after(0, lambda err=str(e): self._on_test_done(False, err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_done(self, ok, msg):
        self.test_btn.config(state=tk.NORMAL)
        if ok:
            self.status_var.set(f'连接成功！模型响应：{msg}')
            messagebox.showinfo('连接成功', f'API 连接正常，模型回复：\n{msg}')
        else:
            self.status_var.set(f'连接失败：{msg}')
            messagebox.showerror('连接失败', msg)

    def _import_question(self):
        p = filedialog.askopenfilename(filetypes=[('文本文件', '*.txt'), ('所有文件', '*.*')])
        if p:
            with open(p, 'r', encoding='utf-8', errors='replace') as f:
                self.q_box.delete('1.0', tk.END)
                self.q_box.insert('1.0', f.read())

    def _upload_image(self):
        p = filedialog.askopenfilename(filetypes=[('图片文件', '*.png;*.jpg;*.jpeg;*.webp;*.bmp'), ('所有文件', '*.*')])
        if p:
            self.image_path = p
            self.img_lbl.config(text=os.path.basename(p), foreground='#1155aa')

    def _clear_image(self):
        self.image_path = None
        self.img_lbl.config(text='未附加图片', foreground='#666666')

    def _selected_paper_key(self):
        label = self.paper_var.get()
        for k_lbl, k_val in PAPER_CHOICES:
            if k_lbl == label:
                return k_val
        return 'a4_photo'

    def _selected_font_style_key(self):
        label = self.font_style_var.get()
        for k_lbl, k_val in FONT_STYLE_CHOICES:
            if k_lbl == label:
                return k_val
        return 'zx'

    def _selected_scribble_key(self):
        label = self.scribble_var.get()
        for k_lbl, k_val in SCRIBBLE_CHOICES:
            if k_lbl == label:
                return k_val
        return 'auto'

    def _selected_camera_fx_key(self):
        label = self.camera_fx_var.get()
        for k_lbl, k_val in CAMERA_FX_CHOICES:
            if k_lbl == label:
                return k_val
        return 'standard'

    def _browse_custom_font(self):
        p = filedialog.askopenfilename(
            title='导入本地手写字体 (.ttf / .otf)',
            filetypes=[('字体文件', '*.ttf *.otf *.ttc'), ('所有文件', '*.*')]
        )
        if not p:
            return
        try:
            ImageFont.truetype(p, 24)
        except Exception as e:
            messagebox.showerror('字体无效', f'无法加载该字体文件：\n{e}')
            return
        self.custom_font_path = p
        self.custom_font_lbl.config(text=os.path.basename(p), foreground='#1155aa')
        self.font_style_var.set(FONT_STYLE_CHOICES[-1][0])
        self.status_var.set(f'已导入自定义字体：{os.path.basename(p)}')

    def _browse_custom_paper(self):
        p = filedialog.askopenfilename(
            title='导入本地纸张照片 (.png / .jpg)',
            filetypes=[('图片文件', '*.png;*.jpg;*.jpeg;*.webp;*.bmp'), ('所有文件', '*.*')]
        )
        if not p:
            return
        try:
            with Image.open(p) as im:
                im.verify()
        except Exception as e:
            messagebox.showerror('图片无效', f'无法读取该纸张图片：\n{e}')
            return
        self.custom_paper_path = p
        self.custom_paper_lbl.config(text=os.path.basename(p), foreground='#1155aa')
        self.paper_var.set(PAPER_CHOICES[1][0])
        self.status_var.set(f'已导入自定义纸张：{os.path.basename(p)}')

    def _clear_custom_paper(self):
        self.custom_paper_path = ''
        self.custom_paper_lbl.config(text='未导入自定义纸张', foreground='#666666')
        if self._selected_paper_key() == 'custom_paper':
            self.paper_var.set(PAPER_CHOICES[0][0])
        self.status_var.set('已清除自定义纸张')

    def _clear_custom_font(self):
        self.custom_font_path = ''
        self.custom_font_lbl.config(text='未导入自定义字体', foreground='#666666')
        if self._selected_font_style_key() == 'custom':
            self.font_style_var.set(FONT_STYLE_CHOICES[0][0])
        self.status_var.set('已清除自定义字体')

    def _set_busy(self, busy):
        st = tk.DISABLED if busy else tk.NORMAL
        self.solve_render_btn.config(state=st)
        self.solve_only_btn.config(state=st)
        self.rerender_btn.config(state=st)
        if hasattr(self, 'ocr_btn'):
            self.ocr_btn.config(state=st)

    def _extra_pages_override(self):
        v = self.tb_extra_var.get()
        if v == '+0页':
            return 0
        if v == '+1页':
            return 1
        if v == '+2页':
            return 2
        return None

    def _import_textbook_pdf(self):
        p = filedialog.askopenfilename(
            title='选择教材 PDF 或 Word 文档 (.pdf / .doc / .docx)',
            filetypes=[('教材文档', '*.pdf;*.doc;*.docx'), ('PDF 文件', '*.pdf'), ('Word 文档', '*.doc;*.docx'), ('所有文件', '*.*')]
        )
        if p:
            self._load_textbook_source(p, silent=False)

    def _import_textbook_dir(self):
        d = filedialog.askdirectory(title='选择含 Word(.doc/.docx) 的教材文件夹或拍好的习题图库文件夹')
        if d:
            self._load_textbook_source(d, silent=False)

    def _clear_textbook(self):
        self.textbook_path = ''
        self.textbook_info = None
        self.tb_status_lbl.config(text='未导入教材（仍可直接粘贴题目或上传单题图片）', foreground='#666666')
        self._save_cfg()

    def _load_textbook_source(self, path, silent=False):
        self.tb_status_lbl.config(text='正在解析教材/转换 Word 为 PDF，请稍候...', foreground='#1155aa')
        self.status_var.set('正在解析本地教材库并建立习题节号索引...')

        def worker():
            info = TB.inspect_textbook_source(path)
            self.root.after(0, lambda: self._on_textbook_loaded(path, info, silent))

        threading.Thread(target=worker, daemon=True).start()

    def _on_textbook_loaded(self, path, info, silent=False):
        if not info.get('ok'):
            self.tb_status_lbl.config(text=f"教材无效：{info.get('error')}", foreground='#cc2222')
            self.status_var.set('教材导入失败')
            if not silent:
                messagebox.showerror('导入教材失败', info.get('error'))
            return
        self.textbook_path = path
        self.textbook_info = info
        sec_cnt = len(info.get('sections') or {})
        sec_tag = f' · 已索引 {sec_cnt} 个习题节' if sec_cnt > 0 else ''
        if info.get('corrupted'):
            self.tb_status_lbl.config(
                text=f"⚠ 教材损坏：{info['name']}（{info.get('metadata_title') or '图像流异常'}）",
                foreground='#cc2222',
            )
            if not silent:
                messagebox.showwarning('检测到 PDF 损坏/错书', info.get('warning') or '该 PDF 无法正常解码。')
        elif info['kind'] == 'image_dir':
            rng = f"P{info['min_page']}~P{info['max_page']}" if info.get('min_page') is not None else '未识别页码'
            self.tb_status_lbl.config(
                text=f"已加载图库：{info['name']}（共 {info['page_count']} 张，{rng}）",
                foreground='#116622',
            )
        elif info['kind'] in ('doc', 'doc_dir'):
            self.tb_status_lbl.config(
                text=f"已加载 Word：{info['name']}（已无损转PDF {info['page_count']} 页{sec_tag}）",
                foreground='#116622',
            )
        else:
            mode_tag = '扫描版(需识图模型)' if info.get('is_scanned') else '文字版'
            self.tb_status_lbl.config(
                text=f"已加载：{info['name']}（共 {info['page_count']} 页 · {mode_tag}{sec_tag}）",
                foreground='#116622',
            )
        self.status_var.set('本地教材库就绪！')
        self._save_cfg()

    def _open_offset_dialog(self):
        if not self.textbook_path or not self.textbook_info or not self.textbook_info.get('ok'):
            messagebox.showinfo('提示', '请先导入教材 PDF 或习题图库文件夹。')
            return
        win = tk.Toplevel(self.root)
        win.title('校对页码偏移（印刷页码 + 偏移 = PDF 第几页）')
        win.geometry('660x760')
        win.transient(self.root)

        bar = ttk.Frame(win, padding=8)
        bar.pack(fill=tk.X)
        ttk.Label(bar, text='印刷页码 P:').pack(side=tk.LEFT, padx=(0, 4))
        p_var = tk.StringVar(value='157')
        ttk.Entry(bar, textvariable=p_var, width=6).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(bar, text='偏移:').pack(side=tk.LEFT, padx=(0, 4))
        off_var = tk.IntVar(value=int(self.tb_offset_var.get() or 0))
        ttk.Entry(bar, textvariable=off_var, width=6).pack(side=tk.LEFT, padx=(0, 6))

        info_var = tk.StringVar(value='')
        lbl = ttk.Label(win, textvariable=info_var, foreground='#1155aa', padding=(8, 2))
        lbl.pack(fill=tk.X)
        pv_lbl = ttk.Label(win, anchor=tk.CENTER)
        pv_lbl.pack(fill=tk.BOTH, expand=True, padx=8, pady=6)
        state = {'tk_im': None}

        def refresh(delta=0):
            try:
                pp = int(p_var.get().strip())
            except Exception:
                info_var.set('请输入有效整数页码')
                return
            off = int(off_var.get() or 0) + delta
            off_var.set(off)
            im, msg = TB.render_single_preview(self.textbook_path, pp, page_offset=off, dpi=110)
            info_var.set(msg)
            if im is not None:
                sc = min(620 / im.width, 620 / im.height)
                disp = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))), Image.LANCZOS)
                state['tk_im'] = ImageTk.PhotoImage(disp)
                pv_lbl.config(image=state['tk_im'], text='')
            else:
                pv_lbl.config(image='', text=msg)

        ttk.Button(bar, text='偏移 -1', command=lambda: refresh(-1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(bar, text='偏移 +1', command=lambda: refresh(1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(bar, text='刷新预览', command=lambda: refresh(0)).pack(side=tk.LEFT, padx=6)

        def apply_off():
            self.tb_offset_var.set(int(off_var.get() or 0))
            self._save_cfg()
            win.destroy()

        ttk.Button(bar, text='应用此偏移', command=apply_off).pack(side=tk.RIGHT)
        refresh(0)

    def _preview_matched_pages(self):
        q_txt = self.q_box.get('1.0', tk.END).strip()
        tasks = TB.parse_assignment(q_txt, extra_pages_override=self._extra_pages_override())
        if not tasks:
            messagebox.showinfo('解析结果', '当前输入框未识别到页码或节号指令（如 P157页 习题4-1 2、4、5题 或 习题4-3：1题、4题）。')
            return
        off = int(self.tb_offset_var.get() or 0)
        lines = []
        for i, t in enumerate(tasks, 1):
            if self.textbook_info and self.textbook_info.get('ok'):
                mode, pages, direct = TB.resolve_task_pages(t, self.textbook_info, page_offset=off)
                if mode == 'section':
                    ps = f"按节号匹配 PDF 第 {pages[0]}~{pages[-1]} 页（共{len(pages)}页）" if pages else '未找到对应节号'
                else:
                    ps = ', '.join(f'P{p}(PDF#{p + off})' for p in pages)
            else:
                ps = ', '.join(f'P{p}(PDF#{p + off})' for p in t['pages']) or '需先导入教材以按节号匹配'
            lines.append(f"{i}. {t['section'] or '未标节号'} -> {ps}\n   要求：{t['requirement']}")
        messagebox.showinfo('作业清单解析预览', '\n'.join(lines))

    def _on_ocr_note(self):
        if not self.image_path or not os.path.exists(self.image_path):
            messagebox.showinfo('提示', '请先点击「上传题目/作业条图片」选择作业纸条照片。')
            return
        self._save_cfg()
        api_key = self.key_var.get().strip()
        base_url = self.url_var.get().strip()
        model = self.model_var.get().strip()
        proto = self._current_protocol()
        img_p = self.image_path
        self._set_busy(True)
        self.status_var.set('正在识别作业纸条内容...')

        def worker():
            try:
                note_txt = AI.ocr_assignment_note(img_p, api_key, base_url, model, protocol=proto)
                self.root.after(0, lambda: self._on_ocr_done(note_txt))
            except Exception as e:
                self.root.after(0, lambda err=str(e): self._on_ai_err(err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ocr_done(self, note_txt):
        self._set_busy(False)
        self.q_box.delete('1.0', tk.END)
        self.q_box.insert('1.0', note_txt)
        self.status_var.set('作业纸条识别完成！核对无误后点击「一键 AI 解题并生成手写稿」。')

    def _start_ai(self, auto_render=True):
        self._save_cfg()
        q_txt = self.q_box.get('1.0', tk.END).strip()
        api_key = self.key_var.get().strip()
        base_url = self.url_var.get().strip()
        model = self.model_var.get().strip()
        proto = self._current_protocol()
        style = self.style_var.get()
        img_p = self.image_path
        tb_path = self.textbook_path
        tb_info = self.textbook_info
        tb_offset = int(self.tb_offset_var.get() or 0)
        extra_ov = self._extra_pages_override()

        if tb_path and tb_info and tb_info.get('corrupted'):
            messagebox.showerror('教材已损坏', tb_info.get('warning') or '当前教材 PDF 已损坏，请先更换有效教材或点击「清除教材库」。')
            return

        self._set_busy(True)
        self.status_var.set('正在调用 AI 大模型解题，请稍候...')

        def worker():
            try:
                cur_q = q_txt
                use_tb = bool(tb_path and tb_info and tb_info.get('ok'))
                if use_tb and (not cur_q) and img_p and os.path.exists(img_p):
                    self.root.after(0, lambda: self.status_var.set('正在识别作业纸条中的页码与题号...'))
                    cur_q = AI.ocr_assignment_note(img_p, api_key, base_url, model, protocol=proto)
                    self.root.after(0, lambda t=cur_q: (self.q_box.delete('1.0', tk.END), self.q_box.insert('1.0', t)))

                tasks = TB.parse_assignment(cur_q, extra_pages_override=extra_ov) if (use_tb and cur_q) else []
                if use_tb and tasks:
                    def prog(_i, _tot, msg):
                        self.root.after(0, lambda m=msg: self.status_var.set(f'[{_i}/{_tot}] {m}'))
                    hw_txt, _raws, _sum = AI.solve_textbook_assignment(
                        cur_q, tb_path, tb_offset, api_key, base_url, model,
                        protocol=proto, style=style, extra_pages_override=extra_ov,
                        progress_cb=prog, source_info=tb_info,
                    )
                else:
                    hw_txt, _raw = AI.call_ai_solve(cur_q, api_key, base_url, model, protocol=proto, image_path=img_p, style=style)
                self.root.after(0, lambda: self._on_ai_ok(hw_txt, auto_render))
            except Exception as e:
                self.root.after(0, lambda err=str(e): self._on_ai_err(err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ai_ok(self, hw_txt, auto_render):
        self.hw_box.delete('1.0', tk.END)
        self.hw_box.insert('1.0', hw_txt)
        if auto_render:
            self._start_render_only()
        else:
            self._set_busy(False)
            self.status_var.set('AI 解题完成，已填入左侧下方手写格式文本区，可微调后点击「重新渲染手写稿」。')

    def _on_ai_err(self, err):
        self._set_busy(False)
        self.status_var.set(f'AI 解题失败：{err}')
        messagebox.showerror('AI 解题失败', err)

    def _start_render_only(self):
        txt = self.hw_box.get('1.0', tk.END).strip()
        if not txt:
            self._set_busy(False)
            messagebox.showwarning('提示', '手写文本区为空，请先运行 AI 解题或输入公式文本。')
            return
        paper = self._selected_paper_key()
        font_style = self._selected_font_style_key()
        scribble_mode = self._selected_scribble_key()
        camera_fx = self._selected_camera_fx_key()
        custom_font = (self.custom_font_path or '').strip() or None
        custom_paper = (self.custom_paper_path or '').strip() or None
        if font_style == 'custom' and (not custom_font or not os.path.isfile(custom_font)):
            self._set_busy(False)
            messagebox.showwarning('提示', '已选择「自定义本地字体」，请先点击「导入 .ttf...」选择一个本地字体文件。')
            return
        if paper == 'custom_paper' and (not custom_paper or not os.path.isfile(custom_paper)):
            self._set_busy(False)
            messagebox.showwarning('提示', '已选择「自定义本地纸张」，请先点击「导入纸张...」选择一张纸张照片。')
            return
        realism = float(self.realism_var.get())
        try:
            seed = int(self.seed_var.get().strip())
        except Exception:
            seed = 42
        self._set_busy(True)
        self.status_var.set('正在渲染超逼真手写稿...')

        def worker():
            try:
                pages = H.render_pages(
                    txt, realism=realism, seed=seed, paper=paper, layout='natural',
                    font_style=font_style, custom_font=custom_font, custom_paper=custom_paper,
                    scribble_mode=scribble_mode, camera_fx=camera_fx,
                )
                self.root.after(0, lambda: self._on_render_ok(pages))
            except Exception as e:
                self.root.after(0, lambda err=str(e): self._on_ai_err(err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_render_ok(self, pages):
        self._set_busy(False)
        self.pages_bytes = pages
        self.pil_pages = [Image.open(io.BytesIO(pb)).convert('RGB') for pb in pages]
        self.cur_page = 0
        self._draw_preview()
        self.status_var.set(f'渲染完成，共 {len(pages)} 页！可直接预览或导出 PNG / PDF。')

    def _turn_page(self, delta):
        if not self.pil_pages:
            return
        self.cur_page = max(0, min(len(self.pil_pages) - 1, self.cur_page + delta))
        self._draw_preview()

    def _toggle_zoom(self):
        self.zoom_mode = '1:1' if self.zoom_mode == 'fit' else 'fit'
        self._draw_preview()

    def _draw_preview(self):
        self.canvas.delete('all')
        if not self.pil_pages:
            self.page_lbl.config(text='第 0 / 0 页')
            return
        self.page_lbl.config(text=f'第 {self.cur_page + 1} / {len(self.pil_pages)} 页')
        im = self.pil_pages[self.cur_page]
        cw = max(100, self.canvas.winfo_width())
        ch = max(100, self.canvas.winfo_height())
        if self.zoom_mode == 'fit':
            sc = min((cw - 20) / im.width, (ch - 20) / im.height)
            nw, nh = max(1, int(im.width * sc)), max(1, int(im.height * sc))
            disp = im.resize((nw, nh), Image.LANCZOS)
        else:
            disp = im
        self._tk_img = ImageTk.PhotoImage(disp)
        self.canvas.create_image(cw // 2, ch // 2, image=self._tk_img, anchor=tk.CENTER)

    def _export_pngs(self):
        if not self.pages_bytes:
            messagebox.showinfo('提示', '请先生成手写稿。')
            return
        d = filedialog.askdirectory(initialdir=_default_out_dir())
        if not d:
            return
        os.makedirs(d, exist_ok=True)
        for i, pb in enumerate(self.pages_bytes, 1):
            with open(os.path.join(d, f'AI手写_第{i}页.png'), 'wb') as f:
                f.write(pb)
        self.status_var.set(f'已导出 {len(self.pages_bytes)} 张 PNG 到 {d}')
        messagebox.showinfo('导出成功', f'已导出 {len(self.pages_bytes)} 张 PNG 到：\n{d}')

    def _export_pdf(self):
        if not self.pil_pages:
            messagebox.showinfo('提示', '请先生成手写稿。')
            return
        p = filedialog.asksaveasfilename(defaultextension='.pdf', filetypes=[('PDF 文件', '*.pdf')], initialdir=_default_out_dir(), initialfile='AI手写作业.pdf')
        if not p:
            return
        os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
        self.pil_pages[0].save(p, 'PDF', resolution=150.0, save_all=True, append_images=self.pil_pages[1:])
        self.status_var.set(f'已导出 PDF：{p}')
        messagebox.showinfo('导出成功', f'PDF 已保存：\n{p}')

    def _open_out_dir(self):
        d = _default_out_dir()
        os.makedirs(d, exist_ok=True)
        os.startfile(d)


def run_smoke_gui():
    _enable_hidpi()
    root = tk.Tk()
    app = AISolverApp(root)
    root.update()
    ok = app.q_box is not None and app.hw_box is not None and app.solve_render_btn is not None
    root.destroy()
    return 0 if ok else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description='AI 解题手写自动化 v16.0')
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--self-test-out', default=None)
    parser.add_argument('--smoke-gui', action='store_true')
    parser.add_argument('--mock-solve', action='store_true')
    parser.add_argument('--check-textbook', default=None)
    parser.add_argument('--parse-assignment', default=None)
    parser.add_argument('--output', default=_default_out_dir())
    parser.add_argument('--paper', default='a4_photo', choices=['a4_photo', 'desk_photo', 'spiral_blank', 'auto', 'line_green', 'line_red', 'custom_paper'])
    parser.add_argument('--font-style', default='zx', choices=['zx', 'stroke_pen', 'jason_note', 'jason_xingkai', 'yozai_pen', 'official_classic', 'custom'])
    parser.add_argument('--scribble', default='auto', choices=['auto', 'high', 'low', 'off'])
    parser.add_argument('--camera-fx', default='standard', choices=['standard', 'soft', 'off'])
    parser.add_argument('--custom-font', default=None)
    parser.add_argument('--custom-paper', default=None)
    parser.add_argument('--realism', type=float, default=1.0)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--report', default=None)
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test(args.self_test_out)
    if args.smoke_gui:
        return run_smoke_gui()
    if args.check_textbook:
        res = TB.inspect_textbook_source(args.check_textbook)
        _write_json(args.report, res)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get('ok') else 1
    if args.parse_assignment:
        tasks = TB.parse_assignment(args.parse_assignment)
        res = {'ok': len(tasks) > 0, 'count': len(tasks), 'tasks': tasks}
        _write_json(args.report, res)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if tasks else 1
    if args.mock_solve:
        return run_mock_solve(args)

    _enable_hidpi()
    root = tk.Tk()
    AISolverApp(root)
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
