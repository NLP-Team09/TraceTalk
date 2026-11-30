import json,time
import psutil
from retriever.core import ROOT,jsonl,admission
from retriever.pipeline import SlangRetrieverPipeline

def build(batch_size=16):
    if not 16<=batch_size<=32: raise ValueError('batch size must be 16..32')
    (ROOT/'reports').mkdir(exist_ok=True)
    path=ROOT/'data/processed/examples.jsonl'
    estimate=admission(sum(1 for _ in jsonl(path)),path.stat().st_size)
    print(estimate,flush=True)
    pipe=SlangRetrieverPipeline(); batch=[]; added=0; skipped=0; peak=0
    started=time.monotonic()
    def save(items):
        nonlocal added,skipped,peak
        stored=pipe.collection.get(ids=[x['example_id'] for x in items],include=['metadatas'])
        existing=set(stored['ids'])
        old_metadata=dict(zip(stored['ids'],stored['metadatas']))
        changed=[x for x in items if x['example_id'] in existing and
                 old_metadata[x['example_id']].get('payload')!=json.dumps(x,ensure_ascii=False)]
        if changed:
            pipe.collection.update(ids=[x['example_id'] for x in changed],
                metadatas=[{'term_id':x['term_id'],'payload':json.dumps(x,ensure_ascii=False)} for x in changed])
        new=[x for x in items if x['example_id'] not in existing]; skipped+=len(existing)
        if new:
            if psutil.virtual_memory().available<1024**3 or psutil.Process().memory_info().rss>4*1024**3:
                raise MemoryError('Embedding stopped: low available RAM or RSS > 4GiB. Completed batches are reusable.')
            embeddings=pipe.embedder.encode([x['context']+'\n'+x['text'] for x in new])
            pipe.collection.upsert(ids=[x['example_id'] for x in new],embeddings=embeddings,
                documents=[x['context']+'\n'+x['text'] for x in new],
                metadatas=[{'term_id':x['term_id'],'payload':json.dumps(x,ensure_ascii=False)} for x in new])
            added+=len(new)
        peak=max(peak,psutil.Process().memory_info().rss)
        state=dict(added=added,reused=skipped,total=pipe.collection.count(),rss_bytes=psutil.Process().memory_info().rss,
            observed_peak_rss_bytes=peak,elapsed_seconds=time.monotonic()-started,batch_size=batch_size)
        with (ROOT/'reports/index-progress.jsonl').open('a') as f: f.write(json.dumps(state)+'\n')
        if (added+skipped)%160==0: print(state,flush=True)
    for item in jsonl(path):
        batch.append(item)
        if len(batch)==batch_size: save(batch); batch=[]
    if batch: save(batch)
    print(dict(added=added,reused=skipped,total=pipe.collection.count()),flush=True)
if __name__=='__main__': build()
