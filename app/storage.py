import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import openpyxl
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from app.schemas import EnrichedLead

DATA_DIR = Path("data")
JSON_FILE = DATA_DIR / "leads.json"
CSV_FILE = DATA_DIR / "leads.csv"
XLSX_FILE = DATA_DIR / "qualified_leads.xlsx"


class LeadStorage:
    def __init__(self):
        DATA_DIR.mkdir(exist_ok=True)
        if not JSON_FILE.exists():
            JSON_FILE.write_text("[]", encoding="utf-8")
        elif not XLSX_FILE.exists():
            existing = self.get_all_leads()
            if existing:
                self._export_xlsx(existing)

    def _normalize_domain(self, url: str) -> str:
        return urlparse(url).netloc.lower().replace("www.", "").strip("/")

    def get_all_leads(self) -> list[dict]:
        return json.loads(JSON_FILE.read_text(encoding="utf-8"))

    def get_existing_domains(self) -> set[str]:
        return {self._normalize_domain(item["website"]) for item in self.get_all_leads() if item.get("website")}

    def save_new_leads(self, leads: list[EnrichedLead], niche: str, location: str) -> list[EnrichedLead]:
        existing = self.get_all_leads()
        known_domains = self.get_existing_domains()
        added = []

        for lead in leads:
            domain = self._normalize_domain(lead.website)
            if not domain or domain in known_domains:
                continue

            existing.append({
                "created_at": datetime.now(timezone.utc).isoformat(),
                "niche": niche,
                "location": location,
                "notified": False,
                **lead.model_dump(),
            })
            known_domains.add(domain)
            added.append(lead)

        if added:
            JSON_FILE.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
            self._export_csv(existing)
            self._export_xlsx(existing)

        return added

    def get_unnotified_qualified_leads(self, min_score: int = 6) -> list[dict]:
        return [x for x in self.get_all_leads() if not x.get("notified") and x.get("icp_score", 0) >= min_score]

    def mark_leads_notified(self, websites: list[str]) -> None:
        targets = set(websites)
        records = self.get_all_leads()
        changed = False

        for item in records:
            if item.get("website") in targets and not item.get("notified"):
                item["notified"] = True
                changed = True

        if changed:
            JSON_FILE.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
            self._export_xlsx(records)

    def _export_csv(self, records: list[dict]) -> None:
        if not records:
            return
        fields = [
            "created_at", "niche", "location", "company_name", "website",
            "contact_email", "icp_score", "business_summary", "pain_points",
            "cold_email_subject", "cold_email_body", "linkedin_message", "telegram_message",
        ]
        with CSV_FILE.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields, delimiter=";")
            writer.writeheader()
            for r in records:
                outreach = r.get("outreach") or {}
                writer.writerow({
                    "created_at": r.get("created_at"),
                    "niche": r.get("niche"),
                    "location": r.get("location"),
                    "company_name": r.get("company_name"),
                    "website": r.get("website"),
                    "contact_email": r.get("contact_email"),
                    "icp_score": r.get("icp_score"),
                    "business_summary": r.get("business_summary"),
                    "pain_points": "; ".join(r.get("pain_points", [])),
                    "cold_email_subject": outreach.get("cold_email_subject"),
                    "cold_email_body": outreach.get("cold_email_body"),
                    "linkedin_message": outreach.get("linkedin_message"),
                    "telegram_message": outreach.get("telegram_message"),
                })

    def _export_xlsx(self, records: list[dict]) -> None:
        if not records:
            return

        rows = sorted(records, key=lambda x: (x.get("icp_score", 0), x.get("created_at", "")), reverse=True)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Leads"

        headers = [
            "Date", "Niche", "Location", "Company", "Website", "Email",
            "Score", "Summary", "Pain Points", "Email Subject",
            "Email Body", "LinkedIn", "Telegram",
        ]
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True)

        for idx, r in enumerate(rows, start=2):
            outreach = r.get("outreach") or {}
            pains = r.get("pain_points") or []
            ws.append([
                str(r.get("created_at", ""))[:16].replace("T", " "),
                r.get("niche", ""),
                r.get("location", ""),
                r.get("company_name", ""),
                r.get("website", ""),
                r.get("contact_email") or "",
                r.get("icp_score", 0),
                r.get("business_summary", ""),
                "\n".join(f"- {p}" for p in pains) if isinstance(pains, list) else str(pains),
                outreach.get("cold_email_subject", ""),
                outreach.get("cold_email_body", ""),
                outreach.get("linkedin_message", ""),
                outreach.get("telegram_message", ""),
            ])
            for cell in ws[idx]:
                cell.alignment = Alignment(wrap_text=True, vertical="top")

        widths = [16, 18, 14, 22, 26, 24, 8, 36, 40, 28, 48, 42, 42]
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        wb.save(XLSX_FILE)