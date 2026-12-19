-- Runs once, when the PostgreSQL volume is created. The schemas are also created by the first
-- Django migration; creating them here lets default privileges for the jobs role attach early.
CREATE SCHEMA IF NOT EXISTS control;
CREATE SCHEMA IF NOT EXISTS landing;
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS rejects;
CREATE SCHEMA IF NOT EXISTS loaded;
