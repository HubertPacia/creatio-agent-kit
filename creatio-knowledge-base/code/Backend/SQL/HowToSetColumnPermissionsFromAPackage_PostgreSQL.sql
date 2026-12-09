-- Set column permissions of an object from a package: a package SQL script that rewrites the rows of the listed columns in SysEntitySchemaColumnRight (PostgreSQL).
--
-- Use when:
--   - Every site the package installs on must have the same column rules for an object ("only Credit management
--     edits the credit limit"). The table cannot be data-bound and clio has no command that writes it.
--
-- How it works (verified on 8.3.4, P-3.19):
--   - One row per (column, role): RightLevel 0 denied, 1 read, 2 read and edit; Position is the priority within the
--     column, 0 the highest. Specific roles first, the catch-all (All employees) last.
--   - An open column is one row: All employees, 2, 0. The platform writes it for every column when the object is
--     installed with AdministratedByColumns on, and for a column added later. A column with no row is not open.
--   - The script deletes the rows of the columns it lists and inserts their rules; other columns keep their rows.
--     To lift a restriction, keep the column with the single open row (UsrOldNotes below).
--   - The rows do nothing unless the object's AdministratedByColumns is on (`objects.py set ... --on admin-columns`).
--   - One statement: the DELETE and the INSERT share one snapshot and run in no fixed order, so the pattern needs a
--     table with no unique key besides Id (true here). On a table with one it can fail with a duplicate key.
--
-- Customize:
--   - '25d7c1ab-...' (twice) -> the UId of the object's root schema (Account here).
--   - The VALUES -> one row per (column UId, role Id, RightLevel, Position), a comment with the names. Column UIds
--     from the package's metadata.json or the kit's stock_columns_<version>.json; roles that ship as bindings.
--   - A listed stock column may carry a stock row of another role (All external users): list it too, or it is gone.
--
-- Install as: `sqlscripts.py new UsrData UsrAccountColumnRights_PostgreSql --file this.sql --engine postgresql
--   --install after-data`. One script per object. Reruns when the body changes; the result is the same every time.
-- Read back: SELECT "SubjectColumnUId", "SysAdminUnitId", "RightLevel", "Position" FROM "SysEntitySchemaColumnRight"
--   WHERE "SubjectSchemaUId" = '<object>' ORDER BY 1, 4;  -- a wrong GUID is not refused, it only adds dead rows

WITH rule (column_uid, role_id, right_level, pos) AS (VALUES
    ('5d2a1c3e-0000-4000-8000-000000000101'::uuid, '5d2a1c3e-0000-4000-8000-000000000201'::uuid, 2, 0),  -- UsrCreditLimit: Credit management edit
    ('5d2a1c3e-0000-4000-8000-000000000101', 'a29a3ba5-4b0d-de11-9a51-005056c00008', 1, 1),              -- UsrCreditLimit: All employees read
    ('5d2a1c3e-0000-4000-8000-000000000102', '5d2a1c3e-0000-4000-8000-000000000201', 1, 0),              -- UsrRiskScore: Credit management read
    ('5d2a1c3e-0000-4000-8000-000000000102', 'a29a3ba5-4b0d-de11-9a51-005056c00008', 0, 1),              -- UsrRiskScore: All employees denied
    ('5d2a1c3e-0000-4000-8000-000000000103', 'a29a3ba5-4b0d-de11-9a51-005056c00008', 2, 0)               -- UsrOldNotes: open again
), cleared AS (
    DELETE FROM "SysEntitySchemaColumnRight"
    WHERE "SubjectSchemaUId" = '25d7c1ab-1de0-4501-b402-02e0e5a72d6e'
      AND "SubjectColumnUId" IN (SELECT column_uid FROM rule)
)
INSERT INTO "SysEntitySchemaColumnRight" ("SubjectSchemaUId", "SubjectColumnUId", "SysAdminUnitId", "RightLevel", "Position")
SELECT '25d7c1ab-1de0-4501-b402-02e0e5a72d6e', column_uid, role_id, right_level, pos
FROM rule;
