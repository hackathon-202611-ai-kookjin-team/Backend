# 넘겨줘 백엔드 — 한 프로세스(워커 1개)로 띄운다. 인수인계마다의 잠금·읽어 주기 보관을 프로세스가 들고 있어서 워커를 늘리면 안 된다.
FROM python:3.12-slim-bookworm

# 한글·워드·발표 파일을 PDF로 바꾸는 LibreOffice와 한글 글꼴, 상태 확인용 curl
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libreoffice-writer libreoffice-impress libreoffice-calc \
      fonts-nanum fonts-noto-cjk curl \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY app ./app

# 인수인계·올린 문서·녹음·쪽 그림·읽어 준 소리와 AI 사용량 기록은 볼륨(/data)에 둔다
ENV NEOMGYEOJWO_DATA_DIR=/data/store \
    NEOMGYEOJWO_USAGE_LEDGER_PATH=/data/usage/ledger.jsonl \
    HOME=/tmp
RUN mkdir -p /data && useradd --system --uid 10001 neomgyeojwo && chown -R neomgyeojwo /data
USER neomgyeojwo
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
