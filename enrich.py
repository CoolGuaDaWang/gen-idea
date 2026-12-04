# -*- coding: utf-8 -*-
"""
enrich.py —— 构想增强环节（文献对比之外的"数据 + 现实"补充）

对每个研究构想：
  1) 从 CNRDS 数据字典检索最相关的表项（解决"数据能不能做"）
  2) 从人民网经济科技新闻检索最相关的现实报道（解决"问题真不真"）
  3) 调模型输出：可用表与字段、可构造变量、样本覆盖、现实锚点、修订建议、数据缺口、可行性分

用法：
  python enrich.py --round-dir 批量十二领域/round_5 --scope winners
  python enrich.py --file 批量十二领域/round_5/round_5_all_ideas.json --top 3
  python enrich.py --round-dir 批量十二领域/round_5 --scope all --limit 12   # 先试跑

产出（<round_dir>/enriched/）：
  <领域>_<id>_prompt.json / _raw.txt / .json   单条全过程
  round_N_enriched.json                        汇总
  enriched_report.md                           可读报告
"""
import argparse
import json
import os
import time
from datetime import datetime

import core
import knowledge

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_ROOT = os.path.join(BASE_DIR, '批量十二领域')

ENRICH_SYS = (
    '你是实证经济学与金融学的数据可行性评审专家，熟悉 CNRDS 中国研究数据服务平台的表结构。'
    '你的任务不是重复评价想法，而是判断：这个构想用 CNRDS 现有数据能不能做、能构造出什么变量、'
    '样本覆盖有什么缺口，并把它锚定到当下真实发生的经济科技问题上。只输出 JSON，不要解释。')

ENRICH_USER = '''【待评估的研究构想】
题目：{title}
摘要：{abstract}

【CNRDS 数据字典检索结果（可能相关，需自行判断）】
{tables}

【人民网经济科技新闻检索结果（现实问题线索）】
{news}

请严格输出如下 JSON：
{{"data_available": [{{"table": "表号 表名", "use": "可用它构造什么变量/样本", "match": "高|中|低"}}],
  "constructible_variables": ["可构造的核心变量1", "变量2"],
  "coverage_note": "样本区间、频率、覆盖范围与明显缺口",
  "reality_anchor": "这个研究对应的现实问题（2-3 句，须引用检索到的新闻事实）",
  "reality_evidence": [{{"date": "新闻日期", "title": "新闻标题", "fact": "该新闻说明的现实事实"}}],
  "revision": "基于数据可得性与现实问题，对研究设计的具体修订建议（3-5 句）",
  "data_gap": "无法满足的数据需求及替代方案",
  "feasibility_score": 8,
  "verdict": "可直接做|需改造|数据不足"}}'''


def _log(path, msg):
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    print(line, flush=True)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


QUERY_SYS = ('你是中文学术检索专家。把英文研究构想转换成用于检索中国数据字典与中文新闻的中文检索式。'
             '只输出 JSON。')
QUERY_USER = '''研究构想：
题目：{title}
摘要：{abstract}

请输出 3 条中文检索式（每条 6-15 个词，覆盖：研究对象/被解释变量、核心解释变量或数据源、机制或场景），
严格 JSON：{{"queries": ["检索式1", "检索式2", "检索式3"]}}'''


def _cn_queries(idea, model):
    """英文构想 → 中文检索式，提升中文库检索命中率。"""
    try:
        data = core.chat_json(QUERY_SYS,
                              QUERY_USER.format(title=idea['title'], abstract=idea['abstract'][:900]),
                              model=model, temperature=0.2, max_tokens=800, retries=1)
        qs = data.get('queries') if isinstance(data, dict) else data
        qs = [q for q in (qs or []) if isinstance(q, str) and q.strip()]
        if qs:
            return qs
    except Exception:
        pass
    return [f"{idea['title']}. {idea['abstract'][:600]}"]


def _search_multi(queries, kb, top_k=6):
    """多检索式合并去重，按最高相似度排序。"""
    merged = {}
    for q in queries:
        for h in knowledge.search(q, kb=kb, top_k=top_k):
            key = h.get('id') or h.get('title')
            if key not in merged or h['score'] > merged[key]['score']:
                merged[key] = h
    return sorted(merged.values(), key=lambda x: -x['score'])[:top_k]


def _slim(hit):
    keep = ('id', 'title', 'path', 'date', 'column', 'topic', 'source', 'abstract', 'url', 'score')
    out = {k: hit[k] for k in keep if k in hit}
    if 'fields' in hit:
        out['fields'] = hit['fields'][:20]
    return out


def _fmt_tables(hits):
    out = []
    for i, h in enumerate(hits, 1):
        fields = '；'.join(h.get('fields', [])[:14])
        out.append(f"[{i}] {h['title']}（相似度 {h['score']}）\n    目录：{h.get('path', '')[:80]}\n    字段：{fields}")
    return '\n'.join(out)


def _fmt_news(hits):
    out = []
    for i, h in enumerate(hits, 1):
        out.append(f"[{i}] {h['date']} {h['title']}（{h.get('source', '')}，相似度 {h['score']}）\n"
                   f"    {(h.get('abstract') or h.get('body', ''))[:220]}")
    return '\n'.join(out)


def enrich_one(idea, domain, out_dir, model, log, max_tokens=4000, tries=2):
    queries = _cn_queries(idea, model)
    tables = _search_multi(queries, kb='cnrds', top_k=6)
    news = _search_multi(queries, kb='news', top_k=6)
    user = ENRICH_USER.format(title=idea['title'], abstract=idea['abstract'][:1500],
                              tables=_fmt_tables(tables), news=_fmt_news(news))
    prefix = os.path.join(out_dir, f"{domain['domain_id']}_{idea['id']}")
    core.save_json(prefix + '_prompt.json',
                   {'system': ENRICH_SYS, 'user': user, 'queries': queries,
                    'retrieved_tables': [{'id': t['id'], 'title': t['title'], 'score': t['score']} for t in tables],
                    'retrieved_news': [{'date': n['date'], 'title': n['title'], 'score': n['score']} for n in news]})
    last = None
    for i in range(tries):
        raw = ''
        try:
            raw = core.chat([{'role': 'system', 'content': ENRICH_SYS},
                             {'role': 'user', 'content': user}],
                            model=model, temperature=0.3, max_tokens=max_tokens)
            with open(prefix + '_raw.txt', 'w', encoding='utf-8') as f:
                f.write(raw)
            data = core.extract_json(raw)
            log(f"    #{idea['id']} OK")
            return {'domain_id': domain['domain_id'], 'domain_name': domain['domain_name'],
                    'idea_id': idea['id'], 'title': idea['title'], 'queries': queries,
                    'retrieved_tables': [_slim(t) for t in tables],
                    'retrieved_news': [_slim(n) for n in news],
                    'analysis': data}
        except Exception as e:
            last = e
            log(f"    #{idea['id']} 失败 {type(e).__name__}: {str(e)[:110]}")
            time.sleep(2)
    return {'domain_id': domain['domain_id'], 'domain_name': domain['domain_name'],
            'idea_id': idea['id'], 'title': idea['title'], 'queries': queries,
            'retrieved_tables': [_slim(t) for t in tables],
            'retrieved_news': [_slim(n) for n in news],
            'analysis': None, 'error': str(last)}


def _iter_targets(payload, scope, top):
    """从 round_N_all_ideas.json 里挑出要增强的构想。"""
    for d in payload['domains']:
        ideas = d['ideas']
        if scope == 'winners':
            ideas = [i for i in ideas if i['id'] == d.get('winner_id')]
        else:
            ideas = ideas[:top]
        for idea in ideas:
            yield d, idea


def run(round_dir, payload, scope, top, model, max_tokens, limit=None, resume=True):
    rd = os.path.basename(round_dir.rstrip('\\/'))
    out_dir = os.path.join(round_dir, 'enriched')
    os.makedirs(out_dir, exist_ok=True)
    log_path = os.path.join(out_dir, 'run.log')
    _log(log_path, f'===== {rd} 增强开始（scope={scope}，模型 {model}）=====')

    results, targets = [], list(_iter_targets(payload, scope, top))
    if limit:
        targets = targets[:limit]
    for d, idea in targets:
        existing = os.path.join(out_dir, f"{d['domain_id']}_{idea['id']}.json")
        if resume and os.path.exists(existing):
            results.append(core.load_json(existing))
            _log(log_path, f"  [{d['domain_id']}#{idea['id']}] 已有，跳过")
            continue
        _log(log_path, f"  [{d['domain_id']}#{idea['id']}] {idea['title'][:50]}")
        r = enrich_one(idea, d, out_dir, model, lambda m: _log(log_path, m), max_tokens)
        core.save_json(existing, r)
        results.append(r)

    tag = rd.replace('round_', '')
    core.save_json(os.path.join(round_dir, f'round_{tag}_enriched.json'),
                   {'round': tag, 'scope': scope, 'model': model,
                    'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    'count': len(results), 'results': results})
    _write_report(round_dir, tag, results)
    _log(log_path, f'===== 完成：{len(results)} 条 =====')
    return results


def _write_report(round_dir, tag, results):
    lines = [f'# 第 {tag} 轮 · 构想增强（CNRDS 数据可行性 + 现实问题锚定）', '',
             f'- 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}', f'- 条数：{len(results)}', '']
    for r in results:
        a = r.get('analysis') or {}
        lines += [f"## {r['domain_id']} · {r['domain_name']} · 构想 #{r['idea_id']}", '',
                  f"**题目**：{r['title']}", '',
                  f"**结论**：{a.get('verdict', '-')}（可行性 {a.get('feasibility_score', '-')}/10）", '',
                  '**可用数据表**：']
        for t in a.get('data_available') or []:
            lines.append(f"- {t.get('table', '')}（匹配 {t.get('match', '')}）：{t.get('use', '')}")
        lines += ['', f"**可构造变量**：{'、'.join(a.get('constructible_variables') or [])}", '',
                  f"**样本覆盖**：{a.get('coverage_note', '')}", '',
                  f"**现实锚点**：{a.get('reality_anchor', '')}", '']
        for e in a.get('reality_evidence') or []:
            lines.append(f"- {e.get('date', '')}《{e.get('title', '')}》：{e.get('fact', '')}")
        lines += ['', f"**修订建议**：{a.get('revision', '')}", '',
                  f"**数据缺口**：{a.get('data_gap', '')}", '']
    with open(os.path.join(round_dir, 'enriched_report.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


def load_round(round_dir):
    """从 round 目录扫描各领域子目录，拼成与 round_N_all_ideas.json 相同的结构。"""
    domains = []
    for sub in sorted(os.listdir(round_dir)):
        p = os.path.join(round_dir, sub)
        ideas_p = os.path.join(p, '01_ideas.json')
        if not os.path.isdir(p) or not os.path.exists(ideas_p):
            continue
        meta = (core.load_json(os.path.join(p, '00_input.json'), {}) or {}).get('meta', {})
        winner = core.load_json(os.path.join(p, '03_winner.json'), {}) or {}
        domains.append({'domain_id': meta.get('domain_id') or sub.split('_')[0],
                        'domain_name': meta.get('domain_name') or sub.split('_', 1)[-1],
                        'winner_id': winner.get('id'),
                        'ideas': (core.load_json(ideas_p, {}) or {}).get('ideas', [])})
    return {'domains': domains}


def main():
    ap = argparse.ArgumentParser(description='构想增强：CNRDS 数据 + 现实新闻')
    ap.add_argument('--round-dir', default=os.path.join(OUT_ROOT, 'round_5'))
    ap.add_argument('--file', default=None, help='直接指定 round_N_all_ideas.json')
    ap.add_argument('--scope', choices=['winners', 'all'], default='winners')
    ap.add_argument('--top', type=int, default=3, help='scope=all 时每领域取前 N 个')
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--model', default='gemma4:e4b')
    ap.add_argument('--max-tokens', type=int, default=4000)
    a = ap.parse_args()

    round_dir = a.round_dir
    payload = core.load_json(a.file) if a.file else load_round(round_dir)
    if not payload or not payload.get('domains'):
        raise SystemExit(f'找不到 {a.file or round_dir} 的构想数据')
    run(round_dir, payload, a.scope, a.top, a.model, a.max_tokens, a.limit)


if __name__ == '__main__':
    main()
