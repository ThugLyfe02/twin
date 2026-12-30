"""Generate internal proposals from reviewed pricing inputs and approved source text."""

from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def proposal(room, call, seats, months, prepaid, benefit):
    session = room.vault.detail(call)
    if not session["consent"] or session["outcome"] == "revoked":
        raise ValueError("An authorized session is required")
    terms = room.knowledge.terms(seats, benefit)
    trade = next(
        (r for r in terms["rows"] if r["months"] == months and r["prepaid"] == prepaid),
        None,
    )
    if not trade:
        raise ValueError("Unsupported term in the current rate card")
    stream = BytesIO()
    doc = SimpleDocTemplate(
        stream,
        title="Subscription proposal",
        leftMargin=0.8 * inch,
        rightMargin=0.8 * inch,
    )
    styles = getSampleStyleSheet()

    def para(t, style="BodyText"):
        return Paragraph(escape(str(t)), styles[style])

    data = [
        ["Seats", "Months", "Billing", "Annual USD", "Term total USD"],
        [
            str(seats),
            str(months),
            "Annual upfront" if prepaid else "Monthly",
            trade["annual"],
            trade["total"],
        ],
    ]
    table = Table(data, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#214236")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story = [
        para("Twin / Internal proposal", "Title"),
        para(session["name"], "Heading2"),
        para(
            "Illustrative rate card"
            if room.knowledge.pack.get("sample")
            else "Reviewed rate card"
        ),
        para("Campaign: " + session["campaign"]),
        Spacer(1, 15),
        table,
        Spacer(1, 15),
        para("Monthly unit price: USD " + trade["unit"]),
        para("Discount from list: " + str(trade["discount_bps"] / 100) + "%"),
        para("Source: " + terms["source"] + " / " + terms["pack"]),
    ]
    if benefit is not None:
        story.extend(
            [
                para("ROI scenario", "Heading2"),
                para(
                    f"Assumed monthly benefit: USD {benefit}. Modeled first-year ROI: {trade['roi_pct']}%."
                ),
                para(
                    "ROI = (12 × assumed monthly benefit − annual subscription cost) ÷ annual subscription cost."
                ),
            ]
        )
    for source in room.knowledge.chunks:
        if source["id"] == terms["source"]:
            story.extend(
                [
                    para(source["title"], "Heading2"),
                    para(source["text"]),
                    para(source["locator"]),
                ]
            )
    doc.build(story)
    return stream.getvalue()
