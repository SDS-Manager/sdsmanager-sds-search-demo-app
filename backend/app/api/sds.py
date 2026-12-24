from fastapi import APIRouter, Body, HTTPException, Query, Request, UploadFile, \
    Form, Header
from fastapi.responses import JSONResponse, Response
from starlette import status

from app import schemas
from app.exceptions import (
    SDSAPIInternalError,
    SDSAPIParamsRequired,
    SDSAPIRateLimitError,
    SDSAPIRequestNotAuthorized,
    SDSBadRequestException,
    SDSNotFoundException,
    SDSNotFoundError,
)
from app.services.sds_service import SDSService
from app.throttling import limiter

from .dependencies import sds_service_dependency

router = APIRouter(prefix="/sds")

MAX_UPLOAD_FILES = 20


@router.post(
    "/details/",
    description="Returns JSON with extracted data of SDS",
    response_model=schemas.SDSDetailsWithHazardousSchema,
)
@limiter.limit("5/minute")
async def sds_details(
    request: Request,
    search_body: schemas.SDSDetailsWithLabelBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
):
    try:
        return await sds_service.get_sds_details(search=search_body, fe=fe)
    except (SDSAPIParamsRequired, SDSBadRequestException):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one param is required",
        )
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid API key"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSNotFoundException:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="SDS not found"
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
            headers={"Retry-After": ex.retry_after} if ex.retry_after else None,
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )


@router.post(
    "/get-dif-language-versions/",
    description="Returns list of SDS versions in different languages for a given SDS",
    response_model=list[schemas.ListSDSSchema],
)
@limiter.limit("5/minute")
async def get_dif_language_versions(
    request: Request,
    search_body: schemas.SDSDifLanguageVersionsBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
):
    try:
        return await sds_service.get_dif_language_versions(search=search_body, fe=fe)
    except (SDSAPIParamsRequired, SDSBadRequestException) as ex:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                ex.args[0]
                if len(ex.args) > 0 and ex.args[0]
                else "At least one param is required"
            ),
        )
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid API key"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSNotFoundException:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="SDS not found"
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )


@router.post(
    "/multipleDetails/",
    description="return list of SDS extracted data",
    response_model=list[schemas.SDSDetailsSchema],
)
@limiter.limit("5/minute")
async def multiple_sds_details(
    request: Request,
    search_body: schemas.MultipleSDSDetailsBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
):
    try:
        return await sds_service.get_multiple_sds_details(
            search=search_body, fe=fe
        )
    except (SDSAPIParamsRequired, SDSBadRequestException) as ex:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                ex.args[0]
                if len(ex.args) > 0 and ex.args[0]
                else "At least one param is required"
            ),
        )
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid API key"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
            headers={"Retry-After": ex.retry_after} if ex.retry_after else None,
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )


@router.post(
    "/search/",
    description="Search for SDS files",
    response_model=list[schemas.ListSDSSchema],
)
@limiter.limit("5/minute")
async def search_for_sds(
    request: Request,
    search_body: schemas.SearchSDSFilesBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
):
    try:
        return await sds_service.search_sds(
            search=search_body,
            page_size=request.query_params._dict.get("page_size", 10),
            page=request.query_params._dict.get("page", 1),
            fe=fe
        )
    except SDSBadRequestException as ex:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ex.args[0],
        )
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Unauthorized access: The provided API key is invalid or does not exist. Please verify your API key and try again."
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSNotFoundError as ex:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Not found",
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
            headers={"Retry-After": ex.retry_after} if ex.retry_after else None,
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )


@router.post(
    "/newRevisionInfo/",
    description="Get newer SDS ID and newer revision date if it exists",
    response_model=schemas.NewRevisionInfoSchema,
)
@limiter.limit("5/minute")
async def search_for_new_sds_revision_info(
    request: Request,
    search_body: schemas.SDSDetailsBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
):
    try:
        return await sds_service.get_newer_sds_info(search=search_body, fe=fe)
    except (SDSAPIParamsRequired, SDSBadRequestException):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one param is required",
        )
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid API key"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSNotFoundException:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="SDS not found"
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
            headers={"Retry-After": ex.retry_after} if ex.retry_after else None,
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )


@router.post(
    "/multipleNewRevisionInfo/",
    description="return list of newer SDS ID and newer revision date if it exists",
    response_model=list[schemas.MultipleNewRevisionInfoSchema],
)
@limiter.limit("5/minute")
async def search_for_multiple_new_sds_revision_info(
    request: Request,
    search_body: schemas.MultipleSDSNewRevisionsBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
):
    try:
        return await sds_service.get_multiple_newer_sds_info(
            search=search_body, fe=fe
        )
    except (SDSAPIParamsRequired, SDSBadRequestException) as ex:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                ex.args[0]
                if len(ex.args) > 0 and ex.args[0]
                else "At least one param is required"
            ),
        )
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid API key"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
            headers={"Retry-After": ex.retry_after} if ex.retry_after else None,
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )


@router.post(
    "/upload/",
    description="If SDS will be successfully extracted, all information will be returned in response. Accepts up to 20 PDF files in a single request via repeated 'file' multipart fields.",
    response_model=(
        schemas.SDSUploadRequestIdSchema
        | schemas.SDSDetailsSchema
        | list[schemas.SDSDetailsSchema]
    ),
)
@limiter.limit("5/minute")
async def upload_new_sds(
    request: Request,
    file: list[UploadFile],
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
    sku: str = Form(default=''),
    upc_ean: str = Form(default=''),
    product_code: str = Form(default=''),
    private_import: bool = Form(default=False),
    email: str | None = Form(default=None),
):
    if len(file) == 0 or len(file) > MAX_UPLOAD_FILES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Upload between 1 and {MAX_UPLOAD_FILES} PDF files",
        )
    try:
        return await sds_service.upload_sds(
            files=file,
            fe=fe,
            sku=sku,
            upc_ean=upc_ean,
            product_code=product_code,
            private_import=private_import,
            email=email,
        )
    except SDSBadRequestException as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid file upload"
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=detail
        )
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid API key"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
            headers={"Retry-After": ex.retry_after} if ex.retry_after else None,
        )
    except SDSAPIInternalError as ex:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                ex.args[0]
                if len(ex.args) > 0 and ex.args[0]
                else "SDS API request failed",
            ),
        )
    
@router.get(
    "/getExtractionStatus/",
    description="Get SDS extraction status by request ID",
    response_model=schemas.SDSExtractionStatusSchema,
)
async def get_sds_extraction_status(
    request: Request,
    request_id: str = Query(..., description="Request ID"),
    email: str | None = Query(None, description="Email associated with the request"),
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
):
    try:
        return await sds_service.get_extraction_status(request_id=request_id, email=email, fe=fe)
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid API key"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
            headers={"Retry-After": ex.retry_after} if ex.retry_after else None,
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )


def _upstream_response(
    status_code: int, body: dict | list, retry_after: str | None
) -> JSONResponse:
    # The supplier routes return admin55's status and body unchanged, so
    # its error codes reach the caller (DIMA-3332).
    return JSONResponse(
        status_code=status_code,
        content=body,
        headers={"Retry-After": retry_after} if retry_after else None,
    )


@router.post(
    "/supplierSearch/",
    description="Live lookup of a product code on one supplier's website. Each candidate with a PDF carries an import_handle for /sds/supplierImport/. Opt-in per account; errors use the upstream error_code envelope.",
    response_model=schemas.SupplierSearchResponseSchema,
)
@limiter.limit("5/minute")
async def supplier_search(
    request: Request,
    search_body: schemas.SupplierSearchBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    x_customer_id: str | None = Header(None),
):
    try:
        upstream = await sds_service.supplier_search(
            search=search_body, end_customer_id=x_customer_id
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )
    return _upstream_response(*upstream)


@router.post(
    "/supplierImport/",
    description="Import a /sds/supplierSearch/ candidate by its import_handle. Returns 202 with a request id to poll with /sds/getExtractionStatus/.",
    response_model=schemas.SDSUploadRequestIdSchema,
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("5/minute")
async def supplier_import(
    request: Request,
    import_body: schemas.SupplierImportBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    x_customer_id: str | None = Header(None),
):
    try:
        upstream = await sds_service.supplier_import(
            body=import_body, end_customer_id=x_customer_id
        )
    except SDSAPIInternalError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )
    return _upstream_response(*upstream)


@router.post(
    "/safetyInformationSummary/",
    description="SDS safety information summary PDF",
)
@limiter.limit("5/minute")
async def get_sds_safety_information_summary(
    request: Request,
    search_body: schemas.SDSSafetyInformationSummaryBodySchema = Body(...),
    sds_service: SDSService = sds_service_dependency,
    fe: bool = Query(False, description="Optional 'fe' parameter"),
):
    try:
        pdf_content = await sds_service.get_sds_safety_information_summary(search=search_body, fe=fe)
        return Response(pdf_content, media_type="application/pdf")
    except (SDSAPIParamsRequired, SDSBadRequestException):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one param is required SDS Id or PDF MD5",
        )
    except SDSAPIRequestNotAuthorized as ex:
        detail = (
            ex.args[0]
            if len(ex.args) > 0 and ex.args[0]
            else "Invalid API key"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
        )
    except SDSNotFoundException:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="SDS not found"
        )
    except SDSAPIRateLimitError as ex:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=ex.args[0] if len(ex.args) > 0 and ex.args[0] else "Rate limit exceeded",
            headers={"Retry-After": ex.retry_after} if ex.retry_after else None,
        )
    except SDSAPIInternalError as ex:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SDS API request failed",
        )