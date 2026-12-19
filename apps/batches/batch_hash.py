"""The batch hash: one SHA-256 over the households staged for a batch, and the people in them.

It is computed when the jobs engine reports TRANSFORMED (what the checks produced) and computed again when a person
decides and when the load starts (what is about to be sent). If they differ, the stored households are not the ones
that were checked, and the batch cannot be approved or sent.

Each household contributes its serial, member count and content hash; each person contributes the row number,
household serial, content hash and the record (jsonb's canonical text: keys sorted, one form per value). PostgreSQL
hashes the rows in fixed chunks, in a fixed order (households by serial in byte order, people by row number), and
returns one digest per chunk; the batch hash is the SHA-256 of those digests. Memory stays flat (one chunk at a time
in the database, a few digests here), and a million rows take seconds, inside one request.

These are read-only queries on the staging tables (the schema itself comes only from migrations).
"""

import hashlib

from django.conf import settings
from django.db import connection

_HOUSEHOLDS = """
SELECT (rn - 1) / %(chunk)s AS c, count(*),
       encode(sha256(convert_to(string_agg('H|' || serial || '|' || member_count || '|' || content_hash, E'\\n'
                                           ORDER BY serial COLLATE "C"), 'UTF8')), 'hex')
FROM (SELECT serial, member_count, content_hash, row_number() OVER (ORDER BY serial COLLATE "C") AS rn
      FROM staging.household WHERE batch_id = %(batch)s) h
GROUP BY 1 ORDER BY 1
"""

_MEMBERS = """
SELECT row_no / %(chunk)s AS c, count(*),
       encode(sha256(convert_to(string_agg('M|' || row_no || '|' || serial || '|' || content_hash || '|' || record::text,
                                           E'\\n' ORDER BY row_no), 'UTF8')), 'hex')
FROM staging.member WHERE batch_id = %(batch)s
GROUP BY 1 ORDER BY 1
"""


CHUNK_KEY = "batch_hash_chunk_rows"  # in Batch.stage_counts: the chunk size the stored hash was computed with


def chunk_rows_for(batch) -> int:
    """The chunk size to recompute a batch's stored hash with: the one saved at TRANSFORMED, so changing the setting
    never blocks a batch already waiting for approval."""
    return int((batch.stage_counts or {}).get(CHUNK_KEY) or settings.BATCH_HASH_CHUNK_ROWS)


def compute(batch_id, chunk_rows: int | None = None) -> tuple[str, int]:
    """Returns (hash, staged household count). An empty batch hashes to "" so it can never match a stored hash."""
    params = {"batch": str(batch_id), "chunk": int(chunk_rows or settings.BATCH_HASH_CHUNK_ROWS)}
    with connection.cursor() as cur:
        cur.execute(_HOUSEHOLDS, params)
        households = cur.fetchall()
        if not households:
            return "", 0
        cur.execute(_MEMBERS, params)
        members = cur.fetchall()
    digest = hashlib.sha256()
    for kind, rows in (("H", households), ("M", members)):
        for chunk, n, d in rows:
            digest.update(f"{kind}|{chunk}|{n}|{d}\n".encode())
    return digest.hexdigest(), sum(n for _, n, _ in households)
