import json
from pathlib import Path
from retriever.core import norm,uid,jsonl,ROOT

def prepare():
    terms={}; seen=set(); read=0; skipped=0; examples=0
    target=ROOT/'data/processed'; target.mkdir(parents=True,exist_ok=True)
    tmp=target/'examples.tmp'
    with tmp.open('w') as out:
        for path in sorted((ROOT/'data/raw/koculture').glob('*.json')):
            for item in json.loads(path.read_text())['rows']:
                read+=1; row=item['row']
                term=norm(row['title']); question=norm(row['question']); answer=norm(row['answer'])
                if not term or not answer or term not in question+' '+answer:
                    skipped+=1; continue
                tid=uid(term)
                terms[tid]=dict(term_id=tid,canonical_form=term,variants=[],meaning=None,
                    source_dataset='KoCulture-Dialogues',definition_status='unavailable')
                eid=uid(tid,answer,question)
                if eid in seen: continue
                seen.add(eid)
                ex=dict(example_id=eid,term_id=tid,term=term,text=answer,context=question,
                    source_dataset='KoCulture-Dialogues',source_type='llm_generated_human_reviewed',
                    source_url='https://huggingface.co/datasets/huggingface-KREW/KoCulture-Dialogues',license='CC-BY-NC-SA-4.0')
                out.write(json.dumps(ex,ensure_ascii=False)+'\n'); examples+=1
    tmp.replace(target/'examples.jsonl')
    (target/'terms.jsonl').write_text(''.join(json.dumps(t,ensure_ascii=False)+'\n' for t in terms.values()))
    result=dict(input_rows=read,terms=len(terms),examples=examples,skipped_no_literal_term_or_empty=skipped)
    (ROOT/'reports').mkdir(exist_ok=True)
    (ROOT/'reports/preparation.json').write_text(json.dumps(result,indent=2)); print(result)
if __name__=='__main__': prepare()
