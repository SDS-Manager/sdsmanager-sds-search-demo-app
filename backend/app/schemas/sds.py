import datetime
import enum
import re
from typing import List
from uuid import UUID
import uuid

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field, validator
from pydantic import ValidationError as PydanticValidationError
from starlette import status

from app.core.config import settings
from app.utils import decrypt_to_number, encrypt_number, is_valid_uuid

LABEL_LANGUAGE_DESCRIPTION = (
    "Language code of the label that the `label_generator` link opens "
    "with, for example `fi`. Use the same codes as `language_code`, without "
    "a region (`pt`, not `pt-BR`; `no` for Norwegian). It does not filter "
    "the SDSs. Without it, or with a language that labels are not available "
    "in, the link has no `label_language` and the label uses its default "
    "language."
)


class BaseSDSSchema(BaseModel):
    search_id: str | None
    id: str | None
    uuid: UUID | None
    pdf_md5: str | None
    sds_pdf_product_name: str | None
    sds_pdf_manufacture_name: str | None
    sds_pdf_revision_date: str | None
    # master_date: str | None
    language: str | None
    regulation_area: str | None
    product_code: str | None
    # cas_no: str | None
    sku: str | None
    permanent_link: str | None
    sds_web_page: str | None
    replaced_by_id: str | None
    newest_version_of_sds_id: str | None
    is_current_version: bool | None
    label_generator: str | None
    safety_information_summary: str | None
    # sds_pdf_chemical_components: list[dict] | None

    @validator("id", pre=True)
    def validate_id(cls, value, values):
        if isinstance(value, int):
            value =  encrypt_number(value, settings.SECRET_KEY)
            search_id = values.get("search_id")
            if isinstance(search_id, str):
                if not search_id.isdigit():
                    if search_id != value:
                        return search_id
        return value
    
    @validator("replaced_by_id", pre=True)
    def validate_replaced_by_id(cls, value, values):
        if isinstance(value, int):
            value =  encrypt_number(value, settings.SECRET_KEY)
            return value
        return value
    
    @validator("newest_version_of_sds_id", pre=True)
    def validate_newest_version_of_sds_id(cls, value, values):
        if isinstance(value, int):
            value =  encrypt_number(value, settings.SECRET_KEY)
            return value
        return value




class ListSDSSchema(BaseSDSSchema):
    pass


class SDSDetailsSchema(BaseSDSSchema):
    english_sdspdf_id: str | None
    extracted_data: dict | None
    other_data: dict | None
    sds_pdf_manufacture_full_info: dict | None
    # full / pending / failed (DIMA-1177); null from an older upstream.
    extraction_status: str | None

    @validator("english_sdspdf_id", pre=True)
    def validate_english_sdspdf_id(cls, value):
        if isinstance(value, int):
            value = encrypt_number(value, settings.SECRET_KEY)
            return value
        return value


class SDSUploadRequestIdSchema(BaseModel):
    id: str

    class Config:
        extra = "forbid"


class HazardousComponentSchema(BaseModel):
    name: str | None
    cas_no: str | None
    ec_no: str | None
    concentration: str | None


class RegulatedIngredientSchema(BaseModel):
    name: str | None
    cas_no: str | None
    concentration: str | None
    regulation: str | None
    # The regulation record's own listing / source data (DIMA-901).
    # Null when the list doesn't provide it; private (customer-owned)
    # lists never carry URLs or a release date.
    listing: str | None
    listing_short_desc: str | None
    listing_url: str | None
    chemical_name: str | None
    ec_no: str | None
    url: str | None
    released_date: str | None


class RegulationCheckSchema(BaseModel):
    has_regulated_ingredients: bool | None
    regulated_ingredients: list[RegulatedIngredientSchema] | None


class HazardousSchema(BaseModel):
    # Regulation semantics follow the customer owner's ingredient check
    # (the regulation lists selected on /hazardous-substances/), matching
    # the eCommerce library API (86caev9yg) — not the SDS document's own
    # metadata.
    is_hazardous: bool | None
    # SDS-level GHS pictogram codes, as shown on the Hazardous
    # substances page (per-ingredient pictograms are not extracted).
    ghs_symbols: list[str] | None
    regulation_check: RegulationCheckSchema | None
    components: list[HazardousComponentSchema] | None


class SDSDetailsWithHazardousSchema(SDSDetailsSchema):
    # Wish-list-gated hazardous classification, forwarded from the
    # upstream SDS API only for /details/ (not /multipleDetails/, which
    # keeps SDSDetailsSchema). Null when the customer has no wish-list
    # item for this SDS or the gateway secret is not configured.
    hazardous: HazardousSchema | None

    @validator("hazardous", pre=True)
    def validate_hazardous(cls, value):
        # A malformed hazardous block from upstream must degrade to
        # null, never fail the whole details response — the rest of
        # the payload (extracted_data etc.) is loose dicts, so this
        # typed field is the only part that could otherwise 500 an
        # SDS whose core data is valid.
        if value is None:
            return None
        if not isinstance(value, dict):
            return None
        try:
            return HazardousSchema(**value)
        except PydanticValidationError:
            return None


class NewerSDSInfoSchema(BaseModel):
    sds_id: str
    revision_date: datetime.date | None
    uuid: uuid.UUID
    search_id: str
    # encryption_search_id: str
    search_pdf_md5: str


class NewRevisionInfoSchema(BaseModel):
    newer: NewerSDSInfoSchema | None


class MultipleNewerSDSInfoSchema(BaseModel):
    sds_id: str
    revision_date: datetime.date | None
    search_id: str
    encryption_search_id: str
    search_pdf_md5: str


class MultipleNewRevisionInfoSchema(BaseModel):
    newer: MultipleNewerSDSInfoSchema | None


class AdvancedSearchSchema(BaseModel):
    supplier_name: str | None
    product_name: str | None
    cas_no: str | None
    product_code: str | None
    sku: str | None


class SearchTypeEnum(str, enum.Enum):
    SIMPLE_QUERY_STRING = "simple_query_string"
    MATCH = "match"
    MATCH_PHRASE = "match_phrase"


class SearchSDSFilesBodySchema(BaseModel):
    advanced_search: AdvancedSearchSchema | None
    search: str | None
    language_code: str | None
    region_short_name: str | None
    search_type: str | None
    order_by: str | None
    minimum_revision_date: str | None
    is_current_version: bool | None
    label_language: str | None = Field(
        None, description=LABEL_LANGUAGE_DESCRIPTION
    )

    @validator("minimum_revision_date", pre=True)
    def validate_minimum_revision_date(cls, value):
        if value is None:
            return value
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                dt = datetime.datetime.strptime(value, fmt)
                return dt.strftime("%Y-%m-%d")
            except (ValueError, TypeError):
                continue
        raise ValueError(
            "invalid datetime format, expected YYYY-MM-DD"
            " or YYYY-MM-DDTHH:MM:SS"
        )


class SDSDifLanguageVersionsBodySchema(BaseModel):
    sds_id: str | None
    pdf_md5: str | None
    language_code: str | None
    is_current_version: bool | None
    label_language: str | None = Field(
        None, description=LABEL_LANGUAGE_DESCRIPTION
    )

    @validator("sds_id")
    def validate_sds_id(cls, value):
        if value:
            if is_valid_uuid(value):
                return {
                    "id": value,
                }

            try:
                return {
                    "id": decrypt_to_number(value, settings.SECRET_KEY),
                    "encrypt": f"{value}",
                }
            except InvalidToken:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unknown SDS ID",
                )

        return value

    @validator("pdf_md5")
    def validate_pdf_md5(cls, value):
        if value:
            if not re.findall(r"^([a-fA-F\d]{32})$", value):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unknown PDF MD5",
                )

        return value


class SDSDetailsBodySchema(BaseModel):
    sds_id: str | None
    pdf_md5: str | None
    language_code: str | None

    @validator("sds_id")
    def validate_sds_id(cls, value):
        if value:
            if is_valid_uuid(value):
                return {
                    "id": value,
                }

            try:
                return {
                    "id": decrypt_to_number(value, settings.SECRET_KEY),
                    "encrypt": f"{value}",
                }
            except InvalidToken:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unknown SDS ID",
                )

        return value

    @validator("pdf_md5")
    def validate_pdf_md5(cls, value):
        if value:
            if not re.findall(r"^([a-fA-F\d]{32})$", value):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unknown PDF MD5",
                )

        return value


class SDSDetailsWithLabelBodySchema(SDSDetailsBodySchema):
    label_language: str | None = Field(
        None, description=LABEL_LANGUAGE_DESCRIPTION
    )


class MultipleSDSDetailsBodySchema(BaseModel):
    sds_id: list[str] | None
    pdf_md5: list[str] | None

    @validator("sds_id")
    def validate_sds_id(cls, value):
        if value:
            if len(value) > settings.VALUE_LIMIT:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Value limit is {settings.VALUE_LIMIT} SDS IDs",
                )
            try:
                return [
                    {
                        "id": decrypt_to_number(v, settings.SECRET_KEY),
                        "encrypt": f"{v}",
                    }
                    for v in value
                ]
            except InvalidToken:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unknown SDS ID",
                )

        return value

    @validator("pdf_md5")
    def validate_pdf_md5(cls, value):
        if value:
            if len(value) > settings.VALUE_LIMIT:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Value limit is {settings.VALUE_LIMIT} PDF MD5",
                )
            for v in value:
                if not re.findall(r"^([a-fA-F\d]{32})$", v):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Unknown PDF MD5",
                    )

        return value


class MultipleSDSNewRevisionsBodySchema(BaseModel):
    sds_id: list[str] | None
    pdf_md5: list[str] | None

    @validator("sds_id")
    def validate_sds_id(cls, value):
        if value:
            if len(value) > settings.VALUE_LIMIT:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Value limit is {settings.VALUE_LIMIT} SDS IDs",
                )
            try:
                return [
                    {
                        "id": decrypt_to_number(v, settings.SECRET_KEY),
                        "encrypt": f"{v}",
                    }
                    for v in value
                ]
            except InvalidToken:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unknown SDS ID",
                )

        return value

    @validator("pdf_md5")
    def validate_pdf_md5(cls, value):
        if value:
            if len(value) > settings.VALUE_LIMIT:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Value limit is {settings.VALUE_LIMIT} PDF MD5",
                )
            for v in value:
                if not re.findall(r"^([a-fA-F\d]{32})$", v):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Unknown PDF MD5",
                    )

        return value

class SDSExtractionStatusSchema(BaseModel):
    request_id: str | None = None
    progress: int | None = None
    step: str | None = None
    email: str | None = None
    replace: bool | None = None
    show_for: bool | None = None
    signup_with_uploading: bool | None = None
    error_message: str | None = None
    error_code: str | None = None
    compression_file_info: dict | None = None
    file_info: dict | None = None
    booklet_info: dict | None = None
    log: dict | None = None

    @validator("file_info", pre=True)
    def encrypt_file_info_ids(cls, value):
        def encrypt_ids(data):
            if isinstance(data, dict):
                for key, val in data.items():
                    if key == "id" and isinstance(val, int):
                        data[key] = encrypt_number(val, settings.SECRET_KEY)
                    elif isinstance(val, (dict, list)):
                        encrypt_ids(val)
            elif isinstance(data, list):
                for item in data:
                    encrypt_ids(item)
            return data

        if value and isinstance(value, (dict, list)):
            value = encrypt_ids(value)
        return value


class SupplierSearchBodySchema(BaseModel):
    # All optional on purpose: the upstream validates and its 400 field
    # errors are returned unchanged (DIMA-3332).
    supplier: str | None
    search: str | None
    country: str | None
    language: str | None
    product_name: str | None
    customer_id: str | None


class SupplierImportBodySchema(BaseModel):
    import_handle: str | None
    customer_id: str | None


class SupplierCandidateSchema(BaseModel):
    supplier: str | None
    product_number: str | None
    product_name: str | None
    brand: str | None
    country: str | None
    language: str | None
    requested_language_available: bool | None
    available_languages: list[str] | None
    pdf_available: bool | None
    import_handle: str | None


class SupplierSearchResponseSchema(BaseModel):
    supplier: str | None
    search: str | None
    country: str | None
    language: str | None
    live_search_failed: bool | None
    candidates: list[SupplierCandidateSchema] | None


class SDSSafetyInformationSummaryBodySchema(BaseModel):
    sds_id: str | None = None
    pdf_md5: str | None = None
    section_display: str | None = None

    @validator("sds_id")
    def validate_sds_id(cls, value):
        if value:
            if is_valid_uuid(value):
                return {
                    "id": value,
                }

            try:
                return {
                    "id": decrypt_to_number(value, settings.SECRET_KEY),
                    "encrypt": f"{value}",
                }
            except InvalidToken:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unknown SDS ID",
                )

        return value

    @validator("pdf_md5")
    def validate_pdf_md5(cls, value):
        if value:
            if not re.findall(r"^([a-fA-F\d]{32})$", value):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unknown PDF MD5",
                )

        return value

   