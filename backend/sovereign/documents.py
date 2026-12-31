"""Local document adapters. No network or model download; optional dependencies."""
from pathlib import Path
import io, tempfile, subprocess, os, re
from .runtime import ToolFault
OFFICE={'.docx','.xlsx','.pptx'}
IMAGES={'.png','.jpg','.jpeg','.tif','.tiff'}

def ocr(data):
    import shutil
    exe=shutil.which('tesseract')
    if not exe: raise ToolFault('Install Tesseract and its local language data for offline OCR')
    try:
        r=subprocess.run([exe,'stdin','stdout','-l','eng'],input=data,capture_output=True,timeout=30)
    except subprocess.TimeoutExpired: raise ToolFault('OCR timed out')
    if r.returncode: raise ToolFault('OCR failed: '+r.stderr.decode(errors='replace')[:400])
    return r.stdout.decode('utf-8',errors='replace')

def sections(data,suffix,allow_ocr=False):
    """Yield (stable section label, text, extraction method)."""
    try:
        if suffix=='.pdf':
            import fitz
            with fitz.open(stream=data,filetype='pdf') as doc:
                if len(doc)>500: raise ToolFault('PDF page limit is 500')
                for i,page in enumerate(doc,1):
                    text=page.get_text(); method='text'
                    if allow_ocr and not text.strip():
                        scale=min(2,2000/max(page.rect.width,page.rect.height,1)); text=ocr(page.get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False).tobytes('png')); method='ocr'
                    yield f'page={i}',text,method
        elif suffix=='.docx':
            from docx import Document
            d=Document(io.BytesIO(data)); lines=[]
            from docx.text.paragraph import Paragraph
            from docx.table import Table
            for element in d.element.body:
                if element.tag.endswith('}p'): lines.append(Paragraph(element,d).text)
                elif element.tag.endswith('}tbl'):
                    lines.extend(' | '.join(c.text for c in row.cells) for row in Table(element,d).rows)
            yield 'section=1','\n'.join(lines),'text'
        elif suffix=='.xlsx':
            from openpyxl import load_workbook
            book=load_workbook(io.BytesIO(data),read_only=True,data_only=False,keep_links=False)
            try:
                for i,sheet in enumerate(book,1):
                    if sheet.max_row and sheet.max_row>10000 or sheet.max_column and sheet.max_column>100: raise ToolFault('Spreadsheet exceeds 10000 rows / 100 columns')
                    yield f'sheet={i}',sheet.title+'\n'+'\n'.join(' | '.join('' if v is None else str(v) for v in row) for row in sheet.iter_rows(values_only=True)),'text'
            finally: book.close()
        elif suffix=='.pptx':
            from pptx import Presentation
            for i,slide in enumerate(Presentation(io.BytesIO(data)).slides,1):
                yield f'slide={i}','\n'.join(shape.text for shape in slide.shapes if shape.has_text_frame),'text'
        elif suffix in IMAGES:
            if allow_ocr: yield 'image=1',ocr(data),'ocr'
        else: yield 'section=1',data.decode('utf-8-sig'),'text'
    except ImportError as e: raise ToolFault('Missing local document dependency: '+str(e)) from e
    except (ValueError,UnicodeError,KeyError) as e: raise ToolFault('Document extraction failed: '+str(e)) from e

def create_office(w,path,title,content):
    """Create actual Office files, never overwrite; content is a bounded JSON object."""
    import json
    from .workspace import digest
    target=w.path(path,OFFICE)
    if target.exists(): raise ToolFault('Deliverable exists; choose a new output path')
    if len(content)>80000 or not title.strip() or len(title)>200: raise ToolFault('Invalid deliverable size/title')
    try: obj=json.loads(content)
    except ValueError: raise ToolFault('content must be a JSON object encoded as a string')
    if not isinstance(obj,dict): raise ToolFault('Expected JSON object')
    buf=io.BytesIO(); suffix=target.suffix.lower()
    try:
        if suffix=='.docx':
            from docx import Document
            d=Document();d.add_heading(title,0)
            for section in obj['sections']:
                d.add_heading(section['heading'],1);d.add_paragraph(section['text'])
            if not obj['sections']: raise ValueError('Empty document')
            d.save(buf); Document(io.BytesIO(buf.getvalue()))
        elif suffix=='.xlsx':
            from openpyxl import Workbook,load_workbook
            rows=obj['rows']
            if not rows or len(rows)>10000 or any(not isinstance(r,list) or len(r)>100 for r in rows): raise ValueError('Invalid rows')
            d=Workbook();s=d.active;s.title='Data'
            for row in rows:
                s.append(row)
                # Imported text is data, not executable spreadsheet formulas.
                for cell in s[s.max_row]:
                    if cell.data_type=='f': cell.data_type='s'
            s.freeze_panes='A2';d.save(buf);load_workbook(io.BytesIO(buf.getvalue()),read_only=True).close()
        elif suffix=='.pptx':
            from pptx import Presentation
            d=Presentation(); slide=d.slides.add_slide(d.slide_layouts[0]);slide.shapes.title.text=title
            if not obj['slides']: raise ValueError('Empty presentation')
            for item in obj['slides']:
                slide=d.slides.add_slide(d.slide_layouts[1]);slide.shapes.title.text=item['title'];slide.placeholders[1].text='\n'.join(item['bullets'])
            d.save(buf);Presentation(io.BytesIO(buf.getvalue()))
    except (ImportError,ValueError,KeyError,TypeError,AttributeError) as e: raise ToolFault('Office generation failed: '+str(e)) from e
    target.parent.mkdir(parents=True,exist_ok=True);target=w.path(path,OFFICE)
    raw=buf.getvalue()
    with target.open('xb') as f: f.write(raw)
    return {'path':target.relative_to(w.root).as_posix(),'revision':digest(raw),'bytes':len(raw),'format':suffix,'validated':'reopened with Office library'}
