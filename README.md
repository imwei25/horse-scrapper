# Tellgen LitPusher · 文献检索 · 影响力筛选 · LLM翻译 · 一键推送企微

关键词检索文献 → 自动筛选**今年**发表的 → 按**影响力因子**过滤 → 可用 **LLM 翻译摘要** → 网页勾选 → 一键推送到企业微信群。

- 检索方式参考 `scientific-discover` 的 literature-review 技能（数据源 Europe PMC / PubMed）。
- 影响力因子参考 `scientific-discover` **main 分支** 的 `impactfactor.py`：用 OpenAlex 近2年篇均被引，免费、无需 key、规避 Clarivate 官方 IF 版权。
- 企微推送方式参考 `spiderly` 的 `dispatch/notify.py`（群机器人 webhook）。
- 翻译走 **OpenAI 格式接口**（base_url / api_key / model 可配置，兼容 OpenAI / DeepSeek / 本地 vLLM 等）。
- **纯 Python 标准库，无需 pip 安装任何第三方依赖**，装了 Python 3 即可运行。

## 安装与启动

**Windows（双击即可）**
1. 双击 `install.bat` —— 自动找到本机 Python 3，在项目内创建 `.venv` 虚拟环境。
2. 双击 `start.bat` —— 用 `.venv` 启动服务，浏览器自动打开 `http://127.0.0.1:8760`。
   （首次若忘了先装，`start.bat` 会自动调用 `install.bat`。）

> 找不到 Python？到 https://www.python.org/downloads/ 安装时勾选 **Add to PATH**；
> 或从 **Anaconda Prompt** 里运行 `install.bat`。

**Linux / macOS**
```bash
./install.sh    # 创建 .venv
./start.sh      # 启动
```

## 配置

编辑 `config.json`（也可运行后在网页「⚙️ 接口配置」里临时填，页面填的优先）：
- `wecom_webhook`：企微群 → 设置 → 群机器人 → 添加 → 复制 Webhook 地址。
- `llm`：翻译用的 OpenAI 格式接口 `base_url` / `api_key` / `model`。

## 用法

输入关键词、设「最低影响力因子」→ 检索 → 需要时点「🌐 翻译全部摘要」→ 勾选 → 「📤 推送勾选到企微群」。

- **最低影响力因子**：填 0 = 不筛选；填 >0 只保留达到阈值的期刊。可勾选「保留未知影响力的期刊」（很多刊 OpenAlex 无数据时不至于被全部筛掉）。
- **LLM 翻译**：整页「翻译全部摘要」或每条单独「翻译此摘要」，译文显示在摘要下方；推送时若有译文则优先推中文。
- 结果按**被引数**从高到低排序。

## 文件

| 文件 | 作用 |
|---|---|
| `install.bat` / `install.sh` | 一键安装：创建本地 `.venv` |
| `start.bat` / `start.sh` | 一键启动服务 |
| `server.py` | 本地服务（静态页 + /api/search + /api/translate + /api/push） |
| `lit.py` | 检索 + 影响力富集 + LLM 翻译 + 企微推送，可单独跑：`python lit.py "关键词"` |
| `index.html` | 前端页面 |
| `config.json` | webhook 与 LLM key（不要外发，已在 .gitignore） |
| `requirements.txt` | 第三方依赖清单（当前为空，本项目仅用标准库） |

## 说明

- 「今年」按运行当天的年份动态计算。年初命中可能较少，可放宽关键词或调低影响力阈值。
- 影响力因子=OpenAlex `2yr_mean_citedness`（近2年篇均被引），与 Clarivate 官方 IF 口径不同、数值偏低，仅供**相对排序/粗筛**。
- 检索式支持 Europe PMC 语法：`"heart failure" AND SGLT2`、`AUTH:"Zhang"` 等。
- 企微 markdown 单条有长度上限，超长会自动分片多条发送。
