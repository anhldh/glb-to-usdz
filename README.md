# 3D USDZ Converter API

### 1. Introduction

Built with **FastAPI**, powered by **glTF-Transform** (WebP/Draco/Meshopt preprocessing) and the **Blender Python API (`bpy`)**, with S3-compatible storage support (**Cloudflare R2**, **MinIO**, and **AWS S3**).

### 2. Features

- Converts 3D models from **.glb** format to **.usdz** (Apple's standard AR format for iOS Quick Look).
- Preprocesses WebP textures, Draco, and Meshopt compression before Blender export.
- Supports uploading/downloading via **Cloudflare R2**, **MinIO**, or **AWS S3** (auto-detected from `.env`).
- Built-in interactive API docs via **Swagger UI** (`/docs`) and **ReDoc** (`/redoc`).

### 3. Environment Requirements

- **Python 3.11** (required for `bpy==5.0.1` — recommended to avoid USD scalar opacity regressions in Blender `5.1+`). If you use a different Python version, you must match the `bpy` version accordingly.
- **[uv](https://docs.astral.sh/uv/)** (recommended to create the virtual environment with the exact Python version automatically).
- **Node.js** (>= 18.17 / 22) and **pnpm** (for `scripts/convertGlb.mjs`).

### 4. Configuration (`.env`)

Supports `STORAGE_*`, `R2_*`, and legacy `MINIO_*` variable names.

**Example — Cloudflare R2:**

```env
STORAGE_PUBLIC_URL=https://pub-xxxx.r2.dev
STORAGE_ENDPOINT=<account_id>.r2.cloudflarestorage.com
STORAGE_ACCESS_KEY=<r2_access_key>
STORAGE_SECRET_KEY=<r2_secret_key>
STORAGE_PORT=443
STORAGE_USE_SSL=true
STORAGE_REGION=auto
STORAGE_BUCKET=models
```

**Example — MinIO (local/dev):**

```env
MINIO_PUBLIC_URL=http://localhost:9000
MINIO_ENDPOINT=localhost
MINIO_ACCESS_KEY=<minio_access_key>
MINIO_SECRET_KEY=<minio_secret_key>
MINIO_PORT=9000
MINIO_USE_SSL=false
MINIO_BUCKET=models
```

> Optional overrides: `STORAGE_PUBLIC_URL_INCLUDE_BUCKET=true|false` (auto `false` for R2 / virtual-hosted S3, `true` for MinIO) and `STORAGE_ADDRESSING_STYLE=auto|path|virtual`.

### 5. Run with Docker

**Step 1: Build Image**

```bash
docker build -t usdz-converter .
```

**Step 2: Run Container**

```bash
docker run -d --name usdz_api -p 8000:8000 --env-file .env usdz-converter
```

### 6. Run Locally

**Step 1: Create and activate virtual environment with Python 3.11 using `uv`**

`uv` will automatically download Python 3.11 if it is not installed on your machine.

```bash
# Create virtual environment with Python 3.11
uv venv venv --python 3.11

# Activate on macOS/Linux
source venv/bin/activate

# (Or) Activate on Windows
venv\Scripts\activate
```

**Step 2: Install Python dependencies**

```bash
uv pip install -r requirements.txt --extra-index-url https://download.blender.org/pypi/
```

**Step 3: Install Node dependencies for GLB preprocessing**

```bash
cd scripts && pnpm install && cd ..
```

**Step 4: Run with auto-reload for development**

```bash
uvicorn main:app --reload --port 8000
```

### 7. API Documentation & Endpoints

Once running, open:

- **Swagger UI:** http://localhost:8000/docs
- **ReDoc:** http://localhost:8000/redoc

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/health` | Health check |
| `POST` | `/convert` | Upload `.glb`, convert to `.usdz`, upload to storage, return public URL |
| `POST` | `/convert-batch` | Upload multiple `.glb` files, convert & upload each, return ordered results with original filenames and URLs |
| `POST` | `/convert-from-url` | Download `.glb` from a public URL, convert, upload to storage |
| `POST` | `/convert-from-storage` | Download `.glb` directly from R2/MinIO/S3 (supports private buckets), convert, upload |
| `POST` | `/convert-from-minio` | Legacy alias for `/convert-from-storage` |
| `POST` | `/convert-local-direct` | Upload `.glb`, convert, and download `.usdz` directly |

#### Optional parameter: `max_size`

All convert endpoints accept an optional `max_size` (meters, `> 0`): if the model's longest dimension is larger, it is scaled down uniformly to exactly `max_size`; smaller models are left untouched. Omit it to keep the original size. AR Quick Look shows models at real-world scale, so oversized source models (e.g. a 100 m butterfly) are otherwise hard to see.

- Multipart endpoints (`/convert`, `/convert-batch`, `/convert-local-direct`): send it as a form field.
- JSON endpoints (`/convert-from-url`, `/convert-from-storage`): add it to the body.

```bash
curl -X POST http://localhost:8000/convert-local-direct \
  -F "file=@butterfly.glb" -F "max_size=0.3" -o butterfly.usdz
```

```json
{ "url": "https://example.com/models/turtle.glb", "max_size": 1.0 }
```
