# Database migrations

When changing the database schema, apply the required Alembic migrations yourself
as part of the task and verify that the database reaches the expected revision.
Do not leave running migrations as a manual step for the user.

For this workspace's local MySQL database, load `instance/mysql.env` before
running `.venv/bin/alembic upgrade head`. Keep credentials out of tool output.
If migration execution fails, investigate and resolve the failure where possible;
report any remaining blocker accurately.
