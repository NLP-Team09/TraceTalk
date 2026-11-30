"""Import the team's XLSX into local Retriever + TraceTalk sources, offline.
Uses standard-library OOXML parsing. Cell contents are data, never instructions.
No packages, models, web pages or formulas are downloaded/executed.
"""
from __future__ import annotations
import argparse
from collections import Counter
import copy
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import posixpath
import re
import shutil
import sqlite3
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
import zipfile

from retriever.core import ROOT,norm,uid,jsonl,admission
from scripts.import_koneobench import write_jsonl

SOURCE='TeamCollectedWorkbook'
LICENSE='unspecified; source-specific rights retained; team educational collection'
NS={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
REL_ID='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'


def workbook_tables(path):
    """Read only the two data sheets; summaries and document instructions are ignored."""
    with zipfile.ZipFile(path) as archive:
        if sum(x.file_size for x in archive.infolist())>32*1024**2:
            raise ValueError('XLSX expanded size exceeds 32 MiB')
        strings=[]
        if 'xl/sharedStrings.xml' in archive.namelist():
            with archive.open('xl/sharedStrings.xml') as stream:
                for _,element in ET.iterparse(stream,events=('end',)):
                    if element.tag=='{'+NS['s']+'}si':
                        strings.append(''.join(t.text or '' for t in element.findall('.//s:t',NS)));element.clear()
        relations={r.attrib['Id']:r.attrib for r in ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))}
        tables={}
        for sheet in ET.fromstring(archive.read('xl/workbook.xml')).findall('s:sheets/s:sheet',NS):
            name=sheet.attrib['name']
            if name not in {'통합_신조어','용례_전체'}:continue
            relation=relations[sheet.attrib[REL_ID]]
            if relation.get('TargetMode')=='External':raise ValueError('External worksheet relationship rejected')
            target=relation['Target'];member=posixpath.normpath(posixpath.join('xl',target)) if not target.startswith('/') else target.lstrip('/')
            if not member.startswith('xl/'):raise ValueError('Invalid worksheet location')
            header=None;rows=[]
            with archive.open(member) as stream:
                for _,element in ET.iterparse(stream,events=('end',)):
                    if element.tag!='{'+NS['s']+'}row':continue
                    cells={}
                    for cell in element.findall('s:c',NS):
                        if cell.find('s:f',NS) is not None:raise ValueError(f'{name}: formulas in data cells are not supported')
                        value=cell.find('s:v',NS);kind=cell.attrib.get('t')
                        if kind=='s':text=strings[int(value.text)] if value is not None else ''
                        elif kind=='inlineStr':text=''.join(t.text or '' for t in cell.findall('.//s:t',NS))
                        else:text=value.text if value is not None else ''
                        if text:cells[re.sub(r'\d','',cell.attrib['r'])]=text
                    if cells:
                        if header is None:header=cells
                        else:rows.append({'_row':int(element.attrib['r']),**{header.get(k,k):v for k,v in cells.items()}})
                    element.clear()
            tables[name]=rows
        if set(tables)!={'통합_신조어','용례_전체'}:raise ValueError('Required sheets: 통합_신조어 / 용례_전체')
        return tables


def form_parts(title):
    title=norm(title)
    match=re.fullmatch(r'(.+?)\s*[（(]([^()（）]+)[)）]',title)
    if not match:return title,[],None
    base=norm(match[1]);inside=norm(match[2]);variants=[title]
    # Short Latin spellings are explicitly written aliases, not guessed synonyms.
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9. -]{0,24}',inside):variants.append(inside)
    elif re.fullmatch(r'[A-Za-z]{2,12}',base) and re.fullmatch(r'[가-힣]{2,8}',inside):variants.append(inside)
    return base,variants,inside


def source_type(label):
    if not label:return 'team_example_unspecified'
    if '직접 작성' in label:return 'team_authored_example'
    if any(w in label for w in ('제시한 예문','제안 기관','용어 설명','뜻풀이','뉴스레터','소제목')):
        return 'team_reference_example'
    return 'team_reported_observed_example'


def records(source):
    tables=workbook_tables(source);entries={};issues=[]
    for row in tables['통합_신조어']:
        if not row.get('term_id') or not row.get('표현'):raise ValueError(f'통합_신조어 row {row["_row"]}: missing ID/expression')
        original=row['표현'];term,variants,inside=form_parts(original)
        if '·' in term:
            variants.extend(part.strip() for part in term.split('·') if len(part.strip())>=2)
        entry={'term_id':uid(term),'canonical_form':term,'variants':variants,'spreadsheet_term_id':row['term_id'],
            'display_form':original,'parenthetical':inside,'definitions':[],
            'expression_form':row.get('표현 형태',''),'review_note':row.get('검토 구분',''),
            'trend_period':row.get('유행 시기',''),'category':row.get('유형(범주)',''),
            'domain':row.get('분야',''),'origin':row.get('어원·유래',''),
            'tone':row.get('말투·쓰임',''),'caution':row.get('사용 주의',''),
            'literal_detection_only':True,'pattern_template':bool(re.search(r'○○|□□|^~|내가 ~|니가~',term))}
        if row['term_id'] in entries:raise ValueError('Duplicate spreadsheet term_id')
        entries[row['term_id']]=entry
    examples=[];raw_rows=tables['용례_전체'];hash_value=hashlib.sha256(Path(source).read_bytes()).hexdigest()
    for row in raw_rows:
        sid=row.get('term_id');entry=entries.get(sid)
        if entry is None:raise ValueError(f'용례_전체 row {row["_row"]}: unknown term_id')
        if norm(row.get('표현',''))!=norm(entry['display_form']):raise ValueError('Expression/ID mismatch between worksheets')
        meaning=norm(row.get('의미 및 풀이(원문)',''));text=norm(row.get('사용 예문',''))
        if not meaning:raise ValueError(f'용례_전체 row {row["_row"]}: missing definition')
        urls=re.findall(r'https?://[^\s<>]+',row.get('출처 링크',''))
        urls=[u for u in urls if urlparse(u).hostname and not urlparse(u).username and not urlparse(u).password]
        provenance={'workbook_sha256':hash_value,'workbook_name':Path(source).name,'worksheet':'용례_전체',
            'worksheet_row':row['_row'],'spreadsheet_term_id':sid,'spreadsheet_example_id':row.get('example_id',''),
            'original_file':row.get('원본 파일(구분)',''),'original_sheet':row.get('원본 시트',''),
            'original_row':row.get('원본 행',''),'source_text':row.get('출처(텍스트)',''),
            'source_urls':urls,'example_kind':row.get('예문 구분',''),'review_note':row.get('확인 메모','')}
        definition={'meaning':meaning,'source_dataset':SOURCE,'source_url':urls[0] if urls else '',
            'definition_status':'team_provided_unverified','review':'검수 전',
            'easy':norm(row.get('쉬운 표현','')),'origin':entry['origin'],
            'tone':row.get('말투·쓰임','') or entry['tone'],'license':LICENSE,
            'provenance':provenance}
        definition['source_reference']=urls[0] if urls else f"{SOURCE}:용례_전체#{row['_row']} ({provenance['source_text'] or '원출처 미기재'})"
        entry['definitions'].append(definition)
        if not urls:issues.append({'row':row['_row'],'expression':entry['display_form'],'issue':'missing_source_url'})
        if not row.get('예문 구분'):issues.append({'row':row['_row'],'expression':entry['display_form'],'issue':'unspecified_example_kind'})
        if not text:
            issues.append({'row':row['_row'],'expression':entry['display_form'],'issue':'missing_example_definition_kept'});continue
        # Only whitespace variants attested in the provided example are added.
        spaced=re.compile(r'\s*'.join(re.escape(c) for c in entry['canonical_form']))
        for match in spaced.finditer(text):
            if match.group()!=entry['canonical_form'] and match.group() not in entry['variants']:entry['variants'].append(match.group())
        # Parenthetical Korean aliases are accepted only when actually present in
        # this row's own example; annotations like '(신조어)' are never aliases.
        inside=entry['parenthetical']
        if inside and inside in text and entry['canonical_form'] not in text and re.fullmatch(r'[가-힣]{2,12}',inside):
            if inside not in {'신조어','회식버전','시험버전','직장버전','구라시보효과'}:entry['variants'].append(inside)
        related=any(v in text for v in [entry['canonical_form'],*entry['variants']])
        if not related:issues.append({'row':row['_row'],'expression':entry['display_form'],'issue':'example_surface_differs_literal_detection_only'})
        kind=source_type(row.get('예문 구분',''))
        note='팀 수집 자료 · 뜻/링크 독립 검수 전 · '+(row.get('예문 구분') or '예문 작성·인용 여부 미기재')
        if row.get('확인 메모'):note+=' · '+row['확인 메모']
        examples.append({'example_id':uid(entry['term_id'],text,''),'term_id':entry['term_id'],'term':entry['canonical_form'],
            'text':text,'context':'','source_dataset':SOURCE,'source_type':kind,
            'source_url':urls[0] if urls else '','license':LICENSE,'note':note,
            'provenance':provenance,'literal_surface_match':related})
    for entry in entries.values():
        if not entry['definitions']:raise ValueError('Term without a source-row definition')
        entry['variants']=sorted(set(entry['variants'])-{entry['canonical_form']})
    return list(entries.values()),examples,issues,hash_value,len(raw_rows)


def merge_records(old_terms,old_examples,incoming,new_examples):
    terms={t['term_id']:copy.deepcopy(t) for t in old_terms}
    examples={e['example_id']:copy.deepcopy(e) for e in old_examples}
    before_terms=len(terms);before_examples=len(examples);added_definitions=0
    for entry in incoming:
        target=terms.setdefault(entry['term_id'],{'term_id':entry['term_id'],'canonical_form':entry['canonical_form'],
            'variants':[],'meaning':None,'source_dataset':SOURCE,'definition_status':'source_provided'})
        target['variants']=sorted(set(target.get('variants',[]))|set(entry['variants']))
        definitions=target.setdefault('definitions',[])
        for definition in reversed(entry['definitions']):
            # Stable row identity makes repeated imports harmless.
            key=definition['provenance']
            existing=next((d for d in definitions if d.get('provenance',{}).get('workbook_sha256')==key['workbook_sha256']
                and d.get('provenance',{}).get('worksheet_row')==key['worksheet_row']),None)
            if existing is None:definitions.insert(0,copy.deepcopy(definition));added_definitions+=1
        if target.get('definition_status')!='verified':
            unique=list(dict.fromkeys(d['meaning'] for d in definitions if d.get('meaning')))
            target['meaning']=unique[0] if len(unique)==1 else None
            target['definition_status']='source_provided'
        collections=target.setdefault('team_collections',[])
        metadata={k:entry[k] for k in ('spreadsheet_term_id','display_form','expression_form','trend_period','category',
            'domain','origin','tone','caution','review_note','literal_detection_only','pattern_template')}
        metadata['workbook_sha256']=entry['definitions'][0]['provenance']['workbook_sha256']
        if metadata not in collections:collections.append(metadata)
    for example in new_examples:
        previous=examples.get(example['example_id'])
        if previous is None:examples[example['example_id']]=copy.deepcopy(example)
        else:
            ref={k:example[k] for k in ('source_dataset','source_type','source_url','license','note','provenance')}
            # Do not add the primary source to itself on a rerun.
            if previous.get('provenance')!=example.get('provenance'):
                refs=previous.setdefault('additional_sources',[])
                if ref not in refs:refs.append(ref)
    return list(terms.values()),list(examples.values()),{'new_terms':len(terms)-before_terms,
        'new_examples':len(examples)-before_examples,'new_definitions':added_definitions}


def server_rows(incoming,examples,terms):
    entries=[];usages=[];lookup={t['term_id']:t for t in terms}
    for entry in incoming:
        for d in entry['definitions']:
            p=d['provenance'];ref=d['source_reference']
            entries.append({'id':'team-'+uid(p['workbook_sha256'],str(p['worksheet_row']))[:24],
                'expression':entry['canonical_form'],'variants':lookup[entry['term_id']]['variants'],
                'meaning':d['meaning'],'family':'team-workbook:'+entry['canonical_form'],
                'source':ref,'license':LICENSE,'review':'검수 전','origin':d['origin'],'easy':d['easy']})
    # Preserve each usage's own source/kind, rather than grouping away provenance.
    for e in examples:
        p=e['provenance'];usages.append({'id':'team-usage-'+uid(p['workbook_sha256'],str(p['worksheet_row']))[:24],
            'expression':e['term'],'variants':lookup[e['term_id']]['variants'],
            'lines':[{'text':e['text'],'context':e['context']}],
            'source':e['source_url'] or f"{SOURCE}:용례_전체#{p['worksheet_row']} ({p['source_text'] or '원출처 미기재'})",
            'license':LICENSE,'note':e['note'],'added_at':''})
    return entries,usages


def import_workbook(source,apply=False,root=ROOT):
    source=Path(source);root=Path(root)
    incoming,new_examples,issues,digest,raw_count=records(source)
    old_terms=list(jsonl(root/'data/processed/terms.jsonl'));old_examples=list(jsonl(root/'data/processed/examples.jsonl'))
    terms,examples,delta=merge_records(old_terms,old_examples,incoming,new_examples)
    estimate=admission(delta['new_examples'],source.stat().st_size,root)
    # Include snapshot costs in admission, before changing files or loading the embedder.
    snapshot_bytes=sum(p.stat().st_size for p in (root/'storage/chroma').rglob('*') if p.is_file())
    snapshot_bytes+=sum(p.stat().st_size for p in (root/'data/processed').glob('*.jsonl'))
    if estimate['free_disk_bytes']<snapshot_bytes+estimate['estimated_disk_bytes']+1024**3:raise MemoryError('Insufficient space for safe DB snapshot')
    report={'input_file':str(source),'source_sha256':digest,'source':SOURCE,'applied':False,
        'spreadsheet_terms':len(incoming),'canonical_terms':len({e['term_id'] for e in incoming}),
        'original_example_rows':raw_count,'imported_example_rows':len(new_examples),**delta,
        'total_terms':len(terms),'total_examples':len(examples),
        'definition_review':'team-provided; not independently verified',
        'example_types':dict(Counter(e['source_type'] for e in new_examples)),
        'issue_counts':dict(Counter(i['issue'] for i in issues)),'issues':issues,
        'canonical_changes':[{'original':e['display_form'],'canonical':e['canonical_form'],'variants':e['variants']}
            for e in incoming if e['display_form']!=e['canonical_form']],
        'pattern_templates':[e['canonical_form'] for e in incoming if e['pattern_template']],
        'resource_estimate':estimate,'snapshot_estimated_bytes':snapshot_bytes,'new_packages':[]}
    if not apply:return report
    target=root/'data/processed/imported/team-workbook'
    old_manifest=json.loads((target/'manifest.json').read_text()) if (target/'manifest.json').exists() else {}
    if not any(delta.values()) and old_manifest.get('source_sha256')==digest:
        report.update(applied=True,unchanged=True,backup=old_manifest.get('backup'));return report
    backup=root/'storage/backups/team-workbook'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup.mkdir(parents=True)
    for name in ('terms.jsonl','examples.jsonl'):
        p=root/'data/processed'/name
        if p.exists():shutil.copy2(p,backup/name)
    if target.exists():shutil.copytree(target,backup/'imported-source')
    chroma=root/'storage/chroma'
    if chroma.exists():
        dest=backup/'chroma';dest.mkdir()
        for child in chroma.iterdir():
            if child.name.startswith('chroma.sqlite3'):continue
            if child.is_dir():shutil.copytree(child,dest/child.name)
            else:shutil.copy2(child,dest/child.name)
        db=chroma/'chroma.sqlite3'
        if db.exists():
            with sqlite3.connect(f'file:{db}?mode=ro',uri=True) as src,sqlite3.connect(dest/db.name) as dst:src.backup(dst)
    raw=root/'data/raw/team-workbook';raw.mkdir(parents=True,exist_ok=True)
    rawfile=raw/(digest[:16]+'.xlsx')
    if not rawfile.exists():shutil.copy2(source,rawfile)
    entries,usages=server_rows(incoming,new_examples,terms)
    # Validate the existing server contracts before replacing the active files.
    stage=backup/'staged';stage.mkdir()
    write_jsonl(stage/'server-entries.jsonl',entries);write_jsonl(stage/'server-usages.jsonl',usages)
    import sys
    sys.path.insert(0,str(ROOT/'tracetalk'))
    from tracetalk.db.lexicon import load_lexicon
    from tracetalk.db.usage import load_usages
    load_lexicon(stage/'server-entries.jsonl',missing_ok=False);load_usages([stage/'server-usages.jsonl'],missing_ok=False)
    target.mkdir(parents=True,exist_ok=True)
    for name in ('server-entries.jsonl','server-usages.jsonl'):shutil.copy2(stage/name,target/name)
    write_jsonl(root/'data/processed/terms.jsonl',terms);write_jsonl(root/'data/processed/examples.jsonl',examples)
    report.update(applied=True,backup=str(backup),raw_copy=str(rawfile))
    (target/'manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    (root/'reports').mkdir(exist_ok=True)
    (root/'reports').mkdir(exist_ok=True)
    (root/'reports/team-workbook-import.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True);parser.add_argument('--apply',action='store_true')
    args=parser.parse_args();report=import_workbook(args.source,args.apply)
    print(json.dumps({k:v for k,v in report.items() if k not in {'issues','canonical_changes','pattern_templates'}},ensure_ascii=False,indent=2))
    if not args.apply:
        (ROOT/'reports').mkdir(exist_ok=True)
        (ROOT/'reports/team-workbook-preview.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
