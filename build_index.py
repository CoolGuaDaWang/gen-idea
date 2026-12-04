# -*- coding: utf-8 -*-
"""
build_index.py —— 构建本地文献向量索引（只跑一次）

从 config.json 的 corpus_csv 读取文献，按年份过滤后取前 corpus_limit 篇，
调用 Qwen3-Embedding-0.6B 生成 1024 维向量，缓存到：
  data/corpus.jsonl   文献元数据
  data/emb.npy        归一化向量矩阵

用法：
  python build_index.py            # 增量：已有缓存则跳过
  python build_index.py --force    # 强制重建
  python build_index.py --limit 5000
"""
import argparse

import core

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--year-min', type=int, default=None)
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()
    n = core.build_index(limit=a.limit, year_min=a.year_min, force=a.force)
    print(f'索引就绪：{n} 篇')
