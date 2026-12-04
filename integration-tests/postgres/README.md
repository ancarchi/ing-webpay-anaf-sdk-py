# Isolated PostgreSQL 18 reference fixtures

The suite provides 35 synthetic PostgreSQL transaction and recovery scenario families. It is not a production migration or universal persistence library.

Install the optional development extra from the repository checkout:

    python -m pip install -e '.[postgres-test]'

For an authorized local run, use a dedicated disposable PostgreSQL 18 database
named sdk_integration_test on an isolated local PostgreSQL instance. Set PGHOST to a single local Unix socket directory, PGUSER, PGDATABASE=sdk_integration_test,
and SDK_TEST_DB_CONFIRM=synthetic-disposable. Use a dedicated role without access
to any production database. The runner drops and recreates synthetic fixtures. It refuses unexpected public relations before reset. This check is defense in depth, not proof of disposability; use a dedicated instance and never share the database with other workloads.
Never point it at a live application database.

    python integration-tests/postgres/run.py

The fixtures use parameterized SQL, separate transactions for each operation,
row locks and post-lock balance reads, conditional state transitions, and exact
replay checks. No real provider credential or external transport is necessary.
Consumer-specific concurrency, schema and recovery acceptance remain the integrator's responsibility.
