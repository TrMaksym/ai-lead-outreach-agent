import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from starlette.middleware.cors import CORSMiddleware

from app.agent import LeadGenAgent, UpstreamModelError
from app.notifier import TelegramLeadNotifier
from app.schemas import LeadSearchRequest, LeadSearchResponse
from app.storage import XLSX_FILE, LeadStorage

logger = logging.getLogger("uvicorn.error")

agent = LeadGenAgent()
storage = LeadStorage()
notifier = TelegramLeadNotifier()
scheduler = AsyncIOScheduler()
lock = asyncio.Lock()

CAMPAIGNS = [
    LeadSearchRequest(
        our_service="AI Customer Support & Automated Appointment Booking Agent",
        target_niche="Aesthetic medicine clinics",
        location="Wroclaw",
        leads_count=3,
    ),
    LeadSearchRequest(
        our_service="AI Lead Qualification & 24/7 Inquiry Assistant",
        target_niche="Real estate agencies",
        location="Gdansk",
        leads_count=3,
    ),
    LeadSearchRequest(
        our_service="AI Document Processing & Dispatch Automation",
        target_niche="Freight forwarding logistics companies",
        location="Poznan",
        leads_count=3,
    ),
    LeadSearchRequest(
        our_service="AI Client Intake & Consultation Booking Assistant",
        target_niche="Immigration law firms",
        location="Berlin",
        leads_count=3,
    ),
    LeadSearchRequest(
        our_service="Python & AI engineers recruitment",
        target_niche="B2B SaaS companies",
        location="London",
        leads_count=3,
    ),
]


async def _flush_telegram():
    pending = storage.get_unnotified_qualified_leads(min_score=6)
    if len(pending) >= notifier.min_batch_size:
        if await notifier.notify_leads_batch(pending, export_path=XLSX_FILE):
            storage.mark_leads_notified([x["website"] for x in pending])
            logger.info(f"Sent {len(pending)} leads to Telegram")


async def run_pipeline():
    if lock.locked():
        logger.warning("Pipeline already running, skipping")
        return {"status": "already_running"}

    async with lock:
        added = 0
        try:
            logger.info("Starting lead search cycle")
            for idx, req in enumerate(CAMPAIGNS):
                if idx > 0:
                    await asyncio.sleep(3)

                try:
                    res = await agent.file_and_enrich_leads(
                        request=req,
                        known_domains=storage.get_existing_domains(),
                    )
                    new_leads = storage.save_new_leads(res.leads, req.target_niche, req.location)
                    added += len(new_leads)
                    logger.info(f"{req.target_niche} ({req.location}): found {len(res.leads)}, saved {len(new_leads)}")
                    await _flush_telegram()
                except Exception as e:
                    logger.error(f"Campaign '{req.target_niche}' failed: {e}")

            pending = storage.get_unnotified_qualified_leads(min_score=6)
            if pending:
                logger.info(f"Buffered {len(pending)}/{notifier.min_batch_size} leads")
        except asyncio.CancelledError:
            logger.info("Pipeline cancelled on shutdown")

        return {"status": "completed", "new_leads_saved": added}


@asynccontextmanager
async def lifespan(app: FastAPI):
    scheduler.add_job(
        run_pipeline,
        trigger="interval",
        hours=4,
        next_run_time=datetime.now(timezone.utc),
        id="lead_autopilot",
        replace_existing=True,
    )
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="Lead Outreach Agent", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def stats():
    job = scheduler.get_job("lead_autopilot")
    return {
        "status": "running",
        "scheduler": scheduler.running,
        "busy": lock.locked(),
        "next_run": job.next_run_time.isoformat() if job and job.next_run_time else None,
        "total_leads": len(storage.get_all_leads()),
        "telegram_enabled": notifier.enabled,
    }


@app.get("/api/leads")
def list_leads():
    return storage.get_all_leads()


@app.get("/api/leads/export")
def export_leads():
    if not XLSX_FILE.exists():
        raise HTTPException(status_code=404, detail="No leads exported yet")
    return FileResponse(
        path=XLSX_FILE,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="qualified_leads.xlsx",
    )


@app.post("/api/trigger-now")
async def trigger_now():
    res = await run_pipeline()
    return {**res, "total_leads": len(storage.get_all_leads())}


@app.post("/api/enrich-leads", response_model=LeadSearchResponse)
async def enrich_leads(request: LeadSearchRequest):
    try:
        res = await agent.file_and_enrich_leads(
            request=request,
            known_domains=storage.get_existing_domains(),
        )
        new_leads = storage.save_new_leads(res.leads, request.target_niche, request.location)
        for lead in new_leads:
            if lead.icp_score >= 6:
                await notifier.notify_new_lead(lead, request.target_niche, request.location)
        return res
    except UpstreamModelError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))