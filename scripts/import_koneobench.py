"""Local KoNeoBench knowledge import; no evaluation inference or model generation.
Uses Task4 gold definitions/examples, never distractors or model predictions.
"""
from __future__ import annotations
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
from collections import Counter

from retriever.core import ROOT,norm,uid,jsonl,admission

SOURCE_URL='https://github.com/bcmilab/ko-neobench'
LICENSE='unspecified; dataset reuse license not declared in repository'
SOURCE='KoNeoBench'

def canonical(headword: str) -> str:
    # The dictionary's homonym numbers are sense indexes, not a spoken suffix.
    return re.sub(r'(?<=[가-힣])0[1-9]$', '', norm(headword))


def clean_example(text: str) -> str:
    return norm(text.replace('¶','').replace('{','').replace('}',''))


def observed_variants(term: str, annotated: str, text: str) -> list[str]:
    variants=[]
    spaced=re.compile(r'\s*'.join(re.escape(c) for c in term))
    # Preserve the attested spacing, never normalize the whole sentence to force a match.
    for m in spaced.finditer(text):
        if m.group()!=term: variants.append(m.group())
    if not spaced.search(text):
        # Braces explicitly identify the word occurrence, including an observed inflection.
        # Strip only quotation marks at the boundaries; do not guess other conjugations.
        for span in re.findall(r'\{([^{}]+)\}',annotated):
            span=norm(span).strip(' \"\'‘’“”')
            if span and len(span)<=120 and span in text and span!=term:
                variants.append(span)
    return sorted(set(variants))


def records(path: Path, categories: Path | None=None):
    domains={}
    for category_file in ([categories,categories.with_name('Task3_type 2_specialized_domain.csv')] if categories else []):
        if not category_file.exists(): continue
        with category_file.open(encoding='utf-8-sig',newline='') as f:
            for row in csv.DictReader(f):
                domains[norm(row['색인표제어'])]={k:row.get(k,'') for k in ['일상어/전문어','전문 분야','의미 범주']}
    rejected=[]; entries=[]; examples=[]
    with path.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        needed={'색인표제어','뜻풀이','용례','최초 출현 연도'}
        if not needed<=set(reader.fieldnames or []): raise ValueError('Unexpected Task4 schema')
        for line,row in enumerate(reader,2):
            raw_head=norm(row['색인표제어']); term=canonical(raw_head)
            meaning=norm(row['뜻풀이']); text=clean_example(row['용례'])
            variants=observed_variants(term,row['용례'],text)
            source_ref=f'{SOURCE_URL}/blob/main/data/task4/Task4_with_ex.csv#L{line}'
            if not term or not meaning:
                rejected.append({'line':line,'headword':raw_head,'reason':'empty headword/definition'});continue
            tid=uid(term)
            definition={'meaning':meaning,'source_dataset':SOURCE,'source_url':source_ref,'source_row':line,
                'source_headword':raw_head,'first_attested_year':row['최초 출현 연도'],
                'definition_status':'source_provided','license':LICENSE,
                'original_form':row.get('원어',''),'word_formation':row.get('단어 형성법',''),
                'domain_metadata':domains.get(raw_head,{})}
            entries.append({'term_id':tid,'canonical_form':term,'variants':variants,'definition':definition})
            # Preserve a definition even if its example is malformed or cannot be linked.
            if not text or '[MASK]' in text or not any(v in text for v in [term,*variants]):
                rejected.append({'line':line,'headword':raw_head,'reason':'example cannot be linked; definition kept'});continue
            examples.append({'example_id':uid(tid,text,''),'term_id':tid,'term':term,'text':text,'context':'',
                'source_dataset':SOURCE,'source_type':'curated_news_example','source_url':source_ref,
                'source_row':line,'source_headword':raw_head,'first_attested_year':row['최초 출현 연도'],
                'license':LICENSE,'note':'KoNeoBench 정답 자료의 뉴스 용례. 대량 최신 밈 수집 자료가 아님.'})
    return entries,examples,rejected


def merge_records(terms: list[dict], examples: list[dict], incoming: list[dict], new_examples: list[dict]):
    terms={t['term_id']:dict(t) for t in terms}; examples={e['example_id']:dict(e) for e in examples}
    before_terms=len(terms); before_examples=len(examples)
    for item in incoming:
        tid=item['term_id']; d=item['definition']
        target=terms.setdefault(tid,{'term_id':tid,'canonical_form':item['canonical_form'],'variants':[],
            'meaning':None,'source_dataset':SOURCE,'definition_status':'source_provided'})
        target['variants']=sorted(set(target.get('variants',[]))|set(item['variants']))
        definitions=target.setdefault('definitions',[])
        same=next((x for x in definitions if x['meaning']==d['meaning'] and x.get('source_url')==d['source_url']),None)
        if same is None: definitions.append(d)
        else: same.update(d)
        # Do not overwrite an existing manually verified meaning.
        if target.get('definition_status')!='verified':
            unique=list(dict.fromkeys(x['meaning'] for x in definitions))
            target['meaning']=unique[0] if len(unique)==1 else None
            target['definition_status']='source_provided'
    for e in new_examples:
        old=examples.get(e['example_id'])
        if old:
            if old['source_dataset']!=SOURCE:
                ref={k:e[k] for k in ['source_dataset','source_type','source_url','license']}
                sources=old.setdefault('additional_sources',[])
                if ref not in sources:sources.append(ref)
        else: examples[e['example_id']]=e
    return list(terms.values()),list(examples.values()),{
        'new_local_terms':len(terms)-before_terms,'new_examples':len(examples)-before_examples}


def write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True,exist_ok=True); tmp=path.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-8') as f:
        for r in rows:f.write(json.dumps(r,ensure_ascii=False)+'\n')
    tmp.replace(path)


def import_dataset(source: Path, apply=False, root=ROOT):
    root=Path(root)
    incoming,new_examples,rejected=records(source,source.parent/'Task3_type 2_semantic.csv')
    estimate=admission(len(new_examples),source.stat().st_size,root)
    old_terms=list(jsonl(root/'data/processed/terms.jsonl')); old_examples=list(jsonl(root/'data/processed/examples.jsonl'))
    terms,examples,delta=merge_records(old_terms,old_examples,incoming,new_examples)
    source_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    source_terms={e['term_id'] for e in incoming}
    report={'source':SOURCE_URL,'input_file':str(source),'source_sha256':source_hash,
        'usage':'knowledge_base; NOT independent evaluation', 'license':LICENSE,
        'input_rows':len(incoming),'canonical_terms':len(source_terms),'source_examples':len(new_examples),
        'observed_variants':sum(len(t['variants']) for t in terms if t['term_id'] in source_terms),
        'years':dict(Counter(e['definition']['first_attested_year'] for e in incoming)),
        **delta,'total_local_terms':len(terms),'total_examples':len(examples),
        'issues':rejected,'resource_estimate':estimate,'applied':apply}
    if not apply:return report
    # Preserve originals, including the originally downloaded benchmark files.
    backup=root/'storage/backups/koneobench'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup.mkdir(parents=True)
    for name in ['terms.jsonl','examples.jsonl']:
        p=root/'data/processed'/name
        if p.exists():shutil.copy2(p,backup/name)
    target=root/'data/processed/imported/koneobench';target.mkdir(parents=True,exist_ok=True)
    raw=root/'data/raw/koneobench';raw.mkdir(parents=True,exist_ok=True)
    rawfile=raw/source.name
    if rawfile.exists() and hashlib.sha256(rawfile.read_bytes()).hexdigest()!=source_hash:
        rawfile=raw/(source.stem+'.'+source_hash[:12]+source.suffix)
    if not rawfile.exists():shutil.copy2(source,rawfile)
    # Server source files keep definitions available even on an internal fallback path.
    server_entries=[]
    for e in incoming:
        d=e['definition']; server_entries.append({'id':'kn-'+uid(e['term_id'],d['meaning'])[:20],
            'expression':e['canonical_form'],'variants':e['variants'],'meaning':d['meaning'],
            'family':'koneobench:'+e['canonical_form'],'source':d['source_url'], 'license':LICENSE,
            'review':'검수 전'})
    by_term={}
    for ex in new_examples:by_term.setdefault(ex['term_id'],[]).append(ex)
    server_usages=[]
    local={t['term_id']:t for t in terms}
    for tid,items in by_term.items():
        term=local[tid];server_usages.append({'id':'kn-usage-'+tid[:20],'expression':term['canonical_form'],
            'variants':term['variants'],'lines':[{'text':x['text'],'context':''} for x in items],
            'source':SOURCE_URL,'license':LICENSE,'note':'KoNeoBench 뉴스 용례 · 2020–2024 · 출처 제공 정의/용례, 팀 검수 전',
            'added_at':datetime.now(timezone.utc).isoformat()})
    write_jsonl(target/'server-entries.jsonl',server_entries)
    write_jsonl(target/'server-usages.jsonl',server_usages)
    write_jsonl(root/'data/processed/terms.jsonl',terms)
    write_jsonl(root/'data/processed/examples.jsonl',examples)
    # Explicit list for future evaluators: all imported canonical terms + sentences are exposed.
    write_jsonl(root/'data/evaluation/exclusions/koneobench-knowledge.jsonl',[
        {'term_id':e['term_id'],'canonical_form':e['canonical_form'],'source_headword':e['definition']['source_headword'],
         'source_row':e['definition']['source_row'],'reason':'ingested_into_knowledge_base'} for e in incoming])
    report['backup']=str(backup)
    (target/'manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    (root/'reports').mkdir(exist_ok=True)
    (root/'reports/koneobench-import.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,default=ROOT/'data/evaluation/koneobench/Task4_with_ex.csv')
    p.add_argument('--apply',action='store_true')
    args=p.parse_args();result=import_dataset(args.source,args.apply)
    print(json.dumps(result,ensure_ascii=False,indent=2))
