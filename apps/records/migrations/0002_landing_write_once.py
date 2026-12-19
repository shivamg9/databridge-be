"""Landing rows are write-once: the database refuses any UPDATE of landing.raw_row.
A repeated chunk inserts with ON CONFLICT (batch_id, row_no) DO NOTHING; retention may DELETE."""

from django.db import migrations

SQL = """
CREATE OR REPLACE FUNCTION landing.raw_row_write_once() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'landing.raw_row is write-once';
END $$;

DROP TRIGGER IF EXISTS raw_row_no_update ON landing.raw_row;
CREATE TRIGGER raw_row_no_update BEFORE UPDATE ON landing.raw_row
  FOR EACH ROW EXECUTE FUNCTION landing.raw_row_write_once();
"""

REVERSE = """
DROP TRIGGER IF EXISTS raw_row_no_update ON landing.raw_row;
DROP FUNCTION IF EXISTS landing.raw_row_write_once();
"""


class Migration(migrations.Migration):
    dependencies = [("records", "0001_initial")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
