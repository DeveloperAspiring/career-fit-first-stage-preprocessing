# Career Fit · DART 1차 정제

공시 ZIP에서 목차·문단·표를 추출하고 사업 관련 블록을 선별한다. 각 블록에는 원문 위치와 지문이 포함된다. [공통 마스터](https://github.com/DeveloperAspiring/career-fit-master)가 작업을 배정하고 제출 후보를 검증한다.

## 빠른 실행

Windows PowerShell에서 Git과 Python 3.12를 사용한다. 기본 시험에는 표준 라이브러리만 필요하다. 새 작업 폴더에서 실행한다.

```powershell
git clone https://github.com/DeveloperAspiring/career-fit-first-stage-preprocessing.git
Set-Location career-fit-first-stage-preprocessing
python -B -m unittest discover -s . -p "test_*.py"
python -B scripts/check-primary-examples.py examples
```

단위 시험 32건이 통과하고 예시 2025·2026 모두 `baseline OK`와 `review OK`가 출력된다. [합성 예시](examples)는 가상 기업 자료와 고정 응답으로 구성된다. 시험은 실제 작업자 프로세스의 배정, 보고, 재전송, 오류 거부까지 포함한다.

## 실제 작업 실행

- `worker.py`는 부모 프로세스의 표준 입력으로 배정과 영수증을 받고 표준 출력으로 JSON 보고를 보낸다. `python -B worker.py ROOT WORKER_ID --checkpoints`를 단독 실행하면 배정 입력을 기다린다. 실제 실행 방법은 마스터 README의 격리 시험을 따른다.
- `ROOT/bindings/<manifestId>`에 마스터가 승인한 `manifest.json`, `source.zip`, `rules.json`을 둔다. [합성 입력 생성 코드](test_worker.py)와 [입력 검증](worker.py)을 참고한다. CP2는 구조, CP3는 검토 결과 후보다.
- 실제 모델은 `PRIMARY_ENABLE_MODEL=1`로 허용한다. `STRATA_MODEL`과 `PRIMARY_WEIGHTS_HASH`는 입력 명세와 일치해야 한다. 전용 Qwen4 엔드포인트는 127.0.0.1이며 `STRATA_PORT` 기본값은 18432다. 인증이 필요한 경우 `STRATA_API_KEY`는 작업자 환경으로만 전달한다.
- `PRIMARY_DISABLE_CACHE=1`은 응답 캐시를 읽거나 쓰지 않고 서버에 `cache_prompt=false`를 요청한다. 검증된 CP2의 구조 복원은 유지한다.

[목차 추출](extract.py) · [선별](review.py) · [결과 검증](verify_result.py) · [메시지 계약](primary_message.py)
