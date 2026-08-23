"""导出本体 JSON Schema 到 docs/generated/ontology-schema.json（A8.4 自检产物）。

用法：cd backend && uv run python scripts/export_ontology_schema.py
"""

import json
from pathlib import Path

from tcm_kg.ontology import ONTOLOGY_VERSION, export_json_schemas

ROOT = Path(__file__).resolve().parents[2]  # backend/scripts -> tcm-kg
OUT = ROOT / "docs" / "generated" / "ontology-schema.json"


def main() -> None:
    """导出全部实体/关系 JSON Schema 并写入文档目录。"""
    schemas = export_json_schemas()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "ontology_version": ONTOLOGY_VERSION,
        "model_count": len(schemas),
        "schemas": schemas,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OK: {len(schemas)} 个模型（本体 v{ONTOLOGY_VERSION}）→ {OUT}")


if __name__ == "__main__":
    main()
