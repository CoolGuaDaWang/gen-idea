# -*- coding: utf-8 -*-
"""
core.py —— 极简研究框架的核心能力（无前端、无 Web 服务）

只做四件事：
  1) 调大模型（OpenAI 兼容 /chat/completions，自动重试、自动提取 JSON）
  2) 调嵌入模型（/embeddings，Qwen3-Embedding-0.6B，1024 维；也可切本地 Ollama bge-m3）
  3) 本地存储（json / jsonl，全部落在 data/ 与 runs/ 下）
  4) 文献向量检索（余弦相似度，本地语料 + 本地向量缓存）

模型名说明：网关的模型 ID 带 @hash 后缀且会轮换，config 里只写稳定关键词
（如 "Qwen3.8-27B"），运行时自动从 /v1/models 解析成当前可用 ID。

运行环境：Python 3.10+，依赖 requests + numpy（pandas 仅建索引时用到）。
"""
import json
import os
import re
import time

import numpy as np
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- 配置
with open(os.path.join(BASE_DIR, 'config.json'), encoding='utf-8') as _f:
    CFG = json.load(_f)

CFG['api_key'] = os.environ.get('RF_API_KEY', CFG['api_key'])
CFG['base_url'] = os.environ.get('RF_BASE_URL', CFG['base_url']).rstrip('/')
CFG['chat_model'] = os.environ.get('RF_CHAT_MODEL', CFG['chat_model'])
CFG['embed_model'] = os.environ.get('RF_EMBED_MODEL', CFG['embed_model'])

CHAT_URL = CFG['base_url'] + '/chat/completions'
EMBED_URL = CFG['base_url'] + '/embeddings'
MODELS_URL = CFG['base_url'] + '/models'
DATA_DIR = os.path.join(BASE_DIR, CFG['data_dir'])
RUN_DIR = os.path.join(BASE_DIR, CFG['run_dir'])
CORPUS_FILE = os.path.join(DATA_DIR, 'corpus.jsonl')
EMB_FILE = os.path.join(DATA_DIR, 'emb.npy')

HEADERS = {'Authorization': f"Bearer {CFG['api_key']}",
           'Content-Type': 'application/json'}


def _session():
    """全局禁用系统代理：部分环境配置了失效代理会导致网关连接被拒。"""
    s = requests.Session()
    s.trust_env = False
    s.proxies = {'http': None, 'https': None}
    return s


_S = _session()


# ---------------------------------------------------------------- 模型解析
_MODELS = {'ids': [], 'ts': 0.0}


def list_models(force=False):
    """拉取网关当前可用模型；10 分钟内复用缓存。"""
    if force or not _MODELS['ids'] or time.time() - _MODELS['ts'] > 600:
        try:
            r = _S.get(MODELS_URL, headers=HEADERS, timeout=60)
            if r.status_code == 200:
                _MODELS['ids'] = [m['id'] for m in r.json().get('data', [])]
                _MODELS['ts'] = time.time()
        except Exception:
            pass
    return _MODELS['ids']


def _norm_key(s):
    return re.sub(r'[^a-z0-9]', '', s.lower())


def resolve_model(name, force=False, kind='chat'):
    """把配置里的关键词解析成网关当前真实模型 ID。
    网关的模型 ID 会轮换（@hash 变化、甚至 - 变 :），故做归一化模糊匹配。"""
    ids = list_models(force)
    if not ids:
        return name
    if name in ids:
        return name
    key = _norm_key(name.split('@')[0])
    for i in ids:                                   # 归一化后完全相等
        if _norm_key(i.split('@')[0]) == key:
            return i
    for i in ids:                                   # 归一化后包含
        if key and key in _norm_key(i):
            return i
    if kind == 'embed':                             # 兜底：任意 embedding 模型
        cand = [i for i in ids if 'embedding' in i.lower()]
        if cand:
            return cand[0]
    else:
        cand = [i for i in ids if 'embedding' not in i.lower() and 'qwen' in i.lower()]
        if cand:
            return cand[0]
    return name


# ---------------------------------------------------------------- 大模型
_THINK = re.compile(r'<think>.*?</think>', re.S)


def default_chat_model():
    """当前对话通道的默认模型名。"""
    if CFG.get('chat_provider') == 'ollama':
        return CFG.get('ollama_chat_model', 'qwen3.8:27b')
    return CFG['chat_model']


def _chat_ollama(name, messages, temperature, max_tokens):
    """本地 Ollama /api/chat（非流式），返回正文字符串。"""
    host = CFG.get('ollama_host', 'http://127.0.0.1:11434').rstrip('/')
    r = _S.post(host + '/api/chat', timeout=3600, json={
        'model': name, 'messages': messages, 'stream': False,
        'options': {'temperature': temperature, 'num_predict': max_tokens}})
    if r.status_code != 200:
        raise RuntimeError(f'Ollama 接口错误 {r.status_code}: {r.text[:300]}')
    text = ((r.json().get('message') or {}).get('content') or '').strip()
    if not text:
        raise RuntimeError('Ollama 返回内容为空')
    return _THINK.sub('', text).strip()


def chat(messages, model=None, temperature=0.8, max_tokens=12000, retries=3):
    """调用对话模型，返回正文字符串。失败自动重试（指数退避）。"""
    use_ollama = CFG.get('chat_provider') == 'ollama'
    name = model or default_chat_model()
    if use_ollama and name == CFG['chat_model']:      # 配置名是网关名时改走本地名
        name = default_chat_model()
    last = None
    for i in range(retries):
        try:
            if use_ollama:
                return _chat_ollama(name, messages, temperature, max_tokens)
            body = {'model': resolve_model(name, force=(i > 0)),
                    'messages': messages,
                    'temperature': temperature,
                    'max_tokens': max_tokens,
                    'stream': False}
            r = _S.post(CHAT_URL, headers=HEADERS, json=body, timeout=1800)
            if r.status_code != 200:
                raise RuntimeError(f'接口错误 {r.status_code}: {r.text[:300]}')
            data = r.json()
            msg = (data.get('choices') or [{}])[0].get('message') or {}
            text = (msg.get('content') or '').strip()
            if not text:                       # 推理模型思考链吃光额度时的兜底
                text = (msg.get('reasoning_content') or msg.get('reasoning') or '').strip()
            if text:
                return _THINK.sub('', text).strip()
            raise RuntimeError('返回内容为空（思考链耗尽 max_tokens 或限流）')
        except Exception as e:
            last = e
            if i < retries - 1:
                time.sleep(2 * (i + 1))
    raise RuntimeError(f'模型调用失败：{last}')


def _repair(text):
    """常见 JSON 小毛病：代码围栏、前后多余文字、尾逗号、截断未闭合。"""
    text = _THINK.sub('', text).strip()
    text = re.sub(r'^```[a-zA-Z]*\s*', '', text)
    text = re.sub(r'\s*```$', '', text)
    text = re.sub(r',\s*([\]}])', r'\1', text)          # 尾逗号

    start = min([i for i in (text.find('['), text.find('{')) if i >= 0], default=-1)
    if start > 0:
        text = text[start:]
    for a, b in (('[', ']'), ('{', '}')):
        if text.startswith(a) and not text.rstrip().endswith(b):
            depth, in_str, esc = 0, False, False
            for ch in text:
                if in_str:
                    if esc:
                        esc = False
                    elif ch == '\\':
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch in '[{':
                    depth += 1
                elif ch in ']}':
                    depth -= 1
            if in_str:
                text += '"'
            if depth > 0:
                text += b * depth
            break
    return text.strip()


def _fix_bare_quotes(s):
    """字符串值内部的修复：裸双引号转义、裸控制字符转义、非法反斜杠转义（LaTeX）。"""
    out, in_str, i, n = [], False, 0, len(s)
    hexset = set('0123456789abcdefABCDEF')
    while i < n:
        ch = s[i]
        if not in_str:
            out.append(ch)
            if ch == '"':
                in_str = True
            i += 1
            continue
        if ch == '\\':
            nxt = s[i + 1] if i + 1 < n else ''
            if nxt in '"\\/bfnrt':
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            if nxt == 'u' and i + 5 < n and all(c in hexset for c in s[i + 2:i + 6]):
                out.append(s[i:i + 6])
                i += 6
                continue
            out.append('\\\\')             # \text、\beta 等 LaTeX 反斜杠
            i += 1
            continue
        if ch == '"':
            j = i + 1
            while j < n and s[j] in ' \t\r\n':
                j += 1
            if j >= n or s[j] in ',:}]':
                out.append('"')
                in_str = False
            else:
                out.append('\\"')          # 裸引号，转义后继续留在字符串内
            i += 1
            continue
        if ch in '\n\r\t':                 # 字符串内的裸控制字符
            out.append({'\\n': '\\n', '\n': '\\n', '\r': '\\r', '\t': '\\t'}[ch])
            i += 1
            continue
        out.append(ch)
        i += 1
    return ''.join(out)


def _fix_bad_escapes(s):
    """把 JSON 字符串里的非法反斜杠转义（如 LaTeX 的 \\text、\\beta）转成 \\\\text。"""
    return re.sub(r'\\(?![\\"/bfnrtu])', r'\\\\', s)


def extract_json(text):
    """从模型输出里抠出 JSON，失败抛 ValueError。"""
    if isinstance(text, (dict, list)):
        return text
    cand = _repair(str(text))
    for variant in (cand, _fix_bare_quotes(cand),
                    _fix_bad_escapes(cand), _fix_bad_escapes(_fix_bare_quotes(cand))):
        try:
            return json.loads(variant)
        except Exception:
            pass
    for a, b in (('[', ']'), ('{', '}')):
        i, j = cand.find(a), cand.rfind(b)
        if 0 <= i < j:
            seg = cand[i:j + 1]
            for variant in (seg, _fix_bare_quotes(seg),
                            _fix_bad_escapes(seg), _fix_bad_escapes(_fix_bare_quotes(seg))):
                try:
                    return json.loads(variant)
                except Exception:
                    continue
    # 截断：只保留最后一个完整对象
    if cand.lstrip().startswith('['):
        k = cand.rfind('}')
        if k > 0:
            for variant in (cand[:k + 1] + ']', _fix_bare_quotes(cand[:k + 1] + ']')):
                try:
                    return json.loads(variant)
                except Exception:
                    continue
    raise ValueError('模型输出不是合法 JSON：' + cand[:200])


def chat_json(system, user, model=None, temperature=0.8, max_tokens=12000, retries=2):
    """要求模型输出 JSON；解析失败自动重试并放宽 max_tokens。"""
    last = None
    for i in range(retries):
        text = chat([{'role': 'system', 'content': system},
                     {'role': 'user', 'content': user}],
                    model=model, temperature=temperature,
                    max_tokens=min(max_tokens * (i + 1), 24000))
        try:
            return extract_json(text)
        except ValueError as e:
            last = e
            time.sleep(1.5)
    raise last


# ---------------------------------------------------------------- 嵌入
def _embed_ollama(chunk, retries=3):
    """本地 Ollama 嵌入（bge-m3，1024 维），作为网关不可用时的替代。"""
    host = CFG.get('ollama_host', 'http://127.0.0.1:11434').rstrip('/')
    body = {'model': CFG.get('ollama_embed_model', 'bge-m3'), 'input': chunk}
    last = None
    for i in range(retries):
        try:
            r = _S.post(host + '/api/embed', json=body, timeout=600)
            if r.status_code == 200:
                return r.json()['embeddings']
            last = f'Ollama 嵌入错误 {r.status_code}: {r.text[:200]}'
        except Exception as e:
            last = f'Ollama 嵌入异常：{e}'
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(last)


def _embed_one_batch(chunk, name, retries=4):
    """单批嵌入：失败重试（404 时自动重新解析模型名）；仍失败则逐条降级。"""
    if CFG.get('embed_provider', 'api') == 'ollama':
        return _embed_ollama(chunk)
    last = None
    for i in range(retries):
        body = {'model': resolve_model(name, force=(i > 0), kind='embed'), 'input': chunk}
        try:
            r = _S.post(EMBED_URL, headers=HEADERS, json=body, timeout=600)
            if r.status_code == 200:
                return [d['embedding'] for d in sorted(r.json()['data'], key=lambda x: x['index'])]
            last = f'嵌入接口错误 {r.status_code}: {r.text[:200]}'
        except Exception as e:
            last = f'嵌入请求异常：{e}'
        time.sleep(1.5 * (i + 1))
    if len(chunk) == 1:
        raise RuntimeError(last)
    out = []
    for t in chunk:                       # 整批 5xx 时逐条重试
        out.extend(_embed_one_batch([t], name, retries=3))
    return out


def embed(texts, batch=None, model=None):
    """批量取向量，返回 (n, dim) float32 且已 L2 归一化。"""
    name = model or CFG['embed_model']
    if batch is None:
        batch = int(CFG.get('embed_batch') or (32 if CFG.get('embed_provider') == 'ollama' else 10))
    out = []
    for i in range(0, len(texts), batch):
        chunk = [str(t)[:700] for t in texts[i:i + batch]]
        out.extend(_embed_one_batch(chunk, name))
    arr = np.asarray(out, dtype=np.float32)
    norm = np.linalg.norm(arr, axis=1, keepdims=True)
    norm[norm == 0] = 1.0
    return arr / norm


# ---------------------------------------------------------------- 存储
def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path


def save_json(path, obj):
    ensure_dir(os.path.dirname(path))
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    return path


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def write_jsonl(path, rows):
    ensure_dir(os.path.dirname(path))
    with open(path, 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    return path


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8') as f:
        return [json.loads(line) for line in f if line.strip()]


def append_jsonl(path, row):
    ensure_dir(os.path.dirname(path))
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')


# ---------------------------------------------------------------- 检索
_INDEX = {'rows': None, 'vec': None}


def build_index(limit=None, year_min=None, force=False):
    """从 config 指定的 CSV 构建本地文献向量索引（只做一次，之后走缓存）。"""
    import pandas as pd

    if not force and os.path.exists(CORPUS_FILE) and os.path.exists(EMB_FILE):
        return len(read_jsonl(CORPUS_FILE))

    limit = int(limit or CFG['corpus_limit'])
    year_min = int(year_min or CFG['corpus_year_min'])
    csv_path = CFG['corpus_csv']
    if not os.path.isabs(csv_path):
        csv_path = os.path.normpath(os.path.join(BASE_DIR, csv_path))

    df = pd.read_csv(csv_path, usecols=['ut', 'title', 'abstract', 'source_title',
                                        'publication_year', 'times_cited_wos_core'])
    df = df.dropna(subset=['title', 'abstract'])
    df = df[df['publication_year'].fillna(0).astype(float) >= year_min]
    df = df.sort_values(['publication_year', 'times_cited_wos_core'],
                        ascending=[False, False]).head(limit)

    rows = [{'ut': str(r.ut), 'title': str(r.title), 'abstract': str(r.abstract),
             'journal': str(r.source_title or ''), 'year': int(r.publication_year)}
            for r in df.itertuples()]
    print(f'[index] 语料 {len(rows)} 篇，开始向量化（{resolve_model(CFG["embed_model"], kind="embed")}）…')
    vecs = []
    for i in range(0, len(rows), 200):
        part = rows[i:i + 200]
        vecs.append(embed([f"{r['title']}. {r['abstract'][:600]}" for r in part]))
        print(f'[index] {min(i + 200, len(rows))}/{len(rows)}')
    vec = np.vstack(vecs)
    write_jsonl(CORPUS_FILE, rows)
    np.save(EMB_FILE, vec)
    print(f'[index] 完成 → {CORPUS_FILE} / {EMB_FILE}')
    return len(rows)


def load_index():
    if _INDEX['vec'] is None:
        if not (os.path.exists(CORPUS_FILE) and os.path.exists(EMB_FILE)):
            build_index()
        _INDEX['rows'] = read_jsonl(CORPUS_FILE)
        _INDEX['vec'] = np.load(EMB_FILE)
    return _INDEX['rows'], _INDEX['vec']


def search(query, top_k=8):
    """余弦相似度检索，返回 [{title, abstract, journal, year, ut, score}]。"""
    rows, vec = load_index()
    q = embed([query])[0]
    sims = vec @ q
    idx = np.argsort(-sims)[:top_k]
    return [dict(rows[i], score=round(float(sims[i]), 4)) for i in idx]
