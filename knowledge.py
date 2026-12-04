# -*- coding: utf-8 -*-
"""
knowledge.py —— 本地知识库（CNRDS 数据字典 + 人民网经济科技新闻）

作用：为研究构想提供"数据可得性"与"现实问题"两类补充上下文。
  - CNRDS：7,776 个表项（表号、表名、原始目录、字段清单）
  - 新闻：人民网经济/科技新闻（日期、标题、栏目、来源、摘要、链接）

建库（只需一次）：
  python knowledge.py build            # 建两个库
  python knowledge.py build --only news

检索：
  from knowledge import search
  hits = search('分析师叙事 投资者情绪', kb='news', top_k=5)
"""
import argparse
import json
import os
import re
import time

import numpy as np

import core

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KB_DIR = os.path.join(core.DATA_DIR, 'kb')

CNRDS_MD = os.path.join(core.DATA_DIR, 'CNRDS全库数据表与字段说明.md')
NEWS_CSV = r'D:\华为家庭存储\AI项目\计算机学习AI\人民网经济科技爬虫\数据\汇总_全部.csv'

_KB = {
    'cnrds': {'docs': os.path.join(KB_DIR, 'cnrds.jsonl'),
              'emb': os.path.join(KB_DIR, 'cnrds_emb.npy')},
    'news': {'docs': os.path.join(KB_DIR, 'news.jsonl'),
             'emb': os.path.join(KB_DIR, 'news_emb.npy')},
}


def _write_jsonl(path, rows):
    with open(path, 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')


def _read_jsonl(path):
    with open(path, encoding='utf-8') as f:
        return [json.loads(l) for l in f if l.strip()]


# ---------------------------------------------------------------- CNRDS
def parse_cnrds():
    """把 md 按 `##### T#### 表名` 切成表项。"""
    with open(CNRDS_MD, encoding='utf-8') as f:
        lines = f.read().split('\n')
    heads = [(i, l) for i, l in enumerate(lines) if l.startswith('##### T')]
    docs = []
    for n, (i, head) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        m = re.match(r'#####\s+(T\d+)\s*(.*)', head)
        if not m:
            continue
        tid, name = m.group(1), m.group(2).strip()
        body = lines[i + 1:end]
        path, fields = '', []
        for l in body:
            if l.startswith('原始目录'):
                path = l.replace('原始目录', '').strip(' \u3000`')
            if l.startswith('|') and not re.match(r'^\|\s*-+', l):
                cells = [c.strip() for c in l.strip('|').split('|')]
                if len(cells) >= 4 and cells[0].isdigit():
                    code, cn = cells[1].strip('`'), cells[2]
                    desc = cells[3][:60]
                    fields.append(f'{code}({cn}){desc}')
        if not fields:
            continue
        docs.append({
            'id': tid,
            'title': f'{tid} {name}',
            'path': path,
            'n_fields': len(fields),
            'fields': fields[:40],
            'text': f'{tid} {name}｜目录：{path}｜字段：' + '；'.join(fields[:30]),
        })
    return docs


def build_cnrds(batch=64):
    os.makedirs(KB_DIR, exist_ok=True)
    docs = parse_cnrds()
    _write_jsonl(_KB['cnrds']['docs'], docs)
    print(f'[CNRDS] 表项 {len(docs)}，开始嵌入…', flush=True)
    vecs = []

    def _flush(chunk, i):
        t = time.time()
        v = core.embed([d['text'][:1200] for d in chunk], batch=batch)
        vecs.append(v)
        print(f'  {i}/{len(docs)}  {time.time() - t:.0f}s', flush=True)

    step = 1000
    for s in range(0, len(docs), step):
        _flush(docs[s:s + step], min(s + step, len(docs)))
    np.save(_KB['cnrds']['emb'], np.vstack(vecs).astype('float32'))
    print(f'[CNRDS] 完成 → {_KB["cnrds"]["emb"]}')


# ---------------------------------------------------------------- 新闻
def parse_news():
    import pandas as pd
    cols = ['发布日期', '标题', '栏目', '主题类别', '来源', '摘要', '正文', '链接']
    df = pd.read_csv(NEWS_CSV, encoding='utf-8-sig', usecols=lambda c: c in cols)
    df = df.dropna(subset=['标题'])
    df = df[df['栏目'].isin(['经济·科技', '科技', '经济'])]
    df = df.drop_duplicates(subset=['标题'])
    docs = []
    for _, r in df.iterrows():
        title = str(r['标题']).strip()
        abstract = str(r.get('摘要') or '')[:300]
        body = str(r.get('正文') or '')[:600]
        docs.append({
            'date': str(r['发布日期']),
            'title': title,
            'column': str(r['栏目']),
            'topic': str(r['主题类别']),
            'source': str(r['来源']),
            'abstract': abstract,
            'body': body,
            'url': str(r.get('链接') or ''),
            'text': f"{title}｜{abstract or body[:300]}",
        })
    docs.sort(key=lambda d: d['date'], reverse=True)
    return docs


def build_news(batch=64):
    os.makedirs(KB_DIR, exist_ok=True)
    docs = parse_news()
    _write_jsonl(_KB['news']['docs'], docs)
    print(f'[新闻] 条目 {len(docs)}，开始嵌入…', flush=True)
    vecs = []
    step = 1000
    for s in range(0, len(docs), step):
        chunk = docs[s:s + step]
        t = time.time()
        vecs.append(core.embed([d['text'][:600] for d in chunk], batch=batch))
        print(f'  {min(s + step, len(docs))}/{len(docs)}  {time.time() - t:.0f}s', flush=True)
    np.save(_KB['news']['emb'], np.vstack(vecs).astype('float32'))
    print(f'[新闻] 完成 → {_KB["news"]["emb"]}')


# ---------------------------------------------------------------- 检索
_CACHE = {}


def _load(kb):
    if kb in _CACHE:
        return _CACHE[kb]
    docs_p, emb_p = _KB[kb]['docs'], _KB[kb]['emb']
    if not (os.path.exists(docs_p) and os.path.exists(emb_p)):
        raise FileNotFoundError(f'知识库 {kb} 未建立，先运行 python knowledge.py build')
    docs = _read_jsonl(docs_p)
    emb = np.load(emb_p)
    _CACHE[kb] = (docs, emb)
    return docs, emb


def search(query, kb='cnrds', top_k=5):
    """跨语言检索：bge-m3 多语向量，中文库可直接用英文 query 检索。"""
    docs, emb = _load(kb)
    q = core.embed([query], batch=1)[0]
    sim = emb @ q
    idx = np.argsort(-sim)[:top_k]
    out = []
    for i in idx:
        d = dict(docs[int(i)])
        d['score'] = round(float(sim[int(i)]), 4)
        out.append(d)
    return out


def stats():
    for kb in ('cnrds', 'news'):
        try:
            docs, emb = _load(kb)
            print(f'{kb}: {len(docs)} 条，向量 {emb.shape}')
        except Exception as e:
            print(f'{kb}: {e}')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['build', 'stats', 'search'])
    ap.add_argument('--only', choices=['cnrds', 'news'])
    ap.add_argument('--kb', default='cnrds')
    ap.add_argument('--query', default='')
    ap.add_argument('--top', type=int, default=5)
    a = ap.parse_args()
    if a.cmd == 'build':
        if a.only != 'news':
            build_cnrds()
        if a.only != 'cnrds':
            build_news()
    elif a.cmd == 'stats':
        stats()
    else:
        for h in search(a.query, kb=a.kb, top_k=a.top):
            print(h.get('score'), h.get('title') or h.get('name'), '|',
                  (h.get('path') or h.get('date') or '')[:60])
