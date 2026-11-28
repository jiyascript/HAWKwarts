# HAWKwarts Academic Schedule Export API

## 1. Overview

The HAWKwarts backend supports generating and downloading
academic semester plans using temporary advising sessions.

Supported export formats:

- JSON: structured academic schedule data.
- CSV: spreadsheet-compatible academic schedule.
- PDF: formatted, printable academic plan.

Exports use an existing successful schedule without
rerunning the scheduling engine.

## 2. Backend Requirements

The implementation uses:

- Python
- FastAPI
- Z3 scheduling engine
- PyMuPDF for PDF generation
- Python standard-library CSV and JSON utilities
- Python threading.RLock for session synchronization

The session-based implementation requires a single
backend process.

Example development server command:

```bash
python -m uvicorn router_api:app --host 127.0.0.1 --port 8000 --workers 1
```

The existing project environment and application
dependencies must be configured before starting the server.

## 3. Session Lifecycle

The academic planning workflow is:

1. Create an advising session.
2. Upload a transcript using the session identifier.
3. Generate an academic schedule.
4. Download the generated schedule in the desired format.

Sessions are stored in process memory.

Session identifiers are generated using
secrets.token_urlsafe(32).

Sessions expire after 30 minutes of inactivity.

Expired sessions are rejected when accessed and are
also cleaned up during new session creation.

Session data is lost when the backend process restarts.

The session identifier acts as a bearer credential.
It must not be shared publicly, logged, or placed in URLs.

## 4. API Endpoint Summary

| Method | Endpoint | Session Required |
|---|---|---|
| POST | /schedule/session | No |
| POST | /transcript | Yes for session-based workflow |
| POST | /schedule | Yes for session-based workflow |
| GET | /schedule/export/{export_format} | Yes |

Session-aware requests must include:

```http
X-Session-ID: <session_id>
```

The transcript and scheduling endpoints temporarily
retain a legacy sessionless compatibility path.

The export endpoint does not support that legacy path.

## 5. Create an Advising Session

### Request

```http
POST /schedule/session
```

No request body is required.

### Successful Response

HTTP 201 Created

```json
{
  "session_id": "<generated_session_identifier>",
  "expires_after_seconds": 1800
}
```

The returned identifier must be retained and included
in subsequent academic planning requests.

## 6. Upload a Transcript

### Request

```http
POST /transcript
X-Session-ID: <session_id>
Content-Type: multipart/form-data
```

Multipart field:

- file: PDF transcript

Maximum accepted file size: 10 MB.

The backend parses and validates the academic history.

Session-aware uploads store the validated history in
the associated advising session.

Replacing academic history invalidates the previously
generated schedule.

### Response Fields

- semesters
- counts
- warnings
- validation_errors
- agent_loaded
- session_loaded

For successful session-aware uploads, session_loaded
is true.

The session-aware upload does not populate the legacy
shared courses agent history.

## 7. Generate an Academic Schedule

### Request

```http
POST /schedule
X-Session-ID: <session_id>
Content-Type: application/json
```

Example request body:

```json
{
  "program_id": "computer-science:bs-bac-ba",
  "academic_level": "undergraduate",
  "enrollment_status": "full_time"
}
```

Supported academic levels:

- undergraduate
- graduate
- coterminal

Supported enrollment statuses:

- full_time
- part_time

The scheduler uses the academic history stored in the
specified session.

A successful result is stored in the session.

A valid new scheduling attempt supersedes the previous
schedule. Failed scheduling attempts do not leave an
outdated successful plan available for export.

Invalid request parameters are rejected before
replacing the existing plan.

### Schedule Result

Successful schedule results use schema version 1.0.

Important fields include:

- schema_version
- status
- academic_level
- enrollment_status
- semesters
- total_planned_credits

Semester entries contain existing courses, planned
courses, credit totals, and enrollment information.

Only successful schedules can be exported.

A scheduling response may contain an unsuccessful
solver status even when the HTTP request succeeds.

Clients should inspect the returned status field.

## 8. Download an Academic Schedule

### Request

```http
GET /schedule/export/{export_format}
X-Session-ID: <session_id>
```

Supported format values:

- json
- csv
- pdf

Format names are normalized to lowercase.

### Successful Response

HTTP 200 OK

| Format | Content-Type | Filename |
|---|---|---|
| JSON | application/json | HAWKwarts_Academic_Plan.json |
| CSV | text/csv | HAWKwarts_Academic_Plan.csv |
| PDF | application/pdf | HAWKwarts_Academic_Plan.pdf |

Successful download responses include:

```http
Content-Disposition: attachment; filename="..."
Cache-Control: no-store
X-Content-Type-Options: nosniff
```

The export service retrieves an independent schedule
snapshot and renders the requested file in memory.

No additional Z3 execution is required.

## 9. JSON Export

JSON exports preserve the stored successful schedule
structure.

The response is UTF-8 encoded and uses schema version
1.0.

JSON is suitable for programmatic consumption and
future application integrations.

## 10. CSV Export

CSV exports contain the following columns:

- Semester
- Course Code
- Course Title
- Credits
- Course Level
- Status

Both existing and planned courses are included.

Unavailable optional titles are represented by empty
fields.

Textual fields are protected against common spreadsheet
formula injection patterns.

CSV files are UTF-8 encoded.

## 11. PDF Export

PDF exports provide a printable academic plan with:

- HAWKwarts branding
- Academic level
- Enrollment status
- Planned credit totals
- Semester headings
- Course tables
- Enrollment warnings
- Page numbers
- Academic advising disclaimers

Multi-page academic schedules are supported.

Common English punctuation is normalized for
compatibility with the standard PDF fonts.

PDF rendering is scoped to English-language content.
General multilingual font support is not implemented.

The exported document is an academic planning aid,
not an official degree audit.

## 12. Export Error Responses

| HTTP Status | Meaning |
|---|---|
| 400 | Unsupported export format |
| 401 | Missing or empty session credential |
| 404 | Unknown or expired advising session |
| 409 | No successful generated schedule available |
| 500 | Internal export failure |

Example error response:

```json
{
  "detail": "No generated schedule is available. Generate a new academic plan before exporting."
}
```

Internal export exceptions return generic error
messages rather than private implementation details.

Error responses do not include attachment headers.

## 13. Command-Line Integration Example

The following commands illustrate the API workflow.

Create a session:

```bash
curl -sS -X POST \
  http://127.0.0.1:8000/schedule/session
```

Set SESSION_ID to the identifier returned by the API:

```bash
SESSION_ID="<returned_session_id>"
```

Upload a local PDF transcript:

```bash
curl -sS -X POST \
  http://127.0.0.1:8000/transcript \
  -H "X-Session-ID: $SESSION_ID" \
  -F "file=@/path/to/transcript.pdf"
```

Generate an academic schedule:

```bash
curl -sS -X POST \
  http://127.0.0.1:8000/schedule \
  -H "X-Session-ID: $SESSION_ID" \
  -H "Content-Type: application/json" \
  -d '{
    "program_id": "computer-science:bs-bac-ba",
    "academic_level": "undergraduate",
    "enrollment_status": "full_time"
  }'
```

Download the JSON schedule:

```bash
curl --fail -sS \
  -H "X-Session-ID: $SESSION_ID" \
  http://127.0.0.1:8000/schedule/export/json \
  -o HAWKwarts_Academic_Plan.json
```

Download the CSV schedule:

```bash
curl --fail -sS \
  -H "X-Session-ID: $SESSION_ID" \
  http://127.0.0.1:8000/schedule/export/csv \
  -o HAWKwarts_Academic_Plan.csv
```

Download the PDF schedule:

```bash
curl --fail -sS \
  -H "X-Session-ID: $SESSION_ID" \
  http://127.0.0.1:8000/schedule/export/pdf \
  -o HAWKwarts_Academic_Plan.pdf
```

Downloaded files may contain private academic
information and must be handled accordingly.

Do not commit downloaded student schedules to Git.

## 14. Session Privacy and Synchronization

The session-based implementation includes:

- Cryptographically generated session identifiers.
- Session-specific academic history.
- Session-specific generated schedules.
- Independent copies of stored academic data.
- In-memory export generation.
- Schedule invalidation after academic history changes.
- Inactivity-based session expiration.
- Reentrant locking for session operations.
- Atomic session-based schedule generation.
- Cache-Control: no-store for handled academic responses.
- Generic internal export error messages.
- Common CSV formula injection protections.

The session manager uses a single reentrant lock.

This serializes scheduling transactions within the
shared manager and prevents conflicting academic
history updates during schedule generation.
