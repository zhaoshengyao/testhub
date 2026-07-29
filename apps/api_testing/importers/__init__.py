from .base import BaseImporter, ImportItem, ImportResult
from .har import HarImporter
from .postman import PostmanImporter
from .swagger_importer import SwaggerImporter

__all__ = ["BaseImporter", "ImportItem", "ImportResult", "HarImporter", "PostmanImporter", "SwaggerImporter"]

IMPORTER_REGISTRY = {
    "postman": PostmanImporter,
    "har": HarImporter,
    "swagger": SwaggerImporter,
    "openapi": SwaggerImporter,
}


def get_importer(import_type: str) -> type[BaseImporter]:
    importer_cls = IMPORTER_REGISTRY.get(import_type)
    if not importer_cls:
        raise ValueError(f"不支持的导入类型: {import_type}")
    return importer_cls
