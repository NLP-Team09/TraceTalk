"""Translate the real local Retriever output into TraceTalk's team DB contract."""
from __future__ import annotations
import time
from pathlib import Path
from typing import Any
from .core import jsonl

SOURCE_LABELS = {
    'llm_generated_human_reviewed': 'LLM 생성 후 사람 검수 · 실제 SNS 관측 아님',
    'synthetic_test': '개발용 합성 예문 · 실제 관측 아님',
    'collected_example': '수집 용례',
    'curated_news_example': '출처에서 제공한 뉴스 용례 · 최신 밈 전체를 대표하지 않음',
    'team_example_unspecified': '팀 수집 예문 · 작성/인용 여부 미기재 · 검수 전',
    'team_reported_observed_example': '팀원이 출처 사용을 보고한 용례 · 독립 검수 전',
    'team_reference_example': '팀 수집 자료의 설명/제시 예문 · 독립 검수 전',
    'team_authored_example': '팀원이 직접 작성한 예문 · 실제 관측 아님',
}

class MADRetrieverAdapter:
    def __init__(self, pipeline: Any, top_k: int = 3, terms: list[dict] | None = None):
        if not 1 <= top_k <= 12: raise ValueError('top_k must be 1..12')
        self.pipeline, self.top_k = pipeline, top_k
        if terms is None:
            terms = list(jsonl(Path(pipeline.root)/'data/processed/terms.jsonl'))
        self.terms = {t['term_id']:t for t in terms}

    def __call__(self, sentence: str) -> tuple[dict, list[dict] | None]:
        started=time.monotonic()
        try:
            result=self.pipeline.run(sentence, top_k=self.top_k)
        except Exception as exc:
            return {'input_sentence':sentence,'detected_terms':[], 'backend':'local_hybrid',
                    'status':'error','fallback':'tracetalk_internal','warnings':[f'검색 실패: {type(exc).__name__}: {exc}'],
                    'elapsed_seconds':round(time.monotonic()-started,3)}, None
        rows=[]; warnings=[]; seen=set()
        for term in result['detected_terms']:
            # The MAD engine resolves one occurrence per dictionary entry. Keep all original
            # detections for display but explicitly report repeated occurrences.
            if term['term_id'] in seen:
                warnings.append(f"{term['canonical_form']}: 반복 출현은 첫 위치를 대표로 해석합니다.")
                continue
            if len(rows)>=20:
                warnings.append('MAD 입력 상한 20개 표현을 초과하여 나머지는 검색 결과에만 표시합니다.')
                break
            seen.add(term['term_id'])
            start,end=term['start'],term['end']
            if not 0<=start<end<=len(sentence) or sentence[start:end]!=term['surface_form']:
                raise ValueError('Retriever returned invalid original-text offsets')
            usages=[]
            for rank,ex in enumerate(term.get('retrieved_examples',[])[:self.top_k],1):
                usages.append({'text':ex['text'],'context':ex.get('context') or '',
                    'source':ex.get('source_dataset') or '출처 미상',
                    'source_type':ex.get('source_type') or 'unspecified',
                    'source_url':ex.get('source_url') or '', 'license':ex.get('license') or '',
                    'example_id':ex.get('example_id') or '',
                    'note':ex.get('note') or SOURCE_LABELS.get(ex.get('source_type'),'원본 출처 유형 확인 필요'),
                    'retrieval_rank':rank,'retrieval_score':ex.get('retrieval_score',0.0),
                    'score_type':ex.get('score_type') or 'rank_score'})
            senses=[]
            registered=self.terms.get(term['term_id'],{})
            if registered.get('definition_status')=='verified' and registered.get('meaning'):
                senses=[{'meaning':registered['meaning'],'source':registered.get('source_dataset','팀 검수'),
                         'review':'검수됨'}]
            for definition in registered.get('definitions',[]):
                if not definition.get('meaning'): continue
                source=definition.get('source_url') or definition.get('source_reference') or definition.get('source_dataset','출처 자료')
                if not any(s['meaning']==definition['meaning'] and s['source']==source for s in senses):
                    sense={'meaning':definition['meaning'],'source':source,'review':'검수 전'}
                    for key in ('easy','origin'):
                        if definition.get(key):sense[key]=definition[key]
                    senses.append(sense)
                if len(senses)>=8: break
            row={'expression':term['canonical_form'],
                 'variants':[term['surface_form']] if term['surface_form']!=term['canonical_form'] else [],
                 'senses':senses,'usages':usages,
                 'match':{'span':term['surface_form'],'start':start,'end':end,'stage':'team'}}
            rows.append(row)
            if term.get('retrieval_error'): warnings.append(term['canonical_form']+': '+term['retrieval_error'])
        result={**result,'backend':'local_'+getattr(self.pipeline,'search_mode','hybrid'),'status':'partial' if warnings else 'ok' if rows else 'no_match',
                'fallback':None if rows else 'tracetalk_internal','warnings':warnings,
                'elapsed_seconds':round(time.monotonic()-started,3)}
        # None deliberately omits db: the server's own dictionary/model can handle an
        # unregistered expression. This is shown explicitly, never labeled "no slang".
        return result, rows or None
