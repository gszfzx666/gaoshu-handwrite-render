# -*- coding: utf-8 -*-
"""从 GitHub 直接拉取并精简集成两大开源项目：
1. skishore/makemeahanzi -> 提取 9,574 汉字逐笔 medians 到 src/data/hanzi_medians.json.gz
2. sparkfish/augraphy (MIT) -> 拉取纯 cv2+numpy 的 5 个相机/墨水真实化模块到 src/third_party/augraphy_lite/
"""
import gzip
import json
import os
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, 'src', 'data')
AUG_DIR = os.path.join(ROOT, 'src', 'third_party', 'augraphy_lite')
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(os.path.join(AUG_DIR, 'base'), exist_ok=True)
os.makedirs(os.path.join(AUG_DIR, 'augmentations'), exist_ok=True)


def _fetch_bytes(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def pull_makemeahanzi():
    out_gz = os.path.join(DATA_DIR, 'hanzi_medians.json.gz')
    notice_p = os.path.join(DATA_DIR, 'MAKEMEAHANZI_NOTICE.txt')
    if not (os.path.isfile(out_gz) and os.path.getsize(out_gz) > 500_000):
        url = 'https://raw.githubusercontent.com/skishore/makemeahanzi/master/graphics.txt'
        print('Streaming makemeahanzi graphics.txt ...')
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        medians_map = {}
        with urllib.request.urlopen(req, timeout=180) as r:
            for raw_line in r:
                line = raw_line.decode('utf-8', errors='ignore').strip()
                if not line:
                    continue
                obj = json.loads(line)
                ch = obj.get('character')
                med = obj.get('medians')
                if ch and med:
                    medians_map[ch] = med
        raw_json = json.dumps(medians_map, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        with gzip.open(out_gz, 'wb', compresslevel=9) as gz:
            gz.write(raw_json)
        print(f'Saved {out_gz}: {len(medians_map)} chars, {os.path.getsize(out_gz):,} bytes')
    with open(notice_p, 'w', encoding='utf-8') as f:
        f.write(
            'Source: https://github.com/skishore/makemeahanzi (master/graphics.txt)\n'
            'Extracted character stroke medians only (no raw SVG outlines) for stroke_pen rendering.\n'
        )
    with gzip.open(out_gz, 'rb') as gz:
        data = json.loads(gz.read().decode('utf-8'))
    assert len(data) >= 9000, f'Unexpected count: {len(data)}'
    for ch in '的是极限积分证明洛必达法则':
        assert ch in data and len(data[ch]) > 0, f'Missing char {ch}'
    print(f'[OK] hanzi_medians.json.gz verified: {len(data)} chars')


def pull_augraphy():
    base_url = 'https://raw.githubusercontent.com/sparkfish/augraphy/master'
    files = {
        'LICENSE': 'LICENSE',
        'augraphy/base/augmentation.py': os.path.join('base', 'augmentation.py'),
        'augraphy/augmentations/depthsimulatedblur.py': os.path.join('augmentations', 'depthsimulatedblur.py'),
        'augraphy/augmentations/inkshifter.py': os.path.join('augmentations', 'inkshifter.py'),
        'augraphy/augmentations/inkmottling.py': os.path.join('augmentations', 'inkmottling.py'),
        'augraphy/augmentations/reflectedlight.py': os.path.join('augmentations', 'reflectedlight.py'),
        'augraphy/augmentations/lowlightnoise.py': os.path.join('augmentations', 'lowlightnoise.py'),
    }
    for rel_src, rel_dst in files.items():
        dst = os.path.join(AUG_DIR, rel_dst)
        raw = _fetch_bytes(f'{base_url}/{rel_src}').decode('utf-8')
        if rel_dst.endswith('.py'):
            raw = raw.replace('from augraphy.', 'from third_party.augraphy_lite.')
        with open(dst, 'w', encoding='utf-8') as f:
            f.write(raw)
        print(f'  Pulled {rel_src} -> {rel_dst} ({len(raw):,} chars)')

    for pkg in [
        os.path.join(ROOT, 'src', 'third_party', '__init__.py'),
        os.path.join(AUG_DIR, '__init__.py'),
        os.path.join(AUG_DIR, 'base', '__init__.py'),
        os.path.join(AUG_DIR, 'augmentations', '__init__.py'),
    ]:
        with open(pkg, 'w', encoding='utf-8') as f:
            f.write('# -*- coding: utf-8 -*-\n')

    # 仅提供 inkshifter.py 所需的极简 update_mask_labels，避免引入 numba/sklearn 等重依赖
    lib_p = os.path.join(AUG_DIR, 'augmentations', 'lib.py')
    with open(lib_p, 'w', encoding='utf-8') as f:
        f.write(
            '# -*- coding: utf-8 -*-\n'
            'def update_mask_labels(mask_labels, mask_value):\n'
            '    return mask_labels\n'
        )
    print('[OK] augraphy_lite MIT modules pulled and patched')


if __name__ == '__main__':
    pull_makemeahanzi()
    pull_augraphy()
