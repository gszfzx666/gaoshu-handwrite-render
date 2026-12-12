# -*- coding: utf-8 -*-
"""手写数学作业渲染器 v30 · 桌面 GUI 与 CLI 入口（支持自定义本地纸张与 PyInstaller 单文件打包）。"""
import argparse
import ctypes
import hashlib
import io
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from PIL import Image, ImageFont, ImageTk
import handwrite_local as H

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

DEFAULT_SAMPLE_TEXT = (
    "第一题  计算下列极限与定积分。\n\n"
    "（1）求 lim(x→0) ln(1+2t²)dt / x³。\n"
    "解：由洛必达法则，原式 = lim(x→0) ln(1+2x²)/(3x²) = lim(x→0) 2x²/(3x²) = 2/3。\n"
    "（2）求 ∫₀^(π/2) √(1−sin x) dx。\n"
    "解：√(1−sin x) = cos(x/2) − sin(x/2)，故原式 = 2(sin(x/2)+cos(x/2))|₀^(π/2) = 2√2 − 2。\n"
    "（3）设 f(x)={x, 0≤x≤π/2; sin x, π/2≤x≤π}，则 ∫₀^π f(x)dx = π²/8 + 1。"
)

PAPER_CHOICES = [
    ('单张实拍 A4 白纸（推荐）', 'a4_photo'),
    ('自定义本地纸张 (.png/.jpg)', 'custom_paper'),
    ('实拍桌面全景活页本（3D透视）', 'desk_photo'),
    ('空白活页线圈本（近景实拍底纸）', 'spiral_blank'),
    ('自动交替（绿线+红线）', 'auto'),
    ('绿横线线圈本', 'line_green'),
    ('米黄红横线纸', 'line_red'),
]

LAYOUT_CHOICES = [
    ('自然作业排版（智能分栏+竖式推导）', 'natural'),
    ('单栏逐行', 'single'),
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

SYMBOL_ROWS = [
    [
        ('lim(x→0)', 'lim(x→0) '),
        ('d/dx', 'd/dx '),
        ('π/2', 'π/2'),
        ('f(x)={...}', 'f(x)={x, 0≤x≤π/2; sin x, π/2≤x≤π}'),
        ('∫₀^(π/2)', '∫₀^(π/2) '),
        ('√(...)', '√()'),
        ('Σ(k=1→n)', 'Σ(k=1→n) '),
    ],
    [
        ('^(x²)', '^(x²)'),
        ('|₀¹', '|₀¹'),
        ('∴', '∴ '),
        ('∵', '∵ '),
        ('π', 'π'),
        ('∞', '∞'),
        ('≤', '≤'),
        ('≥', '≥'),
        ('→', '→'),
        ('−', '−'),
    ],
]


def _enable_hidpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _resource_path(rel):
    """定位打包后 (_MEIPASS) 或源码项目根目录下的只读资源文件。"""
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(_SRC_DIR)
    return os.path.join(base, rel.replace('/', os.sep))


def _default_out_dir():
    """默认输出目录：exe 所在目录/out（打包态）或项目根目录/out（源码态）。"""
    if getattr(sys, 'frozen', False):
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(_SRC_DIR)
    return os.path.join(base, 'out')


def _write_json(path, data):
    if not path:
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def run_self_test(out_json=None):
    """自检：核对骨架引擎、全部 6 个字体、2 张纸张底图及端到端渲染输出。"""
    fonts_status = {}
    for fn in REQUIRED_FONTS:
        p = os.path.join(H.FONTS_DIR, fn)
        ok_f = os.path.isfile(p)
        if ok_f:
            try:
                ImageFont.truetype(p, 24)
            except Exception as e:
                ok_f = False
                fonts_status[fn] = f'load_error: {e}'
                continue
        fonts_status[fn] = ok_f

    papers_status = {
        pn: os.path.isfile(os.path.join(H.PAPER_SRC, pn))
        for pn in REQUIRED_PAPERS
    }

    page_size = None
    png_bytes = 0
    render_err = None
    try:
        pages = H.render_pages(
            "lim(x→0) sin x / x + ∫₀^(π/2) √(1−sin x) dx + Σ(k=1→n) 1/k",
            realism=1.0,
            seed=20261208,
            paper='spiral_blank',
            layout='natural',
            font_style='zx',
        )
        if pages:
            png_bytes = len(pages[0])
            im = Image.open(io.BytesIO(pages[0]))
            page_size = list(im.size)
    except Exception as e:
        render_err = str(e)

    ok = (
        bool(H._PEN_OK)
        and bool(getattr(H, '_AUGRAPHY_OK', False))
        and os.path.isfile(H.HANZI_MEDIANS_GZ)
        and all(v is True for v in fonts_status.values())
        and all(papers_status.values())
        and png_bytes > 1000
        and page_size is not None
        and render_err is None
    )
    report = {
        'ok': ok,
        'pen_ok': bool(H._PEN_OK),
        'pen_err': getattr(H, '_PEN_ERR', None),
        'augraphy_ok': bool(getattr(H, '_AUGRAPHY_OK', False)),
        'augraphy_err': getattr(H, '_AUGRAPHY_ERR', None),
        'hanzi_medians': os.path.isfile(H.HANZI_MEDIANS_GZ),
        'fonts': fonts_status,
        'papers': papers_status,
        'page_size': page_size,
        'png_bytes': png_bytes,
        'render_err': render_err,
    }
    _write_json(out_json, report)
    if sys.stdout:
        try:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        except Exception:
            pass
    return 0 if ok else 1


def export_pages(pages, out_dir, save_png=True, save_pdf=True, prefix='第', pdf_name='手写稿.pdf'):
    """将渲染得到的 PNG bytes 列表保存为 PNG 图片和/或 300dpi PDF。"""
    os.makedirs(out_dir, exist_ok=True)
    png_paths = []
    imgs = []
    md5s = []
    for i, b in enumerate(pages):
        md5s.append(hashlib.md5(b).hexdigest()[:10])
        im = Image.open(io.BytesIO(b)).convert('RGB')
        imgs.append(im)
        if save_png:
            p = os.path.join(out_dir, f'{prefix}{i + 1}页.png')
            with open(p, 'wb') as f:
                f.write(b)
            png_paths.append(p)
    pdf_path = None
    if save_pdf and imgs:
        pdf_path = os.path.join(out_dir, pdf_name)
        imgs[0].save(pdf_path, 'PDF', resolution=300.0, save_all=True, append_images=imgs[1:])
    return png_paths, pdf_path, md5s


def run_cli_batch(args):
    """无界面命令行批量渲染模式。"""
    with open(args.input, 'r', encoding='utf-8') as f:
        text = f.read()
    pages = H.render_pages(
        text,
        realism=args.realism,
        seed=args.seed,
        paper=args.paper,
        layout=args.layout,
        font_style=args.font_style,
        custom_font=args.custom_font,
        custom_paper=args.custom_paper,
        scribble_mode=args.scribble,
        camera_fx=args.camera_fx,
    )
    png_paths, pdf_path, md5s = export_pages(
        pages,
        args.output,
        save_png=not args.no_png,
        save_pdf=not args.no_pdf,
    )
    report = {
        'ok': True,
        'pages': len(pages),
        'png_paths': png_paths,
        'pdf_path': pdf_path,
        'md5s': md5s,
    }
    _write_json(args.report, report)
    if sys.stdout:
        try:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        except Exception:
            pass
    return 0


class HandwriteApp:
    """手写数学作业渲染器桌面端界面。"""

    def __init__(self, root):
        self.root = root
        self.root.title('手写数学作业渲染器 v30')
        self.root.geometry('1220x780')
        self.root.minsize(960, 640)

        ico = _resource_path('assets/app_icon.ico')
        if os.path.isfile(ico):
            try:
                self.root.iconbitmap(ico)
            except Exception:
                pass

        self.rendered_bytes = []
        self.rendered_imgs = []
        self.saved_png_paths = []
        self.saved_pdf_path = None
        self.cur_idx = 0
        self._photo_ref = None
        self._rendering = False
        self._last_canvas_size = (0, 0)

        self._build_ui()
        self._update_engine_status()

    def _build_ui(self):
        style = ttk.Style()
        try:
            if 'vista' in style.theme_names():
                style.theme_use('vista')
        except Exception:
            pass

        main = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        main.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 4))

        # ── 左侧：输入与参数控制 ─────────────────────────────────────────
        left = ttk.Frame(main, padding=8)
        main.add(left, weight=5)

        file_bar = ttk.Frame(left)
        file_bar.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(file_bar, text='输入公式文本', font=('Microsoft YaHei UI', 10, 'bold')).pack(side=tk.LEFT)
        ttk.Button(file_bar, text='清空', width=6, command=self._clear_text).pack(side=tk.RIGHT)
        ttk.Button(file_bar, text='加载示例', width=9, command=self._load_bundled_sample).pack(side=tk.RIGHT, padx=(0, 6))
        ttk.Button(file_bar, text='导入文本', width=9, command=self._import_text).pack(side=tk.RIGHT, padx=(0, 6))

        sym_box = ttk.LabelFrame(left, text='快捷数学符号（点击插入光标处）', padding=(6, 4))
        sym_box.pack(fill=tk.X, pady=(0, 6))
        for row_items in SYMBOL_ROWS:
            rf = ttk.Frame(sym_box)
            rf.pack(fill=tk.X, pady=1)
            for label, val in row_items:
                ttk.Button(
                    rf, text=label, width=max(3, len(label) + 2),
                    command=lambda v=val: self._insert_symbol(v)
                ).pack(side=tk.LEFT, padx=2, pady=1)

        text_frame = ttk.Frame(left)
        text_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 8))
        yscroll = ttk.Scrollbar(text_frame, orient=tk.VERTICAL)
        yscroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.text_box = tk.Text(
            text_frame, wrap=tk.WORD, undo=True,
            font=('Microsoft YaHei UI', 10),
            yscrollcommand=yscroll.set,
            padx=8, pady=8,
        )
        self.text_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        yscroll.config(command=self.text_box.yview)
        self.text_box.insert('1.0', DEFAULT_SAMPLE_TEXT)

        param_box = ttk.LabelFrame(left, text='渲染与导出参数', padding=8)
        param_box.pack(fill=tk.X, pady=(0, 8))
        param_box.columnconfigure(1, weight=1)

        # 纸张
        ttk.Label(param_box, text='纸张底图：').grid(row=0, column=0, sticky=tk.W, pady=3)
        self.paper_var = tk.StringVar(value=PAPER_CHOICES[0][0])
        self.paper_combo = ttk.Combobox(
            param_box, textvariable=self.paper_var, state='readonly',
            values=[label for label, _ in PAPER_CHOICES]
        )
        self.paper_combo.grid(row=0, column=1, columnspan=2, sticky=tk.EW, pady=3)

        # 自定义本地纸张
        ttk.Label(param_box, text='自定义纸张：').grid(row=1, column=0, sticky=tk.W, pady=3)
        cp_row = ttk.Frame(param_box)
        cp_row.grid(row=1, column=1, columnspan=2, sticky=tk.EW, pady=3)
        self.custom_paper_var = tk.StringVar(value='')
        ttk.Entry(cp_row, textvariable=self.custom_paper_var, state='readonly').pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(cp_row, text='导入纸张...', width=10, command=self._browse_custom_paper).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(cp_row, text='清除', width=5, command=self._clear_custom_paper).pack(side=tk.LEFT, padx=(4, 0))

        # 排版模式
        ttk.Label(param_box, text='排版模式：').grid(row=2, column=0, sticky=tk.W, pady=3)
        self.layout_var = tk.StringVar(value=LAYOUT_CHOICES[0][0])
        self.layout_combo = ttk.Combobox(
            param_box, textvariable=self.layout_var, state='readonly',
            values=[label for label, _ in LAYOUT_CHOICES]
        )
        self.layout_combo.grid(row=2, column=1, columnspan=2, sticky=tk.EW, pady=3)

        # 手写字风
        ttk.Label(param_box, text='手写字风：').grid(row=3, column=0, sticky=tk.W, pady=3)
        self.font_style_var = tk.StringVar(value=FONT_STYLE_CHOICES[0][0])
        self.font_style_combo = ttk.Combobox(
            param_box, textvariable=self.font_style_var, state='readonly',
            values=[label for label, _ in FONT_STYLE_CHOICES]
        )
        self.font_style_combo.grid(row=3, column=1, columnspan=2, sticky=tk.EW, pady=3)

        # 自定义本地字体
        ttk.Label(param_box, text='自定义字体：').grid(row=4, column=0, sticky=tk.W, pady=3)
        cf_row = ttk.Frame(param_box)
        cf_row.grid(row=4, column=1, columnspan=2, sticky=tk.EW, pady=3)
        self.custom_font_var = tk.StringVar(value='')
        ttk.Entry(cf_row, textvariable=self.custom_font_var, state='readonly').pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(cf_row, text='导入 .ttf...', width=10, command=self._browse_custom_font).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(cf_row, text='清除', width=5, command=self._clear_custom_font).pack(side=tk.LEFT, padx=(4, 0))

        # 故意涂改
        ttk.Label(param_box, text='故意涂改：').grid(row=5, column=0, sticky=tk.W, pady=3)
        self.scribble_var = tk.StringVar(value=SCRIBBLE_CHOICES[0][0])
        self.scribble_combo = ttk.Combobox(
            param_box, textvariable=self.scribble_var, state='readonly',
            values=[label for label, _ in SCRIBBLE_CHOICES]
        )
        self.scribble_combo.grid(row=5, column=1, columnspan=2, sticky=tk.EW, pady=3)

        # 镜头光学
        ttk.Label(param_box, text='镜头光学：').grid(row=6, column=0, sticky=tk.W, pady=3)
        self.camera_fx_var = tk.StringVar(value=CAMERA_FX_CHOICES[0][0])
        self.camera_fx_combo = ttk.Combobox(
            param_box, textvariable=self.camera_fx_var, state='readonly',
            values=[label for label, _ in CAMERA_FX_CHOICES]
        )
        self.camera_fx_combo.grid(row=6, column=1, columnspan=2, sticky=tk.EW, pady=3)

        # 真实度
        ttk.Label(param_box, text='手写真实度：').grid(row=7, column=0, sticky=tk.W, pady=3)
        self.realism_var = tk.DoubleVar(value=1.0)
        self.realism_val_lbl = ttk.Label(param_box, text='1.00', width=5)
        self.realism_val_lbl.grid(row=7, column=2, sticky=tk.E, padx=(6, 0))
        self.realism_scale = ttk.Scale(
            param_box, from_=0.0, to=1.0, variable=self.realism_var,
            command=lambda v: self.realism_val_lbl.config(text=f'{float(v):.2f}')
        )
        self.realism_scale.grid(row=7, column=1, sticky=tk.EW, pady=3)

        # 随机种子
        ttk.Label(param_box, text='随机种子：').grid(row=8, column=0, sticky=tk.W, pady=3)
        seed_row = ttk.Frame(param_box)
        seed_row.grid(row=8, column=1, columnspan=2, sticky=tk.EW, pady=3)
        self.seed_var = tk.StringVar(value='20261208')
        self.seed_entry = ttk.Entry(seed_row, textvariable=self.seed_var, width=14)
        self.seed_entry.pack(side=tk.LEFT)
        ttk.Button(seed_row, text='随机', width=6, command=self._randomize_seed).pack(side=tk.LEFT, padx=(6, 0))
        self.rand_each_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            seed_row, text='清空(每次随机)', variable=self.rand_each_var,
            command=self._toggle_seed_entry
        ).pack(side=tk.LEFT, padx=(8, 0))

        # 导出格式
        ttk.Label(param_box, text='导出选项：').grid(row=9, column=0, sticky=tk.W, pady=3)
        opt_row = ttk.Frame(param_box)
        opt_row.grid(row=9, column=1, columnspan=2, sticky=tk.EW, pady=3)
        self.save_png_var = tk.BooleanVar(value=True)
        self.save_pdf_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt_row, text='保存 PNG 图片', variable=self.save_png_var).pack(side=tk.LEFT)
        ttk.Checkbutton(opt_row, text='合并导出 PDF', variable=self.save_pdf_var).pack(side=tk.LEFT, padx=(12, 0))

        # 输出目录
        ttk.Label(param_box, text='输出目录：').grid(row=10, column=0, sticky=tk.W, pady=3)
        out_row = ttk.Frame(param_box)
        out_row.grid(row=10, column=1, columnspan=2, sticky=tk.EW, pady=3)
        self.out_dir_var = tk.StringVar(value=_default_out_dir())
        ttk.Entry(out_row, textvariable=self.out_dir_var).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(out_row, text='浏览...', width=7, command=self._browse_out_dir).pack(side=tk.LEFT, padx=(6, 0))

        act_row = ttk.Frame(left)
        act_row.pack(fill=tk.X)
        self.render_btn = ttk.Button(act_row, text='开始渲染并导出', command=self._start_render)
        self.render_btn.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=6)
        ttk.Button(act_row, text='打开输出目录', command=self._open_out_dir).pack(side=tk.LEFT, padx=(8, 0), ipady=6)

        # ── 右侧：实时预览 ───────────────────────────────────────────────
        right = ttk.Frame(main, padding=8)
        main.add(right, weight=6)

        nav = ttk.Frame(right)
        nav.pack(fill=tk.X, pady=(0, 6))
        self.prev_btn = ttk.Button(nav, text='上一页', width=8, command=self._prev_page, state=tk.DISABLED)
        self.prev_btn.pack(side=tk.LEFT)
        self.page_lbl = ttk.Label(nav, text='第 0 / 0 页', font=('Microsoft YaHei UI', 9, 'bold'))
        self.page_lbl.pack(side=tk.LEFT, padx=10)
        self.next_btn = ttk.Button(nav, text='下一页', width=8, command=self._next_page, state=tk.DISABLED)
        self.next_btn.pack(side=tk.LEFT)

        self.save_as_pdf_btn = ttk.Button(nav, text='另存 PDF...', command=self._save_as_pdf, state=tk.DISABLED)
        self.save_as_pdf_btn.pack(side=tk.RIGHT)
        self.open_img_btn = ttk.Button(nav, text='系统查看器打开', command=self._open_current_page, state=tk.DISABLED)
        self.open_img_btn.pack(side=tk.RIGHT, padx=(0, 6))

        self.preview_canvas = tk.Canvas(right, bg='#e7e5e0', highlightthickness=1, highlightbackground='#c5c2bb')
        self.preview_canvas.pack(fill=tk.BOTH, expand=True)
        self.preview_canvas.bind('<Configure>', self._on_canvas_resize)
        self.preview_canvas.create_text(
            260, 220, text='点击左下角「开始渲染并导出」即可预览效果',
            fill='#666666', font=('Microsoft YaHei UI', 11), tags='placeholder'
        )

        # ── 底部状态栏 ──────────────────────────────────────────────────
        status_bar = ttk.Frame(self.root, padding=(10, 2, 10, 6))
        status_bar.pack(fill=tk.X)
        self.engine_lbl = ttk.Label(status_bar, text='', relief=tk.SUNKEN, anchor=tk.W, padding=(6, 2))
        self.engine_lbl.pack(side=tk.LEFT, fill=tk.X)
        self.status_var = tk.StringVar(value='就绪')
        self.status_lbl = ttk.Label(status_bar, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W, padding=(6, 2))
        self.status_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))

    def _update_engine_status(self):
        if H._PEN_OK:
            self.engine_lbl.config(text='引擎就绪（骨架重描+实拍纸已启用）')
        else:
            err = getattr(H, '_PEN_ERR', None) or '未知错误'
            self.engine_lbl.config(text=f'警告：骨架重描未启用（{err}）')

    def _insert_symbol(self, text):
        self.text_box.insert(tk.INSERT, text)
        if text == '√()':
            idx = self.text_box.index(tk.INSERT)
            line, col = map(int, idx.split('.'))
            self.text_box.mark_set(tk.INSERT, f'{line}.{max(0, col - 1)}')
        self.text_box.focus_set()

    def _clear_text(self):
        self.text_box.delete('1.0', tk.END)

    def _import_text(self):
        p = filedialog.askopenfilename(
            title='选择公式文本文件',
            filetypes=[('文本文件', '*.txt *.md'), ('所有文件', '*.*')]
        )
        if not p:
            return
        try:
            with open(p, 'r', encoding='utf-8') as f:
                content = f.read()
        except UnicodeDecodeError:
            with open(p, 'r', encoding='gbk', errors='replace') as f:
                content = f.read()
        self.text_box.delete('1.0', tk.END)
        self.text_box.insert('1.0', content)
        self.status_var.set(f'已导入：{os.path.basename(p)}')

    def _load_bundled_sample(self):
        p = _resource_path('samples/公式版_源文本.txt')
        if not os.path.isfile(p):
            messagebox.showwarning('提示', f'未找到内置示例文件：\n{p}')
            return
        with open(p, 'r', encoding='utf-8') as f:
            content = f.read()
        self.text_box.delete('1.0', tk.END)
        self.text_box.insert('1.0', content)
        self.status_var.set('已加载三页完整示例文本')

    def _randomize_seed(self):
        self.rand_each_var.set(False)
        self.seed_entry.config(state=tk.NORMAL)
        self.seed_var.set(str(random.randint(100000, 99999999)))

    def _toggle_seed_entry(self):
        if self.rand_each_var.get():
            self.seed_entry.config(state=tk.DISABLED)
        else:
            self.seed_entry.config(state=tk.NORMAL)

    def _browse_out_dir(self):
        d = filedialog.askdirectory(title='选择输出目录', initialdir=self.out_dir_var.get() or _default_out_dir())
        if d:
            self.out_dir_var.set(d)

    def _open_out_dir(self):
        d = self.out_dir_var.get().strip() or _default_out_dir()
        os.makedirs(d, exist_ok=True)
        os.startfile(d)

    def _get_paper_key(self):
        label = self.paper_var.get()
        for lb, key in PAPER_CHOICES:
            if lb == label:
                return key
        return 'spiral_blank'

    def _get_layout_key(self):
        label = self.layout_var.get()
        for lb, key in LAYOUT_CHOICES:
            if lb == label:
                return key
        return 'natural'

    def _get_font_style_key(self):
        label = self.font_style_var.get()
        for lb, key in FONT_STYLE_CHOICES:
            if lb == label:
                return key
        return 'zx'

    def _get_scribble_key(self):
        label = self.scribble_var.get()
        for lb, key in SCRIBBLE_CHOICES:
            if lb == label:
                return key
        return 'auto'

    def _get_camera_fx_key(self):
        label = self.camera_fx_var.get()
        for lb, key in CAMERA_FX_CHOICES:
            if lb == label:
                return key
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
        self.custom_font_var.set(p)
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
        self.custom_paper_var.set(p)
        self.paper_var.set(PAPER_CHOICES[1][0])
        self.status_var.set(f'已导入自定义纸张：{os.path.basename(p)}')

    def _clear_custom_paper(self):
        self.custom_paper_var.set('')
        if self._get_paper_key() == 'custom_paper':
            self.paper_var.set(PAPER_CHOICES[0][0])
        self.status_var.set('已清除自定义纸张')

    def _clear_custom_font(self):
        self.custom_font_var.set('')
        if self._get_font_style_key() == 'custom':
            self.font_style_var.set(FONT_STYLE_CHOICES[0][0])
        self.status_var.set('已清除自定义字体')

    def _parse_seed(self):
        if self.rand_each_var.get():
            return None
        s = self.seed_var.get().strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            return s

    def _start_render(self):
        if self._rendering:
            return
        text = self.text_box.get('1.0', tk.END).strip()
        if not text:
            messagebox.showwarning('提示', '请先输入或导入要渲染的数学文本。')
            return
        out_dir = self.out_dir_var.get().strip() or _default_out_dir()
        save_png = bool(self.save_png_var.get())
        save_pdf = bool(self.save_pdf_var.get())
        paper = self._get_paper_key()
        layout = self._get_layout_key()
        font_style = self._get_font_style_key()
        scribble_mode = self._get_scribble_key()
        camera_fx = self._get_camera_fx_key()
        custom_font = self.custom_font_var.get().strip() or None
        custom_paper = self.custom_paper_var.get().strip() or None
        if font_style == 'custom' and (not custom_font or not os.path.isfile(custom_font)):
            messagebox.showwarning('提示', '已选择「自定义本地字体」，请先点击「导入 .ttf...」选择一个本地字体文件。')
            return
        if paper == 'custom_paper' and (not custom_paper or not os.path.isfile(custom_paper)):
            messagebox.showwarning('提示', '已选择「自定义本地纸张」，请先点击「导入纸张...」选择一张纸张照片。')
            return
        realism = round(float(self.realism_var.get()), 3)
        seed = self._parse_seed()

        self._rendering = True
        self.render_btn.config(state=tk.DISABLED, text='正在渲染...')
        self.status_var.set('正在渲染，请稍候...')

        def worker():
            t0 = time.perf_counter()
            try:
                pages = H.render_pages(
                    text, realism=realism, seed=seed, paper=paper, layout=layout,
                    font_style=font_style, custom_font=custom_font, custom_paper=custom_paper,
                    scribble_mode=scribble_mode, camera_fx=camera_fx,
                )
                png_paths, pdf_path, _md5s = export_pages(
                    pages, out_dir, save_png=save_png, save_pdf=save_pdf
                )
                imgs = [Image.open(io.BytesIO(b)).convert('RGB') for b in pages]
                elapsed = time.perf_counter() - t0
                self.root.after(0, lambda: self._on_render_done(pages, imgs, png_paths, pdf_path, elapsed))
            except Exception as exc:
                err_msg = str(exc)
                self.root.after(0, lambda: self._on_render_error(err_msg))

        threading.Thread(target=worker, daemon=True).start()

    def _on_render_done(self, pages, imgs, png_paths, pdf_path, elapsed):
        self._rendering = False
        self.render_btn.config(state=tk.NORMAL, text='开始渲染并导出')
        self.rendered_bytes = pages
        self.rendered_imgs = imgs
        self.saved_png_paths = png_paths
        self.saved_pdf_path = pdf_path
        self.cur_idx = 0
        self._refresh_preview()
        parts = [f'共 {len(pages)} 页', f'耗时 {elapsed:.2f}s']
        if png_paths:
            parts.append(f'PNG×{len(png_paths)}')
        if pdf_path:
            parts.append('PDF 已导出')
        self.status_var.set('渲染完成：' + ' · '.join(parts) + f' → {self.out_dir_var.get().strip()}')

    def _on_render_error(self, err_msg):
        self._rendering = False
        self.render_btn.config(state=tk.NORMAL, text='开始渲染并导出')
        self.status_var.set(f'渲染失败：{err_msg}')
        messagebox.showerror('渲染出错', err_msg)

    def _refresh_preview(self):
        n = len(self.rendered_imgs)
        if n == 0:
            self.page_lbl.config(text='第 0 / 0 页')
            self.prev_btn.config(state=tk.DISABLED)
            self.next_btn.config(state=tk.DISABLED)
            self.open_img_btn.config(state=tk.DISABLED)
            self.save_as_pdf_btn.config(state=tk.DISABLED)
            return

        self.page_lbl.config(text=f'第 {self.cur_idx + 1} / {n} 页')
        self.prev_btn.config(state=tk.NORMAL if self.cur_idx > 0 else tk.DISABLED)
        self.next_btn.config(state=tk.NORMAL if self.cur_idx < n - 1 else tk.DISABLED)
        self.open_img_btn.config(state=tk.NORMAL)
        self.save_as_pdf_btn.config(state=tk.NORMAL)

        cw = max(100, self.preview_canvas.winfo_width())
        ch = max(100, self.preview_canvas.winfo_height())
        im = self.rendered_imgs[self.cur_idx]
        pad = 16
        scale = min((cw - pad) / im.width, (ch - pad) / im.height)
        scale = max(0.05, scale)
        nw = max(1, int(round(im.width * scale)))
        nh = max(1, int(round(im.height * scale)))
        disp = im.resize((nw, nh), Image.LANCZOS)
        self._photo_ref = ImageTk.PhotoImage(disp)
        self.preview_canvas.delete('all')
        self.preview_canvas.create_image(cw // 2, ch // 2, image=self._photo_ref, anchor=tk.CENTER)

    def _on_canvas_resize(self, event):
        sz = (event.width, event.height)
        if sz != self._last_canvas_size:
            self._last_canvas_size = sz
            if self.rendered_imgs:
                self._refresh_preview()

    def _prev_page(self):
        if self.cur_idx > 0:
            self.cur_idx -= 1
            self._refresh_preview()

    def _next_page(self):
        if self.cur_idx < len(self.rendered_imgs) - 1:
            self.cur_idx += 1
            self._refresh_preview()

    def _open_current_page(self):
        if not self.rendered_imgs:
            return
        if self.saved_png_paths and self.cur_idx < len(self.saved_png_paths):
            p = self.saved_png_paths[self.cur_idx]
            if os.path.isfile(p):
                os.startfile(p)
                return
        tmp = os.path.join(tempfile.gettempdir(), f'handwrite_preview_{self.cur_idx + 1}.png')
        with open(tmp, 'wb') as f:
            f.write(self.rendered_bytes[self.cur_idx])
        os.startfile(tmp)

    def _save_as_pdf(self):
        if not self.rendered_imgs:
            return
        p = filedialog.asksaveasfilename(
            title='另存为 PDF',
            defaultextension='.pdf',
            initialfile='手写数学作业.pdf',
            filetypes=[('PDF 文件', '*.pdf')]
        )
        if not p:
            return
        if self.saved_pdf_path and os.path.isfile(self.saved_pdf_path):
            shutil.copyfile(self.saved_pdf_path, p)
        else:
            self.rendered_imgs[0].save(
                p, 'PDF', resolution=300.0, save_all=True, append_images=self.rendered_imgs[1:]
            )
        self.status_var.set(f'PDF 已另存为：{p}')


def run_smoke_gui(out_json=None):
    """GUI 冒烟测试：创建窗口、刷新组件、校验状态并立即退出。"""
    _enable_hidpi()
    root = tk.Tk()
    app = HandwriteApp(root)
    root.update()
    widgets_ok = (
        app.text_box is not None
        and app.render_btn is not None
        and app.preview_canvas is not None
        and len(app.text_box.get('1.0', tk.END).strip()) > 0
    )
    report = {
        'gui_ok': bool(widgets_ok),
        'pen_ok': bool(H._PEN_OK),
        'pen_err': getattr(H, '_PEN_ERR', None),
        'title': root.title(),
        'sample_len': len(app.text_box.get('1.0', tk.END).strip()),
    }
    _write_json(out_json, report)
    root.destroy()
    return 0 if (widgets_ok and H._PEN_OK) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description='手写数学作业渲染器 v30')
    parser.add_argument('--self-test', action='store_true', help='运行内置环境与渲染自检')
    parser.add_argument('--smoke-gui', action='store_true', help='运行 GUI 冒烟测试并退出')
    parser.add_argument('--self-test-out', default=None, help='自检 JSON 报告输出路径')
    parser.add_argument('--input', default=None, help='命令行批量模式输入文本路径')
    parser.add_argument('--output', default=_default_out_dir(), help='命令行批量模式输出目录')
    parser.add_argument('--paper', default='a4_photo', choices=['a4_photo', 'desk_photo', 'spiral_blank', 'auto', 'line_green', 'line_red', 'custom_paper'], help='纸张类型')
    parser.add_argument('--layout', default='natural', choices=['natural', 'single'], help='排版模式')
    parser.add_argument('--font-style', default='zx', choices=['zx', 'stroke_pen', 'jason_note', 'jason_xingkai', 'yozai_pen', 'official_classic', 'custom'], help='手写字风')
    parser.add_argument('--scribble', default='auto', choices=['auto', 'high', 'low', 'off'], help='故意涂改密度')
    parser.add_argument('--camera-fx', default='standard', choices=['standard', 'soft', 'off'], help='Augraphy 镜头光学效果')
    parser.add_argument('--custom-font', default=None, help='自定义本地字体 (.ttf/.otf) 路径')
    parser.add_argument('--custom-paper', default=None, help='自定义本地纸张图片 (.png/.jpg) 路径')
    parser.add_argument('--realism', type=float, default=1.0, help='真实度 0.0~1.0')
    parser.add_argument('--seed', type=int, default=20261208, help='随机种子')
    parser.add_argument('--no-png', action='store_true', help='命令行模式下不保存 PNG')
    parser.add_argument('--no-pdf', action='store_true', help='命令行模式下不保存 PDF')
    parser.add_argument('--report', default=None, help='命令行模式 JSON 结果输出路径')
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test(args.self_test_out)
    if args.smoke_gui:
        return run_smoke_gui(args.self_test_out)
    if args.input:
        return run_cli_batch(args)

    _enable_hidpi()
    root = tk.Tk()
    HandwriteApp(root)
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
