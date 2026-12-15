"""Excel (.xlsx) and PDF (.pdf) report exporters for fleet trip summaries."""

from __future__ import annotations

from io import BytesIO
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .reporting import ReportSummary

EXCEL_HEADERS = [
    "Vehicle Number",
    "Start Location",
    "End Location",
    "Trips Expected",
    "Trips Completed",
    "Distance Travelled (km)",
]


def export_summary_to_xlsx(summary: ReportSummary) -> bytes:
    """Render a ReportSummary into a formatted Excel workbook (.xlsx) byte stream."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Tanker Report"

    title_font = Font(name="Calibri", size=14, bold=True, color="0F172A")
    meta_font = Font(name="Calibri", size=10, italic=True, color="475569")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="0F4C81", end_color="0F4C81", fill_type="solid")
    total_font = Font(name="Calibri", size=11, bold=True, color="0F172A")
    total_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    zero_fill = PatternFill(start_color="FDE2E1", end_color="FDE2E1", fill_type="solid")
    amber_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    thin_border = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )

    ws["A1"] = "Water Tanker Fleet Trip & Mileage Report"
    ws["A1"].font = title_font
    ws["A2"] = (
        f"Period: {summary.period_type.value.upper()} "
        f"({summary.start_date.isoformat()} to {summary.end_date.isoformat()}) | "
        f"Generated (IST): {summary.generated_at_ist}"
    )
    ws["A2"].font = meta_font

    header_row_idx = 4
    for col_idx, header in enumerate(EXCEL_HEADERS, start=1):
        cell = ws.cell(row=header_row_idx, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = thin_border
        cell.alignment = Alignment(
            horizontal="right" if col_idx >= 4 else "left",
            vertical="center",
        )
    ws.row_dimensions[header_row_idx].height = 24
    ws.freeze_panes = f"A{header_row_idx + 1}"

    row_idx = header_row_idx + 1
    for item in summary.rows:
        values = [
            item.vehicle_number,
            item.start_location,
            item.end_location,
            item.trips_expected,
            item.trips_completed,
            round(item.distance_travelled_km, 2),
        ]
        highlight_fill = None
        if item.trips_expected > 0 and item.trips_completed == 0:
            highlight_fill = zero_fill
        elif item.trips_completed < item.trips_expected:
            highlight_fill = amber_fill

        for col_idx, val in enumerate(values, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.border = thin_border
            if highlight_fill is not None:
                cell.fill = highlight_fill
            if col_idx >= 4:
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")
            if col_idx == 6:
                cell.number_format = "0.00"
        row_idx += 1

    total_values = [
        "TOTAL",
        "",
        "",
        summary.total_trips_expected,
        summary.total_trips_completed,
        round(summary.total_distance_km, 2),
    ]
    for col_idx, val in enumerate(total_values, start=1):
        cell = ws.cell(row=row_idx, column=col_idx, value=val)
        cell.font = total_font
        cell.fill = total_fill
        cell.border = thin_border
        cell.alignment = Alignment(
            horizontal="right" if col_idx >= 4 else "left",
            vertical="center",
        )
        if col_idx == 6:
            cell.number_format = "0.00"

    # Auto-fit column widths (excluding merged/banner cells in rows 1-2)
    for col_idx, header in enumerate(EXCEL_HEADERS, start=1):
        max_len = len(header)
        for r in range(header_row_idx + 1, row_idx + 1):
            cell_val = ws.cell(row=r, column=col_idx).value
            if cell_val is not None:
                max_len = max(max_len, len(str(cell_val)))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 5, 45)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


class _NumberedCanvas(canvas.Canvas):
    """ReportLab canvas rendering 'Page X of Y' in the landscape footer."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []

    def showPage(self) -> None:  # noqa: N802
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_page_number(total_pages)
            super().showPage()
        super().save()

    def _draw_page_number(self, page_count: int) -> None:
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748B"))
        self.drawRightString(
            landscape(A4)[0] - 15 * mm,
            8 * mm,
            f"Page {self._pageNumber} of {page_count}",
        )


def export_summary_to_pdf(summary: ReportSummary) -> bytes:
    """Render a ReportSummary into a landscape A4 PDF report with KPI summary and page numbers."""
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title="Water Tanker Fleet Report",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontSize=15,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "ReportMeta",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#475569"),
        spaceAfter=8,
    )
    cell_style = ParagraphStyle(
        "CellText",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=10,
    )

    elements = [
        Paragraph("Water Tanker Fleet Trip &amp; Mileage Report", title_style),
        Paragraph(
            escape(
                f"Period: {summary.period_type.value.upper()} "
                f"({summary.start_date.isoformat()} to {summary.end_date.isoformat()}) | "
                f"Generated (IST): {summary.generated_at_ist}"
            ),
            meta_style,
        ),
    ]

    # Top KPI summary strip
    kpi_table = Table(
        [
            [
                "Fleet Rows",
                "Trips Expected",
                "Trips Completed",
                "Completion %",
                "Distance (km)",
                "Manual Overrides",
            ],
            [
                str(len(summary.rows)),
                str(summary.total_trips_expected),
                str(summary.total_trips_completed),
                f"{summary.overall_completion_pct:.1f}%",
                f"{summary.total_distance_km:.2f}",
                str(summary.total_manual_overrides),
            ],
        ],
        colWidths=[42 * mm, 44 * mm, 44 * mm, 42 * mm, 48 * mm, 48 * mm],
    )
    kpi_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#334155")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8),
                ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 1), (-1, 1), 11),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(kpi_table)
    elements.append(Spacer(1, 6 * mm))

    table_data: list[list] = [EXCEL_HEADERS]
    row_styles: list[tuple] = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F4C81")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("ALIGN", (0, 0), (2, -1), "LEFT"),
        ("ALIGN", (3, 0), (5, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]

    for idx, item in enumerate(summary.rows, start=1):
        table_data.append(
            [
                item.vehicle_number,
                Paragraph(escape(item.start_location), cell_style),
                Paragraph(escape(item.end_location), cell_style),
                str(item.trips_expected),
                str(item.trips_completed),
                f"{item.distance_travelled_km:.2f}",
            ]
        )
        if item.trips_expected > 0 and item.trips_completed == 0:
            row_styles.append(("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#FDE2E1")))
        elif item.trips_completed < item.trips_expected:
            row_styles.append(("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#FEF3C7")))

    total_idx = len(table_data)
    table_data.append(
        [
            "TOTAL",
            "",
            "",
            str(summary.total_trips_expected),
            str(summary.total_trips_completed),
            f"{summary.total_distance_km:.2f}",
        ]
    )
    row_styles.extend(
        [
            ("BACKGROUND", (0, total_idx), (-1, total_idx), colors.HexColor("#E2E8F0")),
            ("FONTNAME", (0, total_idx), (-1, total_idx), "Helvetica-Bold"),
            ("FONTSIZE", (0, total_idx), (-1, total_idx), 9.5),
        ]
    )

    data_table = Table(
        table_data,
        colWidths=[38 * mm, 66 * mm, 66 * mm, 30 * mm, 32 * mm, 36 * mm],
        repeatRows=1,
    )
    data_table.setStyle(TableStyle(row_styles))
    elements.append(data_table)

    doc.build(elements, canvasmaker=_NumberedCanvas)
    return buf.getvalue()
