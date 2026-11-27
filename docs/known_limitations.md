# Known Limitations & Legacy Notes

## Legacy SQLite-to-Supabase Sync
- Ink2Insights defaults to **PostgreSQL** (`DATABASE_BACKEND=postgresql`).
- Outside local `development`/`testing` environments, `DATABASE_BACKEND=sqlite` is blocked at startup (`staging` and `production` refuse to boot with SQLite).
- When running in PostgreSQL mode, the legacy SQLite-to-Supabase background sync and `POST /api/sync/supabase` endpoint are completely disabled (no background sync threads are spawned and no `sync_from_sqlite` calls are made).
- SQLite mode and its sync helpers remain only for legacy local/hermetic unit tests until a future cleanup package retires SQLite completely.
