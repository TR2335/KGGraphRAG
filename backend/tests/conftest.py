"""共享测试夹具。"""

import pytest

from tcm_kg.ontology import Provenance, ProvenanceMethod


@pytest.fixture
def prov() -> Provenance:
    """标准出处：药典数据库导入，置信度 0.95。"""
    return Provenance(
        source_id="src-yp2020",
        confidence=0.95,
        method=ProvenanceMethod.DB_IMPORT,
    )
