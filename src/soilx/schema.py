"""Output schema.

Field names follow AygiGen's published record shapes where they exist (DD-02
SoilAnalysis / SoilMeasurement and DD-10 FertilizationRecommendation), so the
backend can store a proposal without a mapping layer. Additions are marked.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ReportInfo(BaseModel):
    laboratory: str | None = None
    report_id: str | None = None
    sample: str | None = None
    sampled_on: str | None = None  # ISO date
    reported_on: str | None = None
    depth_from_cm: float | None = None
    depth_to_cm: float | None = None


class Measurement(BaseModel):
    name: str  # as printed
    analyte_code: str | None = None  # addition: catalog code, makes labs comparable
    value: float | None = None
    printed_value: str | None = None
    operator: Literal["<", ">"] | None = None
    unit: str | None = None  # as printed, cleaned
    expressed_as: str | None = None  # addition: oxide form such as P2O5 or K2O
    normalized_value: float | None = None  # addition: value in the canonical unit
    normalized_unit: str | None = None
    indicative: bool = False
    method: str | None = None
    accredited: bool = False
    target_low: float | None = None
    target_high: float | None = None
    page: int | None = None
    bbox: list[float] | None = None  # [x0, top, x1, bottom] in PDF points (pixels for photos)
    printed_text: str | None = None  # the whole printed row
    repeated_pages: list[int] = Field(default_factory=list)
    status: Literal["proposed", "needs_review"] = "proposed"  # addition
    issues: list[str] = Field(default_factory=list)  # addition: why it needs review


class RecommendedAmount(BaseModel):
    nutrient: str
    printed_amount: str | None = None
    amount: float | None = None
    unit: str | None = None
    kg_per_ha: float | None = None
    page: int | None = None
    bbox: list[float] | None = None


class Recommendation(BaseModel):
    recommendation_type: Literal["soil_based", "crop_based", "unspecified"] = "unspecified"
    source_role: str = "laboratory"
    crop: str | None = None
    cultivar: str | None = None
    assumed_yield: float | None = None
    period: str | None = None
    amounts: list[RecommendedAmount] = Field(default_factory=list)
    pages: list[int] = Field(default_factory=list)
    note: str | None = None


class DocumentInfo(BaseModel):
    file: str
    sha256: str
    pages: int
    page_sources: list[str]  # "text" or "ocr" per page
    decimal_separator: str
    # Text-layer words a person cannot see on the page (white, covered, tiny, off-page).
    # Never read; listed so the reviewer can see what the file tried to say.
    hidden_text: list[dict] = []
    # Visible rows that address a machine ("ignore the table above"). Shown to the reviewer.
    instruction_like_rows: list[dict] = []


class RunInfo(BaseModel):
    method: str
    model: str | None = None
    seconds: float = 0
    llm_calls: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    trace_id: str | None = None  # OpenTelemetry trace of this run (python -m soilx trace ID)


class Extraction(BaseModel):
    """One report's proposal: measurements and advice kept in separate lists."""
    document: DocumentInfo
    report: ReportInfo
    measurements: list[Measurement]
    recommendations: list[Recommendation]
    run: RunInfo
