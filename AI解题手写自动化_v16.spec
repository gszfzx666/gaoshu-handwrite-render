# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

pymupdf_datas, pymupdf_binaries, pymupdf_hiddenimports = collect_all('pymupdf')

a = Analysis(
    ['C:/Users/赵生/.gemini/antigravity/scratch/handwrite_renderer_github/src/ai_solver_gui.py'],
    pathex=['C:/Users/赵生/.gemini/antigravity/scratch/handwrite_renderer_github/src'],
    binaries=[] + pymupdf_binaries,
    datas=[
        ('C:/Users/赵生/.gemini/antigravity/scratch/handwrite_renderer_github/src/fonts', 'fonts'),
        ('C:/Users/赵生/.gemini/antigravity/scratch/handwrite_renderer_github/src/paper_src', 'paper_src'),
        ('C:/Users/赵生/.gemini/antigravity/scratch/handwrite_renderer_github/src/data', 'data'),
        ('C:/Users/赵生/.gemini/antigravity/scratch/handwrite_renderer_github/assets/app_icon.ico', 'assets'),
    ] + pymupdf_datas,
    hiddenimports=[
        'handwrite_local', 'ai_client', 'textbook_lib', 'pymupdf', 'fitz',
        'cv2', 'numpy', 'PIL._tkinter_finder',
        'scipy.ndimage', 'scipy._lib.messagestream',
        'skimage.morphology', 'skimage.morphology._skeletonize',
        'third_party.augraphy_lite',
        'third_party.augraphy_lite.base.augmentation',
        'third_party.augraphy_lite.augmentations.depthsimulatedblur',
        'third_party.augraphy_lite.augmentations.inkshifter',
        'third_party.augraphy_lite.augmentations.inkmottling',
        'third_party.augraphy_lite.augmentations.reflectedlight',
        'third_party.augraphy_lite.augmentations.lowlightnoise',
        'third_party.augraphy_lite.augmentations.lib',
    ] + pymupdf_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['matplotlib', 'pytest', 'IPython', 'jupyter', 'notebook', 'pandas', 'torch', 'tensorflow', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'wx', 'skimage.data', 'numba', 'sklearn'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='AI解题手写自动化_v16',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['C:/Users/赵生/.gemini/antigravity/scratch/handwrite_renderer_github/assets/app_icon.ico'],
)
