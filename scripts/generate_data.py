"""Generate the simulated Project Alpha environment (50 MW data center).

Writes real .xlsx / .pdf files plus a JSON mailbox and a scripted event scenario.
The data is deliberately a little messy (missing dates, inconsistent vendor names,
claims in cover letters that contradict the datasheets) so the agent has to look
across sources and notice gaps.

Run:  .venv/bin/python scripts/generate_data.py
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table

ROOT = Path(__file__).resolve().parents[1] / "data" / "project_alpha"
STYLES = getSampleStyleSheet()


# ---------------------------------------------------------------- helpers
def write_xlsx(path: Path, sheet: str, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3A5F")
    for r in rows:
        ws.append(r)
    for col in ws.columns:
        width = max(len(str(c.value or "")) for c in col) + 2
        ws.column_dimensions[col[0].column_letter].width = min(width, 60)
    wb.save(path)


def write_pdf(path: Path, title: str, blocks: list) -> None:
    """blocks: str paragraphs, ('h', text) headings, ('table', rows), or 'PAGEBREAK'."""
    path.parent.mkdir(parents=True, exist_ok=True)
    story = [Paragraph(title, STYLES["Title"]), Spacer(1, 8)]
    for b in blocks:
        if b == "PAGEBREAK":
            story.append(PageBreak())
        elif isinstance(b, tuple) and b[0] == "h":
            story.append(Paragraph(b[1], STYLES["Heading3"]))
        elif isinstance(b, tuple) and b[0] == "table":
            story.append(Table(b[1]))
            story.append(Spacer(1, 6))
        else:
            story.append(Paragraph(b, STYLES["BodyText"]))
            story.append(Spacer(1, 4))
    SimpleDocTemplate(str(path), pagesize=LETTER, title=title).build(story)


# ---------------------------------------------------------------- vendors
VENDORS = [
    ["V-01", "Voltline Power Systems", "Rhea Patel", "rhea.patel@voltline.example", "+1-512-555-0101", "Switchgear; Switchboards", 4.1],
    ["V-02", "Northstar Electric", "Tom Becker", "t.becker@northstar-electric.example", "+1-512-555-0102", "Switchgear; Busway", 4.6],
    ["V-03", "Meridian Switchgear Co.", "Ana Ruiz", "ana.ruiz@meridiansg.example", "+1-512-555-0103", "Switchgear", 3.9],
    ["V-04", "ABC Electricals", "Sam Okafor", "s.okafor@abcelectricals.example", "+1-512-555-0104", "Conduit; Cable; Panelboards", 3.7],
    ["V-05", "PolarFlow Cooling", "Lena Hart", "lena.hart@polarflow.example", "+1-512-555-0105", "CRAH; Chillers", 4.3],
    ["V-06", "Ironclad Structural", "Mike Duran", "mduran@ironclad.example", "+1-512-555-0106", "Structural steel", 4.0],
    ["V-07", "Halden Generators", "Priya Nair", "pnair@halden-gen.example", "+1-512-555-0107", "Generators; ATS", 4.4],
    ["V-08", "SafeGuard Fire", "Jin Kim", "j.kim@safeguardfire.example", "+1-512-555-0108", "Fire suppression", 3.8],
    ["V-09", "GridLink UPS", "Omar Haddad", "o.haddad@gridlink.example", "+1-512-555-0109", "UPS; Batteries", 4.2],
]

# ---------------------------------------------------------------- submittals
# Project clock starts 2026-12-03. Messiness on purpose:
#  - SUB-108 has no required date (it is in the OAC minutes instead)
#  - SUB-109 vendor written "Safeguard Fire Protection" (directory: "SafeGuard Fire")
#  - SUB-110 vendor written "ABC Electrical"
SUBMITTALS = [
    ["SUB-101", "26 05 19", "LV power cable product data", "Electrical", "ABC Electricals", "2026-11-05", "2026-11-04", "Approved", "ELEC-200", "-", ""],
    ["SUB-103", "26 05 43", "Duct bank shop drawings", "Electrical", "ABC Electricals", "2026-11-10", "2026-11-12", "Under Review", "ELEC-200", "Engineer", "Reviewer on leave until 12/07"],
    ["SUB-104", "26 24 16", "Panelboards shop drawings", "Electrical", "ABC Electricals", "2026-11-20", "", "Pending", "PROC-104", "Vendor", ""],
    ["SUB-105", "05 12 00", "Structural steel connection calcs", "Structural", "Ironclad Structural", "2026-11-28", "", "Pending", "STR-120", "Vendor", ""],
    ["SUB-106", "23 81 23", "CRAH unit product data", "Mechanical", "PolarFlow Cooling", "2026-11-17", "", "Pending", "PROC-106", "Vendor", ""],
    ["SUB-107", "26 32 13", "Generator set shop drawings", "Electrical", "Halden Generators", "2026-11-24", "", "Pending", "PROC-107", "Vendor", ""],
    ["SUB-108", "26 33 53", "UPS product data", "Electrical", "GridLink UPS", "", "", "Pending", "PROC-108", "Vendor", "Due date TBC - see OAC minutes"],
    ["SUB-109", "21 13 13", "Fire suppression shop drawings", "Fire Protection", "Safeguard Fire Protection", "2026-11-19", "2026-11-10", "Revise & Resubmit", "PROC-109", "Vendor", "Returned 11/14 - resubmittal due 11/19"],
    ["SUB-110", "26 05 33", "Raceway and boxes product data", "Electrical", "ABC Electrical", "2026-12-10", "", "Pending", "ELEC-260", "Vendor", ""],
    ["SUB-111", "26 36 00", "Automatic transfer switch product data", "Electrical", "Halden Generators", "2026-12-15", "", "Pending", "PROC-107", "Vendor", ""],
    ["SUB-112", "26 05 26", "Grounding and bonding product data", "Electrical", "ABC Electricals", "2026-10-20", "2026-10-19", "Approved", "ELEC-200", "-", ""],
]

# ---------------------------------------------------------------- schedule
# ID, name, package, start, finish, dur, preds, total float, critical, %complete, status
SCHEDULE = [
    ["MS-000", "Notice to proceed", "Milestone", "2026-03-02", "2026-03-02", 0, "", 0, "Y", 100, "Complete"],
    ["CIV-100", "Site work and foundations", "Civil", "2026-03-09", "2026-07-31", 105, "MS-000", 0, "Y", 100, "Complete"],
    ["STR-120", "Structural steel erection", "Structural", "2026-08-03", "2026-12-18", 100, "CIV-100", 5, "N", 70, "In Progress"],
    ["ELEC-200", "Underground conduit and duct banks", "Electrical", "2026-10-05", "2026-11-27", 40, "CIV-100", 0, "Y", 75, "Delayed"],
    ["ELEC-230", "MV feeder cable pulling", "Electrical", "2026-11-30", "2027-01-15", 35, "ELEC-200", 3, "N", 0, "Not Started"],
    ["ELEC-260", "Electrical rough-in data halls 1-2", "Electrical", "2026-12-07", "2027-02-26", 60, "ELEC-200; STR-120", 8, "N", 0, "Not Started"],
    ["PROC-104", "Panelboards fabrication and delivery", "Electrical", "2026-12-01", "2027-01-29", 44, "SUB-104 approval", 0, "Y", 0, "Waiting on submittal"],
    ["ELEC-220", "Panelboard installation", "Electrical", "2027-02-01", "2027-02-26", 20, "PROC-104", 0, "Y", 0, "Not Started"],
    ["PROC-106", "CRAH fabrication and delivery", "Mechanical", "2026-12-07", "2027-02-19", 55, "SUB-106 approval", 20, "N", 0, "Waiting on submittal"],
    ["MECH-310", "CRAH installation", "Mechanical", "2027-02-22", "2027-03-26", 25, "PROC-106; STR-120", 20, "N", 0, "Not Started"],
    ["PROC-107", "Generator fabrication and delivery", "Electrical", "2026-12-01", "2027-03-12", 74, "SUB-107 approval", 0, "Y", 0, "Waiting on submittal"],
    ["ELEC-240", "Generator set installation", "Electrical", "2027-03-15", "2027-04-09", 20, "PROC-107", 0, "Y", 0, "Not Started"],
    ["PROC-108", "UPS fabrication and delivery", "Electrical", "2026-12-14", "2027-02-26", 55, "SUB-108 approval", 10, "N", 0, "Waiting on submittal"],
    ["ELEC-250", "UPS installation", "Electrical", "2027-03-01", "2027-03-19", 15, "PROC-108", 10, "N", 0, "Not Started"],
    ["PROC-109", "Fire suppression fabrication", "Fire Protection", "2026-12-07", "2027-03-05", 65, "SUB-109 approval", 30, "N", 0, "Waiting on submittal"],
    ["FP-400", "Fire suppression installation", "Fire Protection", "2027-03-08", "2027-05-14", 50, "PROC-109; STR-120", 30, "N", 0, "Not Started"],
    ["PROC-110", "480V switchgear award and PO", "Electrical", "2027-01-04", "2027-03-15", 50, "", 0, "Y", 0, "Not Started"],
    ["PROC-111", "480V switchgear fabrication and delivery", "Electrical", "2027-03-16", "2027-07-02", 78, "PROC-110", 0, "Y", 0, "Not Started"],
    ["ELEC-210", "480V switchgear installation", "Electrical", "2027-07-05", "2027-08-13", 30, "PROC-111; ELEC-230", 0, "Y", 0, "Not Started"],
    ["CX-900", "Integrated systems testing", "Commissioning", "2027-09-06", "2027-10-01", 20, "ELEC-210; ELEC-240; ELEC-250; MECH-310; FP-400", 0, "Y", 0, "Not Started"],
    ["MS-999", "Substantial completion", "Milestone", "2027-10-15", "2027-10-15", 0, "CX-900", 0, "Y", 0, "Not Started"],
]

PURCHASE_ORDERS = [
    ["PO-2041", "ABC Electricals", "4in Sch40 PVC conduit", 12000, "ft", 7200, "2026-11-16", "2026-12-12", 86400, "Partially delivered", "Balance promised 12/12"],
    ["PO-2050", "Halden Generators", "2.5 MW diesel generator sets (x4)", 4, "ea", 0, "2027-03-12", "", 5960000, "Open", "Release pending SUB-107"],
    ["PO-2055", "PolarFlow Cooling", "CRAH units 150 kW (x24)", 24, "ea", 0, "2027-02-19", "", 2304000, "Open", "Release pending SUB-106"],
    ["PO-2060", "GridLink UPS", "1.2 MW modular UPS (x6)", 6, "ea", 0, "2027-02-26", "", 3120000, "Open", "Release pending SUB-108"],
]

RFI_LOG = [
    ["RFI-015", "Grounding grid depth at substation pad", "2026-10-28", "2026-11-04", "Closed", "Civil EOR", "Answered 11/03"],
    ["RFI-017", "Storm drain conflict with duct bank DB-3", "2026-11-12", "2026-11-19", "Open", "Civil EOR", "No response; ELEC-200 crew working around DB-3"],
    ["RFI-019", "Data hall 2 cable tray elevation", "2026-11-25", "2026-12-02", "Open", "Electrical EOR", ""],
]


def gen_spreadsheets() -> None:
    write_xlsx(ROOT / "vendors" / "vendor_directory.xlsx", "Vendors",
               ["Vendor ID", "Vendor Name", "Contact", "Email", "Phone", "Packages", "Rating"], VENDORS)
    write_xlsx(ROOT / "registers" / "submittal_register.xlsx", "Submittals",
               ["Submittal No", "Spec Section", "Description", "Package", "Vendor", "Required By", "Received",
                "Status", "Linked Activity", "Ball in Court", "Remarks"], SUBMITTALS)
    write_xlsx(ROOT / "schedule" / "project_schedule.xlsx", "Schedule",
               ["Activity ID", "Activity Name", "Package", "Start", "Finish", "Duration (d)", "Predecessors",
                "Total Float (d)", "Critical", "% Complete", "Status"], SCHEDULE)
    write_xlsx(ROOT / "procurement" / "purchase_orders.xlsx", "POs",
               ["PO No", "Vendor", "Item", "Qty", "Unit", "Qty Delivered", "Need Date", "Promised Date",
                "Value (USD)", "Status", "Notes"], PURCHASE_ORDERS)
    write_xlsx(ROOT / "registers" / "rfi_log.xlsx", "RFIs",
               ["RFI No", "Subject", "Issued", "Response Due", "Status", "Assigned To", "Remarks"], RFI_LOG)


# ---------------------------------------------------------------- PDFs
def gen_spec() -> None:
    write_pdf(ROOT / "specs" / "26_24_13_low_voltage_switchgear.pdf", "Section 26 24 13 - Low-Voltage Switchgear", [
        "Project Alpha - 50 MW Data Center. Issued for Construction, Rev 2, 2026-09-14.",
        ("h", "PART 1 - GENERAL"),
        "1.5.A Warranty: Manufacturer warranty of not less than 24 months from energization.",
        "1.6.A Delivery: Switchgear shall be delivered to site no later than 2027-07-02 to support activity ELEC-210.",
        "1.6.B Budget: Package budget is USD 500,000 including start-up and testing.",
        ("h", "PART 2 - PRODUCTS"),
        "2.1.A Rated voltage: 480Y/277 V, 3-phase, 4-wire, 60 Hz.",
        "2.1.B Main bus continuous rating: 4000 A.",
        "2.1.C Short-circuit current rating: not less than 65 kA symmetrical at 480 V.",
        "2.1.D Bus material: tin-plated copper. Aluminum bus is not acceptable.",
        "2.1.E Enclosure: NEMA 1, front and rear accessible.",
        "2.2.A Construction shall be listed to UL 1558 and comply with ANSI C37.20.1.",
        "2.2.B Arc-resistant construction, Type 2B, tested per IEEE C37.20.7, shall be included in the base price.",
        "2.3.A Main and feeder breakers: drawout low-voltage power circuit breakers per ANSI C37.13.",
        "2.3.B Trip units: LSIG with energy-reducing maintenance switch per NEC 240.87.",
        "2.4.A Metering: revenue-grade power meter on each main with Modbus TCP communication.",
        ("h", "PART 3 - EXECUTION"),
        "3.2.A Factory witness testing required. Field start-up and testing by manufacturer included.",
    ])


QUOTES = {
    "voltline": ("Voltline Power Systems", "QT-VL-2291", "2026-11-20", [
        "Cover letter: We are pleased to offer our LV switchgear line-up. Our offer is fully compliant with the project specification.",
        ("h", "Commercial"),
        ("table", [["Item", "Value"], ["Total price (incl. start-up)", "USD 438,500"], ["Lead time", "14 weeks after receipt of order"],
                   ["Validity", "45 days"], ["Payment", "Net 30"], ["Warranty", "18 months from shipment"]]),
        "PAGEBREAK",
        ("h", "Technical data"),
        ("table", [["Parameter", "Offered"], ["Voltage", "480Y/277 V, 3ph 4w, 60 Hz"], ["Main bus", "4000 A"],
                   ["Short-circuit rating", "50 kA symmetrical at 480 V"], ["Bus material", "Tin-plated copper"],
                   ["Enclosure", "NEMA 1, front/rear access"], ["Listing", "UL 1558 / ANSI C37.20.1"],
                   ["Arc resistance", "Type 2B per IEEE C37.20.7 (included)"], ["Breakers", "Drawout, ANSI C37.13"],
                   ["Trip units", "LSIG with ERMS"], ["Metering", "Revenue-grade meter, Modbus TCP"]]),
    ]),
    "northstar": ("Northstar Electric", "NE-Q-7713", "2026-11-22", [
        "Cover letter: Northstar Electric offers the following in accordance with Section 26 24 13 Rev 2.",
        ("h", "Commercial"),
        ("table", [["Item", "Value"], ["Total price", "USD 486,900"], ["Field start-up and testing", "Excluded - available at USD 12,400"],
                   ["Lead time", "16 weeks after receipt of order"], ["Validity", "60 days"], ["Payment", "Net 45"],
                   ["Warranty", "24 months from energization"]]),
        "PAGEBREAK",
        ("h", "Technical data"),
        ("table", [["Parameter", "Offered"], ["Voltage", "480Y/277 V, 3ph 4w, 60 Hz"], ["Main bus", "4000 A"],
                   ["Short-circuit rating", "65 kA symmetrical at 480 V"], ["Bus material", "Tin-plated copper"],
                   ["Enclosure", "NEMA 1, front/rear access"], ["Listing", "UL 1558 / ANSI C37.20.1"],
                   ["Arc resistance", "Type 2B per IEEE C37.20.7 (included)"], ["Breakers", "Drawout, ANSI C37.13"],
                   ["Trip units", "LSIG with ERMS per NEC 240.87"], ["Metering", "Revenue-grade meter per main, Modbus TCP"]]),
    ]),
    "meridian": ("Meridian Switchgear Co.", "MSC-26-0412", "2026-11-25", [
        "Cover letter: Our proposal complies with the specification except as noted in the technical data.",
        ("h", "Commercial"),
        ("table", [["Item", "Value"], ["Total price (incl. start-up)", "USD 472,000"], ["Lead time", "20 weeks after approved drawings"],
                   ["Validity", "30 days"], ["Payment", "30% with order, balance net 30"], ["Warranty", "24 months from energization"]]),
        "PAGEBREAK",
        ("h", "Technical data"),
        ("table", [["Parameter", "Offered"], ["Voltage", "480Y/277 V, 3ph 4w, 60 Hz"], ["Main bus", "4000 A"],
                   ["Short-circuit rating", "65 kA symmetrical at 480 V"], ["Bus material", "Copper or aluminum per factory standard"],
                   ["Enclosure", "NEMA 1, front/rear access"], ["Listing", "UL 1558"],
                   ["Arc resistance", "Type 2B available as option, add USD 28,000 (not included)"],
                   ["Breakers", "Drawout, ANSI C37.13"], ["Trip units", "LSIG"], ["Metering", "Revenue-grade meter, Modbus TCP"]]),
    ]),
}


def gen_quotes() -> None:
    for key, (vendor, qno, date, blocks) in QUOTES.items():
        write_pdf(ROOT / "procurement" / "quotes" / f"quote_{key}.pdf",
                  f"{vendor} - Quotation {qno}",
                  [f"Date: {date}. Project: Project Alpha 50 MW Data Center. Package: 480V Switchgear (Section 26 24 13).", *blocks])


def gen_minutes() -> None:
    write_pdf(ROOT / "minutes" / "oac_meeting_34_2026-11-26.pdf", "OAC Meeting #34 - Minutes (2026-11-26)", [
        "Attendees: Owner PM, GC PM (Dana Lee), GC Project Engineer, Electrical EOR, Civil EOR (absent).",
        ("h", "34.1 Submittals"),
        "34.1.1 GridLink UPS committed at OAC #33 to deliver SUB-108 UPS product data by 2026-11-21. Not yet received. GC to follow up.",
        "34.1.2 SUB-103 duct bank shop drawings with Electrical EOR; reviewer on leave until 2026-12-07.",
        "34.1.3 Generator submittal SUB-107 is on the critical path. Any slip to PROC-107 delays ELEC-240 and commissioning.",
        ("h", "34.2 Procurement"),
        "34.2.1 480V switchgear package (Section 26 24 13): Owner approved a budget of USD 500,000. Award and PO required by 2027-03-15.",
        "34.2.2 Three quotes received: Voltline, Northstar, Meridian. Technical review not yet performed.",
        ("h", "34.3 Schedule"),
        "34.3.1 ELEC-200 underground conduit is behind. ABC Electricals reports short shipment of 4in PVC conduit on PO-2041 and an unresolved storm drain conflict at DB-3 (RFI-017).",
        "34.3.2 ELEC-230 MV feeder pulling cannot start until DB-3 duct bank is complete.",
        ("h", "34.4 Action items"),
        "A-34-1 GC to chase overdue submittals. A-34-2 Civil EOR to answer RFI-017. A-34-3 GC to complete switchgear bid evaluation.",
    ])


DAILY_REPORTS = [
    ("2026-11-24", "Clear", "ABC Electricals 8 of 10 planned", "Duct banks DB-1, DB-2 encased. DB-3 trench open; storm drain encountered at STA 3+40, work stopped pending RFI-017."),
    ("2026-11-25", "Rain 1.2in", "ABC Electricals 0", "Rain day. Trenches flooded, pumped out. No electrical progress."),
    ("2026-11-30", "Clear", "ABC Electricals 6 of 10 planned", "DB-4 conduit placement. 4in PVC conduit running out - PO-2041 short shipped (7,200 of 12,000 ft received). Crew reduced."),
    ("2026-12-01", "Clear", "ABC Electricals 6 of 10 planned", "DB-4 continued. DB-3 still blocked by RFI-017. Foreman reports remaining conduit sufficient for ~2 days."),
    ("2026-12-02", "Cloudy", "ABC Electricals 4 of 10 planned", "Conduit stock exhausted at end of shift. Crew partially demobilized to other site. ELEC-200 at ~75%."),
]


def gen_daily_reports() -> None:
    for date, weather, manpower, notes in DAILY_REPORTS:
        write_pdf(ROOT / "daily_reports" / f"daily_report_{date}.pdf", f"Daily Construction Report - {date}", [
            f"Project Alpha - 50 MW Data Center. Weather: {weather}.",
            f"Electrical manpower: {manpower}.",
            f"Activity ELEC-200 Underground conduit and duct banks: {notes}",
        ])


# ---------------------------------------------------------------- mailbox + scenario
MAILBOX = [
    {"id": "M-0001", "folder": "inbox", "date": "2026-11-21", "from": "o.haddad@gridlink.example", "to": "pe@projectalpha.example",
     "subject": "RE: SUB-108 UPS product data", "body": "Hi, the UPS product data is with our engineering team, we expect to send it next week. Regards, Omar"},
    {"id": "M-0002", "folder": "inbox", "date": "2026-11-27", "from": "s.okafor@abcelectricals.example", "to": "pe@projectalpha.example",
     "subject": "PO-2041 conduit balance", "body": "Balance of 4,800 ft of 4in PVC conduit is scheduled to ship to arrive 2026-12-12. Sam"},
    {"id": "M-0003", "folder": "sent", "date": "2026-11-14", "from": "pe@projectalpha.example", "to": "j.kim@safeguardfire.example",
     "subject": "SUB-109 returned - Revise & Resubmit", "body": "Jin, SUB-109 returned R&R. Please resubmit by 2026-11-19 addressing comments 1-6."},
]

# day offsets from 2026-12-03 (day 0). These arrive only when the simulated clock reaches the day.
SCENARIO = [
    {"day": 1, "type": "email", "title": "Halden replies on SUB-107 with a delivery slip",
     "email": {"from": "pnair@halden-gen.example", "subject": "RE: SUB-107 Generator set shop drawings",
               "body": "Apologies for the delay. Shop drawings for SUB-107 will be submitted on 2026-12-09. Please note our engine supplier has advised a slip: generator delivery moves from 2027-03-12 to 2027-04-02. Priya"}},
    {"day": 2, "type": "email", "title": "PolarFlow submits SUB-106",
     "email": {"from": "lena.hart@polarflow.example", "subject": "RE: SUB-106 CRAH unit product data",
               "body": "Please find the CRAH product data for SUB-106 submitted today via the portal. Lena"}},
    {"day": 2, "type": "email", "title": "ABC Electricals: SUB-104 date and conduit slip",
     "email": {"from": "s.okafor@abcelectricals.example", "subject": "RE: SUB-104 Panelboards shop drawings",
               "body": "SUB-104 panelboard shop drawings will be issued 2026-12-11. Separately, the PO-2041 conduit balance is now 2026-12-19, not 12/12, due to resin shortage at the plant. Sam"}},
    {"day": 3, "type": "document", "title": "RFI-017 answered by Civil EOR",
     "document": {"name": "rfi_017_response.txt", "folder": "rfis",
                  "text": "RFI-017 RESPONSE (2026-12-06): Lower duct bank DB-3 by 18 in at STA 3+40 to clear storm drain. Provide 3 in concrete cover. No change to conduit quantity. - Civil EOR"}},
    {"day": 5, "type": "email", "title": "Voltline revises its price",
     "email": {"from": "rhea.patel@voltline.example", "subject": "Quotation QT-VL-2291 price revision",
               "body": "Due to copper price movement, QT-VL-2291 is revised to USD 456,000 effective immediately. Lead time unchanged. Rhea"}},
]


def gen_mail_and_scenario() -> None:
    (ROOT / "mail").mkdir(parents=True, exist_ok=True)
    (ROOT / "mail" / "mailbox.json").write_text(json.dumps(MAILBOX, indent=2))
    (ROOT / "scenario").mkdir(parents=True, exist_ok=True)
    (ROOT / "scenario" / "events.json").write_text(json.dumps(
        {"project_start": "2026-12-03", "events": SCENARIO}, indent=2))
    (ROOT / "project.json").write_text(json.dumps({
        "project_id": "ALPHA", "name": "Project Alpha - 50 MW Data Center", "location": "Austin, TX",
        "gc_project_manager": "Dana Lee", "agent_mailbox": "pe@projectalpha.example",
        "substantial_completion": "2027-10-15",
        "contacts": [
            {"name": "Dana Lee", "role": "GC Project Manager", "email": "dana.lee@projectalpha.example"},
            {"name": "Marcus Webb", "role": "Owner's Project Manager", "email": "m.webb@alpha-owner.example"},
            {"name": "Electrical EOR", "role": "Electrical Engineer of Record", "email": "elec.eor@designfirm.example"},
            {"name": "Civil EOR", "role": "Civil Engineer of Record", "email": "civil.eor@designfirm.example"},
        ],
    }, indent=2))


def main() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    gen_spreadsheets()
    gen_spec()
    gen_quotes()
    gen_minutes()
    gen_daily_reports()
    gen_mail_and_scenario()
    files = sorted(p.relative_to(ROOT) for p in ROOT.rglob("*") if p.is_file())
    print(f"Generated {len(files)} files in {ROOT}")
    for f in files:
        print("  ", f)


if __name__ == "__main__":
    main()
