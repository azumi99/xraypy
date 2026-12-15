CREATE TABLE cv.xray_machine_catalog (
    warehouse TEXT NOT NULL CHECK (warehouse IN ('cas', 'bgd')),
    machine_id TEXT NOT NULL,
    name TEXT NOT NULL,
    config JSONB NOT NULL CHECK (jsonb_typeof(config) = 'object'),
    PRIMARY KEY (warehouse, machine_id)
);

DO $$
DECLARE
    table_grant record;
BEGIN
    FOR table_grant IN
        SELECT pg_get_userbyid(acl.grantee) AS role_name,
               acl.privilege_type, acl.is_grantable
        FROM pg_class AS relation
        CROSS JOIN LATERAL aclexplode(relation.relacl) AS acl
        WHERE relation.oid = 'cv.xray_device'::regclass
          AND acl.grantee NOT IN (0, relation.relowner)
    LOOP
        EXECUTE format(
            'GRANT %s ON TABLE cv.xray_machine_catalog TO %I%s',
            table_grant.privilege_type,
            table_grant.role_name,
            CASE WHEN table_grant.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END
        );
    END LOOP;
END
$$;
