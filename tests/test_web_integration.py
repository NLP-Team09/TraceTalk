"""Real HTTP/UI contract + actual BM25 database, fake LLM; no model downloads."""
import copy
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path
import pytest
from scripts.run_web import ROOT, build_server
from frontier_fixture import CONDITIONAL_CONFIG
from frontier_fixture import FixtureClient
from retriever.pipeline import SlangRetrieverPipeline
from retriever.mad_adapter import MADRetrieverAdapter
from tracetalk.mad.card import CardAnalyzer,entries_from_request
from tracetalk.db.usage import evidence,for_model
from tracetalk.model import ModelError

class Pipeline:
    search_mode='bm25'
    def __init__(self,verified=False):
        self.result={'input_sentence':'내 추구미는 카페 사장님이야','detected_terms':[{
            'term_id':'t','surface_form':'추구미','canonical_form':'추구미','start':2,'end':5,
            'reference_meaning':None,'retrieved_examples':[
                {'text':'내 추구미는 조용한 카페 사장님','context':None,'example_id':'one',
                 'source_dataset':'KoCulture-Dialogues','source_type':'llm_generated_human_reviewed',
                 'source_url':'https://huggingface.co/datasets/huggingface-KREW/KoCulture-Dialogues',
                 'license':'CC-BY-NC-SA-4.0','retrieval_score':.03,'score_type':'rrf_rank_score'},
                {'text':'이 카페 분위기가 내 추구미','context':'질문','example_id':'two',
                 'source_dataset':'KoCulture-Dialogues','source_type':'llm_generated_human_reviewed',
                 'source_url':'https://example.invalid','license':'CC-BY-NC-SA-4.0',
                 'retrieval_score':.02,'score_type':'rrf_rank_score'}]}]}
        self.terms=[{'term_id':'t','definition_status':'verified' if verified else 'unavailable',
                     'meaning':'원하는 모습','source_dataset':'manual_verified'}]
    def run(self,text,top_k=3):
        r=copy.deepcopy(self.result); r['input_sentence']=text; return r


def test_adapter_preserves_source_and_order():
    p=Pipeline(); result,rows=MADRetrieverAdapter(p,terms=p.terms)(p.result['input_sentence'])
    entry=entries_from_request(rows)[0]
    lines=evidence(entry['usage_group'],p.result['input_sentence'])
    assert [u['example_id'] for u in lines]==['one','two']
    assert lines[0]['license']=='CC-BY-NC-SA-4.0'
    assert for_model(lines)[0]['source_type']=='llm_generated_human_reviewed'
    assert rows[0]['senses']==[] and rows[0]['usages'][0]['context']==''
    assert result['fallback'] is None


def test_clear_sense_uses_single_and_usage_only_uses_debate():
    for verified in [True,False]:
        p=Pipeline(verified); _,rows=MADRetrieverAdapter(p,terms=p.terms)(p.result['input_sentence'])
        client=FixtureClient(); client.probe=lambda payload:.9
        result=CardAnalyzer(client,config=CONDITIONAL_CONFIG).run(text=p.result['input_sentence'],db=rows,mode='card')
        assert result['status']=='completed',result.get('error')
        stages=[c['stage'] for c in result['calls']]
        if verified:
            assert 'single' in stages and 'propose' not in stages and 'judge' not in stages
        else:
            assert stages.count('propose')==2 and stages.count('review')==2 and 'judge' in stages
            observed=[u for payload in client.requests for u in payload.get('observed_usages',[])]
            assert observed and all(u['source_type']=='llm_generated_human_reviewed' for u in observed)


def test_no_match_and_failure_fallback_are_explicit():
    p=Pipeline(); p.result['detected_terms']=[]
    result,rows=MADRetrieverAdapter(p,terms=[])(p.result['input_sentence'])
    assert rows is None and result['status']=='no_match' and result['fallback']=='tracetalk_internal'
    def fail(*args,**kwargs): raise OSError('DB unavailable')
    p.run=fail
    result,rows=MADRetrieverAdapter(p,terms=[])(p.result['input_sentence'])
    assert rows is None and result['status']=='error' and result['warnings']


@pytest.mark.skipif(not (ROOT / "storage/chroma/chroma.sqlite3").is_file(), reason="built Retriever DB required")
def test_real_http_retrieval_to_single_model_and_error(tmp_path):
    # Uses actual persisted corpus and BM25. SBERT and the LLM are not loaded.
    pipeline=SlangRetrieverPipeline(search_mode='bm25')
    client=FixtureClient()
    server=build_server(client,pipeline,port=0,output_dir=tmp_path/'runs',live=tmp_path/'live')
    thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    def request(path,body=None):
        req=urllib.request.Request(base+path,data=None if body is None else json.dumps(body,ensure_ascii=False).encode(),headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=10) as response:
            data=response.read(); return response.status,json.loads(data) if path.startswith('/api/') else data
    def job_for(text,mode='card'):
        body={'text':text}
        if mode is not None:body['mode']=mode
        status,created=request('/api/analyze',body); assert status==202
        for _ in range(300):
            _,job=request('/api/jobs/'+created['job_id'])
            if job['status']!='running': return job
            time.sleep(.01)
        pytest.fail('Job did not finish')
    try:
        for path in ['/','/workspace.css','/styles.css','/app.js']: assert request(path)[0]==200
        assert request('/api/config')[1]['modes'] == ['card_single']
        job=job_for('내 추구미는 조용한 카페 사장님이야', mode='routed')
        assert job['status']=='completed',job
        result=job['result']; assert result['retrieval']['backend']=='local_bm25'
        assert result['request']['mode']=='card_single'
        assert len(result['retrieval']['detected_terms'][0]['retrieved_examples'])==3
        assert any(e['type']=='retrieval_finished' for e in job['events'])
        assert any(c['stage']=='single' for c in result['calls'])
        assert not {'propose','review','judge'}.intersection(c['stage'] for c in result['calls'])
        _,sync=request('/api/interpret',{'text':'내 추구미는 조용한 카페 사장님이야'})
        assert sync['retrieval']['backend']=='local_bm25' and sync['card']
        assert sync['request']['mode']=='card_single'
        assert not {'propose','review','judge'}.intersection(c['stage'] for c in sync['calls'])
        plain=job_for('오늘 날씨 좋아',mode=None)
        assert plain['result']['request']['mode']=='card_single'
        assert plain['result']['retrieval']['fallback']=='tracetalk_internal'
        def fail(*args,**kwargs): raise ModelError('model server unavailable')
        client.generate=fail
        failed=job_for('내 추구미는 조용한 카페 사장님이야')
        assert failed['status'] in {'failed','partial'}
        assert failed['result']['retrieval']['detected_terms'][0]['retrieved_examples']
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)

def test_competing_or_unreadable_sense_probes_trigger_debate():
    p=Pipeline(True); _,rows=MADRetrieverAdapter(p,terms=p.terms)(p.result['input_sentence'])
    cases=[(copy.deepcopy(rows),None),(copy.deepcopy(rows),.9)]
    cases[1][0][0]['senses'].append({'meaning':'경쟁하는 검수 뜻','source':'test','review':'검수됨'})
    for db,probability in cases:
        client=FixtureClient(); client.probe=lambda payload:probability
        result=CardAnalyzer(client,config=CONDITIONAL_CONFIG).run(text=p.result['input_sentence'],db=db,mode='card')
        stages=[c['stage'] for c in result['calls']]
        assert 'propose' in stages and 'judge' in stages

@pytest.mark.parametrize('sentence',[
    '아 크룽지 맨날 사먹는 퀸이 되는게 내 추구미야',
    '크룽지 맨날 사먹는 퀸이 되는게 내 추구미야'])
@pytest.mark.skipif(not (ROOT / "storage/chroma/chroma.sqlite3").is_file(), reason="built Retriever DB required")
def test_reported_sentence_keeps_exact_food_and_known_definitions(sentence,tmp_path):
    from tracetalk.web.server import Jobs
    from tracetalk.db.lexicon import DEFAULT_LEXICON,load_lexicon
    from tracetalk.db.usage import DEFAULT_USAGES,LIVE_DIR,LiveStore
    from tracetalk.mad.card import card_request
    pipeline=SlangRetrieverPipeline(search_mode='bm25')
    assert any(t['canonical_form']=='추구미' for t in pipeline.detector.detect(sentence))
    store=LiveStore([DEFAULT_LEXICON,LIVE_DIR/'entries.jsonl'],[DEFAULT_USAGES,LIVE_DIR/'usages.jsonl'])
    jobs=Jobs(FixtureClient(),[],tmp_path,store=store)
    jobs.team_retriever=MADRetrieverAdapter(pipeline)
    request,retrieval=jobs.retrieve({'text':sentence,'mode':'card'})
    card_request(request)
    rows={r['expression']:r for r in request['db']}
    assert rows['크룽지']['match']['span']=='크룽지'
    assert any(s['meaning']=='크로와상과 누룽지를 합친 디저트 이름.' for s in rows['크룽지']['senses'])
    assert rows['추구미']['senses'] and rows['추구미']['usages']
    assert retrieval['server_supplements']


def test_copula_boundary_does_not_match_inside_other_word():
    from retriever.core import Detector
    d=Detector([{'term_id':'x','canonical_form':'추구미','variants':[]}])
    assert d.detect('내 추구미야')[0]['surface_form']=='추구미'
    assert d.detect('추구미술관')==[]


def test_reported_unknown_debate_abstains_instead_of_claiming_typo():
    from tracetalk.web.server import guard_unsupported_meanings
    # Minimal regression fixture from the reported failure, independent of private run logs.
    recorded={'calls':[{'stage':s} for s in ['propose','propose','review','review','judge']],
              'card':{'items':[{'expression':'줴줴','basis':'model','status':'uncertain',
                'meaning':'통용되지 않는 불명확한 발음 오류나 오타로 판단된다.',
                'easy':'','alternatives':['근거 없는 가설'],'candidates':[], 'posts':[],
                'related_usage':None,'usage_lines':0,
                'detail':{'debate':[{'side':'신조어 쪽','meaning':'검증되지 않은 가설'}]}}]}}
    stages=[c['stage'] for c in recorded['calls']]
    assert stages.count('propose')==2 and stages.count('review')==2 and stages.count('judge')==1
    original=copy.deepcopy(recorded['card']['items'][0])
    result=guard_unsupported_meanings(copy.deepcopy(recorded))
    item=result['card']['items'][0]
    assert item['expression']=='줴줴' and item['status']=='uncertain'
    assert item['meaning']=='' and item['easy']=='' and item['alternatives']==[]
    assert item['detail']['unsupported_model_guess']['meaning']==original['meaning']
    assert item['detail']['debate']==original['detail']['debate']
    assert item['evidence_status']=='missing'
    assert original['meaning']  # the source log must not be rewritten


def test_grounded_sense_is_not_removed_by_unknown_policy():
    from tracetalk.web.server import guard_unsupported_meanings
    for basis in ['db','usage','post','literal']:
        result={'card':{'items':[{'basis':basis,'meaning':'보존할 뜻','status':'proposed'}]}}
        assert guard_unsupported_meanings(result)['card']['items'][0]['meaning']=='보존할 뜻'
