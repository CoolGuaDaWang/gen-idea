# -*- coding: utf-8 -*-
"""
run.py —— 极简四阶段研究流水线（命令行，无前端）

  S1 生成研究构想  →  S2 七维评审取 TopK  →  S3 文献向量检索  →  S4 文献增强优化

用法：
  python build_index.py                     # 首次：建本地文献向量索引（只跑一次）
  python run.py --topic "你的研究主题" --n 10 --top 3
  python run.py --topic "..." --n 10 --top 3 --model deepseek/deepseek-flash   # 换更快模型

所有产出按 runs/<时间戳>/ 分阶段落盘：
  01_ideas.json 02_judge.json 03_retrieval.json 04_proposals.json 05_report.md run.log
"""
import argparse
import os
import time
from datetime import datetime

import core

# ------------------------------------------------------------------ 提示词
S1_SYS = ('你是经济学与金融学的顶刊主编，标准极苛刻。仅凭学识提出可落地、识别策略可信、'
          '且预期发现反直觉的实证研究构想。只输出 JSON，不要任何解释。')

S1_USER = '''研究主题：{topic}

提出 {n} 个全新的实证研究构想，彼此差异化（覆盖不同机制、摩擦与数据场景）。
每个构想须交代：研究问题 → 被解释变量 → 核心解释变量/数据（尽量用文本、高频、平台等非传统数据）
→ 识别策略（DID / 断点 / IV / 事件研究等）→ 预期反直觉发现 → 机制 → 政策含义。
摘要 150-250 词，英文，第一句就是反直觉钩子。

严格输出 JSON 数组：
[{{"id": 1, "title": "英文题目，15词以内", "abstract": "英文摘要"}}]
{avoid}'''

S2_SYS = ('你是顶刊评审委员会。按七个维度打分（合计100）：问题重要性15、反直觉与新意20、'
          '识别策略可信度20、数据可实现性15、机制清晰度10、政策含义10、尺度与视角10。'
          '只输出 JSON。')

S2_USER = '''请评审下面 {n} 个研究构想，选出最优的 {top} 个。

{ideas}

严格输出 JSON：
{{"top5": [{{"id": 1, "total": 88, "scores": {{"重要性": 13, "反直觉": 18, "识别": 18, "数据": 13, "机制": 9, "政策": 8, "尺度": 9}},
           "hook": "一句话说明反直觉钩子", "reason": "入选理由"}}]}}'''

S4_SYS = ('你是顶刊作者兼主编。请在保留原构想内核的前提下，用检索到的真实文献校准其定位，'
          '明确写出理论贡献指向哪篇文献。只输出 JSON。')

S4_USER = '''【原始构想】
题目：{title}
摘要：{abstract}

【评审意见】{judge}

【检索到的相关文献】
{papers}

请输出优化后的完整研究提案，严格 JSON：
{{"title_zh": "中文题目", "title_en": "英文题目",
  "abstract_zh": "中文摘要 300 字左右", "abstract_en": "英文摘要 200 词左右",
  "identification": "识别策略的具体写法",
  "data": "数据来源与新指标构造",
  "hypotheses": [{{"id": 1, "hypothesis": "可检验假说", "test": "检验方法",
                  "contribution": {{"target_theory": "对话的理论/文献", "authors": "作者", "year": 2020, "journal": "期刊"}}}}],
  "contribution": "相对文献的增量贡献（3 句以内）"}}'''


def _ts():
    return datetime.now().strftime('%H:%M:%S')


def _log(path, msg):
    line = f'[{_ts()}] {msg}'
    print(line, flush=True)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


# ------------------------------------------------------------------ 四个阶段
def stage1(topic, n, model, batch, log, model_kwargs):
    ideas, avoid, bid = [], [], 0
    while len(ideas) < n and bid < 8:
        k = min(batch, n - len(ideas))
        user = S1_USER.format(
            topic=topic, n=k,
            avoid=('\n【避免与以下已生成构想重复】\n' + '\n'.join(f'- {t}' for t in avoid)) if avoid else '')
        log(f'[S1] 批次 {bid + 1}：请求 {k} 个构想')
        data = core.chat_json(S1_SYS, user, model=model, temperature=1.0, **model_kwargs)
        if isinstance(data, dict):
            data = data.get('ideas') or data.get('data') or []
        for it in data:
            if isinstance(it, dict) and it.get('title') and it.get('abstract') and len(ideas) < n:
                it['id'] = len(ideas) + 1
                ideas.append({'id': it['id'], 'title': it['title'], 'abstract': it['abstract']})
                avoid.append(it['title'])
        bid += 1
    log(f'[S1] 完成，共 {len(ideas)} 个构想')
    return ideas


def stage2(ideas, top, model, model_kwargs):
    body = '\n\n'.join(f"#{i['id']} {i['title']}\n{i['abstract']}" for i in ideas)
    data = core.chat_json(S2_SYS, S2_USER.format(n=len(ideas), top=top, ideas=body),
                          model=model, temperature=0.2, **model_kwargs)
    tops = data.get('top5') if isinstance(data, dict) else data
    return (tops or [])[:top]


def stage3(idea, top_k):
    return core.search(f"{idea['title']}. {idea['abstract'][:800]}", top_k=top_k)


def stage4(idea, papers, judge, model, model_kwargs):
    ptext = '\n'.join(
        f"[{i + 1}] {p['title']} ({p['year']}, {p['journal']}, 相似度 {p['score']})\n    {p['abstract'][:350]}"
        for i, p in enumerate(papers))
    jtext = f"总分 {judge.get('total', '-')}；钩子：{judge.get('hook', '')}；理由：{judge.get('reason', '')}"
    return core.chat_json(S4_SYS, S4_USER.format(title=idea['title'], abstract=idea['abstract'],
                                                 judge=jtext, papers=ptext),
                          model=model, temperature=0.7, **model_kwargs)


# ------------------------------------------------------------------ 主流程
def main():
    ap = argparse.ArgumentParser(description='极简研究流水线（S1→S2→S3→S4）')
    ap.add_argument('--topic', required=False, help='研究主题')
    ap.add_argument('--resume', default=None, help='续跑：已有运行目录（读取 01_ideas/02_judge 后直接 S3/S4）')
    ap.add_argument('--n', type=int, default=10, help='生成构想数量')
    ap.add_argument('--top', type=int, default=3, help='进入优化的 TopK')
    ap.add_argument('--batch', type=int, default=5, help='S1 每批数量')
    ap.add_argument('--papers', type=int, default=8, help='每个构想检索文献数')
    ap.add_argument('--model', default=core.default_chat_model(), help='对话模型')
    ap.add_argument('--fast', action='store_true', help='改用更快的模型（config.chat_model_fast）')
    args = ap.parse_args()
    if args.fast:
        args.model = core.CFG['chat_model_fast']

    run = args.resume or os.path.join(core.RUN_DIR, datetime.now().strftime('%Y%m%d_%H%M%S'))
    os.makedirs(run, exist_ok=True)
    log_path = os.path.join(run, 'run.log')
    kw = {'max_tokens': 12000}

    if args.resume:
        _log(log_path, f'续跑：{run}')
        data = core.load_json(os.path.join(run, '01_ideas.json'), {'ideas': []})
        ideas = data.get('ideas', [])
        args.topic = args.topic or data.get('topic', '')
        tops = (core.load_json(os.path.join(run, '02_judge.json'), {'top': []}) or {}).get('top', [])
        if not ideas or not tops:
            _log(log_path, '缺少 01_ideas.json 或 02_judge.json，无法续跑')
            return
        _log(log_path, f'载入 {len(ideas)} 个构想 / {len(tops)} 个入围')
    else:
        _log(log_path, f'启动：{args.model}')
        _log(log_path, f'主题：{args.topic}')

        ideas = stage1(args.topic, args.n, args.model, args.batch, lambda m: _log(log_path, m), kw)
        if len(ideas) < 2:
            _log(log_path, '构想不足，退出')
            return
        core.save_json(os.path.join(run, '01_ideas.json'), {'topic': args.topic, 'ideas': ideas})

        _log(log_path, f'[S2] 评审 {len(ideas)} 个构想…')
        tops = stage2(ideas, args.top, args.model, kw)
        core.save_json(os.path.join(run, '02_judge.json'), {'top': tops})
        _log(log_path, '[S2] 入围：' + ', '.join(f"#{t.get('id')}({t.get('total', '-')})" for t in tops))

    by_id = {i['id']: i for i in ideas}
    proposals = []
    for rank, t in enumerate(tops, 1):
        idea = by_id.get(t.get('id')) or {'id': t.get('id'), 'title': t.get('title', ''),
                                          'abstract': t.get('abstract', '')}
        _log(log_path, f"[S3] #{idea['id']} 检索文献…")
        papers = stage3(idea, args.papers)
        core.save_json(os.path.join(run, f'03_retrieval_{rank}_{idea["id"]}.json'),
                       {'idea': idea, 'papers': papers})
        _log(log_path, f"[S4] #{idea['id']} 文献增强优化…")
        prop = stage4(idea, papers, t, args.model, kw)
        proposals.append({'rank': rank, 'idea_id': idea['id'], 'judge': t,
                          'papers': papers, 'proposal': prop})
        _log(log_path, f"[S4] #{idea['id']} → {str(prop.get('title_zh', ''))[:40]}")

    core.save_json(os.path.join(run, '04_proposals.json'), proposals)

    lines = [f'# 研究提案报告', '', f'- 时间：{datetime.now():%Y-%m-%d %H:%M:%S}',
             f'- 主题：{args.topic}', f'- 模型：{args.model}', '']
    for p in proposals:
        q = p['proposal']
        lines += [f"## Top{p['rank']} · 原构想 #{p['idea_id']}", '',
                  f"**中文题目**：{q.get('title_zh', '')}",
                  f"**英文题目**：{q.get('title_en', '')}", '',
                  f"**中文摘要**：{q.get('abstract_zh', '')}", '',
                  f"**识别策略**：{q.get('identification', '')}", '',
                  f"**数据**：{q.get('data', '')}", '']
        for h in q.get('hypotheses') or []:
            c = h.get('contribution') or {}
            lines += [f"- H{h.get('id', '?')}：{h.get('hypothesis', '')}",
                      f"  - 检验：{h.get('test', '')}",
                      f"  - 对话：{c.get('target_theory', '')}（{c.get('authors', '')} {c.get('year', '')} {c.get('journal', '')}）"]
        lines += [f"**增量贡献**：{q.get('contribution', '')}", '']
    with open(os.path.join(run, '05_report.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))

    _log(log_path, f'全部完成 → {run}')


if __name__ == '__main__':
    main()
