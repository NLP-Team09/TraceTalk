"""Meaning-led paraphrase regression; fake model only, no private run-log dependency."""
import copy
import json
import time
import sys
from scripts.run_web import ROOT
from tracetalk.mad.card import CardAnalyzer
from tracetalk.mad.rewrite import units_for,problems_for,output_schema,parse_json,REVIEW_SCHEMA
from frontier_fixture import FixtureClient
import pytest

TEXT='아 에바다. 크룽지 먹어봄? 어쩔티비 저쩔티비'
GOOD='아 에바다. 누룽지처럼 구운 크루아상 먹어봤어? 어쩌라고~ 저쩌라고~'


def item(text,expression,meaning,easy='',**kwargs):
    return dict(expression=expression,start=text.index(expression),end=text.index(expression)+len(expression),
                status='proposed',basis='db',choice='C1',meaning=meaning,db_meaning=meaning,
                easy=easy,easy_source='model',check_needed=False,detail={},**kwargs)


def items():
    return [item(TEXT,'크룽지','크루아상을 누룽지처럼 납작하게 구워 만든 음식.','누룽지처럼 구운 크루아상'),
            item(TEXT,'어쩔티비','상대방의 말에 어쩌라고 하며 장난스럽게 무시하는 표현.','어쩔 수 없이 TV'),
            item(TEXT,'저쩔티비','어쩔티비에 맞받아서 대꾸하는 말. 저쩔 뒤의 말은 특별한 의미를 더하지 않는다.','대꾸해')]


def candidate(sentence,units,second='어쩌라고~ 저쩌라고~'):
    return {'sentence':sentence}


def analyzer(hook):
    client=FixtureClient();client.hook=hook
    a=CardAnalyzer(client,config={'rewrite_policy':'contextual'})
    a.request={'text':TEXT};a.deadline=time.monotonic()+60
    return a,client


def test_connected_expression_is_grouped_and_bad_easy_is_not_a_constraint():
    units=units_for(TEXT,items())
    assert [u['span'] for u in units]==['크룽지','어쩔티비 저쩔티비']
    assert units[1]['expressions']==['어쩔티비','저쩔티비']
    assert all('trusted_easy_hint' not in x for u in units for x in u['interpretations'])
    assert units[1]['interpretations'][1]['reference_definition']
    assert not problems_for(TEXT,candidate(GOOD,units),items(),units)


def test_model_can_paraphrase_pair_without_using_the_bad_word_substitution():
    def hook(payload,data):
        if payload['stage']=='sentence':
            data.clear();data.update(candidate(GOOD,payload.get('unverified_hypotheses',payload)['meaning_units']))
    a,client=analyzer(hook)
    result,problems,by=a.sentence(items(),42)
    assert result==GOOD and not problems and by=='model_contextual'
    assert a.contextual_rewrite['status']=='accepted'
    assert [c['stage'] for c in a.calls]==['sentence','rewrite_check']
    given=client.requests[0].get('unverified_hypotheses',client.requests[0])
    assert 'replace' not in given and 'items' not in given


def test_two_failed_rewrites_do_not_fall_back_to_mechanical_swapping():
    def hook(payload,data):
        if payload['stage']=='sentence':
            data['sentence']=TEXT
    a,_=analyzer(hook)
    result,problems,by=a.sentence(items(),42)
    assert result is None and by is None and problems
    assert len(a.contextual_rewrite['attempts'])==2
    assert a.contextual_rewrite['status']=='withheld'


def test_reported_literal_tv_error_is_rejected():
    units=units_for(TEXT,items())
    out=candidate('아 에바다. 누룽지처럼 구운 크루아상 먹어봄? 어쩔 수 없이 TV 대꾸해',units,'어쩔 수 없이 TV 대꾸해')
    assert any('영문' in p for p in problems_for(TEXT,out,items(),units))


def test_semantic_reviewer_can_reject_fluent_wrong_meaning_then_accept_revision():
    attempts=[]
    def hook(payload,data):
        if payload['stage']=='sentence':
            units=payload.get('unverified_hypotheses',payload)['meaning_units'];attempts.append(1)
            bad='아 에바다. 누룽지처럼 구운 크루아상 먹어봤어? 어쩔 수 없이 텔레비전을 봐'
            data.clear();data.update(candidate(bad if len(attempts)==1 else GOOD,units,
                '어쩔 수 없이 텔레비전을 봐' if len(attempts)==1 else '어쩌라고~ 저쩌라고~'))
        elif payload['stage']=='rewrite_check' and len(attempts)==1:
            data.update(meaning_preserved=False,unsupported_additions=['가전제품을 실제 대상으로 추가함'])
    a,_=analyzer(hook)
    sentence,problems,by=a.sentence(items(),42)
    assert sentence==GOOD and not problems and by=='model_contextual'
    trace=a.contextual_rewrite['attempts']
    assert len(trace)==2 and trace[0]['review']['meaning_preserved'] is False


def test_failed_semantic_review_does_not_publish_the_candidate():
    def hook(payload,data):
        if payload['stage']=='sentence':
            data.clear();data.update(candidate(GOOD,payload.get('unverified_hypotheses',payload)['meaning_units']))
        elif payload['stage']=='rewrite_check':data.update(tone_preserved=False,problems=['놀리는 말투를 확인할 수 없음'])
    a,_=analyzer(hook)
    sentence,problems,by=a.sentence(items(),42)
    assert sentence is None and by is None and problems
    assert len([c for c in a.calls if c['stage']=='rewrite_check'])==2


def test_uncertain_expression_is_protected_and_separate_sentences_do_not_group():
    text='줴줴이야. 크룽지 먹어봄?'
    uncertain=item(text,'줴줴','');uncertain.update(status='uncertain',basis='model')
    known=item(text,'크룽지','납작하게 구운 크루아상.')
    units=units_for(text,[uncertain,known])
    assert len(units)==1
    out={'sentence':'모르겠어. 납작하게 구운 크루아상 먹어봤어?',
         'paraphrases':[{'unit_id':'P1','text':'납작하게 구운 크루아상'}]}
    assert any('줴줴' in p for p in problems_for(text,out,[uncertain,known],units))
    text='크룽지. 어쩔티비'
    assert len(units_for(text,[item(text,'크룽지','음식'),item(text,'어쩔티비','받아치는 말')]))==2


def test_review_booleans_must_be_actual_booleans():
    data={'meaning_preserved':'true','tone_preserved':True,'unsupported_additions':[],'problems':[]}
    with pytest.raises(ValueError):parse_json(json.dumps(data),REVIEW_SCHEMA,TEXT)


def test_complete_card_publishes_phrase_paraphrase_and_discards_bad_easy():
    from frontier_fixture import CONDITIONAL_CONFIG
    by_expression={i['expression']:i for i in items()}
    def hook(payload,data):
        material=payload.get('unverified_hypotheses',payload)
        if payload.get('stage')=='single':
            original=by_expression[material['target_expression']]
            data.update(choice='C1',status='proposed',meaning=original['meaning'],easy=original['easy'])
        elif payload.get('stage')=='sentence':
            data.clear();data.update(candidate(GOOD,material['meaning_units']))
    client=FixtureClient();client.probe=lambda _: .9;client.hook=hook
    db=[{'expression':i['expression'],'senses':[{'meaning':i['db_meaning'],'source':'synthetic regression fixture','review':'검수됨'}]} for i in items()]
    result=CardAnalyzer(client,config=CONDITIONAL_CONFIG).run(text=TEXT,db=db,mode='card')
    assert result['status']=='completed',result.get('error')
    card=result['card']
    assert card['sentence']==GOOD and card['sentence_by']=='model_contextual'
    assert card['rewrite_review']['units'][1]['span']=='어쩔티비 저쩔티비'
    assert card['rewrite_review']['generation_schema']=='sentence_only'
    target=next(i for i in card['items'] if i['expression']=='어쩔티비')
    assert target['easy']=='' and target['easy_suggestion']=='어쩔 수 없이 TV'
    result['test_fixture']='NO-REAL-LLM: controlled paraphrase for pipeline/UI regression, not a measured model answer'


def test_rewrite_connection_failure_keeps_a_withheld_result_instead_of_failing_card():
    from tracetalk.model import ModelError
    def hook(payload,data):
        if payload['stage']=='sentence':
            data.clear();data.update(candidate(GOOD,payload.get('unverified_hypotheses',payload)['meaning_units']))
        if payload['stage']=='rewrite_check':raise ModelError('test connection failure')
    a,_=analyzer(hook)
    sentence,problems,by=a.sentence(items(),42)
    assert sentence is None and by is None and problems
    assert a.contextual_rewrite['status']=='withheld'


def test_copied_meme_is_repaired_in_its_own_task_then_sentence_is_generated_again():
    sentences=[]
    def hook(payload,data):
        if payload.get('stage')=='sentence':
            sentences.append(1)
            if len(sentences)==1:
                data['sentence']='아 에바다. 누룽지처럼 구운 크루아상 먹어봤어? 어쩔티비 저쩔티비'
            else:
                assert payload['phrase_hints']==[{'expression':'어쩔티비 저쩔티비','speech_candidate':'어쩌라고~ 저쩌라고~'}]
                data['sentence']=GOOD
        elif payload.get('stage')=='phrase_rewrite':
            assert payload['target']=='어쩔티비 저쩔티비'
            data['speech']='어쩌라고~ 저쩌라고~'
    a,_=analyzer(hook)
    sentence,problems,by=a.sentence(items(),42)
    assert sentence==GOOD and not problems and by=='model_contextual'
    assert [c['stage'] for c in a.calls]==['sentence','phrase_rewrite','sentence','rewrite_check']
    assert a.calls[0]['messages'][0]['content'].startswith('당신의 일은 원문을 쉬운 말로')
    assert a.calls[1]['messages'][0]['content'].startswith('target은 원문에서 함께 쓰인 표현')


def test_single_sentence_contract_does_not_require_a_parallel_alignment_table():
    assert set(output_schema(units_for(TEXT,items()))['properties'])=={'sentence'}
    assert parse_json(json.dumps({'sentence':GOOD}),output_schema(units_for(TEXT,items())),TEXT)=={'sentence':GOOD}
    assert not problems_for(TEXT,{'sentence':GOOD},items(),units_for(TEXT,items()))


def test_optional_writer_model_does_not_move_the_mad_calls_to_that_model():
    from dataclasses import replace
    from frontier_fixture import CONDITIONAL_CONFIG
    by_expression={i['expression']:i for i in items()}
    base=FixtureClient();base.probe=lambda _: .9
    def base_hook(payload,data):
        if payload.get('stage')=='single':
            reference=by_expression[payload['unverified_hypotheses']['target_expression']]
            data.update(choice='C1',status='proposed',meaning=reference['meaning'],easy=reference['easy'])
    base.hook=base_hook
    writer=FixtureClient();writer.config=replace(writer.config,model='separate-writer-fixture')
    def writer_hook(payload,data):
        if payload.get('stage')=='sentence':data['sentence']=GOOD
    writer.hook=writer_hook
    db=[{'expression':i['expression'],'senses':[{'meaning':i['db_meaning'],'source':'synthetic test','review':'검수됨'}]} for i in items()]
    result=CardAnalyzer(base,rewrite_client=writer,config=CONDITIONAL_CONFIG).run(text=TEXT,db=db,mode='card')
    assert result['status']=='completed' and result['card']['sentence']==GOOD
    assert not any(p.get('stage') in {'sentence','phrase_rewrite','rewrite_check'} for p in base.requests)
    assert [p['stage'] for p in writer.requests]==['sentence','rewrite_check']
    assert all(c.get('model')=='separate-writer-fixture' for c in result['calls'] if c['stage'] in {'sentence','rewrite_check'})
