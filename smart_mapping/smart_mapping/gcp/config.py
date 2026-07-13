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
    output_prefix: str          # optional folder prefix for outputs (e.g. "output/"
                                # in a single-bucket tenant layout); "" = bucket root
    gemini_model: str
    gemini_location: str         # Vertex endpoint for Gemini — "global" for
                                 # Gemini 3 (not yet on regional us-central1)
    embed_model: str

    # Token pricing (USD per 1M tokens) — the Vertex API returns token COUNTS
    # only, never cost, so USD is always an ESTIMATE = tokens × these rates.
    # Env-overridable because Google's published rates change; keep the cost
    # math out of the engine logic. Defaults are list prices for
    # gemini-3-flash + text-embedding-005 (verify against current pricing).
    # Note: Gemini-3 Flash is a thinking model — thought tokens are billed at
    # the OUTPUT rate, so cost folds them in with output_tokens.
    price_in_per_1m: float
    price_out_per_1m: float
    price_embed_per_1m: float

    @property
    def vectors_fqn(self) -> str:
        return f"{self.project}.{self.dataset}.{self.vectors_table}"

    @property
    def mappings_fqn(self) -> str:
        return f"{self.project}.{self.dataset}.{self.mappings_table}"

    @property
    def runs_fqn(self) -> str:
        return f"{self.project}.{self.dataset}.mapping_runs"

    @property
    def results_fqn(self) -> str:
        return f"{self.project}.{self.dataset}.mapping_results"

    def estimate_cost(self, in_tokens: int, out_tokens: int, embed_tokens: int) -> float:
        """USD estimate for a run from its token counts. The API never returns
        cost, so this is tokens × configured rates. `out_tokens` should already
        include thought tokens (billed at the output rate)."""
        return round(
            in_tokens / 1e6 * self.price_in_per_1m
            + out_tokens / 1e6 * self.price_out_per_1m
            + embed_tokens / 1e6 * self.price_embed_per_1m,
            6,
        )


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
        output_prefix=os.environ.get("GCS_OUTPUT_PREFIX", ""),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview"),
        gemini_location=os.environ.get("GEMINI_LOCATION", "global"),
        embed_model=os.environ.get("VERTEX_EMBED_MODEL", "text-embedding-005"),
        price_in_per_1m=float(os.environ.get("PRICE_IN_PER_1M", "0.50")),
        price_out_per_1m=float(os.environ.get("PRICE_OUT_PER_1M", "3.00")),
        price_embed_per_1m=float(os.environ.get("PRICE_EMBED_PER_1M", "0.025")),
    )
