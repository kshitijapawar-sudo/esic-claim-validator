"""Create a proper test claim ZIP with a real hospital bill PDF for testing."""
import os, sys, zipfile, io
sys.path.insert(0, '.')

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    HAS_REPORTLAB = True
except ImportError:
    HAS_REPORTLAB = False
    print("reportlab not installed, using raw PDF")

def _create_with_reportlab():
    """Create PDF using reportlab with clean digital text."""
    pdf_buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        pdf_buffer,
        pagesize=A4,
        rightMargin=30,
        leftMargin=30,
        topMargin=30,
        bottomMargin=30
    )
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'Title',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=16,
        leading=20,
        alignment=1, # Center
        spaceAfter=6
    )
    subtitle_style = ParagraphStyle(
        'Subtitle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9,
        leading=12,
        alignment=1, # Center
        spaceAfter=15
    )
    section_style = ParagraphStyle(
        'Section',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=12,
        leading=16,
        spaceAfter=10
    )
    text_style = ParagraphStyle(
        'Text',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9,
        leading=13
    )
    table_header_style = ParagraphStyle(
        'TableHeader',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=9,
        leading=11,
        textColor=colors.whitesmoke
    )
    table_cell_style = ParagraphStyle(
        'TableCell',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=10
    )
    
    story = []
    
    # Hospital Info
    # Using 'FORTIS HOSPITAL LTD' to trigger exact NABH matching
    story.append(Paragraph("FORTIS HOSPITAL LTD", title_style))
    story.append(Paragraph("Mulund Goregaon Link Road, Mulund West, Mumbai, Maharashtra 400078<br/>NABH Accredited Hospital &middot; Tel: 022-67994155", subtitle_style))
    story.append(Spacer(1, 10))
    
    # Bill Header
    story.append(Paragraph("FINAL IPD BILL &amp; RECONCILIATION SUMMARY", section_style))
    story.append(Spacer(1, 5))
    
    # Patient Meta Data Table
    meta_data = [
        [Paragraph("<b>Patient Name:</b> Rajesh Kumar Sharma", text_style), Paragraph("<b>IPD No:</b> IPD/2025/12345", text_style)],
        [Paragraph("<b>Admission Date:</b> 10-01-2025", text_style), Paragraph("<b>Discharge Date:</b> 15-01-2025", text_style)],
        [Paragraph("<b>Age / Sex:</b> 45 Yrs / Male", text_style), Paragraph("<b>Ward/Bed Category:</b> General Ward", text_style)],
        [Paragraph("<b>ESIC Insurance No:</b> 4192834567", text_style), Paragraph("<b>Primary Diagnosis:</b> Appendicitis with Peritonitis", text_style)],
        [Paragraph("<b>Consulting Doctor:</b> Dr. Pradeep Mehta (MS)", text_style), Paragraph("<b>Accreditation:</b> NABH Accredited", text_style)]
    ]
    
    t_meta = Table(meta_data, colWidths=[270, 270])
    t_meta.setStyle(TableStyle([
        ('VALIGN', (0,0), (-1,-1), 'TOP'),
        ('BOTTOMPADDING', (0,0), (-1,-1), 4),
        ('TOPPADDING', (0,0), (-1,-1), 4),
    ]))
    story.append(t_meta)
    story.append(Spacer(1, 20))
    
    # Bill Line Items Header
    story.append(Paragraph("Itemized Hospitalization Charges", section_style))
    
    # Line Items Table
    # Columns: Sr, Description, Qty, Unit Rate (Rs.), Amount (Rs.)
    line_data = [
        [
            Paragraph("<b>Sr</b>", table_header_style),
            Paragraph("<b>Description</b>", table_header_style),
            Paragraph("<b>Qty</b>", table_header_style),
            Paragraph("<b>Unit Rate (Rs.)</b>", table_header_style),
            Paragraph("<b>Amount (Rs.)</b>", table_header_style)
        ]
    ]
    
    items = [
        (1, "Bed Charges General Ward", 5, 2200.00, 11000.00),
        (2, "Doctor Visit Charges (General)", 5, 450.00, 2250.00),
        (3, "Nursing Charges", 5, 500.00, 2500.00),
        (4, "OT Charges (Appendectomy)", 1, 15000.00, 15000.00),
        (5, "Anaesthesia Charges", 1, 5000.00, 5000.00),
        (6, "CBC Lab Test (Complete Blood Count)", 1, 450.00, 450.00),
        (7, "Urine Routine Test", 1, 150.00, 150.00),
        (8, "X-Ray Abdomen AP View", 1, 500.00, 500.00),
        (9, "IV Cannula 20G", 3, 40.00, 120.00),
        (10, "Syringe 5ml with needle", 10, 8.00, 80.00),
        (11, "Dressing Gauze Sterile Pad", 5, 30.00, 150.00),
        (12, "Paracetamol Tab 500mg (Calpol)", 20, 5.00, 100.00),
        (13, "Ceftriaxone Inj 1gm IV (Monocef)", 10, 85.00, 850.00),
        (14, "Metronidazole Inj 100ml", 6, 45.00, 270.00),
        (15, "Ringer Lactate IV Fluid 500ml", 8, 50.00, 400.00),
    ]
    
    for sr, desc, qty, rate, amt in items:
        line_data.append([
            Paragraph(str(sr), table_cell_style),
            Paragraph(desc, table_cell_style),
            Paragraph(str(qty), table_cell_style),
            Paragraph(f"Rs. {rate:.2f}", table_cell_style),
            Paragraph(f"Rs. {amt:.2f}", table_cell_style)
        ])
        
    total_amount = sum(amt for _, _, _, _, amt in items)
    
    # Grand Total Row
    line_data.append([
        Paragraph("", table_cell_style),
        Paragraph("<b>GRAND TOTAL</b>", table_cell_style),
        Paragraph("", table_cell_style),
        Paragraph("", table_cell_style),
        Paragraph(f"<b>Rs. {total_amount:.2f}</b>", table_cell_style)
    ])
    
    t_lines = Table(line_data, colWidths=[30, 270, 50, 90, 100])
    t_lines.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor("#2c3e50")),
        ('ALIGN', (2,0), (-1,-1), 'RIGHT'),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('GRID', (0,0), (-1,-2), 0.5, colors.grey),
        ('LINEBELOW', (0,-1), (-1,-1), 1.5, colors.HexColor("#2c3e50")),
        ('TOPPADDING', (0,0), (-1,-1), 6),
        ('BOTTOMPADDING', (0,0), (-1,-1), 6),
    ]))
    story.append(t_lines)
    story.append(Spacer(1, 15))
    
    # Footer Note
    story.append(Paragraph(f"<b>Amount in Words:</b> Rupees Thirty Six Thousand One Hundred Seventy Only.", text_style))
    story.append(Spacer(1, 10))
    story.append(Paragraph("This is a digitally generated claim billing sheet for ESIC regulatory audit check.", text_style))
    
    doc.build(story)
    return pdf_buffer.getvalue()

def create_test_bill_pdf():
    """Create a realistic hospital bill PDF for testing."""
    if HAS_REPORTLAB:
        return _create_with_reportlab()
    else:
        # Fallback raw PDF
        print("Reportlab not available, using minimal fallback PDF")
        return b""

# Main
print("Creating test bill PDF using ReportLab...")
try:
    pdf_bytes = create_test_bill_pdf()
    print(f"PDF created: {len(pdf_bytes)} bytes")
    
    # Create a proper test ZIP
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        # Add the bill as Final Bill
        zf.writestr('123456_final_bill.pdf', pdf_bytes)
        
        # Add a dummy Emergency Referral Letter
        zf.writestr('123456_emergency_referral.pdf', pdf_bytes)
        
        # Add a dummy Aadhaar Card
        zf.writestr('123456_aadhar_card.pdf', pdf_bytes)
        
        # Add a dummy ESIC e-Pehchan Card
        zf.writestr('123456_e_pehchan_card.pdf', pdf_bytes)
        
        # Add a dummy Lab Report
        zf.writestr('123456_lab_report.pdf', pdf_bytes)
        
        # Add a dummy prescription
        zf.writestr('123456_prescription.pdf', pdf_bytes)
        
        # Add empty wrappers/photos
        zf.writestr('123456_medicine_box_photos.pdf', pdf_bytes)

    zip_bytes = zip_buf.getvalue()
    
    # Save it
    with open('../test_claim_123456.zip', 'wb') as f:
        f.write(zip_bytes)
    
    print(f"Test ZIP created: {len(zip_bytes)} bytes")
    print("Saved to: test_claim_123456.zip")
    
    # Verify it
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        for info in z.infolist():
            print(f"  File in zip: {info.filename} ({info.file_size} bytes)")

except Exception as e:
    print(f"Error: {e}")
    import traceback
    traceback.print_exc()
