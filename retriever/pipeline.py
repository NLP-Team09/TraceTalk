import json
from pathlib import Path
from .core import ROOT, MODEL, Detector, jsonl, tokens

class Embedder:
    def __init__(self): self.model=None
    def encode(self, texts):
        if self.model is None:
            from sentence_transformers import SentenceTransformer
            self.model=SentenceTransformer(MODEL, device='cpu',local_files_only=True,cache_folder=str(ROOT/'storage/models'))
            self.model.max_seq_length=128
            if self.model.get_embedding_dimension()!=384: raise ValueError('Expected 384 dimensions')
        return self.model.encode(texts,batch_size=16,normalize_embeddings=True,show_progress_bar=False).tolist()

class SlangRetrieverPipeline:
    def __init__(self, root: str | Path = ROOT, embedder=None, search_mode: str = 'hybrid'):
        if search_mode not in {'hybrid', 'bm25', 'semantic'}: raise ValueError('Unknown search mode')
        self.search_mode = search_mode
        self.root=Path(root)
        self.detector=Detector(list(jsonl(self.root/'data/processed/terms.jsonl')))
        self.embedder=embedder or Embedder()
        import chromadb
        from chromadb.config import Settings
        self.client=chromadb.PersistentClient(path=str(self.root/'storage/chroma'),settings=Settings(anonymized_telemetry=False))
        self.collection=self.client.get_or_create_collection('slang',metadata={'model':MODEL,'dimension':384},embedding_function=None)
        if self.collection.metadata.get('model')!=MODEL: raise ValueError('Embedding model mismatch')
    def search(self, term_id: str, sentence: str, top_k: int=3, mode: str='hybrid') -> list[dict]:
        if top_k<1: raise ValueError('top_k must be positive')
        if mode not in {'hybrid','bm25','semantic'}: raise ValueError('Unknown search mode')
        data=self.collection.get(where={'term_id':term_id},include=['documents','metadatas'])
        if not data['ids']: return []
        ranks=[]
        if mode in {'hybrid','bm25'}:
            from rank_bm25 import BM25Okapi
            scores=BM25Okapi([tokens(x) for x in data['documents']]).get_scores(tokens(sentence))
            ranks.append([data['ids'][i] for i in sorted(range(len(scores)),key=lambda i:(-scores[i],data['ids'][i]))])
        if mode in {'hybrid','semantic'}:
            q=self.collection.query(query_embeddings=self.embedder.encode([sentence]),where={'term_id':term_id},n_results=len(data['ids']))
            ranks.append(q['ids'][0])
        rank_scores=[{example_id:1/(60+position) for position,example_id in enumerate(rank,1)}
                     for rank in ranks]
        fused={i:sum(scores.get(i,0.0) for scores in rank_scores) for i in data['ids']}
        lookup={i:json.loads(m['payload']) for i,m in zip(data['ids'],data['metadatas'])}
        return [dict(lookup[i],retrieval_score=fused[i],score_type='rrf_rank_score') for i in sorted(fused,key=lambda i:(-fused[i],i))[:top_k]]
    def run(self, sentence: str, top_k: int=3) -> dict:
        if not isinstance(sentence,str): raise TypeError('sentence must be str')
        result={'input_sentence':sentence,'detected_terms':self.detector.detect(sentence)}
        for term in result['detected_terms']:
            try: term['retrieved_examples']=self.search(term['term_id'],sentence,top_k,mode=self.search_mode)
            except Exception as e:
                term['retrieved_examples']=[]; term['retrieval_error']=f'{type(e).__name__}: {e}'
        return result
    def run_json(self, sentence: str, top_k: int=3) -> str:
        return json.dumps(self.run(sentence,top_k),ensure_ascii=False)
