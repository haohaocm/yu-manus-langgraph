# S1-T3 SANDBOX：预构建非特权隔离执行镜像（运行期默认 --network=none）
# 构建命令示例：docker build -f docker/sandbox.Dockerfile -t yu-manus-sandbox:latest .

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 依赖在镜像构建阶段预安装，运行阶段彻底断网（--network=none）即可执行 pytest 等校验
RUN pip install --no-cache-dir pytest

# 创建非特权运行用户（UID/GID 65532，与 Settings.sandbox_user 默认值对齐）
RUN groupadd --gid 65532 sandbox \
    && useradd --uid 65532 --gid 65532 --create-home --home-dir /home/sandbox --shell /bin/sh sandbox \
    && mkdir -p /workspace \
    && chown -R 65532:65532 /workspace /home/sandbox

WORKDIR /workspace
USER 65532:65532
