# -*- coding: utf-8 -*-
"""
rank.py —— 自我强化打分 + 前10名排序分析 + 证据检索 + 深化优化

流程：
  P1 初评：60 个领域冠军分批绝对打分（严格锚点，抑制分数通胀）
  P2 复评：入围者读取自己上一轮分数与同伴名单，自我校准重打
  P3 终评：附上文献相似度、数据可行性、政策/新闻证据，再排一次
       重复 P3 直至两轮名次 Spearman 相关 ≥ 0.9（最多 3 次），即"自我强化"
  P4 证据：前10名各取 相似文献 Top8 + 新闻/政策证据 Top6
  P5 优化：前10名各出一版深化提案（中文+英文，识别策略、数据、假说、贡献、改动说明）

用法：
  python rank.py                       # 默认对 5 轮 60 个冠军排序
  python rank.py --pool round5         # 只排第5轮 12 个
  python rank.py --top 10 --finalists 12 --shortlist 24

产出：批量十二领域/ranking/
"""
import argparse
import json
import os
import time
from datetime import datetime

import numpy as np

import core
import enrich
import knowledge

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_ROOT = os.path.join(BASE_DIR, '批量十二领域')
RANK_DIR = os.path.join(OUT_ROOT, 'ranking')

SCORE_SYS = ('你是经济学与金融学顶刊编委。打分必须严格、可重复，拒绝分数通胀：'
             '90 分以上只留给"识别干净 + 数据真拿得到 + 结论反直觉"三者同时成立的构想。只输出 JSON。')

SCORE_RUBRIC = '''评分维度与锚点（合计 100）：
- 问题重要性 15：是否回答本领域公认难题；纯换场景、换样本最多 8 分
- 反直觉与新意 20：结论是否与主流预期相反且可信；"加个文本变量"式增量最多 10 分
- 识别策略 20：外生冲击是否可信、平行趋势/排他性是否成立；仅"面板回归+固定效应"最多 11 分
- 数据可实现 15：所需数据是否真实存在并可获取（有 CNRDS 对照的按对照判断）；需自采平台数据且无替代 ≤8 分
- 机制 10：是否有可检验的中间渠道，而非事后叙事
- 政策含义 10：是否指向具体可执行的政策工具
- 尺度与视角 10：是否具备跨市场/跨学科的解释力

分数分布要求：{n} 个构想中，至少 {low} 个低于 75 分；最高分不得高于 92，除非三项硬条件全部满足。'''

SCORE_USER = '''{rubric}

请评审以下 {n} 个研究构想：

{ideas}

严格输出 JSON 数组，每个元素：
[{{"id": 1, "total": 84, "scores": {{"重要性": 12, "反直觉": 16, "识别": 15, "数据": 12, "机制": 8, "政策": 8, "尺度": 8}},
   "key_strength": "一句话最强项", "key_weakness": "一句话最致命短板", "reject_reason": "若低于75分写出理由，否则空字符串"}}]'''

RECAL_SYS = ('你是评审委员会主席。上一轮打分出现通胀与名次矛盾，你要做一致性校准：'
             '同一批构想里，分数必须能区分强弱，且与理由一致。只输出 JSON。')

RECAL_USER = '''以下是 {n} 个构想的上一轮打分与评语：

{prev}

请重新校准打分（维度锚点不变，合计100）。要求：
1) 强弱必须拉开差距，最高不超过 92；
2) 若某构想的短板（数据不可得/识别不干净）在评语中已承认，分数必须相应下调；
3) 输出按新总分从高到低排序。

严格输出 JSON 数组：
[{{"id": 1, "total": 86, "scores": {{"重要性": 13, "反直觉": 17, "识别": 16, "数据": 12, "机制": 9, "政策": 9, "尺度": 10}},
   "change": "相比上一轮上调/下调几分及原因"}}]'''

FINAL_USER = '''这是终评。除构想本身，你还看到三类外部证据，请据此修正分数（证据不足应扣分，不要因为"有新闻"就加分）：

{ideas}

严格输出 JSON 数组，按总分从高到低：
[{{"id": 1, "total": 87, "rank": 1, "scores": {{"重要性": 13, "反直觉": 17, "识别": 16, "数据": 13, "机制": 9, "政策": 9, "尺度": 10}},
   "verdict": "强推|可做|暂缓", "one_line": "一句话定性"}}]'''

OPT_SYS = ('你是顶刊作者。在保留原构想内核的前提下，用真实文献与政策/新闻证据重构提案：'
           '把"大概能做"改成"具体怎么做"，明确写出与哪篇文献对话、用哪份政策文件或新闻事实立题。只输出 JSON。')

OPT_USER = '''【原构想】
题目：{title}
摘要：{abstract}
评审意见：{judge}
数据可行性：{feas}

【相似文献】
{papers}

【政策与新闻证据】
{evidence}

请输出优化后的完整提案，严格 JSON：
{{"title_zh": "中文题目", "title_en": "英文题目",
  "abstract_zh": "中文摘要 350 字左右，第一句是反直觉钩子",
  "abstract_en": "英文摘要 200 词",
  "identification": "识别策略的具体写法（含处理组/对照组、外生冲击来源、固定效应与聚类）",
  "data": "数据来源、样本区间、变量构造（尽量落实到具体库表/字段/新闻事件）",
  "hypotheses": [{{"id": 1, "hypothesis": "可检验假说", "test": "检验方法与预期符号"}}],
  "contribution": "相对文献的增量（3 句以内，点名对话文献）",
  "evidence_used": ["用到的政策文件或新闻事实"],
  "change_log": "相对原构想改了什么（数据、识别、边界条件）",
  "expected_score": 88}}'''


def _log(path, msg):
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    print(line, flush=True)
    for _ in range(3):
        try:
            with open(path, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
            return
        except OSError:
            time.sleep(0.5)


def _ask(sys_p, user_p, model, prefix, log, temperature=0.2, max_tokens=6000, tries=3):
    core.save_json(prefix + '_prompt.json', {'system': sys_p, 'user': user_p})
    last = None
    for i in range(tries):
        t = time.time()
        raw = ''
        try:
            raw = core.chat([{'role': 'system', 'content': sys_p},
                             {'role': 'user', 'content': user_p + (
                                 '\n\n注意：输出必须是完整合法 JSON，不要代码围栏；'
                                 '若内容过长请压缩各字段（摘要≤300字，假说最多2条）。' if i else '')}],
                            model=model, temperature=temperature, max_tokens=max_tokens)
            with open(prefix + '_raw.txt', 'w', encoding='utf-8') as f:
                f.write(raw)
            data = core.extract_json(raw)
            log(f'    OK {time.time() - t:.0f}s')
            return data
        except Exception as e:
            last = e
            with open(prefix + f'_fail{i + 1}.txt', 'w', encoding='utf-8') as f:
                f.write(f'[ERROR] {type(e).__name__}: {e}\n\n[RAW]\n{raw}')
            log(f'    失败 {type(e).__name__}: {str(e)[:90]}')
            time.sleep(2)
    raise RuntimeError(f'解析失败：{last}')


# ---------------------------------------------------------------- 候选
def load_candidates(pool='winners'):
    rounds = ['round_5'] if pool == 'round5' else [f'round_{i}' for i in range(1, 6)]
    cands = []
    for rd in rounds:
        ws = core.load_json(os.path.join(OUT_ROOT, rd, 'round_winners.json'), []) or []
        for w in ws:
            did = w.get('domain_id') or w.get('domain')
            cands.append({
                'key': f'{rd}-{did}-{w.get("id")}',
                'round': rd,
                'domain_id': did,
                'domain_name': w.get('domain_name', ''),
                'id': w.get('id'),
                'title': w.get('title', ''),
                'abstract': w.get('abstract', ''),
                'judge': w.get('judge') or {},
            })
    return cands


def _fmt(c, with_prev=False):
    line = f"[{c['key']}] 领域 {c['domain_id']} {c['domain_name']}\n题目：{c['title']}\n摘要：{c['abstract']}"
    if with_prev:
        j = c.get('judge') or {}
        line += (f"\n上一轮：总分 {j.get('total', '-')}｜钩子 {j.get('hook', '')}｜评语 {j.get('reason', '')[:120]}")
        if c.get('evidence_digest'):
            line += f"\n外部证据：{c['evidence_digest']}"
    return line


def _num(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def _spearman(a, b):
    keys = list(set(a) & set(b))
    if len(keys) < 3:
        return 0.0
    ra = np.argsort([-a[k] for k in keys]).argsort() + 1
    rb = np.argsort([-b[k] for k in keys]).argsort() + 1
    ra, rb = ra - ra.mean(), rb - rb.mean()
    den = np.sqrt((ra ** 2).sum() * (rb ** 2).sum())
    return float((ra * rb).sum() / den) if den else 0.0


# ---------------------------------------------------------------- 证据
POLICY_KW = ('政策', '监管', '规划', '意见', '通知', '条例', '办法', '国务院', '发改委',
             '央行', '财政部', '证监会', '银保监', '金融监管', '改革', '试点', '补贴', '税收')


def gather_evidence(c, log):
    """文献 + 新闻 + 政策三类证据。"""
    q = f"{c['title']}. {c['abstract'][:800]}"
    papers = core.search(q, top_k=8)
    cn = enrich._cn_queries({'title': c['title'], 'abstract': c['abstract']}, 'gemma4:e4b')
    news = enrich._search_multi(cn, kb='news', top_k=8)
    policy = [n for n in news if any(k in (n.get('title', '') + n.get('abstract', '')) for k in POLICY_KW)]
    for p in papers:
        p['abstract'] = (p.get('abstract') or '')[:400]
    for n in news:
        n.pop('text', None)
        n.pop('body', None)
    return {'literature': papers, 'news': news, 'policy': policy[:5], 'queries': cn}


def _digest(ev):
    lit = '；'.join(f"{p.get('title', '')[:28]}({p.get('year', '')})" for p in ev['literature'][:3])
    pol = '；'.join(n.get('title', '')[:26] for n in ev.get('policy', [])[:2])
    return f'近邻文献[{lit}]；政策线索[{pol or "无"}]'


# ---------------------------------------------------------------- 打分流程
def _parse_scores(data):
    rows = data.get('ranking') or data.get('results') or data if isinstance(data, list) else []
    out = {}
    for it in rows if isinstance(rows, list) else []:
        if not isinstance(it, dict):
            continue
        k = it.get('key') or it.get('id')
        if k is None:
            continue
        out[str(k)] = it
    return out


def score_batches(cands, model, log, batch=10, tag='p1'):
    scores = {}
    for i in range(0, len(cands), batch):
        chunk = cands[i:i + batch]
        body = '\n\n'.join(_fmt(c) for c in chunk)
        rubric = SCORE_RUBRIC.format(n=len(chunk), low=max(1, len(chunk) // 3))
        user = SCORE_USER.format(rubric=rubric, n=len(chunk), ideas=body)
        log(f'  [P1] 第 {i // batch + 1} 批（{len(chunk)} 个）')
        data = _ask(SCORE_SYS, user, model, os.path.join(RANK_DIR, f'{tag}_b{i // batch + 1}'),
                    log, temperature=0.2, max_tokens=6000)
        rows = data if isinstance(data, list) else (data.get('results') or data.get('ideas') or [])
        keys = [c['key'] for c in chunk]
        for j, it in enumerate(rows):
            if not isinstance(it, dict):
                continue
            k = str(it.get('key') or it.get('id') or '')
            if k not in keys and k.isdigit():
                idx = int(k) - 1
                k = keys[idx] if 0 <= idx < len(keys) else ''
            if k in keys:
                it['key'] = k
                scores[k] = it
    return scores


def recalibrate(cands, prev, model, log, tag, batch=8):
    out = {}
    for i in range(0, len(cands), batch):
        chunk = cands[i:i + batch]
        prev_txt = []
        for c in chunk:
            p = prev.get(c['key'], {})
            prev_txt.append(f"[{c['key']}] {c['title']}\n  上一轮 {p.get('total', '-')} 分；"
                            f"最强项：{p.get('key_strength', '')}；短板：{p.get('key_weakness', '')}\n"
                            f"  摘要：{c['abstract'][:600]}")
        user = RECAL_USER.format(n=len(chunk), prev='\n\n'.join(prev_txt))
        log(f'  [{tag}] 第 {i // batch + 1} 批（{len(chunk)} 个）')
        data = _ask(RECAL_SYS, user, model, os.path.join(RANK_DIR, f'{tag}_b{i // batch + 1}'),
                    log, temperature=0.2, max_tokens=6000)
        rows = data if isinstance(data, list) else (data.get('results') or [])
        keys = [c['key'] for c in chunk]
        for j, it in enumerate(rows):
            if not isinstance(it, dict):
                continue
            k = str(it.get('key') or it.get('id') or '')
            if k not in keys and k.isdigit():
                idx = int(k) - 1
                k = keys[idx] if 0 <= idx < len(keys) else ''
            if k in keys:
                it['key'] = k
                out[k] = it
    return out


def final_round(cands, prev, model, log, tag):
    body = '\n\n'.join(_fmt(c, with_prev=True) for c in cands)
    if prev:
        order = sorted(prev.items(), key=lambda kv: kv[1])
        body += ('\n\n【上一轮终评名次（供对照，可调整）】\n'
                 + '；'.join(f'{k} 第{v}名' for k, v in order))
    data = _ask(SCORE_SYS, FINAL_USER.format(ideas=body), model,
                os.path.join(RANK_DIR, tag), log, temperature=0.2, max_tokens=6000)
    rows = data if isinstance(data, list) else (data.get('ranking') or [])
    by_key = {c['key']: c for c in cands}
    out = {}
    for rank, it in enumerate(rows, 1):
        if not isinstance(it, dict):
            continue
        k = str(it.get('key') or it.get('id') or '')
        if k not in by_key:
            idx = int(k) - 1 if k.isdigit() else -1
            if 0 <= idx < len(cands):
                k = cands[idx]['key']
        if k in by_key:
            it['key'] = k
            it['rank'] = int(it.get('rank') or rank)
            out[k] = it
    return out


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pool', choices=['winners', 'round5'], default='winners')
    ap.add_argument('--shortlist', type=int, default=24)
    ap.add_argument('--finalists', type=int, default=12)
    ap.add_argument('--top', type=int, default=10)
    ap.add_argument('--model', default='gemma4:e4b')
    ap.add_argument('--skip-opt', action='store_true')
    ap.add_argument('--repair-opt', action='store_true', help='只重建报告：从已保存的 _raw.txt 解析优化提案')
    a = ap.parse_args()
    if a.repair_opt:
        repair_opt()
        return
    os.makedirs(RANK_DIR, exist_ok=True)
    log_path = os.path.join(RANK_DIR, 'run.log')
    _log(log_path, f'===== 排序开始（pool={a.pool}，模型 {a.model}）=====')

    cands = load_candidates(a.pool)
    _log(log_path, f'候选 {len(cands)} 个')
    by_key = {c['key']: c for c in cands}

    # P1 初评
    s1 = score_batches(cands, a.model, lambda m: _log(log_path, m), tag='p1')
    for k, v in s1.items():
        by_key[k]['score_p1'] = _num(v.get('total'))
    ordered = sorted(cands, key=lambda c: -c.get('score_p1', 0))
    short = ordered[:a.shortlist]
    core.save_json(os.path.join(RANK_DIR, 'p1_scores.json'),
                   [{'key': c['key'], 'title': c['title'], 'total': c.get('score_p1'),
                     'detail': s1.get(c['key'])} for c in ordered])
    _log(log_path, f'P1 完成，入围 {len(short)}')

    # P2 校准复评
    s2 = recalibrate(short, s1, a.model, lambda m: _log(log_path, m), tag='p2')
    for c in short:
        c['score_p2'] = _num((s2.get(c['key']) or {}).get('total'), c.get('score_p1', 0))
    short.sort(key=lambda c: -c['score_p2'])
    finals = short[:a.finalists]
    _log(log_path, f'P2 完成，终评入围 {len(finals)}')

    # 证据
    for c in finals:
        _log(log_path, f"  证据检索 {c['key']}")
        ev = gather_evidence(c, lambda m: _log(log_path, m))
        c['evidence'] = ev
        c['evidence_digest'] = _digest(ev)
        c['lit_max_sim'] = max([p.get('score', 0) for p in ev['literature']] or [0])
        c['news_hits'] = len(ev['news'])
        c['policy_hits'] = len(ev['policy'])
        c['feasibility'] = _feasibility(c)
    core.save_json(os.path.join(RANK_DIR, 'finalist_evidence.json'),
                   [{'key': c['key'], 'domain': c['domain_id'], 'title': c['title'],
                     'evidence': c['evidence'], 'digest': c['evidence_digest']} for c in finals])

    # P3 自我强化终评（最多 3 轮，名次稳定即停）
    prev_rank = {}
    final_scores, history = {}, []
    for it in range(3):
        fs = final_round(finals, prev_rank, a.model, lambda m: _log(log_path, m), f'p3_iter{it + 1}')
        ranks = {k: v.get('rank', 99) for k, v in fs.items()}
        rho = _spearman(prev_rank, ranks) if prev_rank else 0.0
        history.append({'iter': it + 1, 'n': len(fs), 'spearman': round(rho, 3)})
        _log(log_path, f'P3 第 {it + 1} 次：覆盖 {len(fs)}，与上次名次 Spearman={rho:.3f}')
        final_scores = fs
        if prev_rank and rho >= 0.9:
            break
        prev_rank = ranks

    # 综合分
    finals.sort(key=lambda c: -_num((final_scores.get(c['key']) or {}).get('total'), 0))
    max_s = max([_num((final_scores.get(c['key']) or {}).get('total')) for c in finals] + [1])
    for c in finals:
        f = final_scores.get(c['key']) or {}
        rev = _num(f.get('total')) / max_s
        novelty = max(0.0, 1 - c.get('lit_max_sim', 0))
        evid = min(1.0, (c.get('news_hits', 0) + 2 * c.get('policy_hits', 0)) / 12)
        c['composite'] = round(0.5 * rev + 0.2 * c.get('feasibility', 0.6) + 0.15 * novelty + 0.15 * evid, 4)
    finals.sort(key=lambda c: -c['composite'])

    top = finals[:a.top]
    ranking = [{'rank': i + 1, **{k: c.get(k) for k in
                ('key', 'domain_id', 'domain_name', 'title', 'abstract', 'composite',
                 'score_p1', 'score_p2', 'feasibility', 'lit_max_sim', 'news_hits', 'policy_hits')},
                'final': final_scores.get(c['key']),
                'evidence': c.get('evidence')} for i, c in enumerate(top)]
    core.save_json(os.path.join(RANK_DIR, 'top10_ranking.json'),
                   {'pool': a.pool, 'candidates': len(cands), 'history': history,
                    'weights': {'review': 0.5, 'feasibility': 0.2, 'novelty': 0.15, 'evidence': 0.15},
                    'ranking': ranking})
    _log(log_path, 'Top10：' + ', '.join(f"{r['rank']}.{r['domain_id']}#{r['key'].split('-')[-1]}({r['composite']})"
                                          for r in ranking))

    # P5 优化
    if not a.skip_opt:
        opt_dir = os.path.join(RANK_DIR, 'top10_opt')
        os.makedirs(opt_dir, exist_ok=True)
        for c in top:
            name = f"{c['key'].replace('/', '_')}"
            prefix = os.path.join(opt_dir, name)
            existing = prefix + '_opt.json'
            if os.path.exists(existing):
                c['optimized'] = core.load_json(existing)
                continue
            papers = '\n'.join(
                f"[{i + 1}] {p.get('title')} ({p.get('year')}, {p.get('journal')}, 相似度 {p.get('score')})\n    {(p.get('abstract') or '')[:280]}"
                for i, p in enumerate(c['evidence']['literature']))
            ev_txt = '\n'.join(
                f"- {n.get('date')}《{n.get('title')}》（{n.get('source')}）{(n.get('abstract') or '')[:150]}"
                for n in (c['evidence']['news'] + c['evidence']['policy'])[:10])
            user = OPT_USER.format(
                title=c['title'], abstract=c['abstract'][:1600],
                judge=json.dumps(final_scores.get(c['key'], {}), ensure_ascii=False)[:600],
                feas=c.get('feasibility_note', '未评估'), papers=papers, evidence=ev_txt)
            _log(log_path, f"  优化 {c['key']}")
            try:
                data = _ask(OPT_SYS, user, a.model, prefix, lambda m: _log(log_path, m),
                            temperature=0.7, max_tokens=10000)
                core.save_json(existing, data)
                c['optimized'] = data
            except Exception as e:
                _log(log_path, f"  优化失败 {c['key']}: {str(e)[:100]}")

    core.save_json(os.path.join(RANK_DIR, 'top10_final.json'),
                   [{'rank': i + 1, **{k: c.get(k) for k in
                    ('key', 'domain_id', 'domain_name', 'title', 'abstract', 'composite',
                     'feasibility', 'lit_max_sim', 'news_hits', 'policy_hits')},
                     'final': final_scores.get(c['key']),
                     'evidence': c.get('evidence'), 'optimized': c.get('optimized')}
                    for i, c in enumerate(top)])
    _write_report(top, final_scores, history, a)
    _log(log_path, f'===== 完成 → {RANK_DIR} =====')


def _feasibility(c):
    """取第5轮增强里的可行性分；没有则给中性值。"""
    rid, did, iid = c['key'].split('-')
    p = os.path.join(OUT_ROOT, rid, 'enriched', f'{did}_{iid}.json')
    d = core.load_json(p, None)
    if d and d.get('analysis'):
        sc = _num(d['analysis'].get('feasibility_score'), 6)
        c['feasibility_note'] = (f"{sc}/10；{d['analysis'].get('verdict', '')}；"
                                 f"{d['analysis'].get('coverage_note', '')[:120]}")
        return min(1.0, sc / 10.0)
    c['feasibility_note'] = '未做数据可行性评估（中性 0.6）'
    return 0.6


def _write_report(top, final_scores, history, a):
    lines = ['# 前10名构想排序分析（自我强化打分）', '',
             f'- 时间：{datetime.now():%Y-%m-%d %H:%M:%S}',
             f'- 候选池：{a.pool}｜终评轮次：{len(history)}｜名次稳定性：'
             + '、'.join(f"第{h['iter']}次 ρ={h['spearman']}" for h in history), '',
             '综合分 = 0.5×终评 + 0.2×数据可行性 + 0.15×文献新颖度 + 0.15×政策新闻证据强度', '',
             '| 排名 | 领域 | 构想 | 综合分 | 终评 | 可行性 | 文献最高相似度 | 政策/新闻 |',
             '|---|---|---|---|---|---|---|---|']
    for i, c in enumerate(top, 1):
        f = final_scores.get(c['key']) or {}
        lines.append(f"| {i} | {c['domain_id']} | {c['title'][:40]} | {c['composite']} | "
                     f"{f.get('total', '-')} | {c.get('feasibility', '-')} | {c.get('lit_max_sim', '-')} | "
                     f"{c.get('policy_hits', 0)}/{c.get('news_hits', 0)} |")
    lines.append('')
    for i, c in enumerate(top, 1):
        f = final_scores.get(c['key']) or {}
        o = c.get('optimized') or {}
        lines += [f"## {i}. {c['domain_id']} · {c['title']}", '',
                  f"**综合分**：{c['composite']}（终评 {f.get('total', '-')}，{f.get('verdict', '')}）",
                  f"**领域**：{c['domain_name']}", '',
                  f"**原摘要**：{c['abstract']}", '',
                  '**相似文献**：']
        for p in c['evidence']['literature'][:8]:
            lines.append(f"- {p.get('title')}（{p.get('year')}, {p.get('journal')}, 相似度 {p.get('score')}）")
        lines += ['', '**政策与新闻证据**：']
        for n in (c['evidence']['policy'] + c['evidence']['news'])[:6]:
            lines.append(f"- {n.get('date')}《{n.get('title')}》（{n.get('source')}）")
        if o:
            lines += ['', '### 优化后提案', '',
                      f"**中文题目**：{o.get('title_zh', '')}",
                      f"**英文题目**：{o.get('title_en', '')}", '',
                      f"**中文摘要**：{o.get('abstract_zh', '')}", '',
                      f"**识别策略**：{o.get('identification', '')}", '',
                      f"**数据**：{o.get('data', '')}", '',
                      '**假说**：']
            for h in o.get('hypotheses') or []:
                lines.append(f"- H{h.get('id', '?')}：{h.get('hypothesis', '')}｜检验：{h.get('test', '')}")
            lines += ['', f"**增量贡献**：{o.get('contribution', '')}", '',
                      f"**改动说明**：{o.get('change_log', '')}", '',
                      f"**预期分数**：{o.get('expected_score', '-')}", '']
    with open(os.path.join(RANK_DIR, 'top10_report.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


def repair_opt():
    """从已落盘的 _raw.txt 重新解析优化提案，并用名次归一化重建综合分与报告。"""
    import types
    rank_path = os.path.join(RANK_DIR, 'top10_ranking.json')
    final_path = os.path.join(RANK_DIR, 'top10_final.json')
    meta = core.load_json(rank_path, {}) or {}
    ranking = core.load_json(final_path, [])
    opt_dir = os.path.join(RANK_DIR, 'top10_opt')
    ok = 0
    for r in ranking:
        k = r['key']
        name = k.replace('/', '_')
        raw_p = os.path.join(opt_dir, name + '_raw.txt')
        opt_p = os.path.join(opt_dir, name + '_opt.json')
        if not r.get('optimized') and os.path.exists(raw_p):
            try:
                d = core.extract_json(open(raw_p, encoding='utf-8').read())
                core.save_json(opt_p, d)
                r['optimized'] = d
            except Exception as e:
                print('仍失败', k, str(e)[:80])
        elif r.get('optimized'):
            ok += 1

    # 名次归一化重算综合分（避免模型分数通胀影响权重）
    n = len(meta.get('ranking') or []) or len(ranking)
    stats = {}
    for i, it in enumerate(meta.get('ranking') or []):
        fr = _num((it.get('final') or {}).get('rank'), i + 1)
        rev = max(0.0, (n - fr + 1) / n)
        it['composite'] = round(0.5 * rev
                                + 0.2 * _num(it.get('feasibility'), 0.6)
                                + 0.15 * max(0.0, 1 - _num(it.get('lit_max_sim'), 0))
                                + 0.15 * min(1.0, (_num(it.get('news_hits')) + 2 * _num(it.get('policy_hits'))) / 12), 4)
        stats[it['key']] = it
    if meta.get('ranking'):
        meta['ranking'].sort(key=lambda x: -x['composite'])
        core.save_json(rank_path, meta)
    for r in ranking:
        s = stats.get(r['key']) or {}
        for f in ('feasibility', 'lit_max_sim', 'news_hits', 'policy_hits'):
            if f in s:
                r[f] = s[f]
        if s:
            r['composite'] = s['composite']
    ranking.sort(key=lambda x: -x['composite'])
    core.save_json(final_path, ranking)
    final_scores = {r['key']: r.get('final') or {} for r in ranking}
    _write_report(ranking, final_scores, meta.get('history', []),
                  types.SimpleNamespace(pool=meta.get('pool', 'winners')))
    print(f'报告已重建，含优化提案 {ok}/{len(ranking)}')


if __name__ == '__main__':
    main()
