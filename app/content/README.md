# 课程内容目录说明（未随仓库上传）

本目录用于存放课程章节元数据/内置回退稿（`ch00.json`–`ch17.json`）以及由课程课件提取的纯文本（`ppt/ch00.txt`–`ppt/ch17.txt`）。

> **说明**：本项目原始适配 **《习近平新时代中国特色社会主义思想概论》** 课程。为尊重版权与资料边界，**本公开仓库仅包含项目代码与排版引擎，未上传任何课程课件、教案、教学大纲、提取文本或内置章节稿**（已在根目录 `.gitignore` 中排除）。

## 本地运行前如何准备数据

1. **章节结构文件（必需）**：按 `sample_chapter.json` 的字段格式，在 `app/content/` 下准备各讲 JSON 文件（命名匹配 `ch*.json`，例如 `ch00.json`、`ch01.json` … `ch17.json`）。
   - `order` 决定页序，`id`（如 `ch00`）用于匹配对应的 `ppt/<id>.txt`。
   - `sections` / `lead` / `keys` / `flow` / `takeaway` 用于未配置大模型或单页异常时的兜底排版。
2. **课件纯文本（AI 模式必需）**：将每讲课件正文提取为 UTF-8 纯文本，放入 `app/content/ppt/<id>.txt`（例如 `app/content/ppt/ch00.txt`）。
   - 编辑智能体在 AI 模式下会读取对应 `ppt/<id>.txt` 作为提炼依据；若该文件缺失，仍可运行但缺少原文约束。
3. **验证加载**：文件就位后可执行：
   ```bash
   python -c "from app.content_store import chapter_metas; print(len(chapter_metas()))"
   ```
   返回实际讲次数量即表示加载成功。
