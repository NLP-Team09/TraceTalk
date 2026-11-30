"""Meaning-led sentence paraphrasing. No deterministic word-substitution fallback.
Adjacent expressions are advisory rewrite units, not new dictionary entries.
"""
from __future__ import annotations
import json
import re
from tracetalk.db.lexicon import compact
from tracetalk.mad.contracts import obj,string,validate
from tracetalk.model import ModelError

REWRITE_ROLE = (
    '당신의 일은 원문을 쉬운 말로 다시 쓰는 것 하나다. 뜻을 설명하는 글을 쓰지 말고 화자가 실제로 할 말을 쓴다. '
    'meaning_units에 적힌 표현은 그 뜻으로 풀어 문장 안에서 바꾼다. 원래 신조어를 그대로 복사하면 안 된다. '
    '붙어 있는 표현은 함께 읽고 놀리기·맞받아치기·반복의 말투를 살린다. '
    'interpretations의 meaning은 출처에서 확인한 뜻이다. 어원 설명의 재료 이름을 실제 대화 대상으로 오해하지 않는다. '
    '원문의 인물·사실·질문·반말/존댓말·감정과 웃음 표시는 유지한다. 새 상황을 만들지 않는다. '
    'keep_expressions에 있는 표현만 뜻이 불확실하므로 그대로 둔다. '
    '예시: 원문 "이거 핵꿀잼ㅋㅋ", 뜻 "정말 재미있다" → {"sentence":"이거 정말 재밌다ㅋㅋ"}. '
    '출력은 sentence 하나만 있는 JSON이다. 대응표, 단어별 정의, 해설을 덧붙이지 않는다.'
)
REVIEW_ROLE = (
    '원문과 출처 정의, MAD가 선택한 의미를 기준으로 의역을 검토한다. 문장이 유창하다는 이유만으로 통과시키지 않는다. '
    '상대방을 놀리는 말/받아치기를 실제 물건이나 행동으로 오해했는지, 발화 의도와 질문/감정/말투를 바꿨는지 확인한다. '
    '새로운 인물·사건·물건·원인·주장, 출처와 충돌하는 뜻이 있으면 unsupported_additions 또는 problems에 적는다. '
    '뜻을 알 수 없어 보존하라고 한 표현은 의역하지 않는다. '
    '새 뜻이 원문/근거에서 뒷받침되고 말투까지 맞을 때만 meaning_preserved와 tone_preserved를 true로 한다.'
)
REVIEW_SCHEMA = obj(meaning_preserved={'type':'boolean'},tone_preserved={'type':'boolean'},
    unsupported_additions={'type':'array','items':string(160),'minItems':0,'maxItems':6},
    problems={'type':'array','items':string(160),'minItems':0,'maxItems':6})
PHRASE_ROLE = (
    'target은 원문에서 함께 쓰인 표현이다. definitions의 뜻을 살려, 그 자리에서 화자가 상대에게 직접 할 짧은 말을 써라. '
    '사전식 설명이나 "이 말은 ...이다"라는 해설을 쓰지 않는다. target의 신조어를 그대로 반복하지 않는다. '
    '놀리기·무시하기·맞받아치기는 그 말투를 살리고, 사물 이름은 그 대상을 쉬운 말로 부른다. '
    '어원의 재료를 실제 대화 대상으로 만들지 않는다. {"speech":"실제로 할 말"} JSON만 출력한다.'
)


def send_task(analyzer,stage,role,schema,seed,material):
    # Unlike Analyzer.call(), this does NOT use the dictionary-analysis SYSTEM.
    # The generation schema is passed by the model adapter, not duplicated in the prompt.
    messages=[{'role':'system','content':role},
              {'role':'user','content':json.dumps({'original_text':analyzer.request['text'],
                 'stage':stage,**material},ensure_ascii=False)}]
    return analyzer.send(stage,role,messages,schema,seed,analyzer.card['caps']['sentence'],None,parse_json,
                         client=getattr(analyzer,'rewrite_client',None))


def repair_remaining_units(analyzer,units,candidate,seed,record):
    hints=[];drafted=0
    # At most one extra draft: prioritize a connected expression over a simple noun.
    for n,u in enumerate(sorted(units,key=lambda x:-len(x['expressions']))):
        if not any(compact(e) in compact(candidate) for e in u['expressions']): continue
        if drafted>=1:break
        drafted+=1
        task={'target':u['span'],'definitions':[{'expression':r['expression'],
            'meaning':r['reference_definition'] or r['contextual_meaning']} for r in u['interpretations']]}
        try:
            draft=send_task(analyzer,'phrase_rewrite',PHRASE_ROLE,obj(speech=string(180)),(seed+240+n)%2**31,task)['speech']
            if (not draft.strip() or any(compact(e) in compact(draft) for e in u['expressions'])
                    or re.search(r'[A-Za-z\u3040-\u30ff\u3400-\u9fff]',draft)):
                raise ValueError('표현 범위의 의역 후보가 원문을 그대로 쓰거나 허용하지 않은 문자를 포함합니다.')
            hints.append({'expression':u['span'],'speech_candidate':draft})
        except ValueError as exc:
            record.setdefault('phrase_draft_problems',[]).append(str(exc))
    record['phrase_drafts']=hints
    return hints


def eligible(item):
    return (item.get('status')=='proposed' and not item.get('check_needed') and item.get('choice')!='L'
            and item.get('basis') in {'db','usage','post'} and bool(item.get('meaning')))


def units_for(text,items):
    groups=[]
    for item in sorted((i for i in items if eligible(i)),key=lambda i:i['start']):
        start,end=item['start'],item['end']
        if not 0<=start<end<=len(text) or text[start:end]!=item['expression']:
            raise ValueError('원문과 일치하지 않는 의역 범위입니다.')
        # Group only immediate neighbors; punctuation ending a sentence breaks a unit.
        if groups and re.fullmatch(r'[\s,·~〜～…]*',text[groups[-1]['end']:start]) and start>=groups[-1]['end']:
            group=groups[-1];group['end']=end;group['items'].append(item)
        else: groups.append({'start':start,'end':end,'items':[item]})
    units=[]
    for n,group in enumerate(groups,1):
        references=[]
        for item in group['items']:
            reference={'expression':item['expression'],'contextual_meaning':item['meaning'],
                'reference_definition':item.get('db_meaning') or '', 'basis':item['basis'],
                'source':item.get('db_source') or '', 'uncertainty':item.get('uncertainty') or '',
                'supporting_usage':item.get('related_usage'), 'clues':item.get('clues',[])}
            # A model-generated easy phrase may be the error we are trying to repair.
            if item.get('easy_source')=='team' and item.get('easy'):
                reference['trusted_easy_hint']=item['easy']
            references.append(reference)
        units.append({'unit_id':f'P{n}','start':group['start'],'end':group['end'],
            'span':text[group['start']:group['end']], 'expressions':[i['expression'] for i in group['items']],
            'interpretations':references})
    return units


def output_schema(units):
    # The real 4B wrote explanations in a second field and copied the original sentence.
    # Ask for exactly one output task; alignment metadata must not block a valid rewrite.
    return obj(sentence=string(3000))


def parse_json(raw,schema,text):
    data=json.loads(raw);validate(data,schema)
    for name,field in schema.get('properties',{}).items():
        if field.get('type')=='boolean' and type(data[name]) is not bool:
            raise ValueError(f'{name}: true/false 값이 필요합니다.')
    return data


def problems_for(original,output,items,units):
    sentence=output['sentence'];problems=[]
    if not sentence.strip(): return ['의역 문장이 비어 있습니다.']
    if re.search(r'[\u3040-\u30ff\u3400-\u9fff]',sentence): problems.append('한자·가나가 섞인 의역입니다.')
    # The old failed output introduced literal "TV" into a sentence that never said TV.
    # Apply the rule to all new Latin words rather than hard-coding this meme.
    latin=lambda s:{w.lower() for w in re.findall(r'[A-Za-z]+',s)}
    if latin(sentence)-latin(original): problems.append('원문에 없던 영문 단어를 새로 넣었습니다.')
    original_key=compact(original); out_key=compact(sentence)
    if not .35<=len(out_key)/max(1,len(original_key))<=5:
        problems.append('원문 대비 의역 길이가 지나치게 달라졌습니다.')
    for item in items:
        expression=item.get('expression','')
        if not expression: continue
        if eligible(item) and compact(expression) in out_key:
            problems.append(f"'{expression}'를 원문 그대로 두었습니다.")
        elif not eligible(item) and compact(expression) not in out_key:
            problems.append(f"뜻이 유보되었거나 근거가 부족한 '{expression}'를 변경했습니다.")
    # Do not compare against a mechanically substituted "expected" sentence.
    covered=set()
    for u in units: covered.update(range(u['start'],u['end']))
    rest={ch for i,ch in enumerate(original) if i not in covered and '가'<=ch<='힣'}
    if len(rest)>=3 and len(rest & set(sentence))/len(rest)<.3:
        problems.append('대상 표현 외의 원문 내용이 대부분 빠졌습니다.')
    return list(dict.fromkeys(problems))


def rewrite(analyzer,items,seed):
    if getattr(getattr(analyzer,'rewrite_client',None),'final_judge',False):
        from tracetalk.mad.groq_judge import judge
        return judge(analyzer,items,seed)
    text=analyzer.request['text']; units=units_for(text,items)
    trace={'policy':'contextual','generation_schema':'sentence_only','units':units,'attempts':[],'status':'pending',
           'reviewer':'writer/checker model; not an independent Judge',
           'writer_model':getattr(getattr(getattr(analyzer,'rewrite_client',None) or analyzer.client,'config',None),'model',None)}
    analyzer.contextual_rewrite=trace
    if not units:
        trace['status']='no_grounded_units'
        return None,['문맥상 뜻이 확인된 표현이 없어 전체 문장을 의역하지 않았습니다.'],None
    keep=[i['expression'] for i in items if not eligible(i)]
    # Do not prime the writer with an earlier erroneous model gloss when a source
    # definition is available. Keep full provenance separately in the trace above.
    prompts=[]
    for u in units:
        prompts.append({'span':u['span'],'interpretations':[
            {'expression':r['expression'],'meaning':r['reference_definition'] or r['contextual_meaning'],
             **({'example':r['supporting_usage']['text']} if r.get('supporting_usage') else {})}
            for r in u['interpretations']]})
    given={'meaning_units':prompts,'keep_expressions':keep}
    material=given;problems=[]
    limit=max(1,min(2,analyzer.card.get('rewrite_attempts',2)))
    for attempt in range(limit):
        record={'attempt':attempt+1};trace['attempts'].append(record)
        try:
            out=send_task(analyzer,'sentence',REWRITE_ROLE,output_schema(units),(seed+200+attempt)%2**31,material)
            record['candidate']=out
            problems=problems_for(text,out,items,units);record['structural_problems']=problems
            if not problems:
                review=send_task(analyzer,'rewrite_check',REVIEW_ROLE,REVIEW_SCHEMA,(seed+220+attempt)%2**31,
                    {**given,'candidate':out})
                record['review']=review
                problems=list(review['unsupported_additions'])+list(review['problems'])
                if not review['meaning_preserved']:problems.append('원래 의미를 보존했다고 확인하지 못했습니다.')
                if not review['tone_preserved']:problems.append('원문의 말투를 유지했다고 확인하지 못했습니다.')
                if not problems:
                    trace.update(status='accepted',paraphrases=[])
                    return out['sentence'],[],'model_contextual'
            record['problems']=problems
            material={**given,'previous_attempt':out,'problems':problems}
            if attempt+1<limit:
                hints=repair_remaining_units(analyzer,units,out['sentence'],seed,record)
                if hints:material['phrase_hints']=hints
        except ValueError as exc:
            problems=[str(exc)];record['problems']=problems
            material={**given,'problems':problems}
        except ModelError as exc:
            problems=['문장 의역/검토 중 모델 응답을 받지 못했습니다: '+str(exc)]
            record['problems']=problems
            trace['status']='withheld'
            return None,problems,None
    trace['status']='withheld'
    # Deliberately no swap() or word-level fallback after failed generation/review.
    return None,problems or ['자연스러운 의역을 검증하지 못했습니다.'],None
