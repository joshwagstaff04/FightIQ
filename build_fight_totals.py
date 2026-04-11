"""
Build the fighter_fight_totals table.

One row per fighter per fight (two rows per fight total).
Each row has the fighter's own summed stats + the opponent's stats absorbed.

Source:  fight_stats + fights + events
Target:  fighter_fight_totals

Leakage-safe for training when filtered by event_date < target_fight_date.
See docs/schema.md for full column spec.
"""

import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()


SCHEMA = """
DROP TABLE IF EXISTS fighter_fight_totals CASCADE;

CREATE TABLE fighter_fight_totals (
    id                          SERIAL PRIMARY KEY,
    fight_id                    INTEGER NOT NULL REFERENCES fights(id),
    fighter_id                  INTEGER NOT NULL REFERENCES fighters(id),
    opponent_id                 INTEGER NOT NULL REFERENCES fighters(id),
    event_id                    INTEGER NOT NULL REFERENCES events(id),
    event_date                  DATE NOT NULL,
    is_winner                   BOOLEAN,
    method                      TEXT,
    rounds_completed            INTEGER,
    fight_duration_sec          INTEGER,
    weightclass                 TEXT,
    is_title_fight              BOOLEAN,

    -- Own stats (summed across all rounds of this fight)
    sig_str_landed              INTEGER,
    sig_str_attempted           INTEGER,
    total_str_landed            INTEGER,
    total_str_attempted         INTEGER,
    td_landed                   INTEGER,
    td_attempted                INTEGER,
    ctrl_time_sec               INTEGER,
    sub_attempts                INTEGER,
    knockdowns                  INTEGER,
    reversals                   INTEGER,
    head_landed                 INTEGER,
    head_attempted              INTEGER,
    body_landed                 INTEGER,
    body_attempted              INTEGER,
    leg_landed                  INTEGER,
    leg_attempted               INTEGER,
    distance_landed             INTEGER,
    distance_attempted          INTEGER,
    clinch_landed               INTEGER,
    clinch_attempted            INTEGER,
    ground_landed               INTEGER,
    ground_attempted            INTEGER,

    -- Absorbed stats (opponent's own stats against this fighter)
    sig_str_absorbed            INTEGER,
    sig_str_absorbed_attempted  INTEGER,
    td_absorbed                 INTEGER,
    td_absorbed_attempted       INTEGER,
    ctrl_time_absorbed_sec      INTEGER,
    knockdowns_absorbed         INTEGER,
    sub_attempts_absorbed       INTEGER,

    UNIQUE (fight_id, fighter_id)
);

CREATE INDEX idx_fft_fighter_date
    ON fighter_fight_totals (fighter_id, event_date DESC);

CREATE INDEX idx_fft_fight
    ON fighter_fight_totals (fight_id);
"""


BUILD_QUERY = """
INSERT INTO fighter_fight_totals (
    fight_id, fighter_id, opponent_id, event_id, event_date,
    is_winner, method, rounds_completed, fight_duration_sec, weightclass, is_title_fight,
    sig_str_landed, sig_str_attempted,
    total_str_landed, total_str_attempted,
    td_landed, td_attempted,
    ctrl_time_sec, sub_attempts, knockdowns, reversals,
    head_landed, head_attempted,
    body_landed, body_attempted,
    leg_landed, leg_attempted,
    distance_landed, distance_attempted,
    clinch_landed, clinch_attempted,
    ground_landed, ground_attempted,
    sig_str_absorbed, sig_str_absorbed_attempted,
    td_absorbed, td_absorbed_attempted,
    ctrl_time_absorbed_sec, knockdowns_absorbed, sub_attempts_absorbed
)
WITH fight_sums AS (
    -- Sum per-round rows into per-fight totals per fighter
    SELECT
        fs.fight_id,
        fs.fighter_id,
        COALESCE(SUM(fs.sig_str_landed), 0)        AS sig_str_landed,
        COALESCE(SUM(fs.sig_str_attempted), 0)     AS sig_str_attempted,
        COALESCE(SUM(fs.total_str_landed), 0)      AS total_str_landed,
        COALESCE(SUM(fs.total_str_attempted), 0)   AS total_str_attempted,
        COALESCE(SUM(fs.td_landed), 0)             AS td_landed,
        COALESCE(SUM(fs.td_attempted), 0)          AS td_attempted,
        COALESCE(SUM(fs.ctrl_time_sec), 0)         AS ctrl_time_sec,
        COALESCE(SUM(fs.sub_attempts), 0)          AS sub_attempts,
        COALESCE(SUM(fs.knockdowns), 0)            AS knockdowns,
        COALESCE(SUM(fs.reversals), 0)             AS reversals,
        COALESCE(SUM(fs.head_landed), 0)           AS head_landed,
        COALESCE(SUM(fs.head_attempted), 0)        AS head_attempted,
        COALESCE(SUM(fs.body_landed), 0)           AS body_landed,
        COALESCE(SUM(fs.body_attempted), 0)        AS body_attempted,
        COALESCE(SUM(fs.leg_landed), 0)            AS leg_landed,
        COALESCE(SUM(fs.leg_attempted), 0)         AS leg_attempted,
        COALESCE(SUM(fs.distance_landed), 0)       AS distance_landed,
        COALESCE(SUM(fs.distance_attempted), 0)    AS distance_attempted,
        COALESCE(SUM(fs.clinch_landed), 0)         AS clinch_landed,
        COALESCE(SUM(fs.clinch_attempted), 0)      AS clinch_attempted,
        COALESCE(SUM(fs.ground_landed), 0)         AS ground_landed,
        COALESCE(SUM(fs.ground_attempted), 0)      AS ground_attempted
    FROM fight_stats fs
    GROUP BY fs.fight_id, fs.fighter_id
),
fight_meta AS (
    -- Fight metadata + exact duration from round + time
    SELECT
        f.id                    AS fight_id,
        f.fighter_1_id,
        f.fighter_2_id,
        f.winner_id,
        f.event_id,
        e.event_date,
        f.method,
        f.round                 AS rounds_completed,
        -- Duration: (round - 1) * 300 seconds + final-round time in seconds
        -- time is stored as 'mm:ss', parse with SPLIT_PART
        (
            (f.round - 1) * 300
            + SPLIT_PART(f.time, ':', 1)::int * 60
            + SPLIT_PART(f.time, ':', 2)::int
        )                       AS fight_duration_sec,
        -- Strip ' Bout' suffix for cleaner weightclass
        TRIM(REGEXP_REPLACE(f.weightclass, 'Bout$', '')) AS weightclass,
        f.is_title_fight
    FROM fights f
    JOIN events e ON e.id = f.event_id
    WHERE f.round IS NOT NULL
      AND f.time IS NOT NULL
      AND f.time ~ '^\\d+:\\d+$'
)
SELECT
    fm.fight_id,
    fs_self.fighter_id,
    CASE
        WHEN fs_self.fighter_id = fm.fighter_1_id THEN fm.fighter_2_id
        ELSE fm.fighter_1_id
    END                                     AS opponent_id,
    fm.event_id,
    fm.event_date,
    (fm.winner_id IS NOT NULL AND fm.winner_id = fs_self.fighter_id) AS is_winner,
    fm.method,
    fm.rounds_completed,
    fm.fight_duration_sec,
    fm.weightclass,
    fm.is_title_fight,

    fs_self.sig_str_landed,      fs_self.sig_str_attempted,
    fs_self.total_str_landed,    fs_self.total_str_attempted,
    fs_self.td_landed,           fs_self.td_attempted,
    fs_self.ctrl_time_sec,       fs_self.sub_attempts,
    fs_self.knockdowns,          fs_self.reversals,
    fs_self.head_landed,         fs_self.head_attempted,
    fs_self.body_landed,         fs_self.body_attempted,
    fs_self.leg_landed,          fs_self.leg_attempted,
    fs_self.distance_landed,     fs_self.distance_attempted,
    fs_self.clinch_landed,       fs_self.clinch_attempted,
    fs_self.ground_landed,       fs_self.ground_attempted,

    fs_opp.sig_str_landed        AS sig_str_absorbed,
    fs_opp.sig_str_attempted     AS sig_str_absorbed_attempted,
    fs_opp.td_landed             AS td_absorbed,
    fs_opp.td_attempted          AS td_absorbed_attempted,
    fs_opp.ctrl_time_sec         AS ctrl_time_absorbed_sec,
    fs_opp.knockdowns            AS knockdowns_absorbed,
    fs_opp.sub_attempts          AS sub_attempts_absorbed

FROM fight_meta fm
JOIN fight_sums fs_self ON fs_self.fight_id = fm.fight_id
JOIN fight_sums fs_opp
    ON fs_opp.fight_id = fm.fight_id
   AND fs_opp.fighter_id <> fs_self.fighter_id
WHERE fs_self.fighter_id IN (fm.fighter_1_id, fm.fighter_2_id)
"""


VALIDATION_QUERIES = {
    "total_rows": "SELECT COUNT(*) FROM fighter_fight_totals",
    "distinct_fights": "SELECT COUNT(DISTINCT fight_id) FROM fighter_fight_totals",
    "distinct_fighters": "SELECT COUNT(DISTINCT fighter_id) FROM fighter_fight_totals",
    "two_rows_per_fight_ok": """
        SELECT COUNT(*) FROM (
            SELECT fight_id, COUNT(*) AS n
            FROM fighter_fight_totals
            GROUP BY fight_id
            HAVING COUNT(*) <> 2
        ) bad
    """,
    "non_null_duration": """
        SELECT COUNT(*) FROM fighter_fight_totals
        WHERE fight_duration_sec IS NULL OR fight_duration_sec <= 0
    """,
    "sample_islam": """
        SELECT fight_id, event_date, is_winner, method,
               rounds_completed, fight_duration_sec,
               sig_str_landed, sig_str_absorbed,
               td_landed, td_absorbed, ctrl_time_sec
        FROM fighter_fight_totals fft
        JOIN fighters f ON f.id = fft.fighter_id
        WHERE f.first_name = 'Islam' AND f.last_name = 'Makhachev'
        ORDER BY event_date DESC
        LIMIT 5
    """,
}


def main():
    print("Connecting to database...")
    conn = psycopg2.connect(os.getenv("DATABASE_URL"))
    conn.autocommit = False
    cur = conn.cursor()

    try:
        print("Creating fighter_fight_totals schema...")
        cur.execute(SCHEMA)
        conn.commit()

        print("Building fighter_fight_totals from fight_stats + fights...")
        cur.execute(BUILD_QUERY)
        conn.commit()

        print("\n=== Validation ===")
        for label, q in VALIDATION_QUERIES.items():
            cur.execute(q)
            if label == "sample_islam":
                rows = cur.fetchall()
                print(f"\n{label}:")
                print("  fight_id | date       | W | method           | rnds | sec  | ss_l | ss_abs | td_l | td_abs | ctrl")
                for r in rows:
                    print(f"  {r[0]:8} | {r[1]} | {'Y' if r[2] else 'N'} | {str(r[3])[:16]:16} | {r[4]:4} | {r[5]:4} | {r[6]:4} | {r[7]:6} | {r[8]:4} | {r[9]:6} | {r[10]}")
            else:
                val = cur.fetchone()[0]
                print(f"  {label}: {val}")

        print("\n✓ fighter_fight_totals built successfully")

    except Exception as e:
        conn.rollback()
        print(f"\nERROR: {e}")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
