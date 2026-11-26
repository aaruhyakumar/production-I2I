-- =============================================================================
-- F-01 Stage 3.1A — Preflight Checks for Migration 003 (STRICTLY READ-ONLY)
-- Run BEFORE applying 003_quota_usage_ledger_integrity.sql.
-- =============================================================================

-- 1. Verify exact SQL types & nullability of all identifier and required columns
SELECT table_name, column_name, data_type, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
  AND (
    (table_name = 'records' AND column_name IN (
        'id', 'camp_id', 'community_id', 'person_name', 'status',
        'structured_record', 'uncertain_fields', 'consent_given',
        'approved_by', 'approved_at', 'locked_by', 'locked_at',
        'created_at', 'updated_at'
    ))
    OR (table_name = 'paediatric_records' AND column_name IN ('id', 'camp_id', 'community_id', 'person_name', 'created_at', 'updated_at'))
    OR (table_name = 'adult_records' AND column_name IN ('id', 'camp_id', 'community_id', 'person_name', 'created_at', 'updated_at'))
    OR (table_name = 'communities' AND column_name IN ('id', 'name', 'code'))
    OR (table_name = 'orgs' AND column_name IN ('id', 'name', 'plan', 'papers_included', 'addon_papers', 'papers_used', 'rollover_papers', 'ai_paused', 'daily_cap'))
    OR (table_name = 'usage_ledger' AND column_name IN (
        'id', 'org_id', 'record_id', 'action', 'model', 'provider',
        'tokens_in', 'tokens_out', 'tokens_think', 'seconds', 'cost_rs', 'notes', 'created_at'
    ))
  )
ORDER BY table_name, column_name;

-- 2. Inspect ALL existing constraints (FK, CHECK, UNIQUE, PK) on affected tables
SELECT conrelid::regclass AS table_name,
       conname,
       contype,
       pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid IN (
    'public.orgs'::regclass,
    'public.usage_ledger'::regclass,
    'public.records'::regclass,
    'public.communities'::regclass
)
ORDER BY table_name, contype, conname;

-- 3. Inspect ALL existing indexes on affected tables
SELECT tablename, indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'public'
  AND tablename IN ('orgs', 'usage_ledger', 'records', 'communities')
ORDER BY tablename, indexname;

-- 4. Check for orphan usage_ledger.org_id values missing from public.orgs
--    Expected: 0 rows. If > 0 rows, ABORT migration until orgs are provisioned.
SELECT ul.org_id, COUNT(*) AS row_count
FROM public.usage_ledger ul
LEFT JOIN public.orgs o ON o.id = ul.org_id
WHERE o.id IS NULL
GROUP BY ul.org_id;

-- 5. Check whether usage_ledger.org_id values exist in public.communities (rollback readiness)
SELECT ul.org_id, COUNT(*) AS row_count
FROM public.usage_ledger ul
LEFT JOIN public.communities c ON c.id = ul.org_id
WHERE c.id IS NULL
GROUP BY ul.org_id;

-- 6. Inspect existing usage_ledger actions, NULL models, and NULL org_ids
SELECT action,
       COUNT(*) AS row_count,
       COUNT(*) FILTER (WHERE model IS NULL) AS null_model_count,
       COUNT(*) FILTER (WHERE record_id IS NULL) AS null_record_id_count
FROM public.usage_ledger
GROUP BY action
ORDER BY action;

-- 7. Inspect existing records count, status distribution, and NULL community_id check
SELECT status,
       COUNT(*) AS row_count,
       COUNT(*) FILTER (WHERE community_id IS NULL) AS null_community_count
FROM public.records
GROUP BY status
ORDER BY status;

-- 8. Inspect existing RLS status, policies, and table privileges (capture before migration)
SELECT tablename, rowsecurity
FROM pg_tables
WHERE schemaname = 'public'
  AND tablename IN ('orgs', 'usage_ledger', 'records', 'communities')
ORDER BY tablename;

SELECT tablename, policyname, roles, cmd, qual, with_check
FROM pg_policies
WHERE schemaname = 'public'
  AND tablename IN ('orgs', 'usage_ledger', 'records', 'communities')
ORDER BY tablename, policyname;

SELECT table_name, grantee, privilege_type
FROM information_schema.table_privileges
WHERE table_schema = 'public'
  AND table_name IN ('orgs', 'usage_ledger', 'records', 'communities')
ORDER BY table_name, grantee, privilege_type;
