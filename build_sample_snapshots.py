"""
Generate a small sample of prefight_matchup_snapshots to validate the pipeline.

Picks ~20 well-known recent fights, builds leakage-safe pre-fight features
for each, and writes them to the prefight_matchup_snapshots table.

Prints one snapshot in full for manual validation.
"""

import os
import json
import psycopg2
import psycopg2.extras
from datetime import date
from dotenv import load_dotenv

from prefight import build_snapshot, print_snapshot

load_dotenv()


SCHEMA = """
DROP TABLE IF EXISTS prefight_matchup_snapshots CASCADE;

CREATE TABLE prefight_matchup_snapshots (
    id                      SERIAL PRIMARY KEY,
    fight_id                INTEGER NOT NULL REFERENCES fights(id) UNIQUE,
    event_date              DATE NOT NULL,
    fighter_a_id            INTEGER NOT NULL REFERENCES fighters(id),
    fighter_b_id            INTEGER NOT NULL REFERENCES fighters(id),
    winner_id               INTEGER REFERENCES fighters(id),
    weightclass             TEXT,
    is_title_fight          BOOLEAN,
    a_features              JSONB,
    b_features              JSONB,
    diff_features           JSONB,
    interaction_features    JSONB,
    generated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_pms_event_date ON prefight_matchup_snapshots (event_date);
"""


# Sample: take recent UFC fights from 2024-2025 where both fighters
# have enough prior UFC history for the leakage-safe features to be meaningful.
SAMPLE_QUERY = """
WITH prior_counts AS (
    SELECT
        f.id AS fight_id,
        e.event_date,
        f.fighter_1_id,
        f.fighter_2_id,
        f.winner_id,
        (
            SELECT COUNT(*) FROM fighter_fight_totals fft
            WHERE fft.fighter_id = f.fighter_1_id
              AND fft.event_date < e.event_date
        ) AS a_prior,
        (
            SELECT COUNT(*) FROM fighter_fight_totals fft
            WHERE fft.fighter_id = f.fighter_2_id
              AND fft.event_date < e.event_date
        ) AS b_prior
    FROM fights f
    JOIN events e ON e.id = f.event_id
    WHERE e.event_date >= '2024-01-01'
      AND f.winner_id IS NOT NULL
)
SELECT fight_id, event_date, fighter_1_id, fighter_2_id, winner_id,
       a_prior, b_prior
FROM prior_counts
WHERE a_prior >= 5 AND b_prior >= 5
ORDER BY event_date DESC
LIMIT 20
"""


def main():
    conn = psycopg2.connect(os.getenv("DATABASE_URL"))
    conn.autocommit = False
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    try:
        print("Creating prefight_matchup_snapshots schema...")
        cur.execute(SCHEMA)
        conn.commit()

        print("\nSelecting sample fights (both fighters have 5+ prior UFC fights)...")
        cur.execute(SAMPLE_QUERY)
        sample = cur.fetchall()
        print(f"  Picked {len(sample)} fights")

        print("\nBuilding snapshots (leakage-safe, event_date < target_date)...")
        snapshots = []
        for row in sample:
            snap = build_snapshot(cur, row["fight_id"])
            snapshots.append(snap)

        print(f"  Built {len(snapshots)} snapshots")

        print("\nInserting snapshots...")
        for snap in snapshots:
            cur.execute("""
                INSERT INTO prefight_matchup_snapshots (
                    fight_id, event_date, fighter_a_id, fighter_b_id,
                    winner_id, weightclass, is_title_fight,
                    a_features, b_features, diff_features, interaction_features
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                snap["fight_id"],
                snap["event_date"],
                snap["fighter_a_id"],
                snap["fighter_b_id"],
                snap["winner_id"],
                snap["weightclass"],
                snap["is_title_fight"],
                json.dumps(snap["a_features"], default=float),
                json.dumps(snap["b_features"], default=float),
                json.dumps(snap["diff_features"], default=float),
                json.dumps(snap["interaction_features"], default=float),
            ))
        conn.commit()

        print(f"  Inserted {len(snapshots)} rows\n")

        # Manual validation — print first snapshot in full
        print("=" * 70)
        print("MANUAL VALIDATION — first snapshot in full")
        print("=" * 70)

        snap = snapshots[0]
        cur.execute("""
            SELECT first_name || ' ' || last_name AS name, id
            FROM fighters
            WHERE id IN (%s, %s)
        """, (snap["fighter_a_id"], snap["fighter_b_id"]))
        names = {r["id"]: r["name"] for r in cur.fetchall()}
        a_name = names.get(snap["fighter_a_id"], "A")
        b_name = names.get(snap["fighter_b_id"], "B")

        print_snapshot(snap, a_name, b_name)

        # Also print a quick table of all sampled fights with result
        print("\n" + "=" * 70)
        print("ALL SAMPLED FIGHTS")
        print("=" * 70)
        print(f"{'Date':12} {'Matchup':50} {'Winner':20}")
        for snap in snapshots:
            cur.execute("""
                SELECT first_name || ' ' || last_name AS name, id
                FROM fighters
                WHERE id IN (%s, %s)
            """, (snap["fighter_a_id"], snap["fighter_b_id"]))
            nm = {r["id"]: r["name"] for r in cur.fetchall()}
            a = nm.get(snap["fighter_a_id"], "?")
            b = nm.get(snap["fighter_b_id"], "?")
            w = nm.get(snap["winner_id"], "—")
            print(f"{str(snap['event_date']):12} {a[:22] + ' vs ' + b[:22]:50} {w[:20]:20}")

        print("\n✓ Pipeline validated end-to-end")

    except Exception as e:
        conn.rollback()
        print(f"\nERROR: {e}")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
