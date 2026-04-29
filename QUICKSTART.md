# MUN 混合神经符号评阅引擎 — 快速上手指南

> **适用**: 教师 / 初次使用者 | **版本**: v3.0

---

## 一、安装与启动

### 1.1 环境要求

- Python 3.12+
- Windows / macOS / Linux
- DashScope API Key（阿里云灵积平台）

### 1.2 安装步骤

```bash
# 1. 克隆或解压项目到本地
cd mun-allocator

# 2. 创建虚拟环境
python -m venv venv

# 3. 激活虚拟环境
# Windows:
venv\Scripts\activate
# macOS/Linux:
source venv/bin/activate

# 4. 安装依赖
pip install -r requirements.txt

# 5. 配置 API Key
# 编辑 config/.env，填入你的 DashScope API Key:
# DASHSCOPE_API_KEY=sk-your-key-here
```

### 1.3 启动系统

```bash
# 启动 API 服务器
cd src
python -m uvicorn api_server:app --host 127.0.0.1 --port 8000 --reload

# 浏览器打开:
# http://127.0.0.1:8000
```

### 1.4 Streamlit 界面（可选）

```bash
# 评分标准编译器
streamlit run streamlit_app/phase0_rubric.py

# 人工审核面板
streamlit run streamlit_app/phase5_review.py
```

---

## 二、使用流程（5 步）

### Step 1: 试卷导入与评分标准编译

1. 打开浏览器 `http://127.0.0.1:8000`
2. 进入「试卷导入」页面
3. 上传教师空白试卷（.docx）→ 系统自动提取所有题目
4. 对每道题，输入自然语言评分标准 → 点击「编译Rubric」
5. 系统自动为每道题编译结构化评分标准（题型、评分点、逻辑实体）
6. 确认所有题目编译完成后，点击「下一步」

**支持的文件格式**:
- 空白试卷: .docx（含题目文本和标准答案）
- 评分标准: 自然语言中文输入

### Step 2: 席位配置

1. 进入「席位分配」配置页面
2. 通过 +/- 按钮增减各国家席位
3. 或通过「导入」按钮加载 `config/seats.json`
4. 可输入特殊规则（自然语言，LLM自动编译）

### Step 3: 批阅试卷

1. 进入「试卷批阅」页面
2. 上传学生答卷 ZIP 包（内含多个 .docx 文件，每个文件名代表学生姓名）
3. 可选：上传背景指南 PDF
4. 点击「提交批阅任务」
5. 系统自动：
   - 并行批阅所有题目（最多 6 题同时进行）
   - 合并每题得分 → 计算加权总分
   - 生成中文自然语言评语
6. 等待完成后，审核被标记的试卷（如有）
   - 查看自然语言批阅总结
   - 查看图尔敏论证结构或命题覆盖详情
   - 必要时调整分数
7. 确认后点击「下一环节」

**ZIP 包要求**:
- 文件名格式: `学生姓名.docx`（如 `张三.docx`）
- 文件内容: 学生的完整答卷文本
- 不支持 .doc 格式（仅 .docx）

### Step 4: 代表导入

1. 进入「代表导入」页面
2. 方式一: 从批阅任务自动导入（选择已完成的任务）
3. 方式二: 上传 CSV（姓名、年级、性别、志愿、捆绑双代）
4. 方式三: 手动录入
5. CSV 导入支持:
   - 自动检测编码（UTF-8 / GBK）
   - 表头自动匹配（中文/英文别名均可）
6. 确认代表数据后点击「下一环节」

**CSV 格式示例**:
```csv
姓名,年级,性别,第一志愿,第二志愿,第三志愿,绑定双代
张三,高一,男,中国,美国,俄罗斯,
李四,高二,女,美国,中国,,张三
```

### Step 5: 席位分配

1. 进入「席位分配」页面
2. 配置分配规则（可独立开关）:
   - 双代优先
   - 分数优先
   - 随机分配
3. 可选：输入特殊规则 → 点击「编译」
4. 点击「执行分配」
5. 查看分配结果:
   - 代表分配表（含每题得分列）
   - 点击分数 → 查看详细批阅结果（自然语言 + 论证结构）
   - 未分配/掉档代表的处理

---

## 三、可配置项一览

所有配置位于 `config/settings.json`。

### 3.1 API 与模型

| 配置项 | 路径 | 默认值 | 说明 |
|---|---|---|---|
| LLM 提供商 | `api.provider` | dashscope | 阿里云 DashScope |
| API Base URL | `api.base_url` | dashscope.aliyuncs.com/compatible-mode/v1 | OpenAI 兼容接口 |
| LLM 模型 | `models.llm` | qwen3.6-plus | 批改使用的语言模型 |
| Embedding 模型 | `models.embedding` | text-embedding-v4 | FAISS 向量化模型 |
| API Key | `config/.env` → `DASHSCOPE_API_KEY` | — | 密钥存储文件 |

### 3.2 服务器

| 配置项 | 路径 | 默认值 | 说明 |
|---|---|---|---|
| 监听地址 | `server.host` | 127.0.0.1 | 仅本地访问 |
| 端口 | `server.port` | 8000 | HTTP 端口 |
| 最大上传 | `server.max_upload_size_mb` | 100 | MB |

### 3.3 批处理

| 配置项 | 路径 | 默认值 | 说明 |
|---|---|---|---|
| 学生试卷目录 | `batch.default_papers_dir` | data/inputs | .docx 存放路径 |
| 结果输出目录 | `batch.default_output_dir` | outputs/batch_results | JSON 结果路径 |
| 并发上限 | `batch.max_workers` | 4 | 每题的并行批改进程数 |
| 默认单席位容量 | `batch.default_seat_count` | 2 | 每个国家的默认席位 |

### 3.4 评分参数

| 配置项 | 路径 | 默认值 | 说明 |
|---|---|---|---|
| 基础分 | `scoring.base_score` | 75.0 | STANCE 题型基础分 |
| 分数下限 | `scoring.score_floor` | 45.0 | 最低分 |
| 分数上限 | `scoring.score_ceiling` | 98.0 | 最高分 |
| 覆盖权重 | `scoring.coverage_weights` | FULL=1.0, PARTIAL=0.5, MISSING=0.0 | MATERIAL 命题覆盖权重 |
| 连贯性乘数 | `scoring.coherence_multipliers` | STRONG=1.10, MINOR=0.95, FRAGMENTED=0.80 | 逻辑连贯性调整 |
| 修辞乘数 | `scoring.rhetoric_multipliers` | FORMAL=1.08, ADEQUATE=1.00, COLLOQUIAL=0.88 | 修辞正式度调整 |
| 外部知识加分 | `scoring.external_knowledge_bonus_per` | 2.0 (上限3项) | 引用课外知识 |
| 法律引用加分 | `scoring.legal_citation_bonus_per` | 2.5 (上限4项) | 引用法律条文 |
| NLI矛盾扣分 | `scoring.nli_contradiction_penalty` | -15.0 | 立场矛盾处罚 |

### 3.5 分数校准

| 配置项 | 路径 | 默认值 | 说明 |
|---|---|---|---|
| 阈值 | `scoring.calibration.thresholds` | [0.15, 0.50, 0.80, 1.00] | 分数段划分阈值 |
| 分数段 | `scoring.calibration.score_ranges` | [88-98], [78-87], [68-77], [50-67] | 各段对应分数 |
| 矛盾上限 | `scoring.calibration.contradiction_cap` | 62 | NLI矛盾时的最高分 |
| 优秀下限 | `scoring.calibration.excellence_floor` | 88 | 优秀线 |

### 3.6 RAG 参数

| 配置项 | 路径 | 默认值 | 说明 |
|---|---|---|---|
| 文本块大小 | `scoring.rag.chunk_size` | 800 | FAISS 文本分块 |
| 重叠大小 | `scoring.rag.chunk_overlap` | 200 | 分块重叠 |
| 检索 Top-K | `scoring.rag.retrieval_top_k` | 5 | 相似文本检索数量 |

### 3.7 LLM 提取参数

| 配置项 | 路径 | 默认值 | 说明 |
|---|---|---|---|
| 温度 | `scoring.extraction.temperature` | 0.1 | 提取 LLM 温度（低=更确定性） |
| 种子 | `scoring.extraction.seed` | 42 | 随机种子 |
| 最大重试 | `scoring.extraction.max_retries` | 2 | LLM 调用失败重试次数 |

---

## 四、配置文件位置汇总

```
config/
├── .env                       # ← API Key (编辑此文件配置密钥)
├── settings.json              # ← 所有系统参数 (编辑此文件调整评分/并发/模型)
├── seats.json                 # ← 席位配置 (默认17个国家各2席)
├── seat_aliases.json          # ← 国家别名 (目前为空，可添加如"USA"→"美利坚合众国")
├── structured_answers.json    # ← 标准答案库 (17个国家的Q1标准答案)
└── 标准答案.md                 # ← 旧版答案文档 (v2遗留)
```

---

## 五、常见问题

**Q: 启动报错 "ModuleNotFoundError: No module named 'xxx'"**  
A: 确保已激活虚拟环境并运行 `pip install -r requirements.txt`

**Q: 批阅任务一直显示"处理中"**  
A: 检查 `config/.env` 中的 API Key 是否正确；检查网络是否能访问 `dashscope.aliyuncs.com`

**Q: CSV 导入后姓名显示乱码**  
A: 系统支持 UTF-8 和 GBK 自动检测。如仍有问题，请将 CSV 另存为 UTF-8 编码

**Q: 席位分配结果不满意**  
A: 可在席位分配页面调整规则开关、添加特殊规则，或使用「重新分配」按钮

**Q: 如何更换 LLM 模型？**  
A: 编辑 `config/settings.json` → `models.llm` 字段；也可更换 `api.base_url` 指向其他 OpenAI 兼容服务

**Q: 系统支持多少道题同时批阅？**  
A: 最多 6 道题并行批阅（在 `api_server.py` 中 `MAX_QUESTION_WORKERS = 6`）；每题内学生试卷并发数由 `batch.max_workers` 控制（默认 4）
