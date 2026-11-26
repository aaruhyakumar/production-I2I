# INK2INSIGHTS — STAGING DATABASE FOUNDATION NOTES
## Migration: `001_initial_schema.sql`

**Target Environment:** Staging Supabase Project (`ktagitgsggysrlizwhtv`)  
**Production Isolation:** Production Supabase project (`vftssavirdkdcqwqwryk`) is completely excluded.  
**Execution Status:** Ready for Review (Zero SQL executed).

---

### 1. Mapping of the 17 Existing Runtime SQLite Tables

Every table currently present in the runtime SQLite database (`backend/clinic_records.db`) is mapped directly to PostgreSQL with full column fidelity and explicit type conversions:

| SQLite Table | PostgreSQL Table | Column Count | Primary Key | Key Type Conversions & Design Notes |
|:---|:---|:---:|:---:|:---|
| `communities` | `public.communities` | 7 | `TEXT` (`comm_*`) | `created_at`, `expires_at` mapped to `TIMESTAMPTZ`. |
| `doctors` | `public.doctors` | 15 | `TEXT` (`doc_*`) | `auth_id` mapped to `UUID UNIQUE`. Enforces two roles: `community_admin` and `worker`. |
| `camps` | `public.camps` | 10 | `TEXT` (`camp_*`) | `date_str` typed as `DATE`. `target_group` defaults to `'paediatric'`. |
| `paediatric_records` | `public.paediatric_records`| 80 | `TEXT` (`test_*`/`rec_*`) | Height, weight, and BMI mapped to `NUMERIC`. JSON fields mapped to `JSONB`. Added optional links to `student_id` and `screening_event_id`. |
| `adult_records` | `public.adult_records` | 67 | `TEXT` (`rec_*`) | Completely separate from paediatric records; preserves all 67 fields (`rbs`, `waist_circumference`, `ecg_notes`, etc.). |
| `records` | `public.records` | 42 | `TEXT` (`rec_*`) | **Maintained as a concrete table** per Task 3 rules. Preserves existing monolithic query compatibility. |
| `files` | `public.files` | 9 | `TEXT` (`file_*`) | `file_size` mapped to `BIGINT`. `storage_path` ready for Supabase Storage paths. |
| `record_audit_log` | `public.record_audit_log` | 10 | `TEXT` (`aud_*`) | Immutable append-only clinical audit journal. |
| `usage_ledger` | `public.usage_ledger` | 13 | `BIGSERIAL` (int) | Claude AI extraction model, token, and cost accounting. |
| `scan_hashes` | `public.scan_hashes` | 5 | `TEXT` (SHA-256) | AI deduplication cache. `result_json` mapped to `JSONB`. |
| `auth_lockouts` | `public.auth_lockouts` | 4 | `TEXT` (phone/email)| Brute-force login defense counter. |
| `auth_otps` | `public.auth_otps` | 5 | `TEXT` (recipient) | Security hardened: dropped cleartext `otp_code`, retained salted SHA-256 `otp_hash`. |
| `invites` | `public.invites` | 9 | `TEXT` (`inv_*`) | `is_revoked` mapped to `BOOLEAN`. Single-use invite code indexing. |
| `app_settings` | `public.app_settings` | 3 | `TEXT` (key) | Global key-value application settings. |
| `orgs` | `public.orgs` | 10 | `TEXT` (`org_*`) | Subscription quotas and billing parameters. |
| `invoices` | `public.invoices` | 9 | `TEXT` (`inv_*`) | Financial amounts mapped to `NUMERIC(10,2)`. |
| `payments` | `public.payments` | 8 | `TEXT` (`pay_*`) | Razorpay payment records mapped to `NUMERIC(10,2)`. |

---

### 2. Additive Structures (3 New Tables)

To support long-term requirements while keeping clinical writes behind the Flask API:

1. **`public.students` (Longitudinal Student Identity):**
   - Tracks children enrolled in educational institutions across multiple health camps and school terms.
   - Includes deterministic normalization helper functions (`normalize_person_name`, `normalize_admission_id`).
   - Links to `community_id` for multi-tenant isolation.
2. **`public.screening_events` (Camp Participation Junction):**
   - Represents a specific student's clinical intake session within a health camp.
   - Links `camp_id` and `student_id`.
   - **Database-Level Atomic Duplicate Guard:** Enforces `CONSTRAINT uq_screening_event_student_camp UNIQUE (camp_id, student_id)`.
3. **`public.camp_live_events` (Zero-PHI Realtime Event Bus):**
   - Lightweight notification table added to the `supabase_realtime` publication.
   - Broadcasts monotonic sequence events (`CAMP_DATA_UPDATED`, `INTAKE_COMPLETED`, `RECORD_APPROVED`) with **zero patient health information or student names**.
   - Receiving clients refresh their camp dashboards over authenticated HTTPS.

---

### 3. Duplicate Prevention Mechanism

The database enforces duplicate prevention at the relational constraint level:
- **Same student, same camp:** The compound unique constraint `uq_screening_event_student_camp UNIQUE (camp_id, student_id)` immediately aborts a second registration attempt with a PostgreSQL `UniqueViolation` (`SQLSTATE 23505`). The Flask backend catches this error and returns `HTTP 409 Conflict`.
- **Same student, different camp:** Because the uniqueness constraint is scoped to `(camp_id, student_id)`, the same student can participate in any future camp session. A new `screening_events` record is created, preserving the child's longitudinal clinical history across camps.

---

### 4. Two Application Roles & Tenant Isolation RLS

#### Exactly Two Application Roles
1. `community_admin`: Clinical directors, lead medical officers, and team administrators.
   - Can create and modify camps.
   - Can generate staff onboarding invites.
   - Can review, approve, and sign off on clinical records.
2. `worker`: Intake field personnel, nurses, and scanner operators.
   - Can submit intake scans, record student vitals, and update personal details.
   - Cannot create camps, issue invites, or approve clinical records.
*(Existing `doctor` records in the database have their clinical review permissions preserved via role mapping).*

#### Bulletproof Multi-Tenant Row Level Security (RLS)
- Helper functions `public.current_community_id()` and `public.current_user_role()` safely read tenant identity from transaction-scoped variables (`app.community_id`) or verified JWT claims (`request.jwt.claims`).
- Helper functions are declared as `STABLE LANGUAGE sql` without `SECURITY DEFINER` to eliminate privilege escalation risks.
- Every tenant table enforces `USING (community_id = public.current_community_id())` and `WITH CHECK (community_id = public.current_community_id())`.
- Background Flask backend processes connect using the Supabase `service_role` key, which is granted bypass policies (`FOR ALL TO service_role USING (true)`).

---

### 5. Compatibility Decisions Preserved

- **No Premature Views or Triggers:** In accordance with Task 3 instructions, the legacy `records` table is created as a concrete physical table. We have **not** created a compatibility view or `INSTEAD OF` trigger in this initial foundation schema, avoiding any unvalidated routing overhead until explicit testing begins.
- **Pre-existing Application IDs:** All primary keys remain `TEXT` (`comm_*`, `doc_*`, `camp_*`, `rec_*`, `file_*`, `stu_*`, `sevt_*`).
- **Adult Functionality:** The 67-column `adult_records` table is completely decoupled from paediatric school forms.
- **AI Pipelines:** 100% column parity with Claude 3.5 Haiku/Sonnet JSON payloads. Gemini and Groq integrations remain completely undisturbed.
