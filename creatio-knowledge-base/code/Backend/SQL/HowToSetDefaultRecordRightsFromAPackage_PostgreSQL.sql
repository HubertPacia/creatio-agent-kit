-- Set the default record rules of an object from a package: a package SQL script that rewrites the object's rows in SysEntitySchemaRecordDefRight (PostgreSQL).
--
-- Use when:
--   - Every site the package installs on must apply the same "records created by role A get rights for role B" rules
--     to an object. The table cannot be data-bound.
--
-- How it works (verified on 8.3.4, P-3.20):
--   - One row per (author, grantee, operation): Operation 0 read, 1 edit, 2 delete; RightLevel 1 granted, 2 granted
--     with the right to delegate. An operation not granted has no row. The rules add up; Position only orders the
--     designer.
--   - The script deletes all rules of the object and inserts the list: a rule taken out of the list is gone.
--   - The rules act when a record is inserted; existing records keep their rights (`clio apply-default-record-rights`
--     per site, destructive). Nothing happens unless the object's AdministratedByRecords is on; turning it on for an
--     object with records leaves them without rights rows (P-3.17).
--   - Per-record rights (Sys<Object>Right) are never written by SQL (P-3.12).
--   - One statement: the DELETE and the INSERT share one snapshot and run in no fixed order, so the pattern needs a
--     table with no unique key besides Id (true here). On a table with one it can fail with a duplicate key.
--
-- Customize:
--   - '5d2a1c3e-...0001' (twice) -> the UId of the object's root schema; '...0202' is a project role (a binding).
--   - The VALUES -> one row per rule, a comment with the role names. On a stock object read its rules first and
--     keep the stock ones (portal, SSP) in the list.
--
-- Install as: `sqlscripts.py new UsrData UsrOrderRecordDefRights_PostgreSql --file this.sql --engine postgresql
--   --install after-data`. One script per object. Reruns when the body changes; the result is the same every time.
-- Read back: `clio get-object-rights --entity-schema-name UsrOrder -e <env>` (record permissions).

WITH rule (author_id, grantee_id, operation, right_level, pos) AS (VALUES
    ('a29a3ba5-4b0d-de11-9a51-005056c00008'::uuid, 'a29a3ba5-4b0d-de11-9a51-005056c00008'::uuid, 0, 1, 0),  -- All employees -> All employees read
    ('a29a3ba5-4b0d-de11-9a51-005056c00008', 'a29a3ba5-4b0d-de11-9a51-005056c00008', 1, 1, 1),              -- All employees -> All employees edit
    ('a29a3ba5-4b0d-de11-9a51-005056c00008', '5d2a1c3e-0000-4000-8000-000000000202', 0, 1, 2),              -- All employees -> Sales managers read
    ('a29a3ba5-4b0d-de11-9a51-005056c00008', '5d2a1c3e-0000-4000-8000-000000000202', 1, 1, 3),              -- All employees -> Sales managers edit
    ('a29a3ba5-4b0d-de11-9a51-005056c00008', '5d2a1c3e-0000-4000-8000-000000000202', 2, 1, 4)               -- All employees -> Sales managers delete
), cleared AS (
    DELETE FROM "SysEntitySchemaRecordDefRight"
    WHERE "SubjectSchemaUId" = '5d2a1c3e-0000-4000-8000-000000000001'
)
INSERT INTO "SysEntitySchemaRecordDefRight" ("SubjectSchemaUId", "AuthorSysAdminUnitId", "GranteeSysAdminUnitId", "Operation", "RightLevel", "Position")
SELECT '5d2a1c3e-0000-4000-8000-000000000001', author_id, grantee_id, operation, right_level, pos
FROM rule;
