# Research Idea Pipeline

面向经济学 / 金融学的自动化研究构想生产流水线：**领域种子 → 构想生成 → 评审 → 数据与现实锚定 → 文献对话 → 自我强化排序 → 提案优化**。全部在本地模型上运行，无前端、无外部数据库依赖。

## 流程

```
十二领域代表想法.json
  │  domain_abstract + core_question
  ▼
S1 生成  每领域 20 个构想（分批 5 个 + 避免重复清单）
  ▼
S2 评审  七维打分（重要性15 / 反直觉20 / 识别20 / 数据15 / 机制10 / 政策10 / 尺度10）
  ▼  取最高分作为下一轮种子，循环 5 轮
S2.5 数据与现实锚定（enrich）
  │  CNRDS 数据字典检索 → 可用表与字段、可构造变量、覆盖缺口
  │  人民网经济科技新闻检索 → 现实问题、政策依据
  ▼
S3 文献检索  本地 1200 篇语料向量检索（bge-m3，余弦相似度）
  ▼
S4 提案优化  文献 + 证据 + 数据可行性 → 中英文完整提案
  ▼
排序  自我强化打分（初评 → 校准复评 → 带证据终评，名次 Spearman 收敛）
  │  综合分 = 0.5×终评分位 + 0.2×数据可行性 + 0.15×文献新颖度 + 0.15×证据强度
  ▼
前 10 名：相似文献 + 政策/新闻证据 + 优化提案
```

## 目录

```
core.py          模型调用 / JSON 稳健解析 / 嵌入 / 本地存储 / 向量检索
knowledge.py     CNRDS 数据字典 + 新闻知识库的构建与检索
enrich.py        数据可行性与现实问题锚定
rank.py          自我强化打分 + 前10排序 + 证据 + 优化
batch_loop.py    12 领域 × 5 轮批量生产
run.py           单主题四阶段流水线（S1→S4）
build_index.py   文献向量索引构建
selftest.py      环境自检
data/            文献语料与两个知识库（向量文件需本地重建）
results/         五轮产出、排序与优化结果
```

## 数据

| 数据 | 位置 | 说明 |
|---|---|---|
| 文献语料 | `data/corpus.jsonl` | 1200 篇 2019 年后高被引文献摘要，用于 S3 检索 |
| CNRDS 数据字典 | `data/kb/cnrds.jsonl` | 7,776 个表项：表号、表名、目录、字段清单 |
| 经济科技新闻 | `data/kb/news.jsonl` | 9,678 条人民网经济/科技报道：日期、标题、来源、摘要、链接 |
| 领域种子 | 需自备 | 12 个领域的 `domain_abstract`，格式见 `batch_loop.py` |

向量索引（`.npy`）体积大且可重建，未纳入仓库：

```bash
python build_index.py --limit 1200 --year-min 2019   # 文献索引
python knowledge.py build                              # CNRDS + 新闻索引
```

重建 CNRDS 库需要本地提供 `data/CNRDS全库数据表与字段说明.md`；
重建新闻库需要本地提供 `汇总_全部.csv`，路径在 `knowledge.py` 顶部配置。

## 使用

```bash
pip install -r requirements.txt

# 1. 自检（对话 / JSON / 嵌入 / 检索）
python selftest.py

# 2. 单主题四阶段
python run.py --topic "分析师叙事与投资者情绪" --n 20 --top 3

# 3. 12 领域 × 5 轮批量
python batch_loop.py --rounds 5 --n 20 --top 3 --batch 5 --model gemma4:e4b

# 4. 数据与现实锚定
python enrich.py --round-dir 批量十二领域/round_5 --scope winners

# 5. 自我强化排序 + 前10证据 + 优化
python rank.py --pool winners --shortlist 24 --finalists 12 --top 10
```

## 模型配置

复制 `config.example.json` 为 `config.json`，填入自己的 Key。支持两种通道：

- `chat_provider = "ollama"`：本地 Ollama（`/api/chat`、`/api/embed`）
- `chat_provider = "openai"`：任意 OpenAI 兼容网关（`/chat/completions`）

网关模型 ID 会轮换，配置里只写稳定关键词（如 `Qwen3.8-27B`），运行时自动从 `/v1/models` 解析。

## 结果

- `results/round_N/`：每轮 240 个构想、12 个领域冠军、可读报告
- `results/ranking/top10_report.md`：前 10 名排序、相似文献、政策/新闻证据、优化提案

## 说明

- 生成内容由模型产出，仅用于选题探索，需人工核验数据可得性与识别策略。
- 仓库不含任何 API Key；新闻与文献摘要仅用于本地检索演示。
