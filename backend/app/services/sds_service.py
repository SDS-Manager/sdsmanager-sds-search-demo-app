from fastapi import UploadFile

from app import schemas
from app.clients.sds_api_client import SDSAPIClient
from app.core.config import settings


class SDSService:
    def __init__(self, sds_api_key: str):
        self.sds_api_client = SDSAPIClient(api_key=sds_api_key)

    async def search_sds(
        self,
        search: schemas.SearchSDSFilesBodySchema,
        page: int,
        page_size: int,
        fe: bool,
    ) -> list[schemas.ListSDSSchema]:
        api_response = await self.sds_api_client.search_sds(
            search=search.search,
            search_type=search.search_type,
            advanced_search=search.advanced_search,
            language_code=search.language_code,
            order_by=search.order_by,
            minimum_revision_date=search.minimum_revision_date,
            region_short_name=search.region_short_name,
            is_current_version=search.is_current_version,
            label_language=search.label_language,
            page=page,
            page_size=page_size,
            fe=fe,
        )
        return [schemas.ListSDSSchema(**el) for el in api_response]

    async def get_sds_details(
        self, search: schemas.SDSDetailsWithLabelBodySchema, fe: bool
    ) -> schemas.SDSDetailsWithHazardousSchema:
        api_response = await self.sds_api_client.get_sds_details(
            sds_id=search.sds_id,
            language_code=search.language_code,
            pdf_md5=search.pdf_md5,
            label_language=search.label_language,
            fe=fe,
        )
        # Defense-in-depth: the public demo frontend (fe / internal
        # fallback key) must never expose hazard data, even if the
        # upstream ever attaches the block without checking the
        # gateway header. The request side already withholds the
        # header for the fallback key; this makes the invariant
        # local to the gateway as well.
        if fe or self.sds_api_client.api_key == settings.SDS_API_KEY:
            api_response.pop("hazardous", None)
        return schemas.SDSDetailsWithHazardousSchema(**api_response)

    async def get_dif_language_versions(
        self, search: schemas.SDSDifLanguageVersionsBodySchema, fe: bool
    ) -> list[schemas.ListSDSSchema]:
        api_response = await self.sds_api_client.get_dif_language_versions(
            sds_id=search.sds_id,
            pdf_md5=search.pdf_md5,
            language_code=search.language_code,
            is_current_version=search.is_current_version,
            label_language=search.label_language,
            fe=fe,
        )
        return [schemas.ListSDSSchema(**el) for el in api_response if isinstance(el, dict)]

    async def get_multiple_sds_details(
        self, search: schemas.MultipleSDSDetailsBodySchema, fe: bool
    ) -> list[schemas.SDSDetailsSchema]:
        api_response = await self.sds_api_client.get_multiple_sds_details(
            sds_id=search.sds_id,
            pdf_md5=search.pdf_md5,
            fe=fe,
        )
        return [schemas.SDSDetailsSchema(**el) for el in api_response]

    async def get_newer_sds_info(
        self, search: schemas.SDSDetailsBodySchema, fe: bool
    ) -> schemas.NewRevisionInfoSchema:
        api_response = await self.sds_api_client.get_new_revision_sds_info(
            sds_id=search.sds_id,
            pdf_md5=search.pdf_md5,
            fe=fe,
        )
        return schemas.NewRevisionInfoSchema(**api_response)

    async def get_multiple_newer_sds_info(
        self, search: schemas.MultipleSDSNewRevisionsBodySchema, fe: bool
    ) -> list[schemas.MultipleNewRevisionInfoSchema]:
        api_response = (
            await self.sds_api_client.get_multiple_new_revision_sds_info(
                sds_id=search.sds_id,
                pdf_md5=search.pdf_md5,
                fe=fe,
            )
        )
        return [
            schemas.MultipleNewRevisionInfoSchema(**el) for el in api_response
        ]

    async def upload_sds(
        self,
        files: list[UploadFile],
        fe: bool,
        sku: str,
        upc_ean: str,
        product_code: str,
        private_import: bool,
        email: str | None = None,
    ) -> schemas.SDSUploadRequestIdSchema | schemas.SDSDetailsSchema:
        api_response = await self.sds_api_client.upload_sds(
            files=files,
            fe=fe,
            sku=sku,
            upc_ean=upc_ean,
            product_code=product_code,
            private_import=private_import,
            email=email,
        )
        if fe or len(files) > 1:
            return schemas.SDSUploadRequestIdSchema(id=api_response["id"])
        return schemas.SDSDetailsSchema(**api_response)

    async def get_extraction_status(
        self, request_id: str, email: str | None, fe: bool
    ) -> schemas.SDSExtractionStatusSchema:
        api_response = await self.sds_api_client.get_extraction_status(
            request_id=request_id, email=email, fe=fe
        )
        return schemas.SDSExtractionStatusSchema(**api_response)

    async def supplier_search(
        self,
        search: schemas.SupplierSearchBodySchema,
        end_customer_id: str | None,
    ) -> tuple[int, dict | list, str | None]:
        return await self.sds_api_client.supplier_search(
            payload=search.dict(exclude_none=True),
            end_customer_id=end_customer_id,
        )

    async def supplier_import(
        self,
        body: schemas.SupplierImportBodySchema,
        end_customer_id: str | None,
    ) -> tuple[int, dict | list, str | None]:
        return await self.sds_api_client.supplier_import(
            payload=body.dict(exclude_none=True),
            end_customer_id=end_customer_id,
        )

    async def get_sds_safety_information_summary(
        self, search: schemas.SDSSafetyInformationSummaryBodySchema, fe: bool
    ) -> bytes:
        api_response = await self.sds_api_client.get_sds_safety_information_summary(
            sds_id=search.sds_id,
            pdf_md5=search.pdf_md5,
            section_display=search.section_display,
            fe=fe
        )
        return bytes(api_response)