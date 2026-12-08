import html
import logging
import os
from pathlib import Path

import httpx

from app.schemas import EnrichedLead

logger = logging.getLogger("uvicorn.error")

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class TelegramLeadNotifier:
    def __init__(self):
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        self.min_batch_size = int(os.getenv("TELEGRAM_BATCH_SIZE", "3"))
        self.enabled = bool(self.bot_token and self.chat_id)
        self.base_url = f"https://api.telegram.org/bot{self.bot_token}"

    async def notify_new_lead(self, lead: EnrichedLead, niche: str, location: str) -> bool:
        if not self.enabled:
            return False

        pains = "\n".join(f"- {html.escape(p[:180])}" for p in lead.pain_points[:4])
        text = (
            f"<b>New lead ({lead.icp_score}/10)</b>\n"
            f"Company: {html.escape(lead.company_name[:100])}\n"
            f"Niche: {html.escape(niche[:80])} ({html.escape(location[:80])})\n"
            f"Site: {html.escape(lead.website)}\n"
            f"Email: {html.escape(lead.contact_email or 'n/a')}\n\n"
            f"{html.escape(lead.business_summary[:350])}\n\n"
            f"<b>Pain points:</b>\n{pains}\n\n"
            f"<b>Subject:</b> <code>{html.escape(lead.outreach.cold_email_subject[:150])}</code>\n"
            f"<b>LinkedIn:</b>\n<code>{html.escape(lead.outreach.linkedin_message[:500])}</code>\n"
            f"<b>Telegram:</b>\n<code>{html.escape(lead.outreach.telegram_message[:500])}</code>"
        )

        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {"inline_keyboard": [[{"text": "Open website", "url": lead.website}]]},
        }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.post(f"{self.base_url}/sendMessage", json=payload)
                if res.status_code != 200:
                    logger.warning(f"Telegram error {res.status_code}: {res.text}")
                    return False
                return True
        except Exception as e:
            logger.warning(f"Telegram send failed: {e}")
            return False

    async def notify_leads_batch(self, leads: list[dict], export_path: Path | None = None) -> bool:
        if not self.enabled or not leads:
            return False

        text = f"<b>Qualified leads batch ({len(leads)})</b>\n\n"
        footer = "\n<i>Full list and email bodies in the attached file.</i>"
        shown = 0

        for i, lead in enumerate(leads, start=1):
            outreach = lead.get("outreach") or {}
            raw_pitch = str(outreach.get("telegram_message", "")).strip()
            pitch = html.escape(raw_pitch[:250] + ("..." if len(raw_pitch) > 250 else ""))

            block = (
                f"<b>{i}. {html.escape(str(lead.get('company_name', ''))[:80])}</b> ({lead.get('icp_score')}/10)\n"
                f"Niche: {html.escape(str(lead.get('niche', ''))[:60])} ({html.escape(str(lead.get('location', ''))[:60])})\n"
                f"Site: {html.escape(str(lead.get('website', '')))}\n"
                f"Email: {html.escape(str(lead.get('contact_email') or 'n/a')[:100])}\n"
                f"Pitch: <code>{pitch}</code>\n\n"
            )

            if len(text) + len(block) + len(footer) > 3950:
                text += f"<i>+ {len(leads) - shown} more in the file.</i>\n"
                break

            text += block
            shown += 1

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res = await client.post(
                    f"{self.base_url}/sendMessage",
                    json={
                        "chat_id": self.chat_id,
                        "text": text + footer,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                )
                if res.status_code != 200:
                    logger.warning(f"Telegram batch error: {res.text}")
                    return False

                if export_path and export_path.exists():
                    with export_path.open("rb") as f:
                        await client.post(
                            f"{self.base_url}/sendDocument",
                            data={"chat_id": self.chat_id, "caption": f"Leads export (+{len(leads)} new)"},
                            files={"document": ("qualified_leads.xlsx", f, XLSX_MIME)},
                        )
            return True
        except Exception as e:
            logger.warning(f"Batch send failed: {e}")
            return False