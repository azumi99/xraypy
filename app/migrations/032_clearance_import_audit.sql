CREATE TABLE cv.clearance_import_log (
    id TEXT PRIMARY KEY,
    warehouse TEXT NOT NULL CHECK (warehouse IN ('cas', 'bgd')),
    uploader_email TEXT NOT NULL,
    uploader_role TEXT NOT NULL,
    pjt_code TEXT,
    filename TEXT NOT NULL,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    uploaded_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('saved', 'rejected')),
    error TEXT,
    inserted INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    unchanged INTEGER NOT NULL,
    duplicates INTEGER NOT NULL
);

CREATE TABLE cv.clearance_import_log_row (
    import_id TEXT NOT NULL REFERENCES cv.clearance_import_log(id),
    row_number INTEGER NOT NULL,
    mawb TEXT NOT NULL,
    hawb TEXT NOT NULL,
    pjt_code TEXT,
    action TEXT NOT NULL CHECK (action IN ('inserted', 'updated', 'unchanged', 'duplicate', 'rejected')),
    before_data TEXT,
    after_data TEXT,
    PRIMARY KEY (import_id, row_number)
);

CREATE INDEX clearance_import_log_uploader_idx
    ON cv.clearance_import_log (warehouse, uploader_email, uploaded_at DESC, id DESC);

-- Follow the existing Clearance Type roles, with append-only audit access.
DO $$
DECLARE
    role_grant record;
BEGIN
    FOR role_grant IN
        SELECT DISTINCT acl.grantee, acl.privilege_type
        FROM pg_class AS relation
        CROSS JOIN LATERAL aclexplode(relation.relacl) AS acl
        WHERE relation.oid = 'cv.clearance_type'::regclass
          AND acl.grantee NOT IN (0, relation.relowner)
          AND acl.privilege_type IN ('SELECT', 'INSERT')
    LOOP
        EXECUTE format('GRANT %s ON cv.clearance_import_log, cv.clearance_import_log_row TO %I',
                       role_grant.privilege_type, pg_get_userbyid(role_grant.grantee));
    END LOOP;
END
$$;
