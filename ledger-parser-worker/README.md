# Ledger Parser Worker

건축물대장 PDF를 S3에서 내려받아 `pdfplumber`로 파싱하고, `file.ocr_text`에 `building_ledger.v1` JSON을 저장하는 CPU 전용 Celery worker입니다.

## 역할

- queue: `ledger_parse`
- task: `ledger.parse_building_ledger_pdf`
- S3 PDF 다운로드
- 건축물대장 텍스트/표/rect 추출
- 위반건축물 file-local 신호 저장
- 대상 파일이 최신 PRIMARY LEDGER인 경우에만 `nest.is_violation_building` 갱신

## 실행

```bash
make up ENV=dev
make logs ENV=dev
make down ENV=dev
```

상위 디렉터리에서는 아래 target으로 실행합니다.

```bash
make ledger-up ENV=dev
make ledger-logs ENV=dev
make ledger-down ENV=dev
```
