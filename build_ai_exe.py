# -*- coding: utf-8 -*-
"""使用 PyInstaller 将 AI 解题手写自动化程序单独打包为单文件 Windows EXE。"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import PyInstaller.__main__


def build():
    sep = ';' if os.name == 'nt' else ':'
    args = [
        os.path.join(ROOT, 'src', 'ai_solver_gui.py'),
        '--name=AI解题手写自动化_v7',
        '--onefile',
        '--windowed',
        '--noupx',
        '--clean',
        '--noconfirm',
        f"--icon={os.path.join(ROOT, 'assets', 'app_icon.ico')}",
        f"--paths={os.path.join(ROOT, 'src')}",
        f"--add-data={os.path.join(ROOT, 'src', 'fonts')}{sep}fonts",
        f"--add-data={os.path.join(ROOT, 'src', 'paper_src')}{sep}paper_src",
        f"--add-data={os.path.join(ROOT, 'assets', 'app_icon.ico')}{sep}assets",
        '--hidden-import=handwrite_local',
        '--hidden-import=ai_client',
        '--hidden-import=cv2',
        '--hidden-import=numpy',
        '--hidden-import=PIL._tkinter_finder',
        '--hidden-import=scipy.ndimage',
        '--hidden-import=scipy._lib.messagestream',
        '--hidden-import=skimage.morphology',
        '--hidden-import=skimage.morphology._skeletonize',
        '--exclude-module=matplotlib',
        '--exclude-module=pytest',
        '--exclude-module=IPython',
        '--exclude-module=jupyter',
        '--exclude-module=notebook',
        '--exclude-module=pandas',
        '--exclude-module=torch',
        '--exclude-module=tensorflow',
        '--exclude-module=PyQt5',
        '--exclude-module=PyQt6',
        '--exclude-module=PySide2',
        '--exclude-module=PySide6',
        '--exclude-module=wx',
        '--exclude-module=skimage.data',
        f"--distpath={os.path.join(ROOT, 'dist')}",
        f"--workpath={os.path.join(ROOT, 'build')}",
        f"--specpath={ROOT}",
    ]
    PyInstaller.__main__.run(args)


if __name__ == '__main__':
    build()
