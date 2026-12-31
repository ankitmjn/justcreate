"""Downloadable public media kit. Private reply preferences never enter here."""
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .invoice_pdf import fonts
from .media_reply import price, rate_label


def render_pdf(kit):
    fonts()
    output = io.BytesIO()
    green, ink, muted = [colors.HexColor(c) for c in ('#174e40', '#253d34', '#627366')]
    body = ParagraphStyle('KitBody', fontName='Invoice', fontSize=9.5, leading=14, textColor=ink,
                          splitLongWords=True, spaceAfter=4)
    small = ParagraphStyle('KitSmall', parent=body, fontSize=8, leading=12, textColor=muted)
    heading = ParagraphStyle('KitHeading', parent=body, fontName='InvoiceBold', fontSize=13,
                             leading=18, textColor=green, spaceBefore=12, spaceAfter=7, keepWithNext=True)
    table_intro = ParagraphStyle('KitTableIntro', parent=small, keepWithNext=True)
    title = ParagraphStyle('KitName', parent=body, fontSize=32, leading=38, textColor=green, spaceAfter=12)
    sub = ParagraphStyle('KitSubtitle', parent=body, fontSize=13, leading=20)
    width = A4[0] - 96

    def p(value, style=body):
        return Paragraph(escape(str(value or '')).replace('\n', '<br/>'), style)

    def table_style(header=True):
        return TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#edf2e9') if header else colors.white),
            ('LINEBELOW', (0, 0), (-1, -1), .4, colors.HexColor('#dfe6dc')),
            ('LEFTPADDING', (0, 0), (-1, -1), 10), ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 10), ('BOTTOMPADDING', (0, 0), (-1, -1), 10)])

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor('#dfe6dc'))
        canvas.line(48, 42, A4[0] - 48, 42)
        canvas.setFont('Invoice', 8)
        canvas.setFillColor(muted)
        canvas.drawString(48, 28, 'Media kit')
        canvas.drawRightString(A4[0] - 48, 28, str(doc.page))
        canvas.restoreState()

    doc = SimpleDocTemplate(output, pagesize=A4, leftMargin=48, rightMargin=48,
                            topMargin=42, bottomMargin=62, title=kit['name'] + ' | Media kit', author=kit['name'])
    story = [p('CREATOR MEDIA KIT', small), Spacer(1, 10), p(kit['name'], title)]
    if kit.get('headline'):
        story.append(p(kit['headline'], sub))
    facts = [kit[key] for key in ('location', 'languages') if kit.get(key)]
    if facts:
        story.append(p(' · '.join(facts), small))
    if kit.get('categories'):
        story.append(p(kit['categories'], small))
    if kit.get('bio'):
        story.extend([p('About me', heading), p(kit['bio'])])
    if kit.get('channels'):
        story.append(p('My community', heading))
        rows = [[p('CHANNEL', small), p('FOLLOWERS', small), p('AVERAGE VIEWS', small)]]
        for channel in kit['channels']:
            name = channel['platform'] + '\n' + channel['handle']
            rows.append([p(name), p(f"{channel['followers']:,}" if channel['followers'] != '' else 'Not listed'),
                         p(f"{channel['average_views']:,}" if channel['average_views'] != '' else 'Not listed')])
        table = Table(rows, colWidths=[width * .52, width * .22, width * .26], repeatRows=1)
        table.setStyle(table_style())
        story.extend([table, Spacer(1, 5), p('Audience figures supplied by the creator.', small)])
    if kit.get('audience'):
        story.extend([p('Who I reach', heading), p(kit['audience'])])
    if kit.get('highlights'):
        story.extend([p('Selected work', heading), p(kit['highlights'])])
    if kit.get('rates'):
        story.extend([p('Commercials', heading), p('Starting prices, subject to the agreed scope.', table_intro)])
        rows = [[p('DELIVERABLE', small), p('STARTING RATE', small), p('INCLUSIONS', small)]]
        for rate in kit['rates']:
            rows.append([p(rate_label(rate)), p(price(rate, kit['currency'], currency_code=True)),
                         p(rate['notes'] or 'Scope to be agreed')])
        table = Table(rows, colWidths=[width * .32, width * .25, width * .43], repeatRows=1)
        table.setStyle(table_style())
        story.append(table)
    if kit.get('terms'):
        story.extend([p('Working together', heading), p(kit['terms'])])
    links = []
    if kit.get('contact_email'):
        links.append(p(kit['contact_email']))
    for value in [kit.get('website')] + [c['url'] for c in kit.get('channels', [])]:
        if value:
            links.append(Paragraph(f'<link href="{escape(value, {chr(34): "&quot;"})}" color="#174e40">{escape(value)}</link>', body))
    if links:
        story.extend([p('Let’s connect', heading), *links])
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()
