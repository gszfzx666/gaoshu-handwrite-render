# -*- coding: utf-8 -*-
"""本地教材库管理、Word(.doc/.docx)无损转PDF、习题节号索引、PDF健康检测与作业清单解析模块。"""
import hashlib
import os
import re
import subprocess
import tempfile
import numpy as np
from PIL import Image

try:
    import pymupdf
    _PYMUPDF_OK = True
    _PYMUPDF_ERR = None
except Exception as e:
    try:
        import fitz as pymupdf
        _PYMUPDF_OK = True
        _PYMUPDF_ERR = None
    except Exception as e2:
        pymupdf = None
        _PYMUPDF_OK = False
        _PYMUPDF_ERR = f'{e}; {e2}'

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp'}
DOC_EXTS = {'.doc', '.docx'}

_PAGE_OR_SEC_RE = re.compile(
    r'(?:(?P<page_prefix>[Pp]\s*|第\s*)(?P<p1>\d{1,4})(?:\s*[-~—至到]\s*[Pp]?(?P<p2>\d{1,4}))?\s*页?)'
    r'|(?P<sec_only>习题\s*\d+\s*[-—–]\s*\d+)'
)
_SECTION_RE = re.compile(r'(?:习题\s*)?(\d+)\s*[-—–]\s*(\d+)')
_SUB_Q_RE = re.compile(r'(\d+)\s*题')
_PAREN_NUM_RE = re.compile(r'[（(](\d+)[）)]')


def _doc_cache_dir():
    appdata = os.environ.get('APPDATA') or os.path.expanduser('~')
    d = os.path.join(appdata, 'HandwriteAISolver', 'doc_cache')
    os.makedirs(d, exist_ok=True)
    return d


def _estimate_extra_pages(req_text):
    """根据作业要求文本自动估算跨页附带页数（0 / 1 / 2）。"""
    if not req_text:
        return 0
    if '全部' in req_text or '所有' in req_text:
        return 1
    big_nums = _SUB_Q_RE.findall(req_text)
    paren_nums = [int(x) for x in _PAREN_NUM_RE.findall(req_text)]
    if len(big_nums) >= 3 or any(n >= 20 for n in paren_nums):
        return 2
    if len(big_nums) >= 2:
        return 1
    return 0


def parse_assignment(text, extra_pages_override=None):
    """解析作业清单（支持「P157页习题4-1...」以及纯节号「习题4-3：1题...」）。"""
    src = (text or '').strip()
    if not src:
        return []

    raw_matches = list(_PAGE_OR_SEC_RE.finditer(src))
    if not raw_matches:
        return []

    # 如果某条页码后面紧跟着一个节号（同一段里的 "P157页习题4-1"），把该节号归并到页码条目中
    anchors = []
    for m in raw_matches:
        if m.group('p1') is not None:
            anchors.append(('page', m))
        else:
            if anchors and anchors[-1][0] == 'page':
                prev_end = anchors[-1][1].end()
                between = src[prev_end:m.start()].strip(' \t.,，。:：;；')
                if len(between) <= 6 and not _PAGE_OR_SEC_RE.search(between):
                    continue
            anchors.append(('sec', m))

    tasks = []
    for idx, (kind, m) in enumerate(anchors):
        seg_start = m.end() if kind == 'page' else m.start()
        seg_end = anchors[idx + 1][1].start() if idx + 1 < len(anchors) else len(src)
        tail = src[seg_start:seg_end].strip(' \t\r\n.,，。:：;；')
        raw = src[m.start():seg_end].strip()

        sec_m = _SECTION_RE.search(raw)
        if sec_m:
            sec_key = f'{int(sec_m.group(1))}-{int(sec_m.group(2))}'
            section = f'习题 {sec_key}'
        else:
            sec_key = ''
            section = ''

        if kind == 'page':
            start_p = int(m.group('p1'))
            end_p_str = m.group('p2')
            end_p = int(end_p_str) if end_p_str else None
            if end_p is not None and end_p < start_p:
                end_p = start_p
            if end_p is not None:
                pages = list(range(start_p, min(end_p, start_p + 15) + 1))
                extra = max(0, len(pages) - 1)
            else:
                if extra_pages_override is not None:
                    extra = max(0, min(5, int(extra_pages_override)))
                else:
                    extra = _estimate_extra_pages(tail)
                pages = list(range(start_p, start_p + extra + 1))
        else:
            start_p = None
            end_p = None
            pages = []
            extra = 0

        tasks.append({
            'page': start_p,
            'end_page': end_p,
            'pages': pages,
            'extra_pages': extra,
            'section': section,
            'section_key': sec_key,
            'requirement': tail,
            'raw': raw,
        })
    return tasks


def convert_office_doc_to_pdf(doc_path, out_pdf=None):
    """通过本机 WPS (KWPS) 或 Word COM 无损导出 .doc/.docx 为 PDF，并带本地缓存。"""
    src = os.path.abspath(doc_path)
    if not os.path.isfile(src):
        raise FileNotFoundError(f'文档不存在：{src}')

    st = os.stat(src)
    key_raw = f'{src}|{st.st_mtime_ns}|{st.st_size}'
    h = hashlib.md5(key_raw.encode('utf-8')).hexdigest()[:16]
    if out_pdf is None:
        base = os.path.splitext(os.path.basename(src))[0].strip()
        out_pdf = os.path.join(_doc_cache_dir(), f'{base}_{h}.pdf')

    if os.path.isfile(out_pdf) and os.path.getsize(out_pdf) > 1024:
        return out_pdf

    vbs_code = (
        'On Error Resume Next\r\n'
        'Dim app, doc, srcPath, dstPath\r\n'
        'Set app = CreateObject("KWPS.Application")\r\n'
        'If Err.Number <> 0 Or app Is Nothing Then\r\n'
        '    Err.Clear\r\n'
        '    Set app = CreateObject("Word.Application")\r\n'
        'End If\r\n'
        'If Err.Number <> 0 Or app Is Nothing Then\r\n'
        '    WScript.Echo "APP_ERR"\r\n'
        '    WScript.Quit 1\r\n'
        'End If\r\n'
        'app.Visible = False\r\n'
        'app.DisplayAlerts = 0\r\n'
        'srcPath = WScript.Arguments(0)\r\n'
        'dstPath = WScript.Arguments(1)\r\n'
        'Set doc = app.Documents.Open(srcPath, False, True)\r\n'
        'If Err.Number <> 0 Then\r\n'
        '    WScript.Echo "OPEN_ERR:" & Err.Description\r\n'
        '    app.Quit\r\n'
        '    WScript.Quit 2\r\n'
        'End If\r\n'
        'doc.ExportAsFixedFormat dstPath, 17\r\n'
        'If Err.Number <> 0 Then\r\n'
        '    Err.Clear\r\n'
        '    doc.SaveAs2 dstPath, 17\r\n'
        'End If\r\n'
        'If Err.Number <> 0 Then\r\n'
        '    WScript.Echo "EXPORT_ERR:" & Err.Description\r\n'
        '    doc.Close False\r\n'
        '    app.Quit\r\n'
        '    WScript.Quit 3\r\n'
        'End If\r\n'
        'doc.Close False\r\n'
        'app.Quit\r\n'
        'WScript.Echo "OK"\r\n'
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
    fd, vbs_path = tempfile.mkstemp(suffix='.vbs', prefix='doc2pdf_')
    os.close(fd)
    try:
        with open(vbs_path, 'w', encoding='utf-16') as f:
            f.write(vbs_code)
        kw = {}
        if os.name == 'nt':
            kw['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        proc = subprocess.run(
            ['cscript', '//nologo', vbs_path, src, os.path.abspath(out_pdf)],
            capture_output=True, text=True, timeout=180, **kw
        )
        if proc.returncode != 0 or not os.path.isfile(out_pdf):
            detail = (proc.stdout or '') + ' ' + (proc.stderr or '')
            raise RuntimeError(f'WPS/Word 转换 PDF 失败（exit={proc.returncode}）：{detail.strip()}')
        return out_pdf
    finally:
        try:
            os.remove(vbs_path)
        except Exception:
            pass


def _nat_sort_key(fn):
    m = re.search(r'(\d+)', fn)
    return (int(m.group(1)) if m else 999999, fn)


def convert_doc_dir_to_merged_pdf(dir_path):
    """将目录内的 .doc/.docx（以及已有 .pdf）按章节顺序无损合并为一个带书签的缓存 PDF。"""
    if not _PYMUPDF_OK:
        raise RuntimeError(f'PyMuPDF 不可用：{_PYMUPDF_ERR}')
    d = os.path.abspath(dir_path)
    entries = []
    for fn in sorted(os.listdir(d), key=_nat_sort_key):
        ext = os.path.splitext(fn)[1].lower()
        fp = os.path.join(d, fn)
        if not os.path.isfile(fp):
            continue
        if ext in DOC_EXTS:
            entries.append((fn, fp, ext))

    if not entries:
        raise ValueError('文件夹内未找到 .doc / .docx 文档')

    sig_parts = [f'{fp}|{os.stat(fp).st_mtime_ns}|{os.stat(fp).st_size}' for _, fp, _ in entries]
    h = hashlib.md5('\n'.join(sig_parts).encode('utf-8')).hexdigest()[:16]
    merged_pdf = os.path.join(_doc_cache_dir(), f'merged_{os.path.basename(d) or "docs"}_{h}.pdf')
    if os.path.isfile(merged_pdf) and os.path.getsize(merged_pdf) > 2048:
        return merged_pdf

    merged = pymupdf.open()
    toc = []
    sec_re = re.compile(r'习题\s*(\d+)\s*[-—–]\s*(\d+)')
    seen_secs = set()
    try:
        for fn, fp, _ext in entries:
            sub_pdf = convert_office_doc_to_pdf(fp)
            sub = pymupdf.open(sub_pdf)
            start_pg = len(merged) + 1
            toc.append([1, os.path.splitext(fn)[0].strip(), start_pg])
            for i in range(len(sub)):
                txt = sub[i].get_text('text') or ''
                for m in sec_re.finditer(txt):
                    sk = f'{int(m.group(1))}-{int(m.group(2))}'
                    if sk not in seen_secs:
                        seen_secs.add(sk)
                        toc.append([2, f'习题{sk}', start_pg + i])
            merged.insert_pdf(sub)
            sub.close()
        if toc:
            merged.set_toc(toc)
        merged.save(merged_pdf, garbage=3, deflate=True)
        return merged_pdf
    finally:
        merged.close()


def index_pdf_sections(pdf_path):
    """扫描 PDF 每页文本，建立 '4-1' -> [start_page, ..., end_page]（1-based PDF 页码）索引。"""
    if not _PYMUPDF_OK or not pdf_path or not os.path.isfile(pdf_path):
        return {}
    pymupdf.TOOLS.mupdf_display_errors(False)
    doc = pymupdf.open(pdf_path)
    try:
        total = len(doc)
        sec_re = re.compile(r'习题\s*(\d+)\s*[-—–]\s*(\d+)')
        starts = []
        seen = set()
        for idx in range(total):
            txt = doc[idx].get_text('text') or ''
            for m in sec_re.finditer(txt):
                sk = f'{int(m.group(1))}-{int(m.group(2))}'
                if sk not in seen:
                    seen.add(sk)
                    starts.append((sk, idx + 1))
        if not starts:
            return {}
        sections = {}
        for i, (sk, sp) in enumerate(starts):
            ep = (starts[i + 1][1] - 1) if (i + 1 < len(starts)) else total
            if ep < sp:
                ep = sp
            sections[sk] = list(range(sp, ep + 1))
        return sections
    finally:
        doc.close()


def _extract_page_from_filename(fname):
    """从图片文件名解析印刷页码，优先匹配 P180 / 第180页 / 独立数字。"""
    stem = os.path.splitext(os.path.basename(fname))[0]
    m = re.search(r'(?:[Pp]|第)\s*(\d{1,4})\s*页?', stem)
    if m:
        return int(m.group(1))
    nums = re.findall(r'(?<!\d)(\d{1,4})(?!\d)', stem)
    if nums:
        return int(nums[-1])
    return None


def _inspect_pdf_file(pdf_path, kind='pdf', display_name=None):
    if not _PYMUPDF_OK:
        return {'ok': False, 'kind': kind, 'path': pdf_path, 'error': f'PyMuPDF 不可用：{_PYMUPDF_ERR}'}

    try:
        pymupdf.TOOLS.mupdf_display_errors(False)
        pymupdf.TOOLS.reset_mupdf_warnings()
        doc = pymupdf.open(pdf_path)
    except Exception as e:
        return {'ok': False, 'kind': kind, 'path': pdf_path, 'corrupted': True, 'error': f'无法打开 PDF：{e}'}

    try:
        if doc.is_encrypted and doc.needs_pass:
            return {'ok': False, 'kind': kind, 'path': pdf_path, 'corrupted': False, 'error': '该 PDF 已加密需要密码，暂无法直接读取。'}

        page_count = len(doc)
        if page_count <= 0:
            return {'ok': False, 'kind': kind, 'path': pdf_path, 'corrupted': True, 'error': 'PDF 页数为 0'}

        meta = doc.metadata or {}
        meta_title = (meta.get('title') or '').strip()

        sample_indices = sorted({0, page_count // 3, (2 * page_count) // 3})
        text_chars = 0
        black_samples = 0
        for idx in sample_indices:
            pg = doc[idx]
            txt = (pg.get_text('text') or '').strip()
            text_chars += len(txt)
            pix = pg.get_pixmap(dpi=80, colorspace=pymupdf.csGRAY)
            arr = np.frombuffer(pix.samples, dtype=np.uint8)
            if arr.size > 0 and float(arr.mean()) < 6.0 and float(arr.std()) < 6.0:
                black_samples += 1

        warnings_str = (pymupdf.TOOLS.mupdf_warnings() or '').strip()
        bad_kw = ('zlib', 'broken xref', 'format error', 'invalid literal', 'invalid code lengths', 'invalid distance')
        has_bad_warn = any(k in warnings_str.lower() for k in bad_kw)
        corrupted = bool(has_bad_warn or black_samples >= 2)
        is_scanned = (text_chars < 60)

        warn_msg = None
        if corrupted:
            parts = []
            if meta_title:
                parts.append(f'元数据书名：《{meta_title}》')
            if has_bad_warn:
                parts.append('PDF 内部图像流/交叉引用已损坏（zlib/xref 错误）')
            if black_samples >= 1:
                parts.append(f'抽样 {len(sample_indices)} 页中有 {black_samples} 页解码全黑')
            warn_msg = '；'.join(parts) + '。请更换完整未损坏的教材 PDF。'

        sections = {} if corrupted else index_pdf_sections(pdf_path)
        return {
            'ok': True,
            'kind': kind,
            'path': pdf_path,
            'resolved_pdf': pdf_path,
            'name': display_name or os.path.basename(pdf_path),
            'page_count': page_count,
            'is_scanned': is_scanned,
            'corrupted': corrupted,
            'metadata_title': meta_title,
            'sections': sections,
            'warning': warn_msg,
            'error': None,
        }
    finally:
        try:
            doc.close()
        except Exception:
            pass


def inspect_textbook_source(path):
    """检查本地教材库（PDF / .doc / .docx / Word 文件夹 / 图片文件夹）的状态与节号索引。"""
    p = (path or '').strip()
    if not p:
        return {'ok': False, 'error': '未提供教材路径'}
    if not os.path.exists(p):
        return {'ok': False, 'error': f'路径不存在：{p}'}

    if os.path.isdir(p):
        doc_files = [fn for fn in os.listdir(p) if os.path.isfile(os.path.join(p, fn)) and os.path.splitext(fn)[1].lower() in DOC_EXTS]
        if doc_files:
            try:
                merged_pdf = convert_doc_dir_to_merged_pdf(p)
            except Exception as e:
                return {'ok': False, 'kind': 'doc_dir', 'path': p, 'error': str(e)}
            res = _inspect_pdf_file(merged_pdf, kind='doc_dir', display_name=f'{os.path.basename(p.rstrip("\\/")) or p} ({len(doc_files)}份Word)')
            res['path'] = p
            return res

        page_map = {}
        unmatched = []
        for fn in sorted(os.listdir(p)):
            ext = os.path.splitext(fn)[1].lower()
            if ext not in IMAGE_EXTS:
                continue
            full = os.path.join(p, fn)
            pg = _extract_page_from_filename(fn)
            if pg is not None:
                page_map[pg] = full
            else:
                unmatched.append(full)
        if not page_map and not unmatched:
            return {'ok': False, 'kind': 'image_dir', 'path': p, 'error': '文件夹内未找到支持的图片或 Word 文档'}
        pages_sorted = sorted(page_map.keys())
        warn = None
        if not page_map:
            warn = '图片文件名中未识别到页码（建议命名为 P180.jpg 或 第180页.jpg）'
        return {
            'ok': True,
            'kind': 'image_dir',
            'path': p,
            'resolved_pdf': None,
            'name': os.path.basename(p.rstrip('\\/')) or p,
            'page_count': len(page_map) + len(unmatched),
            'page_map': page_map,
            'min_page': pages_sorted[0] if pages_sorted else None,
            'max_page': pages_sorted[-1] if pages_sorted else None,
            'is_scanned': True,
            'corrupted': False,
            'metadata_title': '',
            'sections': {},
            'warning': warn,
            'error': None,
        }

    if not os.path.isfile(p):
        return {'ok': False, 'error': f'无效路径：{p}'}

    ext = os.path.splitext(p)[1].lower()
    if ext in DOC_EXTS:
        try:
            conv_pdf = convert_office_doc_to_pdf(p)
        except Exception as e:
            return {'ok': False, 'kind': 'doc', 'path': p, 'error': str(e)}
        res = _inspect_pdf_file(conv_pdf, kind='doc', display_name=os.path.basename(p))
        res['path'] = p
        return res

    return _inspect_pdf_file(p, kind='pdf')


def resolve_task_pages(task, source_info, page_offset=0, max_section_pages=16):
    """根据教材来源智能解析任务对应的页码列表，返回 (match_mode, pages, direct_pdf_pages)。"""
    sections = (source_info or {}).get('sections') or {}
    sk = task.get('section_key') or ''
    kind = (source_info or {}).get('kind', 'pdf')
    total = int((source_info or {}).get('page_count') or 0)

    page_in_range = False
    if task.get('page') is not None and total > 0:
        mapped = int(task['page']) + int(page_offset)
        page_in_range = (1 <= mapped <= total)

    if sk and sk in sections:
        mapped = (int(task['page']) + int(page_offset)) if task.get('page') is not None else None
        if kind in ('doc', 'doc_dir') or mapped is None or not page_in_range or (mapped not in sections[sk]):
            sec_pages = list(sections[sk])[:max_section_pages]
            return 'section', sec_pages, True

    return 'page', list(task.get('pages') or []), False


def _save_resized_jpeg(pil_im, out_path, max_edge=1550):
    im = pil_im.convert('RGB')
    w, h = im.size
    if max(w, h) > max_edge:
        sc = max_edge / float(max(w, h))
        im = im.resize((max(1, int(w * sc)), max(1, int(h * sc))), Image.LANCZOS)
    im.save(out_path, 'JPEG', quality=90)
    return out_path


def extract_book_pages(source_path, pages, page_offset=0, max_edge=1550, out_dir=None,
                       direct_pdf_pages=False, prefer_image=True, resolved_pdf=None):
    """从本地教材库提取对应页（默认渲染高清 JPEG 以完整保留 MathType 矢量公式）。"""
    if out_dir is None:
        out_dir = tempfile.mkdtemp(prefix='hw_textbook_')
    os.makedirs(out_dir, exist_ok=True)

    pdf_path = resolved_pdf
    if not pdf_path:
        info = inspect_textbook_source(source_path)
        if not info.get('ok'):
            return [{'printed_page': p, 'pdf_page': None, 'mode': 'error', 'text': '', 'image_path': None, 'error': info.get('error')} for p in pages]
        if info['kind'] == 'image_dir':
            results = []
            pmap = info.get('page_map', {})
            for p in pages:
                fp = pmap.get(int(p))
                if not fp or not os.path.isfile(fp):
                    results.append({'printed_page': p, 'pdf_page': None, 'mode': 'error', 'text': '', 'image_path': None, 'error': f'图库中未找到第 {p} 页图片'})
                    continue
                try:
                    with Image.open(fp) as im:
                        out_p = os.path.join(out_dir, f'P{p}.jpg')
                        _save_resized_jpeg(im, out_p, max_edge=max_edge)
                    results.append({'printed_page': p, 'pdf_page': None, 'mode': 'image', 'text': '', 'image_path': out_p, 'error': None})
                except Exception as e:
                    results.append({'printed_page': p, 'pdf_page': None, 'mode': 'error', 'text': '', 'image_path': None, 'error': str(e)})
            return results
        pdf_path = info.get('resolved_pdf')

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.reset_mupdf_warnings()
    doc = pymupdf.open(pdf_path)
    results = []
    try:
        total = len(doc)
        for p in pages:
            pdf_page = int(p) if direct_pdf_pages else (int(p) + int(page_offset))
            pdf_idx = pdf_page - 1
            if pdf_idx < 0 or pdf_idx >= total:
                results.append({
                    'printed_page': p,
                    'pdf_page': pdf_page,
                    'mode': 'error',
                    'text': '',
                    'image_path': None,
                    'error': f'页码 P{p} -> PDF 第 {pdf_page} 页超出总页数 {total}',
                })
                continue
            pg = doc[pdf_idx]
            txt = (pg.get_text('text') or '').strip()
            if (not prefer_image) and len(txt) >= 50:
                results.append({'printed_page': p, 'pdf_page': pdf_page, 'mode': 'text', 'text': txt, 'image_path': None, 'error': None})
            else:
                pix = pg.get_pixmap(dpi=160)
                im = Image.frombytes('RGB', [pix.width, pix.height], pix.samples)
                out_p = os.path.join(out_dir, f'pdf_p{pdf_page}.jpg')
                _save_resized_jpeg(im, out_p, max_edge=max_edge)
                results.append({'printed_page': p, 'pdf_page': pdf_page, 'mode': 'image', 'text': txt, 'image_path': out_p, 'error': None})
    finally:
        doc.close()
    return results


def render_single_preview(source_path, printed_page, page_offset=0, dpi=120):
    """渲染单页 PIL.Image 预览（用于校对页码偏移弹窗），返回 (PIL.Image, info_text)。"""
    info = inspect_textbook_source(source_path)
    if not info.get('ok'):
        return None, info.get('error', '教材无效')
    if info['kind'] == 'image_dir':
        fp = info.get('page_map', {}).get(int(printed_page))
        if not fp:
            return None, f'图库中未找到 P{printed_page} 对应图片'
        im = Image.open(fp).convert('RGB')
        return im, f'图库匹配：P{printed_page} -> {os.path.basename(fp)}'

    pdf_path = info.get('resolved_pdf')
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.reset_mupdf_warnings()
    doc = pymupdf.open(pdf_path)
    try:
        total = len(doc)
        pdf_page = int(printed_page) + int(page_offset)
        pdf_idx = pdf_page - 1
        if pdf_idx < 0 or pdf_idx >= total:
            return None, f'越界：P{printed_page} + 偏移 {page_offset} = 第 {pdf_page} 页（共 {total} 页）'
        pix = doc[pdf_idx].get_pixmap(dpi=dpi)
        im = Image.frombytes('RGB', [pix.width, pix.height], pix.samples)
        w_str = (pymupdf.TOOLS.mupdf_warnings() or '').strip()
        msg = f'印刷页 P{printed_page}（偏移 {page_offset:+d}）→ 当前对应 PDF 第 {pdf_page} / {total} 页'
        if w_str:
            msg += ' [警告：PDF图像解码异常]'
        return im, msg
    finally:
        doc.close()


def run_unit_tests(sample_pdf_path=None):
    """运行带页码清单、纯节号清单、图库索引与可选 PDF 自检。"""
    sample = (
        'P157页习题4-1. 2、4、5题  P163页习题4-2. 1-6题\n'
        'P180页习题4-3. 1题、4题到(24)、5题(10)不写、6题(16)、(17)不写\n'
        'P192页习题4-5全部  P200页4-6、1题'
    )
    tasks = parse_assignment(sample)
    if len(tasks) != 5:
        return False, f'expected 5 tasks, got {len(tasks)}'
    if tasks[0]['pages'] != [157] or tasks[0]['section_key'] != '4-1':
        return False, f'P157 mismatch: {tasks[0]}'
    if tasks[2]['pages'] != [180, 181, 182] or tasks[2]['section_key'] != '4-3':
        return False, f'P180 mismatch: {tasks[2]}'
    if tasks[3]['pages'] != [192, 193] or tasks[3]['section_key'] != '4-5':
        return False, f'P192 mismatch: {tasks[3]}'
    if tasks[4]['pages'] != [200] or tasks[4]['section_key'] != '4-6':
        return False, f'P200 mismatch: {tasks[4]}'

    sec_only = parse_assignment('习题4-3：1题、4题到(24)、5题(10)不写  习题4-5：全部')
    if len(sec_only) != 2 or sec_only[0]['section_key'] != '4-3' or sec_only[1]['section_key'] != '4-5':
        return False, f'section-only parse failed: {sec_only}'

    with tempfile.TemporaryDirectory() as td:
        for pg in (180, 181):
            Image.new('RGB', (120, 160), (245, 245, 245)).save(os.path.join(td, f'P{pg}.jpg'))
        dinfo = inspect_textbook_source(td)
        if not dinfo.get('ok') or dinfo.get('kind') != 'image_dir' or dinfo.get('page_count') != 2:
            return False, f'image_dir inspect failed: {dinfo}'
        ext = extract_book_pages(td, [180, 181], out_dir=td)
        if len(ext) != 2 or any(x['mode'] != 'image' for x in ext):
            return False, f'image_dir extract failed: {ext}'

    if sample_pdf_path and os.path.isfile(sample_pdf_path):
        pinfo = inspect_textbook_source(sample_pdf_path)
        if not pinfo.get('ok'):
            return False, f'sample pdf inspect failed: {pinfo}'

    return True, {'tasks': len(tasks), 'sec_only': len(sec_only), 'pymupdf_ok': _PYMUPDF_OK}
