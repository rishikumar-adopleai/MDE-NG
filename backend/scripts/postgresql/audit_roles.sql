-- Apply to the approved disposable database after Alembic 0006.
-- Exercise the accounts as separate logins before approving deployment grants.
BEGIN;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='mde_audit_writer') THEN
        CREATE ROLE mde_audit_writer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='mde_audit_investigator') THEN
        CREATE ROLE mde_audit_investigator NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname IN ('mde_audit_writer', 'mde_audit_investigator')
        AND (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls)
    ) OR EXISTS (
        SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
        WHERE r.rolname IN ('mde_audit_writer', 'mde_audit_investigator')
    ) OR EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner
        WHERE r.rolname IN ('mde_audit_writer', 'mde_audit_investigator')
    ) THEN
        RAISE EXCEPTION 'Audit database role has unexpected authority';
    END IF;
END $$;
REVOKE ALL ON public.audit_chain_entries, public.audit_chain_head
    FROM PUBLIC, mde_audit_writer, mde_audit_investigator;
REVOKE CREATE ON SCHEMA public FROM mde_audit_writer, mde_audit_investigator;
GRANT USAGE ON SCHEMA public TO mde_audit_writer, mde_audit_investigator;
GRANT INSERT, SELECT ON public.audit_chain_entries TO mde_audit_writer;
GRANT SELECT, UPDATE (sequence, digest) ON public.audit_chain_head TO mde_audit_writer;
GRANT SELECT ON public.audit_chain_entries, public.audit_chain_head TO mde_audit_investigator;
COMMIT;
