FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 analytics && useradd -r -u 10001 -g analytics analytics \
    && install -o analytics -g analytics -d /data /run/analytics \
    && printf '#!/bin/sh\nexec python -m analytics "$@"\n' > /usr/local/bin/analytics \
    && chmod 755 /usr/local/bin/analytics
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && pip check
COPY analytics ./analytics
USER 10001:10001
CMD ["analytics", "backend"]
