# Week 9 — AWS Email Server + OpenSearch Search, Recommendations & UI

Integrates **Amazon OpenSearch Service** into the Week 8 AWS Email Server (`Kinesis` + `DynamoDB` + `Lambda` + `API Gateway`) and exposes an interactive **Web UI** (`GET /`) instrumented for:
- **Full-text BM25 Search & Facets** (`GET /search` → `multi_match` on `subject^2, body` + `bool.filter` + `terms` aggs `by_kind`, `by_mailbox`)
- **Content-Based Recommendations** (`GET /recommend?message_id=...` → `more_like_this`)
- **Collaborative Filtering & Cold-Start Fallback** (`GET /recommend?items=...` → `significant_terms` on `readers`, or `terms` popularity fallback when empty)
- **Live Ingestion** (`POST /emails` → `Kinesis` → `DynamoDB` Source of Truth + SigV4-signed `/_bulk` sync to OpenSearch with `dynamic: "strict"`, `_id = message_id`, `body[:2000]`)

## Quick Start
1. Offline unit tests: `python tests/test_integration_unit.py`
2. Deploy stack: `cd cdk && cdk deploy`
3. Open `UiUrl` in your browser, seed emails with `python scripts/seed_emails.py --api-url <ApiEndpoint> --limit 100`, click **Seed 400 Readers**, and test Search, `more_like_this`, and Cold Start.
4. Teardown when done: `cd cdk && cdk destroy`
