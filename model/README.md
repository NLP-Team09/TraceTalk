# TraceTalk 로컬 학습 모델

`tracetalk-student-v1`은 Qwen3.5-4B를 KoCulture 기반 지도 학습 자료로 LoRA 파인튜닝한 뒤 병합하고 Q4_K_M GGUF로 변환한 Ollama 모델입니다. 원래 가중치와 대화 형식을 재사용합니다. 자료 출처와 이용 조건은 [NOTICE](../NOTICE.md)에 있습니다.

| 팀 공유용 GGUF 조각 | 크기 |
| --- | ---: |
| `tracetalk-student-v1.gguf.part-aa` | 1,468,006,400바이트 |
| `tracetalk-student-v1.gguf.part-ab` | 1,240,798,144바이트 |

팀이 공유한 압축 파일에서 두 조각을 꺼내 한 디렉터리에 둡니다. 준비 스크립트가 두 조각과 결합 파일을 [SHA256SUMS](SHA256SUMS)에 따라 확인합니다. 결합된 GGUF는 약 2.71 GB이며 Ollama에 등록할 공간도 필요합니다.

Apple Silicon 맥에서 호환 Ollama 실행 파일을 준비하는 명령입니다. Ollama가 이미 설치된 경우 다음 모델 서버 실행 단계부터 진행합니다.

```bash
conda run --no-capture-output -n gen_conda python -m scripts.prepare_local_model --parts-dir "/경로/모델_조각" --download-ollama
```

모델 서버를 처음 켤 때 별도 터미널에서 실행합니다.

```bash
bash scripts/serve_model.sh
```

프로젝트 루트의 다른 터미널에서 모델을 등록합니다. 파일은 `_mac_runtime/`에 준비되며 이후 실행에서 재사용합니다.

```bash
conda run --no-capture-output -n gen_conda python -m scripts.prepare_local_model --parts-dir "/경로/모델_조각" --register
```

모델 서버는 `127.0.0.1:11435`에서 실행하고 모델을 `tracetalk-student-v1`로 등록합니다. 웹 실행은 [프로젝트 README](../README.md)를 참고합니다.
