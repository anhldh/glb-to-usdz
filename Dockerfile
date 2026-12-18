# Stage 1: Install Node dependencies with pnpm
FROM node:22-slim AS node-deps
WORKDIR /scripts
RUN npm install -g pnpm
COPY scripts/package.json scripts/pnpm-lock.yaml scripts/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile --prod

# Stage 2: Main app
FROM python:3.11-slim-bookworm

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    libgl1-mesa-dev \
    libxi6 \
    libxrender1 \
    libxkbcommon-x11-0 \
    libsm6 \
    libxext6 \
    nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --extra-index-url https://download.blender.org/pypi/ -r requirements.txt

COPY . .

COPY --from=node-deps /scripts/node_modules /app/scripts/node_modules

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]