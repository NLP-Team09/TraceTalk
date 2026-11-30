"""Local single-comment API. UI jobs never masquerade fixture output as a model."""
import copy
import json
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from tracetalk import VERSION, PROTOCOL
from tracetalk.mad.card import MODES as CARD_MODES, CardAnalyzer, card_request, entries_from_store, find
from tracetalk.db.lexicon import compact
from tracetalk.mad.engine import Analyzer, MODES, ROOT, request_from
from tracetalk.model import Cancelled


def guard_unsupported_meanings(result):
    """A model-only debate cannot establish a word's meaning or non-existence.

    Keep hypotheses in the trace for review, but do not publish them as a definition.
    This policy applies to the integrated Retriever service, not legacy experiments.
    """
    for item in (result.get('card') or {}).get('items',[]):
        if (item.get('status')=='failed' or item.get('basis')!='model' or item.get('candidates')
                or item.get('related_usage') or item.get('posts') or item.get('usage_lines')):
            continue
        detail=item.setdefault('detail',{})
        detail.setdefault('unsupported_model_guess',{'meaning':item.get('meaning',''),
            'alternatives':item.get('alternatives',[]),'uncertainty':item.get('uncertainty','')})
        item.update(status='uncertain',evidence_status='missing',meaning='',easy='',easy_if='',
                    alternatives=[],origin='',origin_from='',pos='',check_needed=True,
                    uncertainty='현재 DB와 검색 근거만으로 뜻을 확인할 수 없습니다. '
                        '유행어가 아니라거나 오타라는 판정은 하지 않았습니다. 사용 문맥이나 출처가 더 필요합니다.')
    return result


def related_examples(result, examples):
    """Slide step 3 ("관련 용례"): what the screen shows under the answer.

    usage_mad (v7): the observed usages the model actually read, the ones the judge cited first, one block
    per source, each line with its U number. lexicon / disambiguate: example lines of the accepted
    entries (display only, never sent to the model). Other routes show none.
    """
    routing = result.get("routing") or {}
    lines = routing.get("usage_lines") or []
    if lines:
        cited = (result.get("analysis") or {}).get("supporting_usages", [])
        lines = sorted(lines, key=lambda u: u["id"] not in cited)
        blocks = {}
        for u in lines:
            block = blocks.setdefault(u["source"], {"entry_id": routing["usage_group"]["id"],
                                                    "expression": routing["usage_group"]["expression"], "lines": [],
                                                    "source": u["source"], "license": u["license"], "note": u["note"],
                                                    "added_at": u["added_at"], "cited": []})
            block["lines"].append(f"{u['id']} · {u['text']}")
            block["cited"] += [u["id"]] if u["id"] in cited else []
            block["added_at"] = max(block["added_at"], u["added_at"])
        return list(blocks.values())
    if routing.get("route") not in ("lexicon", "disambiguate"):
        return []
    tau = routing["router"]["tau_sense"]
    return [{"entry_id": c["id"], **{k: examples[c["id"]][k] for k in ("expression", "lines", "source", "license", "note")}}
            for c in routing.get("candidates", [])
            if c.get("p_yes") is not None and c["p_yes"] >= tau and c["id"] in examples]


class Jobs:
    def __init__(self, client, cache, output_dir, lexicon=None, examples=None, store=None):
        self.client, self.cache, self.output_dir = client, cache, Path(output_dir)
        self.lexicon = lexicon or []
        self.examples = examples or {}
        self.store = store  # v7 LiveStore: reread on change, so tracetalk/db/update.py needs no restart
        self.card_config = None  # v9: e.g. {"parallel_items": 1} on a laptop that serves one request at a time
        self.card_analyzer = CardAnalyzer  # The integrated web launcher can select a versioned routing policy.
        self.card_mode = None  # A launcher can pin card requests to its deployed policy.
        self.retriever = None  # tracetalk.db.retriever.Retriever on the Mac demo (tracetalk/web/run.py --retriever auto)
        self.team_retriever = None  # optional local SlangRetrieverPipeline adapter
        self.rewrite_client = None  # Optional separate model for rewriting only.
        # (mode, text) -> a card computed beforehand (tracetalk/web/run.py --prepared): shown at once and labeled as such
        self.prepared = {}
        self.lock = threading.Lock()
        self.items, self.cancels, self.active = {}, {}, None

    def retrieve(self, request, emit=lambda event: None):
        """Run retrieval inside the job, before the LLM. Explicit db bypasses it."""
        if self.team_retriever is None or "db" in request:
            return request, None
        emit({"type": "retrieval_started"})
        retrieval, rows = self.team_retriever(request["text"])
        request = dict(request)
        if rows is not None:
            # External usages must not erase the server's known definitions or other
            # explicitly registered words in the same sentence.
            rows=copy.deepcopy(rows)
            lexicon, usages = self.store.current() if self.store else (self.lexicon, [])
            supplements=[]
            allowed_sense={'meaning','origin','pos','source','added_at','easy','review'}
            allowed_usage={'text','context','source','added_at','source_type','source_url','license','example_id','note'}
            for hit in find(request['text'], entries_from_store(lexicon,usages)):
                entry=hit['entry']
                row=next((r for r in rows if compact(r['expression'])==compact(entry['expression'])),None)
                if row is None:
                    if len(rows)>=20: continue
                    group=entry.get('usage_group') or {}
                    row={'expression':entry['expression'],'variants':entry['variants'], 'senses':[],
                         'usages':[{k:v for k,v in u.items() if k in allowed_usage} for u in group.get('lines',[])[:12]],
                         'match':{'span':hit['span'],'start':hit['start'],'end':hit['end'],'stage':'exact'}}
                    rows.append(row)
                existing={(s['meaning'],s.get('source','')) for s in row['senses']}
                added=0
                for sense in entry['senses']:
                    if len(row['senses'])>=8: break
                    if (sense['meaning'],sense.get('source','')) in existing: continue
                    value={k:v for k,v in sense.items() if k in allowed_sense}
                    if sense.get('easy_source')!='team': value.pop('easy',None)
                    row['senses'].append(value); existing.add((sense['meaning'],sense.get('source',''))); added+=1
                if added: supplements.append({'expression':entry['expression'],'added_senses':added,
                                              'sources':[s.get('source','') for s in row['senses']]})
            retrieval['server_supplements']=supplements
            request["db"] = rows
        emit({"type": "retrieval_finished", "retrieval": retrieval})
        return request, retrieval

    def create(self, body):
        mode = body.get("mode") if isinstance(body, dict) else None
        if self.card_mode and isinstance(body, dict):
            body = {**body, "mode": self.card_mode}
            mode = self.card_mode
        card = mode in CARD_MODES
        request = card_request(body) if card else request_from(body)
        with self.lock:
            if self.active:
                raise RuntimeError("다른 분석이 실행 중입니다.")
            job_id = uuid.uuid4().hex[:16]
            self.items[job_id] = {"id": job_id, "status": "running", "events": [],
                                  "result": None, "error": None}
            self.cancels[job_id] = threading.Event()
            self.active = job_id
            if len(self.items) > 20:
                oldest = next(iter(self.items))
                self.items.pop(oldest)
                self.cancels.pop(oldest)

        def emit(event):
            with self.lock:
                self.items[job_id]["events"].append({**event, "at": time.time()})

        def work():
            outcome = {}
            try:
                lexicon, usages = self.store.current() if self.store else (self.lexicon, [])
                ready = self.prepared.get((request["mode"], request["text"])) if card else None
                if ready:  # a live-demo fallback, never passed off as live: result["prepared"] says when it was made
                    emit({"type": "prepared", **ready["prepared"]})
                    result = copy.deepcopy(ready)
                elif card:
                    enriched, retrieval = self.retrieve(request, emit)
                    if self.cancels[job_id].is_set():
                        raise Cancelled("검색 후 분석이 취소되었습니다.")
                    runner = self.card_analyzer(self.client, emit, self.cancels[job_id], lexicon=lexicon, usages=usages,
                                          config=self.card_config, retriever=self.retriever,
                                          corpus=self.store.posts() if self.store else None,rewrite_client=self.rewrite_client, retrieval_context=retrieval)
                    result = runner.run(**enriched)
                    if self.team_retriever is not None:
                        guard_unsupported_meanings(result)
                    if retrieval is not None:
                        result["retrieval"] = retrieval
                else:
                    runner = Analyzer(self.client, self.cache, emit, self.cancels[job_id], lexicon=lexicon, usages=usages)
                    result = runner.run(**request)
                if self.cancels[job_id].is_set() and result["status"] in ("completed", "partial"):
                    result.update(status="cancelled", analysis=None, input_spans=[], rewrite=None, card=None,
                                  error="분석이 취소되었습니다.")
                result["examples"] = (related_examples(result, self.examples)
                                      if result["status"] == "completed" and not card else [])
                result["created_at"] = datetime.now(timezone.utc).isoformat()
                if card and not ready and self.store and result["status"] in ("completed", "partial"):
                    self.store.collect(result)  # 0.8 collector (no-op unless the store has a candidates file)
                outcome.update(status=result["status"], result=result, error=result["error"])
                self.output_dir.mkdir(parents=True, exist_ok=True)
                path = self.output_dir / f"frontier-{job_id}.json"
                temporary = path.with_suffix(".tmp")
                temporary.write_text(json.dumps({"id": job_id, **result}, ensure_ascii=False,
                                                allow_nan=False, indent=2), encoding="utf-8")
                temporary.replace(path)
                outcome["saved_as"] = path.name
            except Cancelled as exc:
                outcome.update(status="cancelled", error=str(exc))
            except Exception as exc:
                outcome.update(status="failed", error=str(exc))
            finally:
                with self.lock:
                    self.items[job_id].update(outcome)
                    self.active = None

        threading.Thread(target=work, daemon=True).start()
        return job_id

    def snapshot(self, job_id, after=0):
        with self.lock:
            item = self.items.get(job_id)
            if item is None:
                return None
            result = copy.deepcopy({k:v for k,v in item.items() if k != "events"})
            result.update(events=copy.deepcopy(item["events"][after:]), next_cursor=len(item["events"]))
            return result

    def interpret(self, body):
        """v9 team module over HTTP: one comment (and optionally the team DB rows) in, the card out.
        Runs alone like a screen job, so the laptop's model never serves two analyses at once."""
        body = {"mode": "card", **body}
        if self.card_mode:
            body["mode"] = self.card_mode
        request = card_request(body)
        with self.lock:
            if self.active:
                raise RuntimeError("다른 분석이 실행 중입니다.")
            self.active = "interpret"
        try:
            lexicon, usages = self.store.current() if self.store else (self.lexicon, [])
            request, retrieval = self.retrieve(request)
            result = self.card_analyzer(self.client, lexicon=lexicon, usages=usages, config=self.card_config,
                                  retriever=self.retriever, corpus=self.store.posts() if self.store else None,
                                  rewrite_client=self.rewrite_client, retrieval_context=retrieval).run(**request)
            if self.team_retriever is not None:
                guard_unsupported_meanings(result)
            if retrieval is not None:
                result["retrieval"] = retrieval
            if self.store and result["status"] in ("completed", "partial"):
                self.store.collect({**result, "created_at": datetime.now(timezone.utc).isoformat()})  # 0.8 collector
            return result
        finally:
            with self.lock:
                self.active = None

    def cancel(self, job_id):
        with self.lock:
            if job_id != self.active or job_id not in self.cancels:
                return False
            self.cancels[job_id].set()
            return True


def store_summary(store):
    """What the screen shows as "DB 상태": sizes and the latest additions, newest first."""
    lexicon, usages = store.current()
    added = [{"kind": "뜻", "expression": e["expression"], "added_at": e["added_at"], "source": e["source"]}
             for e in lexicon if "added_at" in e]
    added += [{"kind": "용례", "expression": g["expression"], "added_at": u["added_at"], "source": u["source"]}
              for g in usages for u in g["lines"] if u["row"].startswith("live-")]
    from tracetalk.evidence.corpus import post_date
    posts = store.posts()
    dates = [d for d in map(post_date, posts.posts) if d]  # a Trend A Word post carries its date only in its heading
    return {"lexicon_entries": len(lexicon), "usage_groups": len(usages),
            "usage_lines": sum(len(g["lines"]) for g in usages), "posts": len(posts),
            "posts_newest": max(dates) if dates else "",  # v18: how fresh the evidence is
            "update": store.update_state() if hasattr(store, "update_state") else None,  # v18: the last look for new posts
            "latest": sorted(added, key=lambda a: a["added_at"], reverse=True)[:8]}


def make_server(client, cache=None, port=8765, output_dir=ROOT / "runs", lexicon=None, examples=None, store=None):
    jobs = Jobs(client, cache or [], output_dir, lexicon, examples, store)

    class Handler(BaseHTTPRequestHandler):
        def respond(self, data, status=200):
            raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def local(self):
            return self.headers.get("Host", "") in (f"localhost:{self.server.server_port}",
                                                       f"127.0.0.1:{self.server.server_port}")

        def do_GET(self):
            if not self.local():
                return self.respond({"error": "localhost 접속만 지원합니다."}, 403)
            parsed = urlparse(self.path)
            if parsed.path == "/api/health":
                health = client.health()
                with jobs.lock:
                    health["active_job"] = jobs.active
                return self.respond(health)
            if parsed.path == "/api/store":
                if not jobs.store:
                    return self.respond({"error": "DB 파일 없이 실행 중입니다."}, 404)
                try:
                    return self.respond(store_summary(jobs.store))
                except Exception as exc:  # a hand-edited row must not drop the connection
                    return self.respond({"error": f"DB 파일을 읽지 못했습니다: {exc}"}, 500)
            if parsed.path == "/api/config":
                return self.respond({"version": VERSION, "protocol": PROTOCOL,
                                     "modes": [jobs.card_mode] if jobs.card_mode else list(MODES) + list(CARD_MODES), "model": client.config.model,
                                     "default_request": {"mode": jobs.card_mode or "routed", "total_output_tokens": 2560,
                                                         "max_seconds": 120}})
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                try:
                    after = int(parse_qs(parsed.query).get("after", [0])[0])
                    if after < 0:
                        raise ValueError()
                except ValueError:
                    return self.respond({"error": "잘못된 이벤트 커서입니다."}, 400)
                item = jobs.snapshot(parts[2], after)
                return self.respond(item or {"error": "분석 작업을 찾을 수 없습니다."}, 200 if item else 404)
            routes = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                      "/styles.css": ("styles.css", "text/css"), "/workspace.css": ("workspace.css", "text/css")}
            if parsed.path not in routes:
                return self.respond({"error": "Not found"}, 404)
            name, mime = routes[parsed.path]
            raw = (ROOT / "tracetalk/web/static" / name).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            if not self.local():
                return self.respond({"error": "localhost 접속만 지원합니다."}, 403)
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://localhost:{self.server.server_port}",
                                          f"http://127.0.0.1:{self.server.server_port}"):
                return self.respond({"error": "다른 사이트의 분석 요청은 거부됩니다."}, 403)
            try:
                size = int(self.headers.get("Content-Length", 0))
                limit = 200000 if self.path == "/api/interpret" else 20000  # v9: the team DB rows come along
                if not 0 < size <= limit or self.headers.get_content_type() != "application/json":
                    raise ValueError(f"{limit // 1000}KB 이내 JSON 요청이 필요합니다.")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("JSON 객체가 필요합니다.")
                if self.path == "/api/analyze":
                    return self.respond({"job_id": jobs.create(body)}, 202)
                if self.path == "/api/interpret":  # v9 team module: one blocking call, the card comes back
                    return self.respond(jobs.interpret(body))
                parts = self.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel":
                    return self.respond({"cancel_requested": jobs.cancel(parts[2])})
                return self.respond({"error": "Not found"}, 404)
            except (ValueError, TypeError, UnicodeError) as exc:
                return self.respond({"error": str(exc)}, 400)
            except RuntimeError as exc:
                return self.respond({"error": str(exc)}, 409)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.jobs = jobs
    return server


def load_prepared(paths):
    """Cards from run_bench outputs (e.g. mac/measure.sh), keyed by (mode, comment), each labeled as prepared."""
    out = {}
    for path in map(Path, paths):
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line) if line.strip() else None
            result = record and record.get("result")
            if not result or not result.get("card") or result.get("status") not in ("completed", "partial"):
                continue
            made = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="minutes")
            out[(record["method"], result["request"]["text"])] = {
                **result, "prepared": {"from": path.name, "made_at": made, "seconds_then": result["elapsed_seconds"],
                                       "model": result["model_config"]["model"], "protocol": result["protocol"]}}
    return out


def serve(client, cache, port=8765, lexicon=None, examples=None, store=None, card_config=None, retriever=None,
          prepared=None):
    server = make_server(client, cache, port, lexicon=lexicon, examples=examples, store=store)
    server.jobs.card_config = card_config
    server.jobs.retriever = retriever
    server.jobs.prepared = prepared or {}
    print(f"TraceTalk {VERSION}: http://localhost:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        with server.jobs.lock:
            for event in server.jobs.cancels.values():
                event.set()
    finally:
        server.server_close()
