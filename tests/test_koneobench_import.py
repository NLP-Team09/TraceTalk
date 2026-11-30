import csv,json
from pathlib import Path
from scripts.import_koneobench import canonical,clean_example,observed_variants,records,merge_records,import_dataset
from retriever.core import uid,jsonl


def fixture(path,rows):
    fields=['최초 출현 연도','색인표제어','뜻풀이','용례','원어','단어 형성법']
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for row in rows:writer.writerow(dict(zip(fields,row)))


def test_marker_spacing_and_index_numbers_are_not_fabricated_variants():
    assert canonical('쫌쫌따리01')=='쫌쫌따리'
    assert canonical('2030')=='2030'
    annotated='¶“{공적 마스크를} 구했다.”'
    text=clean_example(annotated)
    assert text=='“공적 마스크를 구했다.”'
    assert observed_variants('공적마스크',annotated,text)==['공적 마스크']
    assert observed_variants('긁히다','¶{긁힌} 것 같다','긁힌 것 같다')==['긁힌']


def test_multiple_senses_and_existing_verified_definition_survive(tmp_path):
    f=tmp_path/'Task4_with_ex.csv'
    fixture(f,[['2023','말01','첫 뜻','¶{말을} 했다','',''],['2023','말02','둘째 뜻','¶{말이} 있다','','']])
    incoming,examples,rejected=records(f)
    assert not rejected and len(examples)==2
    old=[{'term_id':uid('말'),'canonical_form':'말','variants':['말은'],'meaning':'사람이 확인한 뜻',
          'source_dataset':'manual_verified','definition_status':'verified'}]
    terms,ex,delta=merge_records(old,[],incoming,examples)
    assert len(terms)==1 and terms[0]['meaning']=='사람이 확인한 뜻'
    assert len(terms[0]['definitions'])==2 and '말은' in terms[0]['variants']
    again,ex2,delta2=merge_records(terms,ex,incoming,examples)
    assert again==terms and ex2==ex and delta2=={'new_local_terms':0,'new_examples':0}


def test_bad_example_does_not_drop_its_definition(tmp_path):
    f=tmp_path/'Task4_with_ex.csv';fixture(f,[['2024','신조어','제공된 정의','¶아무 관계 없는 문장','','']])
    entries,examples,issues=records(f)
    assert len(entries)==1 and not examples and issues


def test_dry_run_and_apply_keep_originals_and_write_exclusions(tmp_path):
    (tmp_path/'data/processed').mkdir(parents=True);(tmp_path/'reports').mkdir()
    (tmp_path/'data/processed/terms.jsonl').write_text('')
    (tmp_path/'data/processed/examples.jsonl').write_text('')
    source=tmp_path/'Task4_with_ex.csv';fixture(source,[['2023','크룽지','납작하게 구운 크루아상.','¶{크룽지}를 먹었다','','혼성']])
    original=source.read_bytes()
    dry=import_dataset(source,root=tmp_path)
    assert dry['new_local_terms']==1 and not list(jsonl(tmp_path/'data/processed/terms.jsonl'))
    applied=import_dataset(source,True,tmp_path)
    assert applied['total_local_terms']==1 and source.read_bytes()==original
    terms=list(jsonl(tmp_path/'data/processed/terms.jsonl'))
    assert terms[0]['definition_status']=='source_provided'
    assert list(jsonl(tmp_path/'data/evaluation/exclusions/koneobench-knowledge.jsonl'))
    assert import_dataset(source,True,tmp_path)['new_examples']==0
