# 자료 출처와 이용 조건

| 자료 | 출처와 사용 |
| --- | --- |
| KoCulture-Descriptions, KoCulture-Dialogues | Hugging Face KREW. CC BY-NC-SA 4.0. 대화는 로컬 검색 용례의 기반이고, 기존 시연 사전·용례와 학습 자료에 KoCulture 파생 자료가 포함됩니다. [KoCulture-Dialogues 데이터 카드](https://huggingface.co/datasets/huggingface-KREW/KoCulture-Dialogues/blob/main/README.md) |
| KoNeoBench | bcmilab. Task 4의 정의와 뉴스 용례를 로컬 지식 DB에 가져오는 코드를 제공합니다. 원자료와 파생 인덱스는 로컬에서 준비합니다. [원 논문](https://aclanthology.org/2026.findings-emnlp.1802/) · [공식 저장소](https://github.com/bcmilab/ko-neobench) |
| 팀 수집 유행어 | 팀이 교육용으로 수집한 뜻·용례입니다. 워크북에서 확인 가능한 원출처를 보존하며 실제 관측으로 보고된 용례, 출처가 제시한 예문, 유형이 표시되지 않은 용례를 기록합니다. |
| `tracetalk-student-v1` | Qwen3.5-4B 기반 KoCulture 파인튜닝 모델. 팀은 학습 자료의 조건에 맞춰 비상업·출처 표시·동일조건변경허락으로 다룹니다. 모델 조각은 팀 공유 파일에서 준비합니다. [모델 안내](model/README.md) |
| 문장 임베딩 | sentence-transformers의 `paraphrase-multilingual-MiniLM-L12-v2`. Apache 2.0. 준비 명령에서 받습니다. [모델 카드](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2) |

신조어의 원자료별 권리는 각 출처의 조건을 따릅니다. 검색 데이터와 로그는 로컬에 생성합니다. 코드의 저작권은 팀에 있습니다.
