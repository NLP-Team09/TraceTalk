# TraceTalk

TraceTalk은 한국어 문장에서 신조어와 유행어를 찾아 문맥에 맞는 뜻과 관련 용례를 보여주고, 문장 전체를 쉬운 한국어로 풀어 쓰는 시스템입니다. 의미를 확정할 근거가 부족하면 해당 표현과 이유를 표시합니다.

## 최종 파이프라인

```mermaid
flowchart LR
    A["웹에서 원문 입력"] --> B["로컬 Retriever<br/>사전 탐지 · BM25 + SBERT"]
    D[("신조어 DB<br/>표제어 · 정의 · 용례 · 출처")] --> B
    B --> C["Ollama 단일 모델<br/>표현별 문맥 해석"]
    B --> E["Groq Judge<br/>뜻 재검토 → 재작성 → 결과 검토"]
    C -->|"표현별 의미 초안 · 판단 상태"| E
    E --> F["웹에서 뜻 · 검색 근거 · 문장 풀이 표시"]
```

1. **Retriever**는 사전의 표제어·등록 변형을 탐지하고 같은 표제어의 용례를 검색합니다. 입력 문장과의 어휘 유사도를 BM25로, 문맥 유사도를 다국어 MiniLM의 384차원 임베딩으로 계산합니다. 두 순위를 RRF로 합쳐 표현당 최대 3개 용례를 가져옵니다.
2. **Ollama**의 `tracetalk-student-v1`은 원문과 검색된 정의·용례를 대조해 표현별 뜻 후보와 판단 상태를 만듭니다. 사전 검색에서 잡히지 않은 표현도 해석 후보로 표시할 수 있습니다.
3. **Groq Judge**는 원문 전체, 대상 표현, Ollama의 뜻 후보·판단 상태, 출처가 있는 DB 정의·용례를 함께 받습니다. 근거를 확인해 뜻을 채택하거나 수정하고, 풀어 쓸 표현을 결정합니다. 이어 쉬운 문장으로 재작성한 뒤 별도 호출로 의미·말투·사실 보존을 검토합니다.
4. **웹**에는 원문과 의역, 표현별 뜻, 관련 용례와 출처를 표시합니다. 모든 표현을 유보하거나 재작성이 검토를 통과하지 못하면 이유를 함께 보여줍니다.

## 신조어 DB

최종 발표에 사용한 검색 DB에는 **고유 표제어 2,638개, 검색 용례 10,506건**이 있습니다. 추가 표제어 수는 출처 간 중복을 병합한 뒤 계산했습니다.

| 출처 | 사용 내용 | 추가 표제어 | 검색 용례 |
| --- | --- | ---: | ---: |
| [KoCulture-Dialogues](https://huggingface.co/datasets/huggingface-KREW/KoCulture-Dialogues/blob/main/README.md) | LLM 생성 후 제작팀이 검수한 대화. 최초 10,000행에서 대상 표현이 들어 있는 용례를 골라 정제 | 311 | 8,048 |
| [KoNeoBench](https://aclanthology.org/2026.findings-emnlp.1802/) | Task 4의 2020–2024년 신어 정의·용례를 가져와 어휘 범위를 확장 | 1,758 | 1,785 |
| 팀 수작업 수집 | 최신 유행어와 문장형 밈의 뜻·용례를 보완하고 제공된 출처를 기록 | 569 | 673 |

KoNeoBench는 검색용 지식 DB 구축에 사용했습니다. 아래 비교는 별도로 구성한 평가 문장을 사용했습니다. 기존 임베딩은 ChromaDB에서 재사용하며, 새 용례는 CPU에서 배치 16개씩 인덱싱합니다. [자료 출처와 이용 조건](NOTICE.md)

## MAD에서 최종 구조까지

초기에는 여러 에이전트가 같은 표현에 대해 가설을 제안하고, 상대의 가설을 근거에 대조해 반박한 뒤 판정하는 MAD(Multi-Agent Debate)를 구현했습니다. 같은 로컬 모델을 쓰는 단일 추론과 비교해 토론을 기본 흐름에 넣을 때의 효과를 평가했습니다.

- **웹 파이프라인 비교(90문장)** — 두 구성에 같은 검색 결과를 제공했습니다. 해석 대상 75문장에서 뜻 초벌 채점은 단일 추론 68/75, 조건부 MAD 69/75였고, 90문장 평균 시간은 각각 13.04초, 61.55초였습니다. 의미 점수는 AI 초벌 채점입니다.
- **Q1. 같은 모델에서 MAD가 문맥에 맞는 뜻과 근거를 더 잘 고르는가?** — 팀원이 문장을 검수한 문맥 평가 40건에 같은 뜻 후보·용례를 제공했습니다. 뜻 선택 과제 30건에서 단일 추론은 뜻 26/30, 뜻·근거 동시 정답 24/30이었고, MAD는 각각 25/30, 23/30이었습니다. 전체 40건 평균 시간은 6.36초와 59.13초였습니다. 이 실험에서 MAD의 정확도 개선은 관찰되지 않아 기본 해석에 단일 추론을 채택했습니다.

<p>
  <img src="docs/figures/context-sense-accuracy.png" width="475" alt="단일 추론과 MAD의 뜻과 근거 선택 정답률 비교">
  <img src="docs/figures/context-sense-latency.png" width="390" alt="단일 추론과 MAD의 평균 응답 시간 비교">
</p>

- **Q2. 왜 Judge 앞에 Ollama를 두었는가?** — 판단 유보가 정답인 30문장에 동일한 검색 결과를 제공했습니다. 대상 표현과 유보 이유를 명시하고 뜻을 단정하지 않은 경우, **Ollama + Judge는 11/30건, Judge 모델 단독은 1/30건**이었습니다. 미등록 실험용 표현은 11/15 대 0/15, 문맥이 부족한 등록 다의어는 0/15 대 1/15였습니다. 모델 처리 시간 평균은 8.36초 대 0.53초였습니다. 미등록 표현의 근거 부족을 사용자에게 더 자주 알려주는 동작을 우선해 결합 구성을 선택했습니다. 등록 다의어에서 결합 구성은 15건 모두 뜻을 하나로 골랐으며, 문맥에 단서가 부족할 때의 유보는 과제로 남았습니다.

<img src="docs/figures/abstention-comparison.png" width="620" alt="Ollama와 Judge 결합 구성 및 Judge 단독 구성의 판단 유보 비교">

단일 추론·MAD·Judge 비교의 평가 범위와 채점 기준은 [실험 기록](docs/EVALUATION.md)에 정리했습니다. 초기 MAD 구현과 시연용 도구는 [이전 커밋](https://github.com/NLP-Team09/TraceTalk/tree/7d4a6c1)에 남아 있습니다.

## 실행

Apple Silicon macOS와 Python 3.11 `gen_conda` 환경에서 검증했습니다. 아래 명령은 저장소 루트에서 실행합니다. 프로젝트 실행에는 Ollama에 등록한 팀 모델, 로컬 검색 DB, `GROQ_API_KEY`가 필요합니다.

### 최초 준비

`gen_conda`가 없으면 `conda create -n gen_conda python=3.11`로 만들고 필요한 패키지를 설치합니다.

```bash
conda run -n gen_conda python -m pip install -e .
conda run --no-capture-output -n gen_conda python -m scripts.download_datasets
conda run -n gen_conda python -m scripts.prepare_data
conda run --no-capture-output -n gen_conda python -m scripts.download_model
```

발표 때 사용한 확장 DB를 만들려면 [KoNeoBench의 Task 4 용례 CSV](https://github.com/bcmilab/ko-neobench/blob/main/data/task4/Task4_with_ex.csv)와 팀이 공유한 통합 XLSX를 준비해 가져옵니다.

```bash
conda run --no-capture-output -n gen_conda python -m scripts.import_koneobench --source "/경로/Task4_with_ex.csv" --apply
conda run --no-capture-output -n gen_conda python -m scripts.import_team_workbook --source "/경로/신조어_유행어_DB_통합본.xlsx" --apply
conda run --no-capture-output -n gen_conda python -m scripts.build_index
```

KoCulture 기반 DB만 준비하는 경우 두 가져오기 명령을 생략하고 `scripts.build_index`를 실행합니다. `scripts.prepare_data`는 초기 KoCulture 데이터를 생성하는 명령이므로 이후 DB를 확장할 때는 가져오기와 인덱싱 명령만 실행합니다.

[모델 준비 안내](model/README.md)에 따라 팀이 공유한 GGUF 두 조각을 준비합니다. Ollama를 설치한 뒤 첫 번째 터미널에서 모델 서버를 실행합니다.

```bash
bash scripts/serve_model.sh
```

두 번째 터미널에서 최초 한 번 모델을 등록합니다. macOS에서 Ollama 실행 파일까지 준비해야 하면 먼저 [모델 준비 안내](model/README.md)의 다운로드 명령을 실행합니다.

```bash
conda run --no-capture-output -n gen_conda python -m scripts.prepare_local_model --parts-dir "/경로/모델_조각" --register
```

### 웹 실행

두 번째 터미널의 환경에 `GROQ_API_KEY`를 등록한 뒤 실행합니다. 키가 이미 설정돼 있으면 상태 확인과 웹 실행 명령부터 사용합니다.

```bash
printf 'Groq API 키: '
read -r -s GROQ_API_KEY
printf '\n'
export GROQ_API_KEY
bash run_web.sh --check
bash run_web.sh
```

브라우저에서 [http://localhost:8765](http://localhost:8765/)를 열고 알고 싶은 문장을 입력하고 결과를 확인합니다.

## 소스 구조

| 경로 | 역할 |
| --- | --- |
| `retriever/` | 표제어·변형 탐지, BM25·SBERT 검색과 RRF, 검색 결과 변환 |
| `scripts/` | 기본 데이터 준비, KoNeoBench·팀 수집 자료 적재, 인덱스 구축, 웹·모델 실행 |
| `tracetalk/mad/` | 표현별 해석과 결과 카드, Judge 뜻 검토·문장 재작성 |
| `tracetalk/web/` | 로컬 웹 API와 원문·해석 비교 화면 |
| `docs/` | 평가 방법과 발표 그래프 |

## 팀원 기여

| 팀원 | 기여 |
| --- | --- |
| 에이찬모 | 중간 발표 영상에서 맡은 부분의 대본 작성 및 내레이션 녹음. 신조어·유행어 후보 50개의 뜻과 사용 예문, 출처 정리 및 공유. 최종 발표 포스터의 초기 구성 아이디어 제안. |
| 전인성 | 초기 아키텍처와 프로토타입 구현. 웹 크롤링, 규칙·LLM 하이브리드 추출, 원문 근거 매칭, 표제어·용례 DB 구축 및 검색으로 이어지는 데이터 파이프라인 개발. 근거 정합성을 확인하는 MAD와 결과 카드 엔진 구현. 실시간 질의 시연과 신규 어휘 검수를 지원하는 초기 로컬 웹 구현. SFT·LoRA 파인튜닝과 Ollama용 모델 준비. 중간 발표 및 포스터 제작 참여. |
| 배인표 | 중간 발표 영상의 콘티 구성, 대본 수정 및 영상 제작. 최종 발표 포스터 제작 참여. 사용자 원문과 해석 결과를 비교하는 데 초점을 둔 프론트엔드 개발. |
| 오정민 | 로컬 Retriever의 사전 탐지, BM25·SBERT·RRF 검색 및 CPU ChromaDB 인덱싱 구현. KoCulture 초기 DB 구축, KoNeoBench와 팀 수집 XLSX의 정의·용례 적재 및 출처 관리. Retriever, Ollama 단일 추론, 기존 웹 화면을 연결하고 Groq Judge의 뜻 재검토·문장 재작성·검토를 통합. 팀 검수를 반영한 90문장 웹 비교 평가, 40문장 문맥별 뜻·근거 선택 실험, Judge 단독 대비 24문장 파일럿과 30문장 판단 유보 실험을 설계·실행·집계하여 그래프 제작. 중간 발표 및 발표자료 제작, 최종 포스터용 실험과 시연 구성. Github 작성 |
