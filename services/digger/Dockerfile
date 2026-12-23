# One image, two roles: `python -m digger run` (the download server) and
# `python -m digger import` (next to Muse: S3 inbox -> Mono).
FROM python:3.12-slim

WORKDIR /app
COPY services/digger/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY services/digger/digger ./digger

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin muse && mkdir -p /state /downloads /work && chown 10001 /state /downloads /work
USER 10001

CMD ["python", "-m", "digger", "run"]
