from pydantic import BaseModel, ConfigDict, Field
from ..services.garant_provenance import GarantReference


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    garant_references: list[GarantReference] = Field(default_factory=list)
    header: dict[str, str | None]
    body: str
    closing: str | None
    subject: str = ""
    issue_summary: str = ""
    factual_section: str = ""
    work_section: str = ""
    legal_section: str = ""
    legal_claims: list[str] = Field(default_factory=list)
    instruction_warning: str | None = None
    closing_section: str = ""
    # The application assembles the final text from header, subject, body and closing.
    full_text: str = ""
    used_case_ids: list[str] = []
    used_context_keys: list[str] = []
    missing_information: list[str] = []
    warnings: list[str] = []
