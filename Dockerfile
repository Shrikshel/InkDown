FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    INKDOWN_WORKSPACE=/workspace \
    INKDOWN_TEMP_DIR=/tmp/inkdown \
    INKDOWN_ALLOW_DISK=1 \
    TMPDIR=/tmp/inkdown

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libharfbuzz0b \
    libharfbuzz-subset0 \
    libcairo2 \
    libgdk-pixbuf-2.0-0 \
    libffi8 \
    shared-mime-info \
    fonts-dejavu-core \
    git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml requirements.txt inkdown.py README.md ./
COPY inkdown ./inkdown

RUN pip install --upgrade pip && pip install .

RUN mkdir -p /workspace /tmp/inkdown

WORKDIR /workspace

EXPOSE 8484

ENTRYPOINT ["inkdown"]
CMD ["--ui", "--host", "0.0.0.0", "--port", "8484", "--no-open"]
