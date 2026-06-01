"""Central GCP configuration — single source of truth, all values env-driven.

Every GCP module imports from here so there are no hard-coded project IDs,
bucket names, or model strings scattered across the codebase.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class GcpConfig:
    project: str
    region: str                 # Vertex AI / Cloud Run region
    bq_location: str            # BigQuery dataset location
    dataset: str                # BigQuery dataset name
    vectors_table: str          # fully-qualified code_vectors table
    mappings_table: str         # fully-qualified mappings table
    input_bucket: str
    data_bucket: str
    output_bucket: str
    gemini_model: str
    embed_model: str

    @property
    def vectors_fqn(self) -> str:
        return f"{self.project}.{self.dataset}.{self.vectors_table}"

    @property
    def mappings_fqn(self) -> str:
        return f"{self.project}.{self.dataset}.{self.mappings_table}"


@lru_cache(maxsize=1)
def get_config() -> GcpConfig:
    project = os.environ.get("GCP_PROJECT", "smart-mapping-engine")
    return GcpConfig(
        project=project,
        region=os.environ.get("GCP_REGION", "us-central1"),
        bq_location=os.environ.get("BQ_LOCATION", "US"),
        dataset=os.environ.get("BQ_DATASET", "smart_mapping"),
        vectors_table=os.environ.get("BQ_VECTORS_TABLE", "code_vectors"),
        mappings_table=os.environ.get("BQ_MAPPINGS_TABLE", "mappings"),
        input_bucket=os.environ.get("GCS_INPUT_BUCKET", f"{project}-input"),
        data_bucket=os.environ.get("GCS_DATA_BUCKET", f"{project}-data"),
        output_bucket=os.environ.get("GCS_OUTPUT_BUCKET", f"{project}-output"),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
        embed_model=os.environ.get("VERTEX_EMBED_MODEL", "text-embedding-005"),
    )
