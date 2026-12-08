import asyncio
import json
import logging
import os
import re

from dotenv import load_dotenv
from google import genai
from google.genai import types

from app.schemas import LeadSearchRequest, LeadSearchResponse
from app.scraper import WebLeadScraper

load_dotenv()
logger = logging.getLogger("uvicorn.error")

MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
]


class UpstreamModelError(Exception):
    def __init__(self, status_code, message):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


class LeadGenAgent:
    def __init__(self):
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY is missing")
        self.client = genai.Client(api_key=api_key)
        self.scraper = WebLeadScraper(timeout=10.0)

    def _clean_json(self, raw):
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`").removeprefix("json").strip()
        return text

    async def file_and_enrich_leads(self, request: LeadSearchRequest, known_domains=None):
        companies = await self.scraper.collect_leads_context(
            niche=request.target_niche,
            location=request.location,
            count=request.leads_count,
            known_domains=known_domains,
        )
        if not companies:
            raise UpstreamModelError(404, f"No candidates found for {request.target_niche} in {request.location}")

        schema = json.dumps(LeadSearchResponse.model_json_schema(), ensure_ascii=False)
        data = json.dumps(companies, ensure_ascii=False)
        prompt = (
            f"Analyze these scraped companies in '{request.target_niche}' ({request.location}) "
            f"and evaluate fit for our service: '{request.our_service}'.\n"
            f"Use only the provided data, do not invent companies or URLs. "
            f"Pick contact_email from emails_found or set null. Score icp_score from 1 to 10, "
            f"list 2-3 automation pain_points, and write personalized outreach messages.\n\n"
            f"Data:\n{data}\n\n"
            f"Return valid JSON matching this schema:\n{schema}"
        )

        last_err = None
        last_status = 503

        for model in MODELS:
            if model.startswith("gemma-"):
                cfg = types.GenerateContentConfig(temperature=0.4)
            else:
                cfg = types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=LeadSearchResponse,
                    temperature=0.4,
                )

            for attempt in range(2):
                try:
                    res = await self.client.aio.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=cfg,
                    )
                    if not res.text:
                        raise ValueError(f"Empty response from {model}")

                    parsed = LeadSearchResponse.model_validate_json(self._clean_json(res.text))
                    logger.info(f"Enriched leads via {model}")
                    return parsed
                except Exception as e:
                    last_err = e
                    err = str(e)

                    if "503" in err or "UNAVAILABLE" in err:
                        last_status = 503
                        logger.warning(f"{model} overloaded (503), retry {attempt + 1}/2")
                        await asyncio.sleep(2)
                        continue

                    if "429" in err or "RESOURCE_EXHAUSTED" in err:
                        last_status = 429
                        logger.warning(f"{model} rate limited (429), switching")
                        break

                    if any(code in err for code in ("404", "NOT_FOUND", "400", "INVALID_ARGUMENT")):
                        logger.warning(f"{model} unavailable, switching")
                        break

                    raise

        raise UpstreamModelError(last_status, f"All models failed: {last_err}")