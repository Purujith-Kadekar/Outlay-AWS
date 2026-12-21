# Outlay (AWS edition)

Snap receipts, file them under a project or event, and see each group's total in the monthly summary.

This is the **AWS-services edition**: S3, DynamoDB, a Lambda and SNS, all running on your machine through
[LocalStack](https://localstack.cloud). There's a twin that uses SQLite and Node instead. **The React app in
`client/` is identical in both**, so they look and behave the same; only the backend stack differs.

| | this repo | SQLite edition |
|---|---|---|
| API | Flask (Python) | Express (Node) |
| Receipt photos | S3 | files on disk |
| Data | DynamoDB | SQLite |
| Receipt reading | ingestion Lambda: Tesseract or EasyOCR | Tesseract.js in the server |
| Alerts | SNS (over budget, possible duplicate) | none |

## What it does

- **Groups** for each project or event ("Tech Summit"), with a running total, optional budget and month-by-month breakdown.
- **Upload many receipts at once.** Each photo goes to S3, the Lambda reads it (shop, date, total, currency) and writes a DynamoDB record.
- **Monthly overview** laid out as a receipt tape: every group's sum on its own line, then the month total.
- **Check stamp** on anything the reader wasn't sure about, fixable in one click.
- **Monthly report** to print or save as PDF, plus CSV export.
- Foreign-currency receipts convert to INR once, at the live rate, and the rate is stored on the record.

## Run it

### A. Everything in Docker (one command)

```bash
docker compose up --build
```

Open <http://localhost:5173>. The first build takes a few minutes. The app starts empty.

### B. Develop on your machine, AWS part in Docker

```bash
docker compose up localstack localstack-init      # S3 + DynamoDB + SNS, resources created for you

pip install -r backend/requirements.txt           # Python 3.10+
cp backend/.env.example backend/.env              # Windows: copy backend\.env.example backend\.env
npm install
npm run dev:all                                   # API on :5000, web on http://localhost:5173
```

Tesseract itself must be installed for the API to read receipts on your machine
(`apt install tesseract-ocr`, `brew install tesseract`, or the UB-Mannheim installer on Windows).
Prefer two terminals? Run `npm run api` and `npm run dev` separately.

### C. No Docker at all

```bash
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
npm install
# in backend/.env:  MOCK_AWS=1   (and SEED_DEMO=1 for demo data)
npm run dev:all
```

`MOCK_AWS=1` runs the exact same code against an in-process AWS mock ([moto](https://github.com/getmoto/moto)).
Data lives in memory until you stop the app.

## How a receipt flows

```
browser ── photo ──> Flask ── put_object ──> S3 (receipts-bucket)
                       │
                       └─ invokes ──> ingestion Lambda
                                        1. download from S3, clean up the image
                                        2. OCR (Tesseract / EasyOCR, local)
                                        3. parse shop / total / date / currency
                                        4. convert to INR at the live rate, once
                                        5. write the record ──> DynamoDB
                                        6. SNS alert if duplicate or over budget
```

Flask calls the Lambda handler in-process instead of relying on S3 event notifications. LocalStack
Community's notification delivery is unreliable, and this also avoids mounting the Docker socket. The same
function deploys unchanged as a real Lambda.

Photos are uploaded to Flask and then to S3 (rather than the browser PUTting straight to a presigned URL)
so the UI stays identical in both editions and there is no `localhost` vs `localstack` hostname problem.

## DynamoDB design

| Table | Key | Purpose |
|---|---|---|
| `ExpenseRecords` | `expense_id` (N) | one item per receipt |
| &nbsp;&nbsp;index `month-date-index` | `month` + `date` | a month's receipts, date-sorted. The monthly total is a **Query**, not a Scan |
| &nbsp;&nbsp;index `group-date-index` | `group_key` + `date` | a group's receipts (`group_key` 0 means no group, so the key is never empty) |
| `Groups` | `group_id` (N) | projects / events |
| `Counters` | `name` | atomic counters, so ids stay small integers |
| `ReceiptFingerprints` | `file_hash` | spots an exact photo uploaded twice |

DynamoDB has no `GROUP BY`, so totals are summed in Python after the query. That is fine at this scale.
The all-time views use a Scan; at much larger scale you would add a summary table.

## Keeping your data

**LocalStack Community keeps everything in memory.** `docker compose down`, or a restart, wipes it. So:

```bash
python localstack/backup.py export     # tables + photos -> ./backup/   (do this before you stop the stack)
python localstack/backup.py import     # restore from ./backup/ after it is back up
```

(`pip install boto3` first if you are not already using the backend's Python environment.)
`backup/` is git-ignored. For storage that survives on its own, point it at real AWS: run
`aws configure`, then `python localstack/init.py --aws`, and leave `AWS_ENDPOINT_URL` unset.

`GET /api/system/storage` answers "why isn't my data saving?": it shows the mode and whether each table and the bucket are reachable.

## OCR engines

Tesseract is the default (small image, fast build). For messier receipts use EasyOCR: change `OCR_ENGINE`
in **both** places in `docker-compose.yml` (the build arg and the environment) to `easyocr`. That makes a
~2 GB image, because it bundles CPU PyTorch and the model weights so the container runs fully offline.

## Tests

```bash
MOCK_AWS=1 python backend/smoke_test.py       # or: npm run test:api
```

Draws a fake receipt, uploads it through S3, the Lambda, real OCR and DynamoDB, and exercises every route.

## What changed from the original Smart-Expense

- Receipts are filed into **groups** instead of one flat list; the monthly total shows each group's sum.
- Single user: **no login**, budgets-per-month and the SES email-a-bill feature are gone. Budgets now belong to a group and can trigger an SNS alert.
- The image-forensics fraud pipeline is replaced by duplicate detection (same photo, or same shop/date/amount).
- New UI.

## Notes

- Photos must be JPG, PNG or WebP.
- No login, so the API only listens on `127.0.0.1` outside Docker. Don't expose it to a network you don't trust.
- The Docker files were written against LocalStack 3.8; I could only test the API against an AWS-compatible mock here, not Docker itself.
