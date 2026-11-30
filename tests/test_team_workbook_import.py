import copy
import json
from pathlib import Path
import zipfile
import xml.etree.ElementTree as ET
import pytest
from scripts.import_team_workbook import workbook_tables,records,merge_records,import_workbook,form_parts
from retriever.core import uid,jsonl
from retriever.mad_adapter import MADRetrieverAdapter


def workbook(path,terms,examples,extra_summary=False,formula=False):
    ns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    ET.register_namespace('',ns)
    def xml(rows):
        sheet=ET.Element('{'+ns+'}worksheet');data=ET.SubElement(sheet,'{'+ns+'}sheetData')
        for n,values in enumerate(rows,1):
            row=ET.SubElement(data,'{'+ns+'}row',r=str(n))
            for k,v in enumerate(values):
                if v is None:continue
                cell=ET.SubElement(row,'{'+ns+'}c',r=f'{chr(65+k)}{n}',t='inlineStr')
                if formula and n==2 and k==0:ET.SubElement(cell,'{'+ns+'}f').text='1+1'
                inline=ET.SubElement(cell,'{'+ns+'}is');ET.SubElement(inline,'{'+ns+'}t').text=str(v)
        return ET.tostring(sheet,encoding='utf-8')
    names=['통합_신조어','용례_전체']
    with zipfile.ZipFile(path,'w') as z:
        z.writestr('xl/workbook.xml','<workbook xmlns="'+ns+'" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'+''.join(f'<sheet name="{name}" sheetId="{n}" r:id="r{n}"/>' for n,name in enumerate(names,1))+'</sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels','<Relationships>'+''.join(f'<Relationship Id="r{n}" Target="worksheets/sheet{n}.xml"/>' for n in range(1,3))+'</Relationships>')
        z.writestr('xl/worksheets/sheet1.xml',xml([['term_id','표현'],*terms]))
        z.writestr('xl/worksheets/sheet2.xml',xml([['example_id','term_id','표현','사용 예문','의미 및 풀이(원문)','예문 구분','쉬운 표현','출처 링크'],*examples]))


def sample(path):
    workbook(path,[['S1','야차']],[
        ['E1','S1','야차','야차 한 판 뜨자','장난스러운 결투 제안','','한 판 붙자',None],
        ['E2','S1','야차','밖에서 야차를 즐겼다','야외에서 차를 마시는 활동','실제 기사 본문 일부','밖에서 차 마시기','https://example.org/tea']])


def test_individual_senses_and_uncertain_example_provenance_are_kept(tmp_path):
    path=tmp_path/'team.xlsx';sample(path)
    incoming,examples,issues,digest,count=records(path)
    assert count==2 and len(incoming)==1 and len(incoming[0]['definitions'])==2
    assert {d['meaning'] for d in incoming[0]['definitions']}=={'장난스러운 결투 제안','야외에서 차를 마시는 활동'}
    assert examples[0]['source_type']=='team_example_unspecified'
    assert examples[1]['source_type']=='team_reported_observed_example'
    assert all(d['review']=='검수 전' for d in incoming[0]['definitions'])
    assert examples[0]['provenance']['worksheet_row']==2
    assert examples[0]['provenance']['workbook_sha256']==digest
    assert any(i['issue']=='missing_source_url' for i in issues)


def test_merge_is_idempotent_and_does_not_mutate_verified_meaning(tmp_path):
    path=tmp_path/'team.xlsx';sample(path)
    incoming,examples,*_=records(path)
    old=[{'term_id':uid('야차'),'canonical_form':'야차','variants':['야차야'],
          'meaning':'기존 검수 뜻','definition_status':'verified','source_dataset':'manual'}]
    original=copy.deepcopy(old)
    terms,stored,delta=merge_records(old,[],incoming,examples)
    assert old==original and terms[0]['meaning']=='기존 검수 뜻'
    assert '야차야' in terms[0]['variants'] and delta['new_definitions']==2
    terms2,stored2,delta2=merge_records(terms,stored,incoming,examples)
    assert terms2==terms and stored2==stored
    assert not any(delta2.values())


def test_explicit_annotations_and_placeholders_do_not_create_guessed_matches(tmp_path):
    assert form_parts('고트(G.O.A.T)')[:2]==('고트',['고트(G.O.A.T)','G.O.A.T'])
    assert form_parts('갈비 (신조어)')[:2]==('갈비',['갈비 (신조어)'])
    assert form_parts('Rizz (리즈)')[:2]==('Rizz',['Rizz (리즈)','리즈'])
    path=tmp_path/'team.xlsx'
    workbook(path,[['S1','○○ 정보']],[['E1','S1','○○ 정보','엄마 정보 좀','정보 요청을 빌린 장난','','',None]])
    incoming,examples,issues,*_=records(path)
    assert incoming[0]['pattern_template'] is True and incoming[0]['literal_detection_only'] is True
    assert '엄마 정보 좀' not in incoming[0]['variants']
    assert len(examples)==1 and not examples[0]['literal_surface_match']
    assert any(i['issue']=='example_surface_differs_literal_detection_only' for i in issues)


def test_bad_cross_sheet_id_and_formula_are_rejected(tmp_path):
    path=tmp_path/'bad.xlsx'
    workbook(path,[['S1','야차']],[['E1','S2','야차','야차 뜨자','뜻']])
    with pytest.raises(ValueError,match='unknown term_id'):records(path)
    workbook(path,[['S1','야차']],[['E1','S1','야차','야차 뜨자','뜻']],formula=True)
    with pytest.raises(ValueError,match='formulas'):records(path)


def test_dry_apply_server_contracts_backup_and_repeat_noop(tmp_path):
    root=tmp_path/'project';(root/'data/processed').mkdir(parents=True);(root/'reports').mkdir()
    (root/'data/processed/terms.jsonl').write_text('')
    (root/'data/processed/examples.jsonl').write_text('')
    path=tmp_path/'team.xlsx';sample(path);original=path.read_bytes()
    dry=import_workbook(path,root=root)
    assert dry['new_terms']==1 and not dry['applied']
    assert not list(jsonl(root/'data/processed/terms.jsonl'))
    result=import_workbook(path,True,root)
    assert Path(result['backup']).is_dir() and path.read_bytes()==original
    assert len(list(jsonl(root/'data/processed/imported/team-workbook/server-entries.jsonl')))==2
    before=(root/'data/processed/examples.jsonl').read_bytes()
    again=import_workbook(path,True,root)
    assert again['unchanged'] and not any(again[k] for k in ('new_terms','new_examples','new_definitions'))
    assert (root/'data/processed/examples.jsonl').read_bytes()==before


def test_adapter_passes_team_easy_phrase_and_specific_source_row(tmp_path):
    path=tmp_path/'team.xlsx';sample(path)
    incoming,examples,*_=records(path);terms,_,_=merge_records([],[],incoming,examples)
    class Pipeline:
        search_mode='bm25'
        def run(self,sentence,top_k=3):
            return {'input_sentence':sentence,'detected_terms':[{'term_id':uid('야차'),'surface_form':'야차',
                'canonical_form':'야차','start':0,'end':2,'retrieved_examples':[examples[0]]}]}
    retrieval,rows=MADRetrieverAdapter(Pipeline(),terms=terms)('야차 뜨자')
    senses=rows[0]['senses']
    assert senses[0]['easy']=='한 판 붙자' and '용례_전체#2' in senses[0]['source']
    assert all(s['review']=='검수 전' for s in senses)
    assert '작성·인용 여부 미기재' in rows[0]['usages'][0]['note']


def test_exact_canonical_entry_wins_over_group_heading_alias():
    from retriever.core import Detector
    grouped={'term_id':uid('야르·개야르'),'canonical_form':'야르·개야르','variants':['야르','개야르'],'meaning':'묶음 설명'}
    standalone={'term_id':uid('야르'),'canonical_form':'야르','variants':[],'meaning':'개별 설명'}
    detector=Detector([grouped,standalone])
    assert detector.detect('야르')[0]['canonical_form']=='야르'
    assert detector.detect('야르·개야르')[0]['canonical_form']=='야르·개야르'
