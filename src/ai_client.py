# -*- coding: utf-8 -*-
"""AI 解题 API 客户端与 LaTeX -> 手写公式文本无损转换器（纯 Python 标准库实现）。"""
import base64
import json
import mimetypes
import os
import re
import urllib.error
import urllib.request

PROVIDERS = {
    'DeepSeek': {
        'base_url': 'https://api.deepseek.com/v1',
        'model': 'deepseek-chat',
        'protocol': 'openai',
    },
    'OpenAI / 兼容中转': {
        'base_url': 'https://api.openai.com/v1',
        'model': 'gpt-4o',
        'protocol': 'openai',
    },
    '通义千问 (阿里云百炼)': {
        'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'model': 'qwen-plus',
        'protocol': 'openai',
    },
    '通义千问 Vision (识图推荐)': {
        'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'model': 'qwen-vl-max',
        'protocol': 'openai',
    },
    '智谱 GLM': {
        'base_url': 'https://open.bigmodel.cn/api/paas/v4',
        'model': 'glm-4-plus',
        'protocol': 'openai',
    },
    '智谱 GLM-4V (识图推荐)': {
        'base_url': 'https://open.bigmodel.cn/api/paas/v4',
        'model': 'glm-4v-plus',
        'protocol': 'openai',
    },
    'Google Gemini': {
        'base_url': 'https://generativelanguage.googleapis.com/v1beta',
        'model': 'gemini-2.5-flash',
        'protocol': 'gemini',
    },
    '自定义 OpenAI 兼容接口': {
        'base_url': '',
        'model': '',
        'protocol': 'openai',
    },
}

STYLE_PROMPTS = {
    '简洁作业版': '像中国大学生手写高数作业那样简洁明了，保留关键推导步骤，用「（1）」「解：」「故」「原式 = ...」组织。',
    '详细步骤版': '写出完整的中文推导与说明步骤，每一步原因清晰，适合直接交作业。',
    '仅解题过程': '直接给出解题核心步骤与最终答案，尽量精简文字说明。',
}

SYSTEM_PROMPT_BASE = (
    "你是一名擅长高等数学与大学数学作业的学生助教。请根据题目给出准确解答，并严格遵守以下输出排版格式，"
    "以便直接送入手写渲染器生成手写作业照片：\n"
    "1. 不要输出任何 Markdown 标题（#）、加粗（**）、代码块（```）或 LaTeX 定界符（$、$$、\\[、\\]、\\(、\\)）。\n"
    "2. 数学符号直接用清晰纯文本/Unicode：∫₀¹、∫_(−1)²、∫₀^(π/2)、Σ(k=1→n)、lim(x→0)、√(...)、a/b、"
    "x²、x³、e^(x²)、≤、≥、≠、→、∴、∵、π、∞、−。\n"
    "3. 分段函数用大括号加分号：{表达式1, 条件1; 表达式2, 条件2}。\n"
    "4. 尽量不要输出 \\frac、\\int 等 LaTeX 反斜杠命令；如必须写出，也请保持括号配对。\n"
    "5. 题号用「（1）」「（2）」开头，解答用「解：」或「证：」开头，结尾可用「。」或「证毕。」。"
)

_SUP_DIGITS = {'0': '⁰', '1': '¹', '2': '²', '3': '³', '4': '⁴', '5': '⁵', '6': '⁶', '7': '⁷', '8': '⁸', '9': '⁹', 'n': 'ⁿ'}
_SUB_DIGITS = {'0': '₀', '1': '₁', '2': '₂', '3': '₃', '4': '₄', '5': '₅', '6': '₆', '7': '₇', '8': '₈', '9': '₉'}


def _config_path():
    appdata = os.environ.get('APPDATA') or os.path.expanduser('~')
    return os.path.join(appdata, 'HandwriteAISolver', 'config.json')


def load_config():
    p = _config_path()
    if os.path.exists(p):
        try:
            with open(p, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {
        'provider': 'DeepSeek',
        'base_url': PROVIDERS['DeepSeek']['base_url'],
        'model': PROVIDERS['DeepSeek']['model'],
        'protocol': 'openai',
        'api_key': '',
        'style': '简洁作业版',
        'font_style': 'zx',
        'scribble_mode': 'auto',
        'camera_fx': 'standard',
        'custom_font': '',
        'custom_paper': '',
        'paper': '',
        'textbook_path': '',
        'textbook_offset': 0,
        'textbook_extra_pages': 'auto',
    }


def save_config(cfg):
    p = _config_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def _read_braced(s, idx):
    """从 s[idx] == '{' 读取配对花括号内部文本，返回 (inner, next_idx)。"""
    if idx >= len(s) or s[idx] != '{':
        return '', idx
    depth = 0
    buf = []
    i = idx
    while i < len(s):
        c = s[i]
        if c == '{':
            depth += 1
            if depth > 1:
                buf.append(c)
        elif c == '}':
            depth -= 1
            if depth == 0:
                return ''.join(buf), i + 1
            buf.append(c)
        else:
            buf.append(c)
        i += 1
    return ''.join(buf), len(s)


def _read_script_arg(s, idx):
    """读取 _ 或 ^ 后的参数（{...} 或单字符），返回 (arg, next_idx)。"""
    while idx < len(s) and s[idx] == ' ':
        idx += 1
    if idx >= len(s):
        return '', idx
    if s[idx] == '{':
        return _read_braced(s, idx)
    return s[idx], idx + 1


def _needs_parens_for_frac(expr):
    e = expr.strip()
    if not e:
        return False
    # 若最外层已有一对完整括号则无需再加
    if e.startswith('(') and e.endswith(')'):
        dep = 0
        ok = True
        for k, ch in enumerate(e):
            if ch == '(':
                dep += 1
            elif ch == ')':
                dep -= 1
                if dep == 0 and k < len(e) - 1:
                    ok = False
                    break
        if ok and dep == 0:
            return False
    # 仅检测括号外层 (depth == 0) 是否存在二元运算符或空格
    dep = 0
    for ch in e:
        if ch in '([{':
            dep += 1
        elif ch in ')]}':
            dep = max(0, dep - 1)
        elif dep == 0 and ch in ('+', '-', '−', ' ', '*', '·', '/', '='):
            return True
    return False


def _replace_cmd_frac(s):
    out = []
    i = 0
    n = len(s)
    while i < n:
        if s[i:i + 5] == '\\frac' or s[i:i + 6] == '\\dfrac' or s[i:i + 6] == '\\tfrac':
            j = i + (6 if s[i:i + 2] in ('\\d', '\\t') else 5)
            while j < n and s[j] == ' ':
                j += 1
            num, j = _read_braced(s, j) if j < n and s[j] == '{' else (s[j:j + 1], min(n, j + 1))
            while j < n and s[j] == ' ':
                j += 1
            den, j = _read_braced(s, j) if j < n and s[j] == '{' else (s[j:j + 1], min(n, j + 1))
            num_c = _replace_cmd_frac(num.strip())
            den_c = _replace_cmd_frac(den.strip())
            if _needs_parens_for_frac(num_c):
                num_c = f'({num_c})'
            if _needs_parens_for_frac(den_c):
                den_c = f'({den_c})'
            out.append(f'{num_c}/{den_c}')
            i = j
        else:
            out.append(s[i])
            i += 1
    return ''.join(out)


def _replace_cmd_sqrt(s):
    out = []
    i = 0
    n = len(s)
    while i < n:
        if s[i:i + 5] == '\\sqrt':
            j = i + 5
            while j < n and s[j] == ' ':
                j += 1
            root_n = ''
            if j < n and s[j] == '[':
                k0 = j + 1
                while j < n and s[j] != ']':
                    j += 1
                root_n = s[k0:j].strip()
                j = min(n, j + 1)
                while j < n and s[j] == ' ':
                    j += 1
            if j < n and s[j] == '{':
                inner, j = _read_braced(s, j)
                body = _replace_cmd_sqrt(inner.strip())
                if root_n and root_n != '2':
                    if len(root_n) == 1 and root_n in _SUP_DIGITS:
                        out.append(f'{_SUP_DIGITS[root_n]}√({body})')
                    else:
                        out.append(f'({body})^(1/{root_n})')
                else:
                    out.append(f'√({body})')
            else:
                out.append('√')
            i = j
        else:
            out.append(s[i])
            i += 1
    return ''.join(out)


def _replace_cmd_int_sum_lim(s):
    # \begin{cases} ... \end{cases}
    def _conv_cases(m):
        body = m.group(1).strip()
        rows = [r.strip() for r in re.split(r'\\\\', body) if r.strip()]
        cleaned_rows = []
        for r in rows:
            parts = [p.strip().rstrip(',，') for p in r.split('&') if p.strip()]
            cleaned_rows.append(', '.join(p for p in parts if p))
        return '{' + '; '.join(cleaned_rows) + '}'

    s = re.sub(r'\\begin\{cases\}(.*?)\\end\{cases\}', _conv_cases, s, flags=re.S)

    out = []
    i = 0
    n = len(s)
    while i < n:
        if s[i:i + 4] == '\\int' and (i + 4 == n or not s[i + 4].isalpha()):
            j = i + 4
            lo, hi = '', ''
            for _ in range(2):
                while j < n and s[j] == ' ':
                    j += 1
                if j < n and s[j] == '_':
                    lo, j = _read_script_arg(s, j + 1)
                elif j < n and s[j] == '^':
                    hi, j = _read_script_arg(s, j + 1)
                else:
                    break
            lo = lo.strip()
            hi = hi.strip()
            if lo in _SUB_DIGITS and hi in _SUP_DIGITS and not lo.startswith('-'):
                out.append(f'∫{_SUB_DIGITS[lo]}{_SUP_DIGITS[hi]}')
            elif lo or hi:
                lo_part = f'_({lo})' if lo else ''
                if hi:
                    hi_part = _SUP_DIGITS[hi] if (hi in _SUP_DIGITS and lo_part) else f'^({hi})'
                else:
                    hi_part = ''
                out.append('∫' + lo_part + hi_part)
            else:
                out.append('∫')
            i = j
            continue
        if s[i:i + 4] == '\\sum' and (i + 4 == n or not s[i + 4].isalpha()):
            j = i + 4
            lo, hi = '', ''
            for _ in range(2):
                while j < n and s[j] == ' ':
                    j += 1
                if j < n and s[j] == '_':
                    lo, j = _read_script_arg(s, j + 1)
                elif j < n and s[j] == '^':
                    hi, j = _read_script_arg(s, j + 1)
                else:
                    break
            lo = lo.strip().replace('=', '=').replace(' ', '')
            hi = hi.strip()
            if lo and hi and '=' in lo:
                out.append(f'Σ({lo}→{hi})')
            elif lo:
                out.append(f'Σ({lo})')
            else:
                out.append('Σ')
            i = j
            continue
        if s[i:i + 4] == '\\lim' and (i + 4 == n or not s[i + 4].isalpha()):
            j = i + 4
            while j < n and s[j] == ' ':
                j += 1
            if j < n and s[j] == '_':
                sub, j = _read_script_arg(s, j + 1)
                out.append(f'lim({sub.strip()})')
            else:
                out.append('lim')
            i = j
            continue
        out.append(s[i])
        i += 1
    return ''.join(out)


def _unwrap_latex_cmds(s, cmds):
    """安全剥离 \\text{...}、\\mathrm{...} 等命令并一并去掉配对右花括号。"""
    changed = True
    while changed:
        changed = False
        out = []
        i = 0
        n = len(s)
        while i < n:
            matched = None
            for cmd in cmds:
                if s.startswith(cmd, i):
                    matched = cmd
                    break
            if matched:
                j = i + len(matched)
                while j < n and s[j] == ' ':
                    j += 1
                if j < n and s[j] == '{':
                    inner, j2 = _read_braced(s, j)
                    out.append(inner)
                    i = j2
                    changed = True
                    continue
            out.append(s[i])
            i += 1
        s = ''.join(out)
    return s


def _replace_exponents(s):
    out = []
    i = 0
    n = len(s)
    while i < n:
        if s[i] == '^' and i + 1 < n:
            if s[i + 1] == '{':
                inner, j = _read_braced(s, i + 1)
                inner = _replace_exponents(inner.strip())
                if len(inner) == 1 and inner in _SUP_DIGITS:
                    out.append(_SUP_DIGITS[inner])
                elif inner:
                    out.append(f'^({inner})')
                i = j
                continue
            elif s[i + 1] in _SUP_DIGITS:
                out.append(_SUP_DIGITS[s[i + 1]])
                i += 2
                continue
        out.append(s[i])
        i += 1
    return ''.join(out)


def _replace_subscripts(s):
    out = []
    i = 0
    n = len(s)
    while i < n:
        if s[i] == '_' and i + 1 < n:
            prev_ch = out[-1] if out else ''
            if s[i + 1] == '{':
                inner, j = _read_braced(s, i + 1)
                inner = _replace_exponents(_replace_subscripts(inner.strip()))
                if len(inner) == 1 and inner in _SUB_DIGITS and prev_ch not in ('|', '∫'):
                    out.append(_SUB_DIGITS[inner])
                elif inner:
                    out.append(f'_({inner})')
                i = j
                continue
            elif s[i + 1] in _SUB_DIGITS and prev_ch not in ('|', '∫'):
                out.append(_SUB_DIGITS[s[i + 1]])
                i += 2
                continue
        out.append(s[i])
        i += 1
    return ''.join(out)


def latex_to_handwrite(raw_text):
    """将大模型返回的混合 LaTeX / Markdown 数学文本转为 handwrite_local 可直接渲染的纯净手写格式。"""
    if not raw_text:
        return ''
    s = raw_text.replace('\r\n', '\n')
    # 去掉代码围栏与 Markdown 标题/加粗
    s = re.sub(r'```[a-zA-Z]*\n?', '', s)
    s = s.replace('```', '')
    s = re.sub(r'^\s*#{1,6}\s*', '', s, flags=re.M)
    s = s.replace('**', '')

    # 去掉 LaTeX 数学定界符
    s = s.replace('$$', '').replace('\\[', '').replace('\\]', '').replace('\\(', '').replace('\\)', '')
    s = s.replace('$', '')

    # 展开对齐环境（aligned / align / gather）标签，待 cases 解析后再把 \\ / & 转成换行/空格
    for env in ('aligned', 'align\\*', 'align', 'gather\\*', 'gather'):
        s = re.sub(rf'\\begin\{{{env}\}}', '', s)
        s = re.sub(rf'\\end\{{{env}\}}', '', s)

    # 常见函数、符号与格式命令替换
    s = re.sub(r'\\left\s*([(\[{|])', r'\1', s)
    s = re.sub(r'\\right\s*([)\]}|])', r'\1', s)
    s = s.replace('\\left.', '').replace('\\right.', '').replace('\\left', '').replace('\\right', '')
    for sz_cmd in ('\\Biggl', '\\Biggr', '\\Bigg', '\\biggl', '\\biggr', '\\bigg', '\\Bigl', '\\Bigr', '\\Big', '\\bigl', '\\bigr', '\\big'):
        s = s.replace(sz_cmd, '')
    for disp_cmd in ('\\displaystyle', '\\textstyle', '\\scriptstyle', '\\limits', '\\nolimits', '\\!'):
        s = s.replace(disp_cmd, '')
    s = _unwrap_latex_cmds(s, (
        '\\operatorname', '\\boldsymbol', '\\mathrm', '\\mathbf', '\\mathit',
        '\\mathcal', '\\mathbb', '\\textbf', '\\text', '\\rm',
    ))
    s = s.replace('\\quad', '  ').replace('\\qquad', '    ').replace('\\,', ' ').replace('\\;', ' ')

    # 结构型命令：cases / int / sum / lim / frac / sqrt
    s = _replace_cmd_int_sum_lim(s)
    s = s.replace('&=', '=').replace('&', ' ').replace('\\\\', '\n')
    s = _replace_cmd_frac(s)
    s = _replace_cmd_sqrt(s)

    replacements = [
        ('\\arctan', 'arctan'), ('\\arcsin', 'arcsin'), ('\\arccos', 'arccos'),
        ('\\sin', 'sin'), ('\\cos', 'cos'), ('\\tan', 'tan'), ('\\cot', 'cot'),
        ('\\sec', 'sec'), ('\\csc', 'csc'), ('\\ln', 'ln'), ('\\log', 'log'), ('\\exp', 'exp'),
        ('\\max', 'max'), ('\\min', 'min'),
        ('\\leqslant', '≤'), ('\\geqslant', '≥'),
        ('\\leq', '≤'), ('\\le', '≤'), ('\\geq', '≥'), ('\\ge', '≥'), ('\\neq', '≠'),
        ('\\approx', '≈'), ('\\equiv', '≡'), ('\\sim', '~'),
        ('\\implies', '→'), ('\\iff', '↔'), ('\\leftrightarrow', '↔'), ('\\mapsto', '→'),
        ('\\rightarrow', '→'), ('\\to', '→'), ('\\Rightarrow', '→'),
        ('\\infty', '∞'), ('\\pi', 'π'),
        ('\\cdots', '…'), ('\\ldots', '…'), ('\\dots', '…'),
        ('\\cdot', '·'), ('\\times', '×'), ('\\div', '÷'), ('\\pm', '±'), ('\\mp', '∓'), ('\\circ', '∘'), ('\\prime', "'"),
        ('\\therefore', '∴'), ('\\because', '∵'), ('\\notin', '∉'), ('\\in', '∈'), ('\\partial', '∂'), ('\\nabla', '∇'),
        ('\\forall', '∀'), ('\\exists', '∃'), ('\\subseteq', '⊆'), ('\\subset', '⊂'),
        ('\\cup', '∪'), ('\\cap', '∩'), ('\\emptyset', '∅'), ('\\perp', '⊥'), ('\\parallel', '∥'),
        ('\\angle', '∠'), ('\\triangle', '△'), ('\\neg', '¬'),
        ('\\varepsilon', 'ε'), ('\\epsilon', 'ε'), ('\\alpha', 'α'), ('\\beta', 'β'), ('\\gamma', 'γ'),
        ('\\delta', 'δ'), ('\\Delta', 'Δ'), ('\\theta', 'θ'), ('\\lambda', 'λ'), ('\\mu', 'μ'),
        ('\\xi', 'ξ'), ('\\sigma', 'σ'), ('\\varphi', 'φ'), ('\\phi', 'φ'), ('\\psi', 'ψ'),
        ('\\omega', 'ω'), ('\\Omega', 'Ω'), ('\\eta', 'η'), ('\\rho', 'ρ'), ('\\tau', 'τ'),
        ('⩽', '≤'), ('⩾', '≥'), ('⇒', '→'), ('⟺', '↔'),
        ('\\langle', '('), ('\\rangle', ')'),
        ('\\{', '{'), ('\\}', '}'),
    ]
    for k, v in replacements:
        s = s.replace(k, v)

    # 上下标递归转换（先下标再上标，再补一轮以覆盖嵌套）
    s = _replace_subscripts(s)
    s = _replace_exponents(s)
    s = _replace_subscripts(s)
    # 将数学减号 '-' 统一转为手写体减号 '−'（保留编号如 4-2 中的连字符）
    s = re.sub(r'(?<=\s)-(?=\s|[0-9a-zA-Z(√])', '−', s)
    s = re.sub(r'(?<=[0-9a-zA-Z)π∞])-(?=[0-9a-zA-Z(√π])', '−', s)
    s = re.sub(r'(?<=[(])-(?=[0-9a-zA-Zπ∞√])', '−', s)

    # 清理零碎残留多余空格与空行
    lines = [re.sub(r'[ \t]{3,}', '  ', ln).rstrip() for ln in s.split('\n')]
    return '\n'.join(lines).strip()


def _encode_image_data_uri(image_path):
    mime, _ = mimetypes.guess_type(image_path)
    if not mime:
        mime = 'image/png'
    with open(image_path, 'rb') as f:
        b64 = base64.b64encode(f.read()).decode('ascii')
    return mime, b64, f'data:{mime};base64,{b64}'


def call_ai_solve(question_text, api_key, base_url, model, protocol='openai',
                  image_path=None, image_paths=None, style='简洁作业版', timeout=90):
    """调用 OpenAI 兼容接口或 Gemini 原生接口解题（支持单图/多图），返回 (handwrite_text, raw_reply)。"""
    api_key = (api_key or '').strip()
    base_url = (base_url or '').strip().rstrip('/')
    model = (model or '').strip()
    if not api_key:
        raise ValueError('请先填写 API Key')
    if not base_url:
        raise ValueError('请先填写 Base URL')
    if not model:
        raise ValueError('请先填写 Model 名称')

    imgs = []
    for p in ([image_path] if image_path else []) + list(image_paths or []):
        if p and os.path.exists(p) and p not in imgs:
            imgs.append(p)

    style_note = STYLE_PROMPTS.get(style, STYLE_PROMPTS['简洁作业版'])
    sys_prompt = SYSTEM_PROMPT_BASE + '\n答题风格要求：' + style_note
    q_txt = (question_text or '').strip()
    if not q_txt and imgs:
        q_txt = '请识别图片中的数学题目，并按要求格式给出完整解答。'
    if not q_txt:
        raise ValueError('请输入题目文本或上传题目图片')

    if protocol == 'gemini':
        url = f"{base_url}/models/{model}:generateContent?key={api_key}"
        parts = [{'text': sys_prompt + '\n\n题目：\n' + q_txt}]
        for ip in imgs:
            mime, b64, _ = _encode_image_data_uri(ip)
            parts.append({'inline_data': {'mime_type': mime, 'data': b64}})
        payload = {
            'contents': [{'role': 'user', 'parts': parts}],
            'generationConfig': {'temperature': 0.2},
        }
        headers = {'Content-Type': 'application/json'}
    else:
        url = f"{base_url}/chat/completions"
        if imgs:
            user_content = [{'type': 'text', 'text': q_txt}]
            for ip in imgs:
                _, _, data_uri = _encode_image_data_uri(ip)
                user_content.append({'type': 'image_url', 'image_url': {'url': data_uri}})
        else:
            user_content = q_txt
        payload = {
            'model': model,
            'messages': [
                {'role': 'system', 'content': sys_prompt},
                {'role': 'user', 'content': user_content},
            ],
            'temperature': 0.2,
        }
        headers = {
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {api_key}',
        }

    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        err_msg = e.read().decode('utf-8', errors='replace')
        raise RuntimeError(f'HTTP {e.code}: {err_msg[:300]}')
    except Exception as e:
        raise RuntimeError(f'请求失败: {e}')

    if protocol == 'gemini':
        try:
            raw = body['candidates'][0]['content']['parts'][0]['text']
        except Exception:
            raise RuntimeError(f'Gemini 返回格式异常: {str(body)[:300]}')
    else:
        try:
            raw = body['choices'][0]['message']['content']
        except Exception:
            raise RuntimeError(f'API 返回格式异常: {str(body)[:300]}')

    return latex_to_handwrite(raw), raw


def test_api_connection(api_key, base_url, model, protocol='openai'):
    """发送极简 1+1=? 探针验证 API Key 与地址连通性。"""
    cleaned, raw = call_ai_solve('只回答 1+1 等于几', api_key, base_url, model, protocol=protocol, style='仅解题过程', timeout=25)
    return True, cleaned[:80]


def ocr_assignment_note(image_path, api_key, base_url, model, protocol='openai', timeout=60):
    """识别手写作业纸条/清单照片，只返回规范化的纯文本作业清单（如 P157页习题4-1：2、4、5题）。"""
    if not image_path or not os.path.exists(image_path):
        raise ValueError('请先选择作业清单图片')
    prompt = (
        "请准确识别这张图片中的手写作业清单，只输出整理后的纯文本清单（不要解题，不要多余解释）。\n"
        "格式示例：\n"
        "P157页 习题4-1：2、4、5题\n"
        "P180页 习题4-3：1题、4题到(24)、5题(10)不写\n"
        "请保留所有页码（如P157）、习题节号、要求做的题号及「不写」等限制。"
    )
    hw, raw = call_ai_solve(prompt, api_key, base_url, model, protocol=protocol, image_path=image_path, style='仅解题过程', timeout=timeout)
    return (raw or hw).strip()


def solve_textbook_assignment(assignment_text, source_path, page_offset, api_key, base_url, model,
                              protocol='openai', style='简洁作业版', extra_pages_override=None,
                              progress_cb=None, timeout=120, source_info=None):
    """根据作业清单自动从本地教材库（PDF/Word/图库）按节号或页码提取书页并分批调用 AI 解题。"""
    import textbook_lib as TB

    tasks = TB.parse_assignment(assignment_text, extra_pages_override=extra_pages_override)
    if not tasks:
        raise ValueError('未能从作业清单中解析出页码或习题节号（格式示例：P157页 习题4-1 2、4、5题 或 习题4-3：1题、4题）')

    info = source_info or TB.inspect_textbook_source(source_path)
    if not info.get('ok'):
        raise RuntimeError(info.get('error') or '本地教材库无效')
    if info.get('corrupted'):
        raise RuntimeError(info.get('warning') or '本地教材 PDF 已损坏')

    hw_parts = []
    raw_list = []
    warnings = []
    total = len(tasks)
    for idx, t in enumerate(tasks, 1):
        sec_title = t['section'] or (f"P{t['page']}" if t.get('page') is not None else f'第{idx}组')
        match_mode, target_pages, direct_pdf = TB.resolve_task_pages(t, info, page_offset=page_offset)
        if not target_pages:
            raise RuntimeError(f"第 {idx} 组任务（{t['raw']}）未匹配到任何页码，请检查节号或页码。")

        page_tag = f"PDF第{target_pages[0]}~{target_pages[-1]}页" if (direct_pdf and len(target_pages) > 1) else ','.join(str(x) for x in target_pages)
        if progress_cb:
            progress_cb(idx, total, f"正在定位 {sec_title}（{page_tag}）并调用 AI 解题...")

        extracted = TB.extract_book_pages(
            source_path, target_pages, page_offset=page_offset,
            direct_pdf_pages=direct_pdf, prefer_image=True, resolved_pdf=info.get('resolved_pdf'),
        )
        page_imgs = [x['image_path'] for x in extracted if x.get('mode') == 'image' and x.get('image_path')]
        errs = [x['error'] for x in extracted if x.get('error')]
        if errs:
            warnings.extend(errs)
        if not page_imgs:
            raise RuntimeError(f"第 {idx} 组任务（{t['raw']}）未能提取到任何教材页面：" + '; '.join(errs))

        # 若某节页数超过 6 页（如带详细解答的 Word 章节），每批最多发 6 张图片以防超出视觉模型上限
        chunks = [page_imgs[k:k + 6] for k in range(0, len(page_imgs), 6)] if len(page_imgs) > 6 else [page_imgs]
        for c_idx, chunk_imgs in enumerate(chunks, 1):
            p_hdr = f"{sec_title}（P{t['page']}）" if t.get('page') is not None else sec_title
            batch_note = f"\n（本节共分 {len(chunks)} 批图片，当前第 {c_idx}/{len(chunks)} 批：只解答这批图片中出现且符合要求、且尚未解答过的题号；若本批全是已解过题目的延续答案或无目标题号，请只输出空行。）" if len(chunks) > 1 else ''
            prompt = (
                f"请严格对照附带的教材/习题集书页图片，完成以下指定作业要求：\n"
                f"【作业要求】{t['raw']}\n"
                f"【重要规则】\n"
                f"1. {'开头先写一行标题：' + p_hdr if c_idx == 1 else '承接上一批，不要重复写标题'}\n"
                f"2. 只解答作业要求中点到的题目，明确写「不写」的题号必须跳过；\n"
                f"3. 若要求「到(24)」则从该大题第(1)小题一直解到第(24)小题；\n"
                f"4. 题目文字与公式必须以图片为准，不得自行编造图片上不存在的题目。"
                f"{batch_note}"
            )
            hw_txt, raw = call_ai_solve(
                prompt, api_key, base_url, model, protocol=protocol,
                image_paths=chunk_imgs, style=style, timeout=timeout,
            )
            if hw_txt.strip():
                hw_parts.append(hw_txt.strip())
            raw_list.append(raw)

    summary = {'groups': total, 'warnings': warnings}
    return '\n\n'.join(p for p in hw_parts if p), raw_list, summary
