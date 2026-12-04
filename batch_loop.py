# -*- coding: utf-8 -*-
"""
batch_loop.py —— 十二领域 × 5 大轮次 批量生成研究想法（本地 Ollama）

流程：
  round_1 : 对 12 个领域的 domain_abstract 各生成 N 个构想 → 七维评审 → 取最高分
  round_2..5 : 以上一轮每个领域的最高分构想为输入，继续生成 N 个 → 评审 → 取最高分

所有过程文档（提示词、模型原始返回、解析结果、日志）逐领域落盘：
  批量十二领域/
    round_1/
      A_资产定价/00_input.json  01_gen_b1_prompt.json  01_gen_b1_raw.txt
                 01_ideas.json  02_judge_prompt.json  02_judge_raw.txt
                 02_judge.json  03_winner.json  run.log
      ...
      summary.json  round_report.md  round_winners.json
    round_2/ ... round_5/

用法：
  python batch_loop.py --rounds 5 --n 20 --top 3 --batch 5 --model gemma4:e4b
  断点续跑：已存在 01_ideas.json / 02_judge.json 的领域会跳过。
"""
import argparse
import json
import os
import re
import time
from datetime import datetime

import core
import run as R

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SEED_FILE = r'D:\华为家庭存储\文献分析\感兴趣的研究\研究想法库_12领域\十二领域代表想法.json'
OUT_ROOT = os.path.join(BASE_DIR, '批量十二领域')


def _safe(name, maxlen=28):
    s = re.sub(r'[\\/:*?"<>|\s]+', '_', str(name)).strip('_')
    return s[:maxlen] or 'x'


def _log(path, msg):
    line = f'[{datetime.now():%H:%M:%S}] {msg}'
    print(line, flush=True)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def load_domains():
    with open(SEED_FILE, encoding='utf-8') as f:
        return json.load(f)['domains']


def _ask_json(sys_prompt, user_prompt, model, out_prefix, log, temperature=0.9,
              max_tokens=8000, tries=3):
    """调用模型 + 保存提示词与原始返回 + 解析 JSON。"""
    core.save_json(out_prefix + '_prompt.json', {'system': sys_prompt, 'user': user_prompt})
    last = None
    for i in range(tries):
        t = time.time()
        raw = ''
        try:
            raw = core.chat([{'role': 'system', 'content': sys_prompt},
                             {'role': 'user', 'content': user_prompt}],
                            model=model, temperature=temperature, max_tokens=max_tokens)
            with open(out_prefix + '_raw.txt', 'w', encoding='utf-8') as f:
                f.write(raw)
            data = core.extract_json(raw)
            log(f'    OK {time.time() - t:.0f}s，{len(str(raw))} 字符')
            return data
        except Exception as e:
            last = e
            with open(out_prefix + f'_raw_fail{i + 1}.txt', 'w', encoding='utf-8') as f:
                f.write(f'[ERROR] {type(e).__name__}: {e}\n\n[RAW]\n{raw}')
            log(f'    失败 {type(e).__name__}: {str(e)[:100]}')
            time.sleep(2)
    raise RuntimeError(f'模型输出无法解析：{last}')


GEN_USER = R.S1_USER.replace(
    '严格输出 JSON 数组：',
    '严格要求：每个对象只允许有 id、title、abstract 三个字段；'
    '不要把研究问题、识别策略、机制、政策含义等拆成额外字段，全部写进 abstract；'
    '不要输出 markdown 代码围栏或任何解释文字。\n\n严格输出 JSON 数组：')


def gen_ideas(topic, n, batch, model, out_dir, log, max_tokens):
    """分批生成 n 个构想，返回列表。"""
    ideas, avoid = [], []
    for bid in range(1, 20):
        if len(ideas) >= n:
            break
        k = min(batch, n - len(ideas))
        avoid_txt = ('\n【避免与以下已生成构想重复】\n' +
                     '\n'.join(f'- {t}' for t in avoid)) if avoid else ''
        user = GEN_USER.format(topic=topic, n=k, avoid=avoid_txt)
        log(f'  [生成] 批次 {bid}：请求 {k} 个')
        try:
            data = _ask_json(R.S1_SYS, user, model,
                             os.path.join(out_dir, f'01_gen_b{bid}_{k}'),
                             log, temperature=1.0, max_tokens=max_tokens)
        except Exception as e:
            log(f'  批次 {bid} 放弃：{str(e)[:120]}')
            continue
        if isinstance(data, dict):
            data = data.get('ideas') or data.get('data') or []
        for it in data:
            if isinstance(it, dict) and it.get('title') and it.get('abstract') and len(ideas) < n:
                ideas.append({'id': len(ideas) + 1,
                              'title': str(it['title']).strip(),
                              'abstract': str(it['abstract']).strip()})
                avoid.append(ideas[-1]['title'])
    return ideas


def judge(ideas, top, model, out_dir, log, max_tokens):
    body = '\n\n'.join(f"#{i['id']} {i['title']}\n{i['abstract']}" for i in ideas)
    user = R.S2_USER.format(n=len(ideas), top=top, ideas=body)
    data = _ask_json(R.S2_SYS, user, model, os.path.join(out_dir, '02_judge'),
                     log, temperature=0.2, max_tokens=max_tokens)
    if isinstance(data, dict):
        tops = None
        for k in ('top5', 'top3', 'top', 'ranking', 'results', 'best', 'items'):
            if isinstance(data.get(k), list):
                tops = data[k]
                break
        if tops is None:
            lists = [v for v in data.values() if isinstance(v, list)]
            tops = lists[0] if lists else []
    else:
        tops = data
    cleaned = [t for t in (tops or []) if isinstance(t, dict) and t.get('id') is not None]
    return cleaned[:top]


def run_one(topic, out_dir, meta, args, log):
    """一个领域（或一个种子）跑完：生成 → 评审 → 保存最高分。"""
    os.makedirs(out_dir, exist_ok=True)
    log_path = os.path.join(out_dir, 'run.log')
    core.save_json(os.path.join(out_dir, '00_input.json'),
                   {'meta': meta, 'topic': topic,
                    'model': args.model, 'n': args.n, 'top': args.top,
                    'started_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S')})

    ideas_path = os.path.join(out_dir, '01_ideas.json')
    if os.path.exists(ideas_path):
        ideas = core.load_json(ideas_path)['ideas']
        _log(log_path, f'[S1] 已有 {len(ideas)} 个构想，跳过生成')
    else:
        ideas = gen_ideas(topic, args.n, args.batch, args.model, out_dir,
                          lambda m: _log(log_path, m), args.max_tokens)
        core.save_json(ideas_path, {'topic': topic, 'ideas': ideas})
        _log(log_path, f'[S1] 完成，共 {len(ideas)} 个构想')

    if len(ideas) < 2:
        _log(log_path, '[!] 构想不足，跳过评审')
        return None

    judge_path = os.path.join(out_dir, '02_judge.json')
    cached = core.load_json(judge_path, {}) if os.path.exists(judge_path) else {}
    if cached.get('top'):
        tops = cached['top']
        _log(log_path, '[S2] 已有评审结果，跳过')
    else:
        _log(log_path, f'[S2] 评审 {len(ideas)} 个构想')
        tops = judge(ideas, args.top, args.model, out_dir,
                     lambda m: _log(log_path, m), args.max_tokens)
        core.save_json(judge_path, {'top': tops})
        _log(log_path, '[S2] 入围：' +
             ', '.join(f"#{t.get('id')}({t.get('total', '-')})" for t in tops))

    by_id = {i['id']: i for i in ideas}
    winner = None
    if tops:
        best = max(tops, key=lambda t: float(t.get('total') or 0))
        winner = dict(by_id.get(best.get('id')) or {}, **{'judge': best})
        winner['domain_id'] = meta.get('domain_id')
        winner['domain'] = meta.get('domain_id')
        winner['domain_name'] = meta.get('domain_name')
        core.save_json(os.path.join(out_dir, '03_winner.json'), winner)
        _log(log_path, f"[结果] 最高分 #{winner.get('id')} "
                       f"({best.get('total')}) {winner.get('title', '')[:50]}")
    return winner


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rounds', type=int, default=5)
    ap.add_argument('--n', type=int, default=20, help='每个领域每轮生成数量')
    ap.add_argument('--top', type=int, default=3, help='每轮进入 TopK')
    ap.add_argument('--batch', type=int, default=5, help='每批生成数量')
    ap.add_argument('--model', default='gemma4:e4b')
    ap.add_argument('--max-tokens', type=int, default=8000)
    ap.add_argument('--start-round', type=int, default=1)
    ap.add_argument('--enrich', action='store_true', help='每轮结束后追加数据/现实增强环节')
    ap.add_argument('--enrich-scope', choices=['winners', 'all'], default='winners')
    args = ap.parse_args()

    domains = load_domains()
    print(f'领域数 {len(domains)}，轮次 {args.rounds}，每轮每领域 {args.n} 个构想')

    prev_winners = None
    for rd in range(1, args.rounds + 1):
        if rd < args.start_round:
            prev_winners = core.load_json(
                os.path.join(OUT_ROOT, f'round_{rd}', 'round_winners.json'))
            continue
        rd_dir = os.path.join(OUT_ROOT, f'round_{rd}')
        os.makedirs(rd_dir, exist_ok=True)
        rd_log = os.path.join(rd_dir, 'run.log')
        _log(rd_log, f'===== 第 {rd} 轮开始（模型 {args.model}，每领域 {args.n} 个）=====')
        winners = []

        if rd == 1:
            for d in domains:
                meta = {'domain_id': d['id'], 'domain_name': d['name'],
                        'round': 1, 'core_question': d.get('core_question', '')}
                topic = (f"领域：{d['name']}\n核心问题：{d.get('core_question', '')}\n"
                         f"领域摘要：{d['domain_abstract']}")
                out_dir = os.path.join(rd_dir, f"{d['id']}_{_safe(d['name'])}")
                _log(rd_log, f"[{d['id']}] {d['name']}")
                try:
                    w = run_one(topic, out_dir, meta, args, rd_log)
                except Exception as e:
                    _log(rd_log, f"[{d['id']}] 失败跳过：{str(e)[:150]}")
                    w = None
                if w:
                    winners.append(w)
                _log(rd_log, f'[{d["id"]}] 完成，累计 {len(winners)}/{len(domains)}')
        else:
            for w0 in prev_winners or []:
                did = w0.get('domain_id') or w0.get('domain')
                dname = w0.get('domain_name') or ''
                meta = {'domain_id': did,
                        'domain_name': dname, 'round': rd,
                        'seed_idea_id': w0.get('id'),
                        'seed_title': w0.get('title', '')}
                topic = (f"领域：{dname}\n"
                         f"上一轮最优构想：{w0.get('title', '')}\n"
                         f"摘要：{w0.get('abstract', '')}\n\n"
                         f"请在此基础上深化与拓展，提出新的、可检验的实证构想，"
                         f"不得重复原构想的识别策略与结论。")
                out_dir = os.path.join(rd_dir, f"{did}_{_safe(dname)}")
                _log(rd_log, f"[{did}] 第 {rd} 轮种子：{w0.get('title', '')[:40]}")
                try:
                    w = run_one(topic, out_dir, meta, args, rd_log)
                except Exception as e:
                    _log(rd_log, f"[{did}] 失败跳过：{str(e)[:150]}")
                    w = None
                if w:
                    winners.append(w)

        core.save_json(os.path.join(rd_dir, 'round_winners.json'), winners)
        _write_report(rd_dir, rd, winners)
        if args.enrich:
            import enrich
            _log(rd_log, f'===== 第 {rd} 轮增强（CNRDS 数据 + 现实新闻）=====')
            try:
                enrich.run(rd_dir, enrich.load_round(rd_dir), args.enrich_scope,
                           args.top, args.model, 4000)
            except Exception as e:
                _log(rd_log, f'增强环节失败：{str(e)[:150]}')
        _log(rd_log, f'===== 第 {rd} 轮完成，{len(winners)} 个领域产出 =====')
        prev_winners = winners

    print('全部轮次完成 →', OUT_ROOT)


def _write_report(rd_dir, rd, winners):
    lines = [f'# 第 {rd} 轮 · 十二领域最优构想汇总', '',
             f'- 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}',
             f'- 领域数：{len(winners)}', '']
    for w in winners:
        j = w.get('judge') or {}
        lines += [f"## {w.get('domain_id')} · {w.get('domain_name')}", '',
                  f"**总分**：{j.get('total', '-')}",
                  f"**题目**：{w.get('title', '')}", '',
                  f"**摘要**：{w.get('abstract', '')}", '',
                  f"**钩子**：{j.get('hook', '')}", '',
                  f"**入选理由**：{j.get('reason', '')}", '']
    with open(os.path.join(rd_dir, 'round_report.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    core.save_json(os.path.join(rd_dir, 'summary.json'),
                   [{'domain_id': w.get('domain_id'), 'domain_name': w.get('domain_name'),
                     'total': (w.get('judge') or {}).get('total'),
                     'title': w.get('title'), 'abstract': w.get('abstract'),
                     'judge': w.get('judge')} for w in winners])


if __name__ == '__main__':
    main()
