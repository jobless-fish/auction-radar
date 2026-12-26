# 보안 설계

혼자 운영하는 작은 서비스지만, 인증키 두 개와 발주 승인 화면이 있어 지킬 것이 분명합니다. 무엇을 어떻게 막았는지, 그것을 무엇으로 확인하는지, 아직 못 막은 것은 무엇인지 적습니다.

## 지키는 것

1. **인증키**: 공공데이터포털 키, Claude 키
2. **발주 결정**: 사람이 승인하지 않은 발주가 나가지 않는 것, 누가 언제 정했는지 나중에 속일 수 없는 것
3. **화면을 보는 사람**: 밖에서 받은 글자가 방문자의 브라우저에서 코드로 실행되지 않는 것
4. **같은 서버의 다른 서비스**: 이 프로그램이 잘못돼도 옆 서비스가 멈추지 않는 것

## 구조

```mermaid
flowchart LR
  V[방문자] -->|https| C[Caddy]
  M[관리자] -->|https + 비밀번호| C
  C -->|정적 파일만| W[만들어 둔 화면]
  C -->|/admin/api 만| A[승인 서버<br>127.0.0.1]
  R[수집기<br>공공데이터 키] --> D[(SQLite)]
  X[해설<br>Claude 키] --> D
  A --> D
  D --> S[화면 만들기<br>키 없음 · 인터넷 없음] --> W
```

밖에서 닿는 것은 Caddy뿐입니다. 공개 화면은 1분마다 만들어 둔 파일이라, 방문자의 요청이 파이썬 프로그램이나 DB까지 가지 않습니다.

## 막는 방법과 확인

| 걱정 | 막는 방법 | 확인 |
|---|---|---|
| 키가 저장소·기록·화면으로 샘 | 키는 root만 읽는 파일(600)에만 둠. 입력은 화면에 보이지 않게 받고, 오류 문구에서 키 모양을 지움 | `test_key_prompt_is_hidden_and_stored_root_only` `test_key_never_in_errors_or_hook` `test_key_is_never_stored_or_shown` |
| 한 곳이 뚫려 모든 키가 샘 | 서비스마다 필요한 키만 줌. 화면 만들기와 승인 서버는 키를 받지 않음 | `test_each_service_gets_only_its_own_key` |
| 뚫린 프로그램이 서버 전체를 건드림 | 로그인할 수 없는 전용 계정, 관리자 권한 없음, 쓰기는 자기 폴더만. 화면 만들기는 인터넷을 못 쓰고, 승인 서버는 서버 안에서만 통신 | `test_services_are_locked_down` |
| 옆 서비스까지 느려짐 | 서비스마다 CPU·메모리 상한과 낮은 우선순위 | `test_services_are_locked_down` |
| 밖에서 받은 글자에 스크립트가 섞임 | 글자는 `textContent`로만 넣고, CSP로 이 사이트의 스크립트만 허용 | `test_screens_never_build_html_from_text` |
| 승인 화면에 아무나 들어옴 | Caddy가 비밀번호를 확인(10자 이상, bcrypt로 저장). 승인 서버는 `127.0.0.1`에서만 들음 | `test_real_caddy_guards_admin_and_passes_login_name` `test_admin_only_listens_on_loopback` |
| 다른 사이트가 로그인된 브라우저로 몰래 승인함(CSRF) | 쓰기 요청은 `Origin`·`Sec-Fetch-Site`가 이 사이트일 때만, JSON만, 16KB까지 | `test_admin_write_guards_and_decision` |
| 로그인 이름을 속임 | 밖에서 보낸 이름 헤더를 Caddy가 로그인한 이름으로 덮어씀 | `test_real_caddy_guards_admin_and_passes_login_name` |
| 승인 기록을 나중에 고침 | 고치기·지우기를 DB가 막고, 줄마다 앞 줄의 해시를 이어 받아 몰래 고치면 그 자리가 드러남 | `test_audit_log_is_append_only_and_tamper_evident` |
| AI가 틀린 말을 하거나 멋대로 정함 | AI에게는 도구를 주지 않음. 답은 코드가 근거 숫자와 맞춰 보고 통과한 문장만 올림. 초안은 사람이 승인해야만 발주가 됨 | `test_number_check_allows_copying_and_rounding_only` `test_people_decide_with_a_draft_and_the_machine_cannot` |
| 사람이 쓴 메모가 AI로 나감 | 보내는 근거에서 뺌 | `test_facts_carry_numbers_ids_and_no_human_notes` |
| 검사하지 않은 코드가 배포됨 | 서버가 CI를 통과한 커밋만 직접 가져감. GitHub에는 서버 접속 키가 없음 | `test_anything_but_success_stays_out` `test_no_answer_from_github_keeps_the_current_version` |

확인 칸의 이름은 모두 [`tests`](../tests)에 있는 테스트이고, 코드를 올릴 때마다 CI가 돌립니다. 이 표에 적힌 테스트가 없어지면 CI가 실패합니다.

## 직접 점검한 것 (2026-12-26)

- **운영 서버**: 비밀번호 없이 `/admin/`과 `/admin/api/`는 401, 숨은 파일은 404, http는 https로 넘어갑니다.
- **git 기록 전체**: 이 저장소를 포함한 공개 저장소 3개의 모든 커밋에서 API 키·토큰·개인 키 모양을 찾았습니다. 나온 것은 테스트용 가짜 키 2개뿐입니다.
- **라이브러리**: `pip-audit`로 본 알려진 취약점은 없었습니다.
- **점검하며 고친 것**: 브라우저가 늘 https로만 접속하게 하는 헤더(HSTS)가 빠져 있어 넣었습니다.

## 남은 위험

막지 못했거나 일부러 남겨 둔 것입니다.

| 위험 | 지금 상태 | 줄이려면 |
|---|---|---|
| 축산물 API에 키가 암호화 없이 나감 | 기관이 http 주소만 제공하고 https는 연결되지 않음. 이 키는 공공데이터 조회에만 쓰임 | 기관이 https를 열면 바로 바꿈 |
| GitHub 계정을 빼앗기면 서버까지 위험함 | 자동 반영이 저장소의 설치 스크립트를 root로 실행함. CI 통과는 실수를 막을 뿐 악의를 막지 못함 | 서명한 커밋만 받기 |
| 비밀번호를 여러 번 넣어 보는 것을 따로 막지 않음 | 긴 비밀번호와 느린 bcrypt에 기댐 | 시도 횟수 제한 |
| 라이브러리 버전이 설치할 때 정해짐 | CI에서 시험한 버전과 서버 버전이 다를 수 있음 | 버전과 해시를 고정한 잠금 파일 |
| 서비스들이 같은 계정과 DB를 씀 | 한 서비스가 뚫리면 감사 기록을 처음부터 새로 만들 수 있음. 해시 사슬은 일부만 고친 것을 찾음 | 마지막 해시를 서버 밖에도 남기기 |
