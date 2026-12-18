import bpy
import os
import sys
import io
import uuid
import asyncio
import urllib.request
from typing import Literal, Optional
from urllib.parse import unquote, urlparse
import boto3
from botocore.client import Config
from fastapi import FastAPI, UploadFile, File, Form, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import subprocess

# Import
from config import settings
from quicklook_fixes import GLTF_IMPORT_OPTIONS, prepare_scene_for_quicklook

# Cấu hình S3-compatible client (hỗ trợ Cloudflare R2, MinIO, AWS S3)
s3_client = boto3.client(
    's3',
    endpoint_url=settings.endpoint_url,
    aws_access_key_id=settings.STORAGE_ACCESS_KEY,
    aws_secret_access_key=settings.STORAGE_SECRET_KEY,
    region_name=settings.region_name,
    config=Config(
        signature_version='s3v4',
        s3={'addressing_style': settings.STORAGE_ADDRESSING_STYLE},
        request_checksum_calculation='when_required',
        response_checksum_validation='when_required',
    )
)

TAGS_METADATA = [
    {
        "name": "System",
        "description": "Kiểm tra trạng thái hoạt động của service.",
    },
    {
        "name": "Convert",
        "description": "Các API chuyển đổi mô hình 3D từ `.glb` sang `.usdz` (hỗ trợ upload trực tiếp, từ URL công khai, hoặc từ storage S3-compatible như Cloudflare R2 / MinIO / AWS S3).",
    },
]

app = FastAPI(
    title="3D USDZ Converter API",
    version="1.0.0",
    description=(
        "API chuyển đổi file 3D từ **GLB** sang **USDZ** (định dạng AR cho Apple / iOS Quick Look) "
        "sử dụng **glTF-Transform** (tiền xử lý WebP/Draco/Meshopt) và **Blender Python API (`bpy`)**.\n\n"
        "- Swagger UI: `/docs`\n"
        "- ReDoc: `/redoc`\n"
        "- OpenAPI JSON: `/openapi.json`"
    ),
    openapi_tags=TAGS_METADATA,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)


def _patch_binary_schemas(node):
    """Đổi contentMediaType sang format=binary để Swagger UI hiện nút chọn file cho list[UploadFile]."""
    if isinstance(node, dict):
        if node.get("contentMediaType") == "application/octet-stream":
            node.pop("contentMediaType", None)
            node["type"] = "string"
            node["format"] = "binary"
        for value in node.values():
            _patch_binary_schemas(value)
    elif isinstance(node, list):
        for item in node:
            _patch_binary_schemas(item)


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = FastAPI.openapi(app)
    _patch_binary_schemas(openapi_schema)
    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi

TEMP_DIR = "/tmp/usdz_converter"
os.makedirs(TEMP_DIR, exist_ok=True)


class HealthResponse(BaseModel):
    status: str = Field(..., examples=["ok"], description="Trạng thái hiện tại của API.")


class ConvertSuccessResponse(BaseModel):
    status: str = Field(..., examples=["success"], description="Kết quả xử lý.")
    usdz_url: str = Field(
        ...,
        examples=["https://cdn.example.com/550e8400-e29b-41d4-a716-446655440000.usdz"],
        description="Public URL của file `.usdz` sau khi upload lên storage.",
    )


class BatchConvertItemResult(BaseModel):
    index: int = Field(..., examples=[0], description="Thứ tự file trong danh sách gửi lên (bắt đầu từ 0).")
    filename: str = Field(..., examples=["chair.glb"], description="Tên file `.glb` gốc.")
    status: Literal["success", "error"] = Field(
        ...,
        examples=["success"],
        description="Trạng thái convert của file này.",
    )
    usdz_url: Optional[str] = Field(
        default=None,
        examples=["https://cdn.example.com/550e8400-e29b-41d4-a716-446655440000.usdz"],
        description="Public URL của file `.usdz` sau khi upload (null nếu lỗi).",
    )
    error: Optional[str] = Field(
        default=None,
        examples=[None],
        description="Chi tiết lỗi nếu file này xử lý thất bại (null nếu thành công).",
    )


class BatchConvertResponse(BaseModel):
    status: Literal["success", "partial_success", "failed"] = Field(
        ...,
        examples=["success"],
        description=(
            "Trạng thái tổng của batch: `success` (tất cả thành công), "
            "`partial_success` (một phần thành công, một phần lỗi), `failed` (tất cả lỗi)."
        ),
    )
    total: int = Field(..., examples=[2], description="Tổng số file đã nhận.")
    succeeded: int = Field(..., examples=[2], description="Số file convert & upload thành công.")
    failed: int = Field(..., examples=[0], description="Số file xử lý thất bại.")
    results: list[BatchConvertItemResult] = Field(
        ...,
        description="Danh sách kết quả giữ nguyên đúng thứ tự gửi lên, kèm tên file gốc và link đã upload.",
    )


class ErrorResponse(BaseModel):
    detail: str = Field(..., examples=["Chỉ chấp nhận file định dạng .glb"], description="Chi tiết lỗi.")


MAX_SIZE_DESCRIPTION = (
    "Tuỳ chọn. Giới hạn cạnh dài nhất của model (đơn vị mét). Model lớn hơn sẽ được thu nhỏ đều "
    "về đúng kích thước này (AR Quick Look hiển thị theo kích thước thật); model nhỏ hơn giữ nguyên. "
    "Bỏ trống để giữ nguyên kích thước gốc."
)


class ConvertUrlRequest(BaseModel):
    url: str = Field(
        ...,
        examples=["https://example.com/models/chair.glb"],
        description="URL HTTP/HTTPS công khai trỏ trực tiếp tới file `.glb`.",
    )
    max_size: Optional[float] = Field(default=None, gt=0, examples=[1.0], description=MAX_SIZE_DESCRIPTION)


class ConvertFromStorageRequest(BaseModel):
    url: str = Field(
        ...,
        examples=[
            "https://pub-xxxx.r2.dev/models/chair.glb",
            "models/chair.glb",
        ],
        description=(
            "URL file trên storage (R2 public URL, MinIO URL, S3 endpoint/virtual-hosted URL) "
            "hoặc object key nằm trong bucket cấu hình sẵn (ví dụ `chair.glb` hoặc `folder/chair.glb`)."
        ),
    )
    max_size: Optional[float] = Field(default=None, gt=0, examples=[1.0], description=MAX_SIZE_DESCRIPTION)

SCRIPTS_DIR = os.path.join(os.path.dirname(__file__), "scripts")

def preprocess_glb(input_path: str, output_path: str):
    """Chuyển WebP textures sang JPG/PNG bằng gltf-transform"""
    result = subprocess.run(
        ["node", os.path.join(SCRIPTS_DIR, "convertGlb.mjs"), input_path, output_path],
        capture_output=True, text=True, timeout=120
    )
    if result.returncode != 0:
        raise Exception(f"Preprocess GLB failed: {result.stderr}")
    # print(result.stdout)

def convert_glb_to_usdz_sync(input_path: str, output_path: str, max_size: Optional[float] = None):
    preprocessed_path = input_path.replace(".glb", "_processed.glb")
    
    preprocess_glb(input_path, preprocessed_path)

    # Suppress Blender logs
    old_stdout = sys.stdout
    old_stderr = sys.stderr
    sys.stdout = io.StringIO()
    sys.stderr = io.StringIO()

    try:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        try:
            bpy.ops.import_scene.gltf(filepath=preprocessed_path, **GLTF_IMPORT_OPTIONS)
        except Exception as e:
            raise Exception(f"Lỗi đọc file GLB: {str(e)}")

        try:
            prepare_scene_for_quicklook(bpy.context.scene, max_size=max_size)
        except Exception as e:
            raise Exception(f"Lỗi chuẩn hoá model cho Quick Look: {str(e)}")

        try:
            bpy.ops.wm.usd_export(
                filepath=output_path,
                export_materials=True,
                export_uvmaps=True,
                export_normals=True,
                export_animation=True,
                evaluation_mode='RENDER'
            )
        except Exception as e:
            raise Exception(f"Lỗi xuất file USDZ: {str(e)}")
    finally:
        sys.stdout = old_stdout
        sys.stderr = old_stderr
        if os.path.exists(preprocessed_path):
            os.remove(preprocessed_path)

def build_public_url(object_name: str) -> str:
    """Tạo Public URL phù hợp cho R2 (không kèm bucket) hoặc MinIO/S3 path-style (có kèm bucket)"""
    base_url = settings.STORAGE_PUBLIC_URL.rstrip("/")
    key = object_name.lstrip("/")
    if settings.public_url_includes_bucket:
        parsed_base = urlparse(base_url)
        if parsed_base.path.rstrip("/") != f"/{settings.STORAGE_BUCKET}":
            return f"{base_url}/{settings.STORAGE_BUCKET}/{key}"
    return f"{base_url}/{key}"


def parse_storage_url(url: str) -> tuple[str, str]:
    """Parse URL hoặc object key sang (source_bucket, object_key) hỗ trợ R2, MinIO và S3"""
    url = url.strip()
    if not url:
        raise ValueError("URL không được để trống")

    if not (url.startswith("http://") or url.startswith("https://")):
        return settings.STORAGE_BUCKET, url.lstrip("/")

    parsed = urlparse(url)
    clean_path = unquote(parsed.path).lstrip("/")
    if not clean_path:
        raise ValueError("URL không hợp lệ")

    host = (parsed.hostname or "").lower()
    endpoint_host = (urlparse(settings.endpoint_url).hostname or "").lower() if settings.endpoint_url else ""

    # 1. URL là S3 API endpoint (path-style) hoặc public URL kiểu MinIO có tên bucket ở đầu path
    if (endpoint_host and host == endpoint_host) or settings.public_url_includes_bucket:
        path_parts = clean_path.split("/", 1)
        if len(path_parts) < 2 or not path_parts[1]:
            raise ValueError("URL không hợp lệ")
        return path_parts[0], path_parts[1]

    # 2. AWS S3 virtual-hosted URL: https://<bucket>.s3[.<region>].amazonaws.com/<key>
    if host.endswith(".amazonaws.com") and ".s3" in host:
        bucket_from_host = host.split(".s3", 1)[0]
        if bucket_from_host:
            return bucket_from_host, clean_path

    # 3. R2 public URL (*.r2.dev / custom domain) hoặc CDN gắn thẳng vào bucket
    return settings.STORAGE_BUCKET, clean_path


def upload_to_storage_sync(file_path: str, object_name: str) -> str:
    """Hàm upload file lên Storage (R2/MinIO/S3) và trả về Public URL"""
    try:
        # Đẩy file lên bucket kèm ContentType chuẩn cho USDZ (iOS AR Quick Look)
        s3_client.upload_file(
            file_path,
            settings.STORAGE_BUCKET,
            object_name,
            ExtraArgs={"ContentType": "model/vnd.usdz+zip"},
        )

        return build_public_url(object_name)
    except Exception as e:
        raise Exception(f"Lỗi khi upload lên storage: {str(e)}")

def cleanup_files(paths: list):
    """Hàm dọn rác"""
    for path in paths:
        if os.path.exists(path):
            os.remove(path)

@app.get(
    "/health",
    tags=["System"],
    summary="Health check",
    description="Kiểm tra API đang chạy bình thường.",
    response_model=HealthResponse,
)
def healthcheck() -> HealthResponse:
    return HealthResponse(status="ok")


# API upload file
@app.post(
    "/convert",
    tags=["Convert"],
    summary="Upload file GLB và lưu USDZ lên storage",
    description="Nhận file `.glb` qua multipart form-data, chuyển đổi sang `.usdz`, upload lên storage (R2/MinIO/S3) và trả về Public URL.",
    response_model=ConvertSuccessResponse,
    responses={
        400: {"model": ErrorResponse, "description": "File upload không đúng định dạng `.glb`."},
        500: {"model": ErrorResponse, "description": "Lỗi trong quá trình convert hoặc upload lên storage."},
    },
)
async def convert_model(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(..., description="File mô hình 3D định dạng `.glb`."),
    max_size: Optional[float] = Form(default=None, gt=0, description=MAX_SIZE_DESCRIPTION),
):
    if not file.filename or not file.filename.lower().endswith('.glb'):
        raise HTTPException(status_code=400, detail="Chỉ chấp nhận file định dạng .glb")

    job_id = str(uuid.uuid4())
    input_path = os.path.join(TEMP_DIR, f"{job_id}.glb")
    output_path = os.path.join(TEMP_DIR, f"{job_id}.usdz")

    object_key = f"{job_id}.usdz"

    try:
        with open(input_path, "wb") as buffer:
            buffer.write(await file.read())

        convert_glb_to_usdz_sync(input_path, output_path, max_size)

        public_url = await asyncio.to_thread(upload_to_storage_sync, output_path, object_key)

        background_tasks.add_task(cleanup_files, [input_path, output_path])

        return {
            "status": "success",
            "usdz_url": public_url
        }

    except Exception as e:
        cleanup_files([input_path, output_path])
        raise HTTPException(status_code=500, detail=str(e))


# API upload nhiều file cùng lúc
@app.post(
    "/convert-batch",
    tags=["Convert"],
    summary="Upload nhiều file GLB và lưu USDZ lên storage",
    description=(
        "Nhận danh sách nhiều file `.glb` qua multipart form-data (`files`), convert tuần tự từng file sang `.usdz` "
        "(an toàn cho state của Blender `bpy`) và upload lên storage.\n\n"
        "- Giữ nguyên đúng thứ tự gửi lên (`index`) kèm tên file gốc (`filename`) và `usdz_url`.\n"
        "- Hỗ trợ **partial success**: nếu 1 file lỗi hoặc sai định dạng, các file hợp lệ còn lại vẫn được convert bình thường."
    ),
    response_model=BatchConvertResponse,
    responses={
        400: {"model": ErrorResponse, "description": "Không có file nào được gửi lên."},
    },
)
async def convert_models_batch(
    files: list[UploadFile] = File(..., description="Danh sách các file mô hình 3D định dạng `.glb`."),
    max_size: Optional[float] = Form(default=None, gt=0, description=MAX_SIZE_DESCRIPTION),
):
    if not files:
        raise HTTPException(status_code=400, detail="Vui lòng gửi ít nhất 1 file .glb")

    results: list[BatchConvertItemResult] = []
    succeeded = 0
    failed = 0

    for index, file in enumerate(files):
        filename = file.filename or f"file_{index}"
        if not file.filename or not file.filename.lower().endswith(".glb"):
            await file.close()
            failed += 1
            results.append(
                BatchConvertItemResult(
                    index=index,
                    filename=filename,
                    status="error",
                    error="Chỉ chấp nhận file định dạng .glb",
                )
            )
            continue

        job_id = str(uuid.uuid4())
        input_path = os.path.join(TEMP_DIR, f"{job_id}.glb")
        output_path = os.path.join(TEMP_DIR, f"{job_id}.usdz")
        object_key = f"{job_id}.usdz"

        try:
            with open(input_path, "wb") as buffer:
                buffer.write(await file.read())

            convert_glb_to_usdz_sync(input_path, output_path, max_size)

            public_url = await asyncio.to_thread(upload_to_storage_sync, output_path, object_key)

            succeeded += 1
            results.append(
                BatchConvertItemResult(
                    index=index,
                    filename=filename,
                    status="success",
                    usdz_url=public_url,
                )
            )
        except Exception as e:
            failed += 1
            results.append(
                BatchConvertItemResult(
                    index=index,
                    filename=filename,
                    status="error",
                    error=str(e),
                )
            )
        finally:
            await file.close()
            cleanup_files([input_path, output_path])

    total = len(files)
    if succeeded == total:
        batch_status: Literal["success", "partial_success", "failed"] = "success"
    elif succeeded == 0:
        batch_status = "failed"
    else:
        batch_status = "partial_success"

    return BatchConvertResponse(
        status=batch_status,
        total=total,
        succeeded=succeeded,
        failed=failed,
        results=results,
    )


# API Convert from url
@app.post(
    "/convert-from-url",
    tags=["Convert"],
    summary="Convert GLB từ URL công khai",
    description="Tải file `.glb` từ URL HTTP/HTTPS công khai, convert sang `.usdz`, upload lên storage và trả về Public URL.",
    response_model=ConvertSuccessResponse,
    responses={
        500: {"model": ErrorResponse, "description": "Không thể tải file từ URL, lỗi convert hoặc lỗi upload."},
    },
)
async def convert_from_url(request: ConvertUrlRequest, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())
    input_path = os.path.join(TEMP_DIR, f"{job_id}.glb")
    output_path = os.path.join(TEMP_DIR, f"{job_id}.usdz")
    
    object_key = f"{job_id}.usdz"

    try:
        try:
            await asyncio.to_thread(urllib.request.urlretrieve, request.url, input_path)
        except Exception as e:
            raise Exception(f"Không thể tải file từ URL: {str(e)}")

        convert_glb_to_usdz_sync(input_path, output_path, request.max_size)

        public_url = await asyncio.to_thread(upload_to_storage_sync, output_path, object_key)

        background_tasks.add_task(cleanup_files, [input_path, output_path])

        return {
            "status": "success",
            "usdz_url": public_url
        }

    except Exception as e:
        cleanup_files([input_path, output_path])
        raise HTTPException(status_code=500, detail=str(e))


# API Convert from Storage (R2 / MinIO / S3)
@app.post(
    "/convert-from-storage",
    tags=["Convert"],
    summary="Convert GLB trực tiếp từ Storage (R2 / MinIO / S3)",
    description=(
        "Tải file `.glb` trực tiếp qua S3 API (hỗ trợ cả bucket private) từ Cloudflare R2, MinIO hoặc AWS S3, "
        "convert sang `.usdz`, upload ngược lại bucket và trả về Public URL."
    ),
    response_model=ConvertSuccessResponse,
    responses={
        400: {"model": ErrorResponse, "description": "URL hoặc object key không hợp lệ."},
        500: {"model": ErrorResponse, "description": "Không thể tải từ storage, lỗi convert hoặc lỗi upload."},
    },
)
async def convert_from_storage(request: ConvertFromStorageRequest, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())
    input_path = os.path.join(TEMP_DIR, f"{job_id}.glb")
    output_path = os.path.join(TEMP_DIR, f"{job_id}.usdz")

    try:
        source_bucket, source_object_key = parse_storage_url(request.url)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Không thể parse URL: {str(e)}")

    output_object_key = f"{job_id}.usdz"

    try:
        try:
            await asyncio.to_thread(s3_client.download_file, source_bucket, source_object_key, input_path)
        except Exception as e:
            raise Exception(
                f"Không thể tải từ storage (bucket: {source_bucket}, key: {source_object_key}): {str(e)}"
            )

        convert_glb_to_usdz_sync(input_path, output_path, request.max_size)

        public_url = await asyncio.to_thread(upload_to_storage_sync, output_path, output_object_key)

        background_tasks.add_task(cleanup_files, [input_path, output_path])

        return {
            "status": "success",
            "usdz_url": public_url
        }

    except Exception as e:
        cleanup_files([input_path, output_path])
        raise HTTPException(status_code=500, detail=str(e))


@app.post(
    "/convert-from-minio",
    tags=["Convert"],
    summary="Convert GLB từ Storage (alias cũ của /convert-from-storage)",
    description="Alias tương thích ngược cho `/convert-from-storage`. Khuyến nghị dùng `/convert-from-storage` cho tích hợp mới.",
    response_model=ConvertSuccessResponse,
    deprecated=True,
    responses={
        400: {"model": ErrorResponse, "description": "URL hoặc object key không hợp lệ."},
        500: {"model": ErrorResponse, "description": "Không thể tải từ storage, lỗi convert hoặc lỗi upload."},
    },
)
async def convert_from_minio(request: ConvertFromStorageRequest, background_tasks: BackgroundTasks):
    return await convert_from_storage(request, background_tasks)


@app.post(
    "/convert-local-direct",
    tags=["Convert"],
    summary="Convert GLB sang USDZ và tải về trực tiếp",
    description="Nhận file `.glb`, convert sang `.usdz` và trả trực tiếp file binary (`model/vnd.usdz+zip`) về client mà không upload lên storage.",
    responses={
        200: {
            "description": "File `.usdz` đã chuyển đổi.",
            "content": {
                "model/vnd.usdz+zip": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        },
        400: {"model": ErrorResponse, "description": "File upload không đúng định dạng `.glb`."},
        500: {"model": ErrorResponse, "description": "Lỗi trong quá trình convert."},
    },
)
async def convert_model_local_direct(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(..., description="File mô hình 3D định dạng `.glb`."),
    max_size: Optional[float] = Form(default=None, gt=0, description=MAX_SIZE_DESCRIPTION),
):
    if not file.filename or not file.filename.lower().endswith('.glb'):
        raise HTTPException(status_code=400, detail="Chỉ chấp nhận file định dạng .glb")

    job_id = str(uuid.uuid4())
    input_path = os.path.join(TEMP_DIR, f"{job_id}.glb")
    output_path = os.path.join(TEMP_DIR, f"{job_id}.usdz")

    try:
        # 1. Lưu file GLB người dùng upload vào thư mục tạm
        with open(input_path, "wb") as buffer:
            buffer.write(await file.read())

        # 2. Chạy hàm convert qua Blender
        convert_glb_to_usdz_sync(input_path, output_path, max_size)

        # Lấy tên file gốc (bỏ đuôi .glb) để đặt tên cho file tải về
        original_filename = os.path.splitext(file.filename)[0]
        download_filename = f"{original_filename}.usdz"

        # 3. Lên lịch dọn rác cả 2 file (FastAPI sẽ chạy cái này SAU KHI trả file về)
        background_tasks.add_task(cleanup_files, [input_path, output_path])

        # 4. Trả file trực tiếp về cho client
        return FileResponse(
            path=output_path, 
            filename=download_filename, 
            media_type='model/vnd.usdz+zip'
        )

    except Exception as e:
        # Nếu có lỗi giữa chừng thì dọn rác ngay lập tức
        cleanup_files([input_path, output_path])
        raise HTTPException(status_code=500, detail=str(e))