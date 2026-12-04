# -*- coding: utf-8 -*-
"""
selftest.py —— 30 秒自检：模型通道 / JSON 解析 / 嵌入 / 本地检索是否都通

用法：python selftest.py
"""
import time

import core

print('1) 对话模型：', core.CFG['chat_model'])
t = time.time()
print('   →', core.chat([{'role': 'user', 'content': '用一句中文说明什么是叙事经济学'}],
                        max_tokens=2000)[:120], f'({time.time() - t:.1f}s)')

print('2) JSON 输出：')
t = time.time()
print('   →', core.chat_json('只输出JSON', '输出JSON数组：[{"id":1,"title":"x","abstract":"y"}]',
                            max_tokens=2000), f'({time.time() - t:.1f}s)')

print('3) 嵌入模型：', core.CFG['embed_model'])
t = time.time()
v = core.embed(['分析师报告叙事经济学', 'narrative economics of analyst reports'])
print(f'   → shape={v.shape} cos={float(v[0] @ v[1]):.3f} ({time.time() - t:.1f}s)')

print('4) 本地文献检索：')
rows, _ = core.load_index()
print(f'   → 索引 {len(rows)} 篇')
for p in core.search('analyst report narrative and stock returns', top_k=3):
    print(f'     [{p["score"]:.3f}] {p["year"]} {p["title"][:80]} | {p["journal"][:40]}')

print('\n全部通过。')
