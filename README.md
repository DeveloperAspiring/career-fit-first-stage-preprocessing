# Career Fit · DART 1차 정제

공시 ZIP에서 목차·문단·표를 추출하고 사업 관련 블록을 선별한다. 각 블록에는 원문 위치와 지문이 포함된다. [공통 마스터](https://github.com/DeveloperAspiring/career-fit-master)가 작업을 배정하고 제출 후보를 검증한다.

## 다른 PC의 마스터에 연결해 상시 대기

[마스터 PC 설정](https://github.com/DeveloperAspiring/career-fit-master#readme)에서 `init`을 먼저 실행한다. 마스터가 발급한 **primary.json 한 개**를 안전한 경로로 이 PC에 복사한다. 이 파일에는 접속 주소, 서버 인증서, 단계별 인증키가 들어 있다. 채팅이나 Git으로 공유하지 않는다. 마스터와 이 PC의 시간을 동기화한다. DB 계정, 공유 폴더, 외부에서 이 PC로 들어오는 포트는 필요 없다.

Windows PowerShell과 Python 3.12를 사용한다. 첫 시험은 아래 명령만으로 합성 공시를 처리한다. 실제 공시의 모델 검토에 필요한 설정은 아래를 확인한다. 처음 한 번 저장소 루트에서 `New-Item -ItemType Directory -Force .credentials`를 실행하고 받은 파일을 `.credentials\primary.json`으로 저장한다.

### 매번 실행할 명령

저장소 루트의 PowerShell 창에서 실행한다. 재시작할 때도 같은 명령을 사용한다.

```powershell
python -B -u .\network_worker.py --config .\.credentials\primary.json
```

- `ONLINE PRIMARY`와 `WAITING PRIMARY`가 나오면 정상이다. 창을 열어 둔다. `Ctrl+C`로 종료한다.
- 배정되면 `ASSIGN`이 출력된다. `SUBMIT ACCEPTED`는 마스터가 CP3 후보를 받았다는 뜻이다. 최종 채택은 마스터의 `PRIMARY CP4 ADOPTED`로 확인한다. 완료 후 다시 대기한다.
- `RECONNECT`가 반복되면 인증 파일과 단계, 인증서 유효 기간, 마스터 주소와 방화벽을 확인한다. `Test-NetConnection <마스터IP> -Port 9443`의 IP와 포트를 실제 값으로 바꿔 점검한다. 연결이 끊기면 실행 중인 자식 프로세스를 종료하고 자동 재접속한다.
- 실제 Qwen 검토가 필요한 작업은 이 PC에 별도로 준비한 로컬 추론 서버와 아래 환경 설정이 필요하다. 네트워크 실행 명령은 Qwen 서버를 설치하거나 시작하지 않는다. 작업 파일은 `runs/primary/lease-*`에만 임시 보관한다. 권한 있는 계정으로 실행하고 비정상 종료 후 남은 파일은 작업이 끝난 뒤 점검한다.
- 이 프로세스는 종료할 때까지 대기한다. PC 재부팅 후 자동 시작하려면 Windows 작업 스케줄러의 실행 프로그램에 Python 절대 경로, 인수에 위 명령의 `-B`부터 나머지 부분, 시작 위치에 저장소 루트를 넣는다. 동일 계정으로 한 인스턴스만 실행한다.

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

## 전체 상장사 공시 호환성

유가증권·코스닥·코넥스 정기보고서의 6자리 영문 대문자·숫자 종목코드를 처리한다. 본문의 닫는 태그가 없는 `<경고>`와 `이사ㆍ감사` 등의 재무 표기는 원문 바이트 좌표를 유지하며 파싱한다. 마스터의 `slave/primary`와 이 작업자의 버전을 함께 갱신해야 한다. 서로 다른 파서를 사용하면 CP2 재검증에서 거절될 수 있다. 전체 시장 설정과 호출 예산은 [수집기 README](https://github.com/DeveloperAspiring/career-fit-batch-api#readme)를 참조한다.
