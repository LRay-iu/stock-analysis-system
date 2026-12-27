# -*- coding: utf-8 -*-
"""纯标准库多工作表 xlsx 读写器（append-only 导出用，无第三方依赖）。

生成标准 OOXML（inlineStr + 数字单元格 + 冻结首行 + 表头样式 + 自动筛选），
可被 Excel / WPS / 腾讯文档在线表格正常打开。
"""

from __future__ import annotations

import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from xml.sax.saxutils import escape

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_CELL_REF = re.compile(r"^([A-Z]+)(\d+)$")


def col_letter(n: int) -> str:
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def sig_value(v) -> str:
    """行签名归一化：1031 与 1031.0 视为同一数值，避免重复追加。"""
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        f = float(v)
        return str(int(f)) if f.is_integer() else f"{f:.10g}"
    return str(v).strip()


def _cell_xml(ref: str, val, style: int = 0) -> str:
    s_attr = f' s="{style}"' if style else ""
    if val is None or val == "":
        return ""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return f'<c r="{ref}"{s_attr}><v>{val}</v></c>'
    return f'<c r="{ref}"{s_attr} t="inlineStr"><is><t xml:space="preserve">{escape(str(val))}</t></is></c>'


def _sheet_xml(headers: list[str], rows: list[list], widths: list[float]) -> str:
    cols = "".join(
        f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(widths, 1)
    )
    out = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<worksheet xmlns="{NS_MAIN}">',
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews>',
        '<sheetFormatPr defaultRowHeight="15"/>',
        f"<cols>{cols}</cols>",
        "<sheetData>",
        "<row r=\"1\">" + "".join(_cell_xml(f"{col_letter(i)}1", h, 1) for i, h in enumerate(headers, 1)) + "</row>",
    ]
    for ri, row in enumerate(rows, 2):
        cells = "".join(_cell_xml(f"{col_letter(ci)}{ri}", v) for ci, v in enumerate(row, 1) if v is not None and v != "")
        out.append(f'<row r="{ri}">{cells}</row>')
    out.append("</sheetData>")
    last = col_letter(max(1, len(headers))) + str(max(1, len(rows) + 1))
    out.append(f'<autoFilter ref="A1:{last}"/>')
    out.append("</worksheet>")
    return "".join(out)


def _calc_widths(headers: list[str], rows: list[list]) -> list[float]:
    widths = []
    for ci, h in enumerate(headers):
        w = max(10, min(34, len(str(h)) * 2 + 4))
        for row in rows[:25]:
            v = row[ci] if ci < len(row) else None
            if v is not None and v != "":
                w = max(w, min(34, len(str(v)) * 1.6 + 3))
        widths.append(round(w, 1))
    return widths


def write_workbook(path: str, sheets: dict[str, tuple[list[str], list[list]]]) -> None:
    """sheets: 有序 dict，工作表标题 -> (表头列表, 行数据列表)。"""
    names = list(sheets)
    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    for i in range(1, len(names) + 1):
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
    content_types.append("</Types>")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{NS_PKG_REL}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    wb_sheets = "".join(
        f'<sheet name="{escape(name[:31])}" sheetId="{i}" r:id="rId{i}"/>'
        for i, name in enumerate(names, 1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">'
        f"<sheets>{wb_sheets}</sheets></workbook>"
    )
    wb_rels = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<Relationships xmlns="{NS_PKG_REL}">',
    ]
    for i in range(1, len(names) + 1):
        wb_rels.append(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
        )
    wb_rels.append(
        f'<Relationship Id="rId{len(names) + 1}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    )
    wb_rels.append("</Relationships>")

    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<styleSheet xmlns="{NS_MAIN}">'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><color rgb="FFFFFFFF"/><sz val="10"/><name val="Calibri"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF1E4E79"/><bgColor indexed="64"/></patternFill></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
        '</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>'
    )

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".xlsx_", dir=os.path.dirname(os.path.abspath(path)))
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", "".join(content_types))
            z.writestr("_rels/.rels", root_rels)
            z.writestr("xl/workbook.xml", workbook)
            z.writestr("xl/_rels/workbook.xml.rels", "".join(wb_rels))
            z.writestr("xl/styles.xml", styles)
            for i, name in enumerate(names, 1):
                headers, rows = sheets[name]
                z.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(headers, rows, _calc_widths(headers, rows)))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def read_sheet_rows(path: str, sheet_name: str, fields: list[str]) -> tuple[list[str], list[list]]:
    """读取现有 xlsx 某个工作表的表头与行（兼容旧版 openpyxl / 本模块生成的文件）。"""
    if not os.path.isfile(path):
        return [], []
    with zipfile.ZipFile(path, "r") as z:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter(f"{{{NS_MAIN}}}t")) for si in root.findall(f"{{{NS_MAIN}}}si")]
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rid_map = {r.get("Id"): r.get("Target") for r in rels}
        target = ""
        for sh in wb.iter(f"{{{NS_MAIN}}}sheet"):
            if sh.get("name") == sheet_name:
                target = rid_map.get(sh.get(f"{{{NS_REL}}}id"), "")
                break
        if not target:
            return [], []
        t = target.lstrip("/")
        part = t if t.startswith("xl/") else "xl/" + t
        if part not in z.namelist():
            return [], []
        root = ET.fromstring(z.read(part))
    rows: list[list] = []
    headers: list[str] = []
    for row in root.iter(f"{{{NS_MAIN}}}row"):
        cells: dict[int, str | float] = {}
        for c in row.findall(f"{{{NS_MAIN}}}c"):
            m = _CELL_REF.match(c.get("r") or "")
            if not m:
                continue
            ci = col_index(m.group(1))
            t = c.get("t")
            if t == "inlineStr":
                v = "".join(x.text or "" for x in c.iter(f"{{{NS_MAIN}}}t"))
            else:
                ve = c.find(f"{{{NS_MAIN}}}v")
                if ve is None or ve.text is None:
                    continue
                v = shared[int(ve.text)] if t == "s" else (ve.text or "")
                if t is None:
                    try:
                        v = float(v)
                        if v.is_integer():
                            v = int(v)
                    except ValueError:
                        pass
            cells[ci] = v
        if not cells:
            continue
        n = max(cells)
        ordered = [cells.get(i, "") for i in range(1, n + 1)]
        if int(row.get("r") or 0) == 1:
            headers = [str(x) for x in ordered]
        else:
            rows.append((ordered + [""] * len(fields))[:len(fields)])
    return headers, rows
