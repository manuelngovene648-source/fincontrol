Financial Control System — first working audit engine
What works
CSV upload in memory (15 MiB / 20,000 data-row limits).
User-selected columns for transaction amount, charged fee, and optional transaction ID.
Contract fee calculation: amount * percentage / 100 + fixed fee.
Decimal arithmetic with cent rounding (no binary float arithmetic for money); rejects extreme numeric magnitudes.
Duplicate transaction-ID flagging (repeated IDs after the first occurrence).
Potential fee-overcharge calculation using a configurable tolerance.
Per-row results and downloadable CSV report generated in the browser.
/health endpoint for deployment checks.
Important limits
This is a first functional engine, not a complete enterprise financial audit platform. It does not yet parse XLSX/PDF, understand tiered pricing, interchange-plus pricing, refunds, chargebacks, taxes, multiple contract periods, or bank-specific exceptions. A duplicate ID is a review flag, not proof of a duplicate payment. A fee difference is not automatically a recoverable debt.
The CSV multipart stream is configured to stay in process memory and is not written by this application to disk or Supabase. Hosting providers may still retain infrastructure-level logs. Basic authentication is required through the APP_ACCESS_PASSWORD environment variable. This is only a private test gate, not enterprise multi-user authentication. Do not upload real customer financial data until HTTPS, role-based access controls, privacy terms, security review, and deployment settings have been completed.
Run locally
pip install -r requirements.txt
export FLASK_SECRET_KEY="replace-with-a-long-random-secret"
python app.py
Open http://127.0.0.1:5000.
Render
The included render.yaml defines a Python web service. Connect this repository to Render and deploy. Check /health after deployment. Review Render's current free-plan limits before relying on it for business workloads; free hosting is not an enterprise availability or security guarantee.
Supabase
Run supabase_schema.sql in the Supabase SQL Editor. It creates company, membership, and audit-run metadata tables with Row Level Security. The current Flask engine does not connect to Supabase yet and does not require Supabase credentials. The SQL is a foundation for company membership and audit summaries only; it is not yet wired to the Flask application. Do not add a service-role key to frontend code. The authenticated multi-company integration must be implemented and tested before using this with multiple real customers.
