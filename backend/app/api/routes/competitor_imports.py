"""竞品 CSV 导入路由（EC-023）。

owner_id 一律取自认证用户；CSV 在内存中解析，不落盘；
整批失败（编码/列/大小/行数）返回 400/413，行级失败在报告中逐行给出；
跨租户竞品返回 404；预览不写库。
"""

import uuid
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)

from app.api.deps import CurrentUser, SessionDep, get_current_user
from app.domains.competitors.import_schemas import (
    MAX_FILE_BYTES,
    CompetitorImportBatchesPublic,
    CompetitorImportReport,
)
from app.domains.competitors.import_service import (
    ImportFileError,
    get_template_csv,
    list_import_batches,
    run_import,
)
from app.domains.competitors.service import (
    ArchivedTargetError,
    CompetitorNotFoundError,
)

router = APIRouter(prefix="/competitor-imports", tags=["competitor-imports"])

MAX_PAGE_LIMIT = 100
# MIME 仅作辅助判断，不作信任依据；真正的内容校验在 Service 中
_ALLOWED_MIME = {
    "text/csv",
    "application/csv",
    "text/plain",
    "application/vnd.ms-excel",
    "application/octet-stream",
}


async def _read_csv_upload(file: UploadFile) -> tuple[str | None, bytes]:
    filename = file.filename
    try:
        if not filename or not filename.lower().endswith(".csv"):
            raise HTTPException(status_code=400, detail="Only .csv files are accepted")
        mime = (file.content_type or "").split(";")[0].strip().lower()
        if mime and mime not in _ALLOWED_MIME:
            raise HTTPException(status_code=415, detail="Unsupported media type")
        content = await file.read(MAX_FILE_BYTES + 1)
    finally:
        await file.close()
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File size exceeds limit")
    return filename, content


def _run(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    competitor_id: uuid.UUID,
    filename: str | None,
    content: bytes,
    dry_run: bool,
) -> CompetitorImportReport:
    try:
        return run_import(
            session=session,
            owner_id=current_user.id,
            competitor_id=competitor_id,
            filename=filename,
            content=content,
            dry_run=dry_run,
        )
    except CompetitorNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor not found")
    except ArchivedTargetError:
        raise HTTPException(status_code=409, detail="Competitor is archived")
    except ImportFileError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/template", dependencies=[Depends(get_current_user)])
def download_template() -> Response:
    return Response(
        content=get_template_csv(),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="competitor_snapshots_template.csv"'
        },
    )


@router.post("/preview", response_model=CompetitorImportReport)
async def preview_import(
    session: SessionDep,
    current_user: CurrentUser,
    competitor_id: uuid.UUID = Form(...),
    file: UploadFile = File(...),
) -> Any:
    filename, content = await _read_csv_upload(file)
    return _run(
        session=session,
        current_user=current_user,
        competitor_id=competitor_id,
        filename=filename,
        content=content,
        dry_run=True,
    )


@router.post("", response_model=CompetitorImportReport)
async def import_csv(
    session: SessionDep,
    current_user: CurrentUser,
    competitor_id: uuid.UUID = Form(...),
    file: UploadFile = File(...),
) -> Any:
    filename, content = await _read_csv_upload(file)
    return _run(
        session=session,
        current_user=current_user,
        competitor_id=competitor_id,
        filename=filename,
        content=content,
        dry_run=False,
    )


@router.get("", response_model=CompetitorImportBatchesPublic)
def read_import_batches(
    session: SessionDep,
    current_user: CurrentUser,
    competitor_id: uuid.UUID | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=MAX_PAGE_LIMIT),
) -> Any:
    rows, total = list_import_batches(
        session=session,
        owner_id=current_user.id,
        competitor_id=competitor_id,
        skip=skip,
        limit=limit,
        view_all=current_user.is_superuser,
    )
    return CompetitorImportBatchesPublic(data=rows, count=total)
