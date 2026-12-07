from pydantic import BaseModel, Field


class LeadSearchRequest(BaseModel):
    our_service: str = Field(..., examples=["AI customer support automation"])
    target_niche: str = Field(..., examples=["Dental clinics"])
    location: str = Field(..., examples=["Warsaw"])
    leads_count: int = Field(default=3, ge=1, le=10)


class OutreachChannels(BaseModel):
    cold_email_subject: str
    cold_email_body: str
    linkedin_message: str
    telegram_message: str = Field(
        ..., description="Short outreach message for Telegram or WhatsApp"
    )


class EnrichedLead(BaseModel):
    company_name: str
    website: str
    business_summary: str
    icp_score: int = Field(..., ge=1, le=10)
    pain_points: list[str]
    outreach: OutreachChannels


class LeadSearchResponse(BaseModel):
    query_summary: str
    total_found: int
    leads: list[EnrichedLead]