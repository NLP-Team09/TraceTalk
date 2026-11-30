"""Real HTTP serialization with fake responses. No network/GPU calls."""
import copy
from dataclasses import replace
import io
import json
import time
from urllib.error import HTTPError
import pytest
from scripts.run_web import ROOT
from tracetalk.mad.card import CardAnalyzer
from tracetalk.mad.groq_judge import make_judge, MODEL, material_for, validate_plan
from test_contextual_rewrite import TEXT, GOOD, items, FixtureClient


def plan():
    return {'decisions':[{'target_id':f'T{n}','decision':'rewrite','meaning':i['db_meaning'],
        'easy_phrase':phrase,'evidence_ids':[],'reason':'출처 정의와 문맥이 일치함'}
        for n,(i,phrase) in enumerate(zip(items(),['누룽지처럼 구운 크루아상','어쩌라고~','저쩌라고~']),1)],
        'preserve':['먹어본 경험을 묻는 질문, 반말, 놀리며 맞받아치는 말투']}


def review(**kw):
    return {'violations':[],'style_notes':[],**kw}


def blocking_review():
    return review(violations=[{'category':'content_changed','original_quote':'먹어봄?',
        'candidate_quote':'','reason':'원문에서 묻는 내용이 누락되었습니다.'}])


def setup(monkeypatch, responses=None, strict=False):
    monkeypatch.setenv('GROQ_API_KEY','test-secret-not-a-real-key')
    captured=[];responses={k:list(v) if isinstance(v,list) else v for k,v in (responses or {}).items()}
    def urlopen(request,timeout=None):
        captured.append(request);payload=json.loads(request.data)
        given=json.loads(payload['messages'][1]['content']);stage=given['stage']
        supplied=responses.get(stage)
        if isinstance(supplied,list):output=supplied.pop(0)
        elif supplied is not None:output=supplied
        elif stage in {'judge_meaning','judge_meaning_retry'}:
            output=plan()
            for decision,target in zip(output['decisions'],given['targets']):decision['evidence_ids']=target['evidence_ids'][:1]
        elif stage=='judge_rewrite':output={'sentence':GOOD}
        else:output=review()
        if isinstance(output,Exception):raise output
        body={'model':MODEL,'choices':[{'message':{'content':json.dumps(output,ensure_ascii=False)},
            'finish_reason':'stop'}],'usage':{'prompt_tokens':100,'completion_tokens':50}}
        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self):return json.dumps(body).encode()
        return Response()
    monkeypatch.setattr('urllib.request.urlopen',urlopen)
    judge=make_judge()
    if strict:judge.config=replace(judge.config,response_format="json_schema")
    a=CardAnalyzer(None,config={'rewrite_policy':'contextual'},rewrite_client=judge,
        retrieval_context={'detected_terms':[{'canonical_form':'크룽지','surface_form':'크룽지',
            'retrieved_examples':[{'text':'실제 용례','source_dataset':'source'}]}]})
    a.request={'text':TEXT,'db':[{'expression':'크룽지','usages':[{'text':'용례','source':'원출처'}]}]}
    a.deadline=time.monotonic()+300
    return a,captured


def inputs(requests):return [json.loads(json.loads(r.data)['messages'][1]['content']) for r in requests]


def test_missing_key(monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY',raising=False)
    with pytest.raises(ValueError,match='GROQ_API_KEY'):make_judge()


def test_http_payload_and_separation_of_evidence_from_writer(monkeypatch):
    a,requests=setup(monkeypatch)
    rows=items();rows[0]['detail']={'debate':[{'side':'가설 1','meaning':'틀린 초기뜻',
        'revised':{'meaning':'최종 후보','choice':'C1'},'clues':['짧은 근거']} ]}
    sentence,problems,by=a.sentence(rows,42)
    assert sentence==GOOD and by=='groq_judge' and not problems
    assert len(requests)==3
    for request in requests:
        payload=json.loads(request.data)
        assert request.full_url=='https://api.groq.com/openai/v1/chat/completions'
        assert request.headers['Authorization']=='Bearer test-secret-not-a-real-key'
        assert request.get_header('User-agent')=='TraceTalk/1.0'
        assert payload['model']==MODEL and payload['reasoning_effort']=='none'
        assert payload['temperature']==0.0 and isinstance(payload['seed'],int)
        assert payload['max_completion_tokens']<=2048 and 'chat_template_kwargs' not in payload
        assert payload['response_format']=={'type':'json_object'}
    material,writer,checker=inputs(requests)
    assert material['original_text']==TEXT
    assert any(p.get('source')=='원출처' for e in material['evidence'] for p in e.get('provenance',[]))
    agents=material['targets'][0]['mad_candidates']['agents']
    assert agents[0]['final_candidate']['meaning']=='최종 후보'
    assert agents[0]['short_reasons']==['짧은 근거']
    assert 'targets' not in writer and 'evidence' not in writer and 'mad_candidates' not in json.dumps(writer)
    assert len(writer['rewrite_units'])==2 and writer['rewrite_units'][1]['span']=='어쩔티비 저쩔티비'
    assert writer['preserve'] and checker['candidate']['sentence']==GOOD
    assert 'test-secret' not in json.dumps(a.calls)
    assert [c['stage'] for c in a.calls]==['judge_meaning','judge_rewrite','judge_review']


def test_source_registry_deduplicates_examples_and_preserves_provenance(monkeypatch):
    a,_=setup(monkeypatch)
    a.request['db'][0]['usages']=[{'text':'실제 용례','source':'source','source_type':'curated_news_example'}]
    rows=items();rows[0]['related_usage']={'text':'실제 용례','source':'source'}
    material=material_for(a,rows)
    examples=[e for e in material['evidence'] if e['text']=='실제 용례']
    assert len(examples)==1
    assert any(p.get('source_type')=='curated_news_example' for p in examples[0]['provenance'])
    assert len(material['targets'][0]['evidence_ids'])==len(set(material['targets'][0]['evidence_ids']))


def test_expanded_question_keeps_evidence_for_the_matched_occurrence(monkeypatch):
    a,_=setup(monkeypatch)
    form='야차뜰래'
    text=f'{form}? 줴줴이야. {form}!'
    match={'span':form,'start':0,'end':len(form)}
    a.request={'text':text,'db':[{'expression':'야차','match':match,'senses':[
        {'meaning':'야외에서 차 마시기'},{'meaning':'결투 제안'}]},
        {'expression':'줴줴이야','senses':[{'meaning':'GG'}]}]}
    term={'canonical_form':'야차','surface_form':form,'start':0,'end':len(form)}
    a.retrieval_context={'detected_terms':[
        {**term,'retrieved_examples':[{'text':'야차 뜰래?'}]},
        {**term,'start':text.rindex(form),'end':len(text)-1,'retrieved_examples':[{'text':'다른 위치의 용례'}]}]}
    items=[{'expression':form+'?','headword':'야차','db_span':form,'start':0,'end':len(form)+1},
           {'expression':'줴줴이야','start':6,'end':10}]
    material=material_for(a,items)
    evidence={e['id']:e['text'] for e in material['evidence']}
    assert [[evidence[i] for i in t['evidence_ids']] for t in material['targets']]==[
        ['야외에서 차 마시기','결투 제안','야차 뜰래?'],['GG']]


def test_copied_terms_are_sent_back_as_feedback_once(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':[{'sentence':TEXT},{'sentence':GOOD}]})
    sentence,problems,by=a.sentence(items(),42)
    assert sentence==GOOD and not problems and by=='groq_judge'
    assert [c['stage'] for c in a.calls]==['judge_meaning','judge_rewrite','judge_rewrite','judge_review']
    retry=inputs(requests)[2]
    assert retry['previous_attempt']['sentence']==TEXT
    assert all(any(i['expression'] in p for p in retry['problems']) for i in items())


def test_reported_real_failure_gets_target_specific_feedback(monkeypatch):
    failed='와 에바네. 그 납작하게 구운 크룽지 챙기면 안 돼? 어쩔티비 심드렁~ 저쪽에선 또 저쩔티비로 받아치는 중이야.'
    a,requests=setup(monkeypatch,{'judge_rewrite':[{'sentence':failed},{'sentence':GOOD}]})
    assert a.sentence(items(),42)[0]==GOOD
    retry=inputs(requests)[2]
    assert retry['previous_attempt']['sentence']==failed
    assert len(retry['problems'])==3 and len(requests)==4


def test_repeated_failure_withholds_without_substitution_fallback(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':{'sentence':TEXT}})
    sentence,problems,by=a.sentence(items(),42)
    assert sentence is None and problems and by is None
    assert len(requests)==3 and a.contextual_rewrite['status']=='withheld'


def test_semantic_change_gets_review_feedback_and_bounded_retry(monkeypatch):
    bad='아 에바다. 누룽지처럼 구운 크루아상 챙기면 안 돼? 어쩌라고~ 저쩌라고~'
    a,requests=setup(monkeypatch,{'judge_rewrite':[{'sentence':bad},{'sentence':GOOD}],
        'judge_review':[review(violations=[{'category':'question_changed','original_quote':'먹어봄?','candidate_quote':'챙기면 안 돼?','reason':'경험 질문을 허락 요청으로 바꿨습니다.'}]),review()]})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence==GOOD and not problems and len(requests)==5
    assert '허락 요청' in str(inputs(requests)[3]['problems'])
    assert a.contextual_rewrite['attempts'][0]['review']['meaning_preserved'] is False


def test_two_failed_semantic_reviews_stop_at_five_calls(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_review':blocking_review()})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and problems and len(requests)==5
    assert a.contextual_rewrite['calls_used']==5


def test_invalid_json_writer_and_malformed_review_are_not_accepted(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':[{'wrong':'field'},{'sentence':GOOD}]})
    assert a.sentence(items(),42)[0]==GOOD and len(requests)==4
    a,requests=setup(monkeypatch,{'judge_review':review(violations='not an array')})
    assert a.sentence(items(),42)[0] is None and len(requests)==5


@pytest.mark.parametrize('problem',['unknown_id','duplicate','no_evidence','copied_phrase','wrong_target_evidence'])
def test_invalid_meaning_plan_cannot_invent_grounding(monkeypatch,problem):
    a,_=setup(monkeypatch);material=material_for(a,items());p=plan()
    for decision,target in zip(p['decisions'],material['targets']):decision['evidence_ids']=target['evidence_ids'][:1]
    if problem=='unknown_id':p['decisions'][0]['target_id']='T99'
    elif problem=='duplicate':p['decisions'][1]=copy.deepcopy(p['decisions'][0])
    elif problem=='no_evidence':p['decisions'][0]['evidence_ids']=[]
    elif problem=='copied_phrase':p['decisions'][0]['easy_phrase']='그 크룽지'
    else:p['decisions'][0]['evidence_ids']=material['targets'][2]['evidence_ids'][:1]
    with pytest.raises(ValueError):validate_plan(p,material,items())


def test_unknown_expression_cannot_be_converted_without_evidence(monkeypatch):
    a,requests=setup(monkeypatch)
    rows=items();rows[0].update(meaning='추정',db_meaning='',candidates=[],related_usage=None,basis='model')
    a.request.pop('db');a.retrieval_context=None
    sentence,problems,_=a.sentence(rows,42)
    assert sentence is None and '근거' in str(problems) and len(requests)==1


def test_plan_can_correct_uncertain_mad_without_overwriting_original(monkeypatch):
    a,_=setup(monkeypatch)
    rows=items();rows[0].update(status='uncertain',check_needed=True,meaning='잘못된 후보')
    sentence,problems,by=a.sentence(rows,42)
    assert sentence==GOOD and by=='groq_judge' and not problems
    assert rows[0]['meaning']=='잘못된 후보'
    assert a.contextual_rewrite['corrections'][0]['meaning']==items()[0]['db_meaning']


def test_keep_decision_protects_unresolved_expression(monkeypatch):
    a,requests=setup(monkeypatch)
    p=plan()
    # Fill the other target citations from the actual material.
    material=material_for(a,items())
    for decision,target in zip(p['decisions'],material['targets']):decision['evidence_ids']=target['evidence_ids'][:1]
    p['decisions'][0].update(decision='keep',meaning='',easy_phrase='',reason='이 문맥에서는 판단 유보')
    a,requests=setup(monkeypatch,{'judge_meaning':p,'judge_meaning_retry':p,'judge_rewrite':{'sentence':'아 에바다. 크룽지 먹어봤어? 어쩌라고~ 저쩌라고~'}})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence and not problems
    assert inputs(requests)[2]['keep_expressions']==['크룽지']
    assert a.contextual_rewrite['kept_expressions']==['크룽지']


def test_single_card_routes_only_final_stages_to_groq(monkeypatch):
    from frontier_fixture import CONDITIONAL_CONFIG
    a,requests=setup(monkeypatch)
    local=FixtureClient();local.probe=lambda _: .9
    known={i['expression']:i for i in items()}
    def hook(payload,data):
        material=payload.get('unverified_hypotheses',payload)
        if payload.get('stage')=='single':
            source=known[material['target_expression']]
            data.update(choice='C1',status='proposed',meaning=source['meaning'],easy=source['easy'])
    local.hook=hook
    db=[{'expression':i['expression'],'senses':[{'meaning':i['db_meaning'],'source':'test fixture','review':'검수됨'}]} for i in items()]
    result=CardAnalyzer(local,config=CONDITIONAL_CONFIG,rewrite_client=a.rewrite_client,
        retrieval_context=a.retrieval_context).run(text=TEXT,db=db,mode='card_single')
    assert result['status']=='completed',result.get('error')
    assert result['card']['sentence']==GOOD and result['card']['sentence_by']=='groq_judge'
    assert len(requests)==3 and len(inputs(requests)[0]['targets'])==3
    stages={c['stage'] for c in result['calls']}
    assert 'single' in stages
    assert not stages.intersection({'propose','review','judge'})
    assert all(c.get('model')==MODEL for c in result['calls'] if c['stage'].startswith('judge_'))
    assert not any(c['stage'] in {'sentence','rewrite_check','phrase_rewrite'} for c in result['calls'])
    result['test_fixture']='NO-REAL-LLM: controlled Groq HTTP responses for UI/pipeline checks, not model performance'


@pytest.mark.parametrize('body,code,expected',[
    (b'error code: 1010',403,'1010'),
    (b'{"error":{"code":"model_permission_blocked_org","message":"test-secret"}}',403,'조직'),
    (b'{"error":{"code":"model_permission_blocked_project"}}',403,'프로젝트'),
    (b'{"error":{"code":"invalid_api_key"}}',401,'GROQ_API_KEY'),
    (b'unknown error test-secret',403,'HTTP 403'),
    (b'limit',429,'429'),
])
def test_error_ends_flow_without_retries_or_key_leak(monkeypatch,body,code,expected):
    a,requests=setup(monkeypatch,{'judge_meaning':HTTPError('https://api.groq.com',code,'error',{},io.BytesIO(body))})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and expected in str(problems)
    assert 'test-secret' not in str(problems) and len(requests)==1


def kept_plan():
    p=plan()
    for decision,reason in zip(p['decisions'],[
        '정의와 용례에 따라 해당 신조어 본래 뜻으로 쓰였고, 변형이나 다른 뉘앙스가 없는 표준적 사용임.',
        '대꾸하는 단어 조합으로서 어감과 정의에 부합하며, 문맥상 특별한 변형 없이 관례대로 사용됨.',
        '상대편 표현에 대응하는 용례와 일치하는 규칙적 사용으로, 확대 해석 없이 정의에 의존할 수 있음.'
    ]):
        decision.update(decision='keep',meaning='',easy_phrase='',evidence_ids=[],reason=reason)
    return p


def test_attested_meaning_misclassified_as_keep_is_rechecked(monkeypatch):
    # Reproduce the latest actual response: the model said all definitions fit,
    # but took "normal slang use" to mean no explanation was needed.
    a,requests=setup(monkeypatch,{'judge_meaning':kept_plan()})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence==GOOD and not problems
    given=inputs(requests)
    assert [g['stage'] for g in given]==['judge_meaning','judge_meaning_retry','judge_rewrite','judge_review']
    retry=given[1]
    assert retry['recheck_targets']==['T1','T2','T3']
    assert retry['previous_plan']==kept_plan()
    assert retry['evidence']==given[0]['evidence']
    assert '정의·용례와 일치' in retry['clarification']
    assert len(a.contextual_rewrite['meaning_attempts'])==2


def test_unresolved_after_recheck_keeps_actual_reason_and_never_forces_rewrite(monkeypatch):
    p=kept_plan()
    for decision in p['decisions']:decision['reason']='제공된 뜻들이 이 문맥에 모두 들어맞아 하나로 결정하기 어렵다.'
    a,requests=setup(monkeypatch,{'judge_meaning':p,'judge_meaning_retry':p})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and len(requests)==2
    assert '모든 표현을 원문 유지' in problems[0]
    assert '크룽지' in str(problems) and '하나로 결정하기 어렵다' in str(problems)
    assert not any(g['stage']=='judge_rewrite' for g in inputs(requests))
    assert a.contextual_rewrite['calls_used']==2


def test_no_evidence_does_not_trigger_definition_recheck(monkeypatch):
    p=kept_plan()
    a,requests=setup(monkeypatch,{'judge_meaning':p})
    a.request.pop('db');a.retrieval_context=None
    rows=items()
    for row in rows:row.update(db_meaning='',candidates=[],related_usage=None)
    sentence,problems,_=a.sentence(rows,42)
    assert sentence is None and len(requests)==1
    assert 'meaning_retry_targets' not in a.contextual_rewrite


def test_keep_recheck_and_two_semantic_failures_stop_at_six_requests(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_meaning':kept_plan(),
        'judge_review':blocking_review()})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and problems and len(requests)==6
    assert a.contextual_rewrite['calls_used']==a.contextual_rewrite['max_calls']==6


def http400(code='json_validate_failed',message='Failed to generate JSON',param=None):
    return HTTPError('https://api.groq.com',400,'Bad Request',{},io.BytesIO(json.dumps(
        {'error':{'code':code,'type':'invalid_request_error','message':message,'param':param},
         'failed_generation':'must never print failed generation gsk_hidden'}).encode()))


def grounded_plan(a):
    p=plan()
    for decision,target in zip(p['decisions'],material_for(a,items())['targets']):
        decision['evidence_ids']=target['evidence_ids'][:1]
    return p


def test_known_json_400_switches_format_once_with_local_validation(monkeypatch):
    a,_=setup(monkeypatch);p=grounded_plan(a)
    a,requests=setup(monkeypatch,{'judge_meaning':[http400(),p]},strict=True)
    sentence,problems,_=a.sentence(items(),42)
    assert sentence==GOOD and not problems and len(requests)==4
    assert json.loads(requests[0].data)['response_format']['type']=='json_schema'
    assert all(json.loads(r.data)['response_format']=={'type':'json_object'} for r in requests[1:])
    assert all('output_schema' in given for given in inputs(requests)[1:])
    assert a.contextual_rewrite['format_recovery']['local_schema_validation'] is True
    assert a.contextual_rewrite['calls_used']==4
    assert 'json_validate_failed' in a.calls[0]['error']
    assert a.calls[0]['valid'] is False and a.calls[1]['valid'] is True
    assert 'gsk_hidden' not in json.dumps(a.calls)


def test_json_object_recovery_does_not_accept_wrong_schema(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_meaning':[http400(),{'decisions':[],'preserve':[]}]},strict=True)
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and '누락' in str(problems) and len(requests)==2


def test_second_format_http_error_is_not_retried(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_meaning':[http400(),http400()]},strict=True)
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and 'json_validate_failed' in str(problems) and len(requests)==2


def test_other_400_shows_sanitized_reason_and_never_changes_format(monkeypatch):
    error=http400(code='invalid_parameter',message='Parameter temperature rejected; test-secret-not-a-real-key Bearer gsk_example',param='temperature')
    a,requests=setup(monkeypatch,{'judge_meaning':error})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and len(requests)==1
    assert 'temperature rejected' in str(problems) and 'invalid_parameter' in str(problems)
    assert 'test-secret' not in str(problems) and 'gsk_example' not in str(problems)
    assert 'format_recovery' not in a.contextual_rewrite


def test_format_recovery_obeys_existing_total_request_cap(monkeypatch):
    a,_=setup(monkeypatch);p=grounded_plan(a)
    a,requests=setup(monkeypatch,{'judge_meaning':[http400(),kept_plan()],
        'judge_meaning_retry':p,'judge_review':blocking_review()},strict=True)
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and len(requests)==6
    assert a.contextual_rewrite['calls_used']==a.contextual_rewrite['max_calls']==6


def rate_error(seconds=1.748571428,headers=None):
    body={'error':{'code':'rate_limit_exceeded','type':'tokens',
        'message':f'Rate limit reached on input tokens per minute. Please try again in {seconds}s.'}}
    return HTTPError('https://api.groq.com',429,'Too Many Requests',headers or {},io.BytesIO(json.dumps(body).encode()))


def test_groq_starts_in_json_object_mode_without_wasteful_schema_request(monkeypatch):
    a,requests=setup(monkeypatch)
    assert a.rewrite_client.config.response_format=='json_object'
    assert a.sentence(items(),42)[0]==GOOD and len(requests)==3
    assert all(json.loads(r.data)['response_format']=={'type':'json_object'} for r in requests)
    assert all('output_schema' in p for p in inputs(requests))


def test_short_429_waits_and_retries_only_the_failed_stage(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':[rate_error(),{'sentence':GOOD}]})
    waits=[];monkeypatch.setattr('tracetalk.mad.groq_judge.wait_for_retry',lambda analyzer,seconds:waits.append(seconds))
    sentence,problems,_=a.sentence(items(),42)
    assert sentence==GOOD and not problems and len(requests)==4
    assert [x['stage'] for x in inputs(requests)]==['judge_meaning','judge_rewrite','judge_rewrite','judge_review']
    assert waits==pytest.approx([1.998571428])
    assert inputs(requests)[1]==inputs(requests)[2]
    assert a.contextual_rewrite['rate_limit_waits'][0]['stage']=='judge_rewrite'


def test_retry_after_header_takes_precedence_over_body(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':[rate_error(9,{'retry-after':'2'}),{'sentence':GOOD}]})
    waits=[];monkeypatch.setattr('tracetalk.mad.groq_judge.wait_for_retry',lambda analyzer,seconds:waits.append(seconds))
    assert a.sentence(items(),42)[0]==GOOD and waits==[2.25]


def test_second_429_stops_without_retry_loop(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':[rate_error(),rate_error()]})
    waits=[];monkeypatch.setattr('tracetalk.mad.groq_judge.wait_for_retry',lambda analyzer,seconds:waits.append(seconds))
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and '429' in str(problems) and len(requests)==3 and len(waits)==1


def test_rate_limit_can_be_retried_once_in_each_stage(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':[rate_error(),{'sentence':GOOD}],
                                'judge_review':[rate_error(),review()]})
    waits=[]
    monkeypatch.setattr('tracetalk.mad.groq_judge.wait_for_retry',lambda a,s:waits.append(s))
    assert a.sentence(items(),42)==(GOOD,[],'groq_judge')
    assert len(requests)==5 and len(waits)==2
    assert [p['stage'] for p in inputs(requests)]==[
        'judge_meaning','judge_rewrite','judge_rewrite','judge_review','judge_review']


def test_resume_validated_meaning_only_requests_writing_and_review(monkeypatch):
    from tracetalk.mad.groq_judge import judge
    a,requests=setup(monkeypatch)
    material=material_for(a,items())
    saved=plan()
    for d,t in zip(saved['decisions'],material['targets']):
        d['evidence_ids']=t['evidence_ids'][:1]
    assert judge(a,items(),42,saved_plan=saved)==(GOOD,[],'groq_judge')
    assert [p['stage'] for p in inputs(requests)]==['judge_rewrite','judge_review']
    assert a.contextual_rewrite['resumed_meaning_plan']
    saved['decisions'][0]['evidence_ids']=['missing']
    requests.clear()
    assert judge(a,items(),42,saved_plan=saved)[0] is None
    assert not requests


def test_long_quota_delay_is_not_automatically_waited(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':rate_error(3600)})
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and '429' in str(problems) and len(requests)==2
    assert not a.contextual_rewrite.get('rate_limit_waits')


def test_rate_wait_respects_remaining_analysis_time(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_rewrite':rate_error(20)})
    a.deadline=time.monotonic()+10
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and '남은 분석 시간' in str(problems) and len(requests)==2


def test_rate_wait_can_be_cancelled_without_another_request(monkeypatch):
    from tracetalk.model import Cancelled
    a,_=setup(monkeypatch)
    from tracetalk.mad.groq_judge import wait_for_retry
    a.cancel.set()
    with pytest.raises(Cancelled):wait_for_retry(a,20)


def test_rate_retry_still_respects_global_six_request_limit(monkeypatch):
    a,requests=setup(monkeypatch,{'judge_meaning':kept_plan(),
        'judge_rewrite':[rate_error(),{'sentence':GOOD},{'sentence':GOOD}],
        'judge_review':blocking_review()})
    monkeypatch.setattr('tracetalk.mad.groq_judge.wait_for_retry',lambda *args:None)
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and len(requests)==6 and a.contextual_rewrite['calls_used']==6


def test_loss_of_meme_sound_is_nonblocking_style_feedback():
    from tracetalk.mad.groq_judge import parse_review, REVIEW_SCHEMA
    original='그래도 산책했으니 럭키비키!'
    candidate='그래도 산책했으니 운이 좋았어!'
    data=review(style_notes=['원래 유행어의 발음 매력은 줄어들었지만 긍정적인 반응은 유지됐다.'])
    parsed=parse_review(json.dumps(data,ensure_ascii=False),REVIEW_SCHEMA,original,candidate)
    assert parsed['meaning_preserved'] and parsed['tone_preserved']
    assert parsed['problems']==[] and parsed['style_notes']


@pytest.mark.parametrize('category,before,after,meaning,tone',[
    ('content_changed','산책','',False,True),
    ('question_changed','먹어봄?','챙겨줘',False,True),
    ('negation_or_time_changed','품절','재고가 있어',False,True),
    ('unsupported_addition','','친구가 사줬다',False,True),
    ('register_changed','먹어봄?','드셔 보셨나요?',True,False),
    ('emotion_reversed','럭키비키','운이 나빴어',True,False),
    ('interaction_changed','어쩔티비','고마워',True,False),
    ('untranslated_target','럭키비키','럭키비키',False,True),
    ('glossary_instead_of_sentence','어쩔티비','어쩔 (어쩌라고)',False,True),
])
def test_concrete_semantic_and_communicative_errors_still_block(category,before,after,meaning,tone):
    from tracetalk.mad.groq_judge import parse_review, REVIEW_SCHEMA
    data=review(violations=[{'category':category,'original_quote':before,'candidate_quote':after,'reason':'구체적인 의미/발화 오류'}])
    parsed=parse_review(json.dumps(data,ensure_ascii=False),REVIEW_SCHEMA,
        '품절이라 산책. 먹어봄? 럭키비키 어쩔티비',
        '재고가 있어. 챙겨줘. 친구가 사줬다. 드셔 보셨나요? 운이 나빴어. 고마워. 럭키비키 어쩔 (어쩌라고)')
    assert parsed['meaning_preserved'] is meaning and parsed['tone_preserved'] is tone
    assert parsed['problems']


@pytest.mark.parametrize('before,after', [('없는 원문','짜증나네'),('킹받네','없는 의역'),('','')])
def test_blocking_review_requires_actual_original_and_candidate_citations(before,after):
    from tracetalk.mad.groq_judge import parse_review, REVIEW_SCHEMA
    data=review(violations=[{'category':'emotion_reversed','original_quote':before,'candidate_quote':after,'reason':'감정 반전'}])
    with pytest.raises(ValueError):parse_review(json.dumps(data,ensure_ascii=False),REVIEW_SCHEMA,'킹받네','짜증나네')


def test_unsupported_aesthetic_category_is_not_a_valid_blocking_finding():
    from tracetalk.mad.groq_judge import parse_review, REVIEW_SCHEMA
    data=review(violations=[{'category':'lost_wit','original_quote':'럭키비키','candidate_quote':'좋네','reason':'말맛 감소'}])
    with pytest.raises(ValueError):parse_review(json.dumps(data,ensure_ascii=False),REVIEW_SCHEMA,'럭키비키','좋네')


def test_latest_reported_sentence_is_not_withheld_for_plain_positive_words(monkeypatch):
    from test_contextual_rewrite import item
    original='두쫀쿠 품절이라니 킹받네. 그래도 산책했으니 럭키비키!'
    written='두바이 쫀득 쿠키가 품절이라니 짜증나네. 그래도 산책했으니 운이 좋았어!'
    expressions=['두쫀쿠','킹받네','럭키비키']
    meanings=['두바이 쫀득 쿠키','몹시 짜증 나거나 화가 난다','안 좋은 상황에서도 좋은 점을 찾아 운이 좋다고 여기는 표현']
    phrases=['두바이 쫀득 쿠키','짜증나네','운이 좋았어']
    p={'decisions':[{'target_id':f'T{n}','decision':'rewrite','meaning':meaning,'easy_phrase':phrase,
        'evidence_ids':[f'E{n}'],'reason':'자료와 문맥에 맞는 쉬운 말'}
        for n,(meaning,phrase) in enumerate(zip(meanings,phrases),1)],'preserve':['품절 사실과 짜증, 산책을 긍정하는 반응']}
    note='원래 유행어의 발음 매력은 감소했지만 이는 쉬운 말 의역에서 허용되는 변화다.'
    a,requests=setup(monkeypatch,{'judge_meaning':p,'judge_rewrite':{'sentence':written},
        'judge_review':review(style_notes=[note])})
    a.request={'text':original,'db':[{'expression':e,'senses':[{'meaning':m,'source':'controlled fixture'}]}
                                  for e,m in zip(expressions,meanings)]}
    a.retrieval_context=None
    rows=[item(original,e,m) for e,m in zip(expressions,meanings)]
    sentence,problems,by=a.sentence(rows,42)
    assert sentence==written and not problems and by=='groq_judge' and len(requests)==3
    assert a.contextual_rewrite['style_notes']==[note]
    assert a.contextual_rewrite['review_policy']=='easy_language_grounded_lexicon_v3'
    assert a.contextual_rewrite['attempts'][0]['review']['tone_preserved'] is True


def test_saved_candidate_review_does_not_rerun_meaning_or_writing(monkeypatch):
    from tracetalk.mad.groq_judge import review_saved_candidate
    a,requests=setup(monkeypatch,{'judge_review':review(style_notes=['말맛 감소는 참고사항이다.'])})
    sentence,problems,by=review_saved_candidate(a,items(),grounded_plan(a),GOOD)
    assert sentence==GOOD and not problems and by=='groq_judge'
    assert len(requests)==1 and inputs(requests)[0]['stage']=='judge_review'
    assert a.contextual_rewrite['calls_used']==1 and a.contextual_rewrite['style_notes']


def test_saved_review_short_429_is_bounded_to_two_requests(monkeypatch):
    from tracetalk.mad.groq_judge import review_saved_candidate
    a,requests=setup(monkeypatch,{'judge_review':[rate_error(),review()]})
    waits=[];monkeypatch.setattr('tracetalk.mad.groq_judge.wait_for_retry',lambda a,s:waits.append(s))
    assert review_saved_candidate(a,items(),grounded_plan(a),GOOD)[0]==GOOD
    assert len(requests)==2 and len(waits)==1
    assert all(p['stage']=='judge_review' for p in inputs(requests))


def test_saved_candidate_with_untranslated_terms_is_not_sent_to_api(monkeypatch):
    from tracetalk.mad.groq_judge import review_saved_candidate
    a,requests=setup(monkeypatch)
    sentence,problems,_=review_saved_candidate(a,items(),grounded_plan(a),TEXT)
    assert sentence is None and problems and not requests


YACHA_TEXT='밖에서 차 마시자는 뜻으로 야차 하자고 한 거야. 싸우자는 말 아니야.'
YACHA_BAD='밖에서 차 마시자는 뜻으로 야외에서 차를 마시러하자고 한 거야. 싸우자는 말 아니야.'
YACHA_GOOD='밖에서 차를 마시자는 뜻으로 한 말이야. 싸우자는 말 아니야.'
TEA='야외에서 차를 마시는 행위'
FIGHT='차를 마시는 척하며 실제로 싸움을 제안한다는 뜻'


def yacha_plan():
    return {'decisions':[{'target_id':'T1','decision':'rewrite','meaning':TEA,
        'easy_phrase':'야외에서 차를 마시러','evidence_ids':['E1'],'reason':'차 마시기라는 명시적 문맥과 부정문을 존중함'}],
        'preserve':['차 마시기 제안과 싸움 제안이 아니라는 부정']}


def yacha_setup(monkeypatch,responses=None):
    from test_contextual_rewrite import item
    a,requests=setup(monkeypatch,responses)
    a.retrieval_context=None
    a.request={'text':YACHA_TEXT,'db':[{'expression':'야차','senses':[
        {'meaning':TEA,'source':'https://example.org/tea','review':'검수 전'},
        {'meaning':FIGHT,'source':'https://example.org/fight','review':'검수 전'}]}]}
    row=item(YACHA_TEXT,'야차',FIGHT,easy='맞짱')
    row.update(choice='C2',db_source='https://example.org/fight',easy_source='team',
        related_usage={'id':'U1','text':'야차 뜰래?','source':'싸움 용례'},supporting_usages=['U1'],
        candidates=[{'id':'C1','meaning':TEA,'source':'https://example.org/tea','review':'검수 전'},
                    {'id':'C2','meaning':FIGHT,'source':'https://example.org/fight','review':'검수 전'}],
        detail={'debate':[{'side':'가설 1','meaning':FIGHT,'choice':'C2'}]})
    return a,requests,row


def test_final_card_meaning_choice_and_source_follow_accepted_judge(monkeypatch):
    from tracetalk.mad.groq_judge import apply_accepted_plan
    a,_,row=yacha_setup(monkeypatch)
    before=copy.deepcopy(row)
    trace={'status':'accepted','meaning_plan':yacha_plan()}
    apply_accepted_plan(a,[row],trace)
    assert row['meaning']==TEA and row['choice']=='C1' and row['db_source']=='https://example.org/tea'
    assert row['db_review']=='검수 전' and row['basis']=='db' and row['decided_by']=='groq_judge'
    assert row['easy']=='' and row['related_usage'] is None and row['supporting_usages']==[]
    assert row['detail']['before_final_judge']['meaning']==before['meaning']
    assert row['detail']['before_final_judge']['db_source']=='https://example.org/fight'
    assert row['detail']['debate']==before['detail']['debate']
    assert row['final_judge']['evidence'][0]['text']==TEA
    assert trace['final_items_published']


def test_failed_final_review_never_overwrites_mad_item(monkeypatch):
    from tracetalk.mad.groq_judge import apply_accepted_plan
    a,_,row=yacha_setup(monkeypatch);before=copy.deepcopy(row)
    apply_accepted_plan(a,[row],{'status':'withheld','meaning_plan':yacha_plan()})
    assert row==before


def duel_question(monkeypatch,responses=None,context='너 약속 장소에 안 나오면 끝인 거지 ㅋ'):
    a,requests,row=yacha_setup(monkeypatch,responses)
    row.update(expression='야차뜰래?',headword='야차',db_span='야차뜰래',start=0,end=5)
    a.request['text']=row['expression']+' '+context
    entry=a.request['db'][0]
    entry['match']={'span':'야차뜰래','start':0,'end':4}
    entry['senses'][1].update(meaning='장난스럽게 한판 붙자고 제안하는 말',easy='한판 붙기')
    row['candidates'][1]['meaning']=entry['senses'][1]['meaning']
    row['db_meaning']=row['candidates'][1]['meaning']
    entry['usages']=[{'text':'야차 뜰래?','source_url':'https://example.org/fight'}]
    return a,requests,row


def test_two_senses_retry_then_publish_one_registered_meaning(monkeypatch):
    from tracetalk.mad.groq_judge import apply_accepted_plan
    mixed=yacha_plan()
    mixed['decisions'][0].update(meaning='차를 마시자는 결투 제안',evidence_ids=['E1','E2','E3'])
    mixed['preserve']=['약속에 늦으면 벌을 준다','약속 장소']
    one=copy.deepcopy(mixed)
    one['decisions'][0]['evidence_ids']=['E2','E3']
    good='한판 붙을래? 너 약속 장소에 안 나오면 끝인 거지 ㅋ'
    a,requests,row=duel_question(monkeypatch,{'judge_meaning':mixed,'judge_meaning_retry':one,
                                             'judge_rewrite':{'sentence':good}})
    assert a.sentence([row],42)==(good,[],'groq_judge')
    first,retry,writer,reviewer=inputs(requests)
    assert first['targets'][0]['preferred_definition_id']=='E2'
    assert retry['recheck_targets']==['T1']
    for payload in (writer,reviewer):
        interp=payload['rewrite_units'][0]['interpretations'][0]
        assert interp['meaning']==row['db_meaning'] and interp['easy_phrase']=='한판 붙기'
        assert payload['preserve']==['약속 장소']
    apply_accepted_plan(a,[row],a.contextual_rewrite)
    assert row['meaning']==row['final_judge']['meaning']=='장난스럽게 한판 붙자고 제안하는 말'
    assert row['choice']=='C2' and row['db_source']=='https://example.org/fight'


def test_explicit_context_can_override_same_form_usage(monkeypatch):
    a,_,row=duel_question(monkeypatch,context='밖에서 차 마시자는 뜻이야.')
    material=material_for(a,[row])
    plan=yacha_plan()
    with pytest.raises(ValueError,match='원문의 단서'):
        validate_plan(plan,material,[row])
    plan['decisions'][0]['reason']='원문에서 “차 마시자는 뜻”이라고 설명했다.'
    validated,_,_=validate_plan(plan,material,[row])
    assert validated[0]['meaning']==TEA and validated[0]['choice']=='C1'


def test_grammar_error_is_concrete_blocking_issue_not_aesthetic_feedback():
    from tracetalk.mad.groq_judge import parse_review,REVIEW_SCHEMA
    data=review(violations=[{'category':'ungrammatical_construction','original_quote':'야차 하자고',
        'candidate_quote':'마시러하자고','reason':'목적 어미와 하다를 기계적으로 붙여 용언 결합이 성립하지 않는다.'}])
    parsed=parse_review(json.dumps(data,ensure_ascii=False),REVIEW_SCHEMA,YACHA_TEXT,YACHA_BAD)
    assert parsed['meaning_preserved'] and not parsed['sentence_well_formed'] and parsed['problems']


def test_grammar_failure_gets_rewrite_feedback_with_correct_grounding(monkeypatch):
    grammar=review(violations=[{'category':'ungrammatical_construction','original_quote':'야차 하자고',
        'candidate_quote':'마시러하자고','reason':'목적 어미와 하다의 결합을 자연스럽게 다시 써야 한다.'}])
    a,requests,row=yacha_setup(monkeypatch,{'judge_meaning':yacha_plan(),
        'judge_rewrite':[{'sentence':YACHA_BAD},{'sentence':YACHA_GOOD}],
        'judge_review':[grammar,review()]})
    sentence,problems,_=a.sentence([row],42)
    assert sentence==YACHA_GOOD and not problems and len(requests)==5
    assert '자연스럽게 다시' in str(inputs(requests)[3]['problems'])
    unit=a.contextual_rewrite['units'][0]['interpretations'][0]
    assert unit['source']=='https://example.org/tea' and unit['supporting_usage'] is None


def test_single_model_card_publishes_final_judge_and_preserves_local_draft(monkeypatch):
    a,requests,row=yacha_setup(monkeypatch,{'judge_meaning':yacha_plan(),
        'judge_rewrite':{'sentence':YACHA_GOOD}})
    client=FixtureClient();client.probe=lambda _: .9
    def hook(payload,data):
        if payload.get('stage') == 'single':
            data.update(choice='C2',status='proposed',meaning=FIGHT,easy='맞짱')
    client.hook=hook
    # Reviewed fixture senses permit the local decision fixture; publishing must
    # still keep the selected source's declared review flag unchanged.
    db=copy.deepcopy(a.request['db'])
    for sense in db[0]['senses']:sense['review']='검수됨'
    result=CardAnalyzer(client,config={'parallel_items': 1, 'rewrite_policy': 'contextual'},rewrite_client=a.rewrite_client).run(
        text=YACHA_TEXT,db=db,mode='card_single')
    assert result['status']=='completed',result.get('error')
    final=result['card']['items'][0]
    assert result['card']['sentence']==YACHA_GOOD and final['meaning']==TEA
    assert final['choice']=='C1' and final['db_source']=='https://example.org/tea'
    assert final['detail']['before_final_judge']['meaning']==FIGHT
    assert final['easy']=='' and len(requests)==3
    assert [call['stage'] for call in result['calls'] if call['stage'].startswith('judge_')] == [
        'judge_meaning', 'judge_rewrite', 'judge_review']
    assert not {'propose', 'review', 'judge'}.intersection(call['stage'] for call in result['calls'])
    result['test_fixture']='NO-REAL-LLM: controlled corrected homonym and sentence; UI/pipeline regression only'


PHOTO_TEXT='이 사진은 기카노보야. 보정한 줄 알았는데 원래 이렇게 나온 거래.'
PHOTO_BAD='이 사진은 걸터버리지 않은 원본 사진이야. 보정한 줄 알았는데 원래 이렇게 나온 거래.'
PHOTO_GOOD='이 사진은 기본 카메라로 찍고 보정하지 않은 원본이야. 보정한 줄 알았는데 원래 이렇게 나온 거래.'


def photo_setup(monkeypatch,responses=None):
    from test_contextual_rewrite import item
    meaning='필터나 보정 없이 기본 카메라로 찍은 원본 사진'
    a,requests=setup(monkeypatch,responses)
    a.request={'text':PHOTO_TEXT,'db':[{'expression':'기카노보야','senses':[
        {'meaning':meaning,'source':'https://example.org/photo','review':'검수 전'}]}]}
    a.retrieval_context=None
    row=item(PHOTO_TEXT,'기카노보야',meaning)
    p={'decisions':[{'target_id':'T1','decision':'rewrite','meaning':meaning,
        'easy_phrase':'기본 카메라로 찍고 보정 안 한 사진이야','evidence_ids':['E1'],
        'reason':'정의의 촬영 도구와 무보정 조건을 보존함'}],
       'preserve':['사진 보정 여부를 오해했다가 바로잡은 상황과 전해 들은 말투']}
    return a,requests,row,p


def test_malformed_word_choice_is_not_dismissed_as_style():
    from tracetalk.mad.groq_judge import parse_review,REVIEW_SCHEMA
    data=review(violations=[{'category':'unsupported_word_choice','original_quote':'기카노보야',
        'candidate_quote':'걸터버리지 않은','reason':'선택된 사진 보정 의미를 설명하지 못하는 단어를 사용했다.'}])
    parsed=parse_review(json.dumps(data,ensure_ascii=False),REVIEW_SCHEMA,PHOTO_TEXT,PHOTO_BAD)
    assert not parsed['meaning_preserved'] and parsed['problems']
    assert not parsed['style_notes']


def test_missing_definition_detail_is_not_satisfied_by_other_original_clause():
    from tracetalk.mad.groq_judge import parse_review,REVIEW_SCHEMA
    incomplete='이 사진은 보정하지 않은 원본이야. 보정한 줄 알았는데 원래 이렇게 나온 거래.'
    data=review(violations=[{'category':'definition_detail_missing','original_quote':'기카노보야',
        'candidate_quote':'보정하지 않은 원본이야','reason':'선택된 뜻의 기본 카메라 촬영 조건이 빠졌다.'}])
    parsed=parse_review(json.dumps(data,ensure_ascii=False),REVIEW_SCHEMA,PHOTO_TEXT,incomplete)
    assert not parsed['meaning_preserved'] and '기본 카메라' in parsed['problems'][0]


def test_reported_photo_error_receives_specific_feedback_and_low_temperature(monkeypatch):
    # Controlled responses verify the handling, not actual Qwen proficiency.
    a,_,_,p=photo_setup(monkeypatch)
    rejection=review(violations=[{'category':'unsupported_word_choice','original_quote':'기카노보야',
        'candidate_quote':'걸터버리지 않은','reason':'보정하지 않았다는 뜻을 익숙한 단어로 다시 써야 한다.'}])
    a,requests,row,_=photo_setup(monkeypatch,{'judge_meaning':p,
        'judge_rewrite':[{'sentence':PHOTO_BAD},{'sentence':PHOTO_GOOD}],
        'judge_review':[rejection,review()]})
    sentence,problems,_=a.sentence([row],42)
    assert sentence==PHOTO_GOOD and not problems and len(requests)==5
    assert '익숙한 단어' in str(inputs(requests)[3]['problems'])
    assert all(json.loads(r.data)['temperature']==0.0 for r in requests)
    assert a.contextual_rewrite['sampling']=={'temperature':0.0,'parameters_sent':True}


def test_valid_plain_photo_sentence_passes_without_lexical_blacklist(monkeypatch):
    a,_,_,p=photo_setup(monkeypatch)
    a,requests,row,_=photo_setup(monkeypatch,{'judge_meaning':p,'judge_rewrite':{'sentence':PHOTO_GOOD}})
    sentence,problems,_=a.sentence([row],42)
    assert sentence==PHOTO_GOOD and not problems and len(requests)==3
    assert a.contextual_rewrite['review_policy']=='easy_language_grounded_lexicon_v3'


def test_all_groq_stage_caps_fit_reported_1000_otpm_single_request_limit(monkeypatch):
    a,requests=setup(monkeypatch)
    assert a.sentence(items(),42)[0]==GOOD
    payloads=[json.loads(r.data) for r in requests]
    assert all(0<p['max_completion_tokens']<1000 for p in payloads)
    assert [p['max_completion_tokens'] for p in payloads]==[768,512,512]
    assert a.contextual_rewrite['token_caps']=={'meaning':768,'rewrite':512,'review':512}


def test_review_only_also_fits_output_request_limit(monkeypatch):
    from tracetalk.mad.groq_judge import review_saved_candidate
    a,requests=setup(monkeypatch)
    assert review_saved_candidate(a,items(),grounded_plan(a),GOOD)[0]==GOOD
    assert json.loads(requests[0].data)['max_completion_tokens']==512


def test_oversized_output_request_never_waits_and_retries_same_payload(monkeypatch):
    message='Request too large on output tokens per minute (OTPM): Limit 1000, Requested 1024. The request expected output tokens exceed the enforced limit.'
    body={'error':{'code':'rate_limit_exceeded','type':'tokens','message':message}}
    error=HTTPError('https://api.groq.com',429,'Too Many Requests',{'retry-after':'1'},io.BytesIO(json.dumps(body).encode()))
    a,requests=setup(monkeypatch,{'judge_meaning':error})
    waits=[];monkeypatch.setattr('tracetalk.mad.groq_judge.wait_for_retry',lambda *args:waits.append(True))
    sentence,problems,_=a.sentence(items(),42)
    assert sentence is None and 'Requested 1024' in str(problems)
    assert len(requests)==1 and not waits
