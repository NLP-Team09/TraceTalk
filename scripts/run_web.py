"""Serve the final TraceTalk pipeline on localhost."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from retriever.mad_adapter import MADRetrieverAdapter
from retriever.pipeline import SlangRetrieverPipeline
from tracetalk.db.lexicon import DEFAULT_EXAMPLES, DEFAULT_LEXICON, load_examples
from tracetalk.db.usage import DEFAULT_USAGES, LIVE_DIR, LiveStore
from tracetalk.mad.groq_judge import make_judge
from tracetalk.model import ModelConfig, make_client
from tracetalk.web.server import make_server

ROOT = Path(__file__).resolve().parents[1]


def build_server(client, pipeline, port=8765, output_dir=None, live=None, rewrite_client=None):
    live = Path(live) if live else LIVE_DIR
    sources = sorted((ROOT / 'data/processed/imported').glob('*/manifest.json'))
    store = LiveStore(
        [DEFAULT_LEXICON, *[p.parent / 'server-entries.jsonl' for p in sources], live / 'entries.jsonl'],
        [DEFAULT_USAGES, *[p.parent / 'server-usages.jsonl' for p in sources], live / 'usages.jsonl'],
    )
    lexicon, _ = store.current()
    server = make_server(
        client, port=port, output_dir=output_dir or ROOT / 'storage/runs', lexicon=lexicon,
        examples=load_examples([DEFAULT_EXAMPLES], {row['id'] for row in lexicon}), store=store,
    )
    server.jobs.team_retriever = MADRetrieverAdapter(pipeline)
    server.jobs.rewrite_client = rewrite_client
    server.jobs.card_config = {'parallel_items': 1, 'rewrite_policy': 'contextual'}
    server.jobs.card_mode = 'card_single'
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--check', action='store_true', help='DB와 모델 접속 상태만 확인')
    parser.add_argument('--mad-policy', choices=['single'], default='single', help=argparse.SUPPRESS)
    parser.add_argument('--judge', choices=['groq'], default='groq', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('port는 1024~65535 범위여야 합니다.')
    terms = ROOT / 'data/processed/terms.jsonl'
    index = ROOT / 'storage/chroma/chroma.sqlite3'
    if not terms.is_file() or not index.is_file():
        parser.error('검색 DB가 필요합니다. README의 최초 준비 절을 참고하세요.')

    rewrite_client = make_judge()
    client = make_client(ModelConfig(
        provider='ollama', model='tracetalk-student-v1', base_url='http://127.0.0.1:11435',
        context_size=8192, timeout=180,
    ))
    pipeline = SlangRetrieverPipeline(search_mode='hybrid')
    health = client.health()
    if args.check:
        judge_health = rewrite_client.health()
        with terms.open(encoding='utf-8') as stream:
            term_count = sum(bool(line.strip()) for line in stream)
        print(json.dumps({
            'local_model': health, 'judge': judge_health, 'terms': term_count,
            'examples': pipeline.collection.count(), 'retrieval': 'hybrid', 'mode': 'card_single',
        }, ensure_ascii=False, indent=2))
        return 0 if health['ready'] and judge_health['ready'] else 1
    if not health['ready']:
        raise RuntimeError(health['message'])

    server = build_server(client, pipeline, port=args.port, rewrite_client=rewrite_client)
    print(f'TraceTalk http://localhost:{args.port} · Ollama 단일 추론 + Groq Judge', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        with server.jobs.lock:
            for cancel in server.jobs.cancels.values():
                cancel.set()
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, ImportError, RuntimeError) as exc:
        raise SystemExit(f'실행 오류: {exc}') from exc
