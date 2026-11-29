# 课堂笔记生成器运行镜像：Python 3.11 + 开源中文黑体（页眉/页码）+ 内置 Yozai 手写体
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

# 安装页眉与页码用的中文无衬线字体（文泉驿正黑）及系统时区数据
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-wqy-zenhei tzdata \
    && rm -rf /var/lib/apt/lists/*

# 使用与宿主机 ubuntu 一致的 UID/GID 1000，确保挂载 ./data 目录权限一致
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --home-dir /app --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=1000:1000 app ./app
COPY --chown=1000:1000 tools ./tools
RUN mkdir -p /app/data/jobs && chown -R 1000:1000 /app/data

USER 1000:1000
EXPOSE 8787

# 单 worker 运行：任务表与登录限流计数保存在进程内存，避免多进程状态分裂
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8787", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips=*"]
