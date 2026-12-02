-- Run as a database object owner with role administration rights, after migration.
-- Role groups have no passwords and cannot log in. Use deployment-managed login roles.
BEGIN;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mde8b_runtime') THEN
        CREATE ROLE mde8b_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mde8b_document_reader') THEN
        CREATE ROLE mde8b_document_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname IN ('mde8b_runtime', 'mde8b_document_reader')
          AND (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls)
    ) OR EXISTS (
        SELECT 1 FROM pg_auth_members m JOIN pg_roles member ON member.oid = m.member
        WHERE member.rolname IN ('mde8b_runtime', 'mde8b_document_reader')
    ) OR EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner
        WHERE r.rolname IN ('mde8b_runtime', 'mde8b_document_reader')
    ) OR EXISTS (
        SELECT 1 FROM pg_namespace n JOIN pg_roles r ON r.oid = n.nspowner
        WHERE r.rolname IN ('mde8b_runtime', 'mde8b_document_reader')
    ) THEN
        RAISE EXCEPTION 'Database service role has unexpected authority';
    END IF;
END $$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC, mde8b_runtime, mde8b_document_reader;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, mde8b_runtime, mde8b_document_reader;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, mde8b_runtime, mde8b_document_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO mde8b_runtime, mde8b_document_reader;
GRANT SELECT ON public.workspace_snapshots, public.reference_files,
    public.security_organizations, public.security_case_organizations,
    public.security_case_grants, public.security_staff_organizations,
    public.security_va_organization_scopes, public.security_claimant_bindings,
    public.security_examiner_bindings TO mde8b_runtime;

-- The reader receives document columns only when its transaction explicitly
-- supplies a matching actor, case and organization. The role cannot read grants
-- directly or change rows. Runtime maintains the existing scoped application reads.
CREATE OR REPLACE FUNCTION public.mde8b_document_scope(row_esr text, row_org text)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
SELECT row_esr = NULLIF(current_setting('mde.esr', true), '')
   AND row_org = NULLIF(current_setting('mde.organization', true), '')
   AND EXISTS (
       SELECT 1 FROM public.security_case_grants g
       JOIN public.security_case_organizations c
         ON c.esr_id=g.esr_id AND c.organization_id=g.organization_id
       JOIN public.security_staff_organizations m
         ON m.account_id=g.account_id AND m.organization_id=g.organization_id
       JOIN public.security_organizations o ON o.organization_id=g.organization_id
       WHERE g.esr_id=row_esr AND g.organization_id=row_org
         AND g.account_id=NULLIF(current_setting('mde.actor', true), '')
         AND g.active=1 AND m.active=1 AND o.active=1
   );
$$;
REVOKE ALL ON FUNCTION public.mde8b_document_scope(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.mde8b_document_scope(text, text) TO mde8b_document_reader;
DROP POLICY IF EXISTS mde8b_evidence_select ON public.security_document_originals;
DROP POLICY IF EXISTS mde8b_evidence_boundary ON public.security_document_originals;
CREATE POLICY mde8b_evidence_select ON public.security_document_originals
    FOR SELECT TO mde8b_document_reader
    USING (public.mde8b_document_scope(esr_id, organization_id));
CREATE POLICY mde8b_evidence_boundary ON public.security_document_originals
    AS RESTRICTIVE FOR SELECT TO mde8b_document_reader
    USING (public.mde8b_document_scope(esr_id, organization_id));
GRANT SELECT ON public.security_document_originals TO mde8b_document_reader;
ALTER TABLE public.security_document_originals ENABLE ROW LEVEL SECURITY;
COMMIT;
