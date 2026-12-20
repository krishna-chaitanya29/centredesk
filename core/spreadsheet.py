"""Minimal, zero-dependency .xlsx and UTF-8 .csv reader & .xlsx writer using Python stdlib."""
import csv
import io
import zipfile
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape
from django.core.exceptions import ValidationError

MAX_IMPORT_BYTES = 5 * 1024 * 1024  # 5 MB

_MAIN_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'


def _col_ref_to_index(cell_ref: str) -> int:
    """Convert an Excel cell ref like 'A1' or 'AB12' to a 0-based column index."""
    col = 0
    for ch in cell_ref:
        if ch.isalpha():
            col = col * 26 + (ord(ch.upper()) - ord('A') + 1)
        else:
            break
    return max(0, col - 1)


def _normalize_xlsx_numeric(raw_v: str) -> str:
    """Strip Excel/Google Sheets float artifacts like '1.0', '5.0', or scientific notation on integers."""
    text = (raw_v or '').strip()
    if not text:
        return ''
    try:
        dec = Decimal(text)
        if not dec.is_finite():
            return text
        if dec == dec.to_integral_value():
            return f'{dec.quantize(Decimal(1)):f}'
        return format(dec.normalize(), 'f')
    except (InvalidOperation, ArithmeticError):
        return text


def _read_xlsx_rows(raw: bytes):
    """Parse first worksheet of an .xlsx archive into (headers, row_dicts)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ValidationError('Invalid Excel (.xlsx) file.')

    with zf:
        names = set(zf.namelist())
        shared_strings = []
        if 'xl/sharedStrings.xml' in names:
            ss_root = ET.fromstring(zf.read('xl/sharedStrings.xml'))
            for si in ss_root.findall(f'{{{_MAIN_NS}}}si'):
                parts = [t.text or '' for t in si.iter(f'{{{_MAIN_NS}}}t')]
                shared_strings.append(''.join(parts))

        sheet_name = 'xl/worksheets/sheet1.xml'
        if sheet_name not in names:
            candidates = sorted(n for n in names if n.startswith('xl/worksheets/sheet') and n.endswith('.xml'))
            if not candidates:
                raise ValidationError('The Excel file does not contain any worksheet.')
            sheet_name = candidates[0]

        sheet_root = ET.fromstring(zf.read(sheet_name))
        parsed_rows = []
        for row_el in sheet_root.iter(f'{{{_MAIN_NS}}}row'):
            cells = {}
            max_col = -1
            for c_el in row_el.findall(f'{{{_MAIN_NS}}}c'):
                ref = c_el.attrib.get('r', '')
                col_idx = _col_ref_to_index(ref) if ref else (max_col + 1)
                max_col = max(max_col, col_idx)
                c_type = c_el.attrib.get('t', '')
                val = ''
                if c_type == 'inlineStr':
                    is_el = c_el.find(f'{{{_MAIN_NS}}}is')
                    if is_el is not None:
                        val = ''.join(t.text or '' for t in is_el.iter(f'{{{_MAIN_NS}}}t'))
                else:
                    v_el = c_el.find(f'{{{_MAIN_NS}}}v')
                    if v_el is not None and v_el.text is not None:
                        raw_v = v_el.text
                        if c_type == 's':
                            try:
                                val = shared_strings[int(raw_v)]
                            except (ValueError, IndexError):
                                val = raw_v
                        elif c_type in ('str', 'b', 'e'):
                            val = raw_v
                        else:
                            val = _normalize_xlsx_numeric(raw_v)
                cells[col_idx] = val.strip()
            if max_col >= 0 and any(cells.values()):
                parsed_rows.append([cells.get(i, '') for i in range(max_col + 1)])

    if not parsed_rows:
        raise ValidationError('The Excel file is empty or missing a header row.')
    headers = [h.strip() for h in parsed_rows[0]]
    if not any(headers):
        raise ValidationError('The Excel file is missing column headers in row 1.')
    dict_rows = []
    for r in parsed_rows[1:]:
        row_dict = {headers[i]: (r[i] if i < len(r) else '') for i in range(len(headers)) if headers[i]}
        if any(row_dict.values()):
            dict_rows.append(row_dict)
    return headers, dict_rows


def read_spreadsheet_rows(uploaded_file):
    """Read rows from an uploaded .xlsx or UTF-8 .csv file into (headers, row_dicts)."""
    if uploaded_file.size and uploaded_file.size > MAX_IMPORT_BYTES:
        raise ValidationError('File is too large (max 5 MB).')
    raw = uploaded_file.read()
    name = (getattr(uploaded_file, 'name', '') or '').lower()
    if name.endswith('.xlsx') or raw.startswith(b'PK\x03\x04'):
        return _read_xlsx_rows(raw)
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ValidationError('Upload a valid .xlsx Excel/Google Sheets file or UTF-8 .csv file.')
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError('The CSV file is empty or missing a header row.')
    headers = [h.strip() for h in reader.fieldnames if h]
    dict_rows = []
    for row in reader:
        cleaned = {(k or '').strip(): (v or '').strip() for k, v in row.items() if k}
        if any(cleaned.values()):
            dict_rows.append(cleaned)
    return headers, dict_rows


def _index_to_col_letters(idx: int) -> str:
    letters = ''
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def build_xlsx_bytes(headers, rows, sheet_name='Roster') -> bytes:
    """Build a minimal valid .xlsx workbook using Python stdlib only."""
    all_rows = [headers, *rows]
    row_xml_parts = []
    for r_idx, row in enumerate(all_rows, start=1):
        cell_xml = []
        for c_idx, val in enumerate(row):
            ref = f'{_index_to_col_letters(c_idx)}{r_idx}'
            text = escape(str(val or ''))
            cell_xml.append(f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cell_xml)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_MAIN_NS}">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
        '</worksheet>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_MAIN_NS}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(sheet_name[:31])}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types)
        zf.writestr('_rels/.rels', root_rels)
        zf.writestr('xl/workbook.xml', workbook_xml)
        zf.writestr('xl/_rels/workbook.xml.rels', workbook_rels)
        zf.writestr('xl/worksheets/sheet1.xml', sheet_xml)
    return buf.getvalue()
