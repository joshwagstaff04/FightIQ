import os
import re
import pandas as pd
import psycopg2
from psycopg2.extras import execute_values
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
DATA_DIR = os.path.join(os.path.dirname(__file__), "ufc_data", "scrape_ufc_stats-main")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_height_cm(val):
    """'5\' 11\"' -> 180.34, '--' -> None"""
    if not val or str(val).strip() in ("--", ""):
        return None
    m = re.match(r"(\d+)'\s*(\d+)\"", str(val))
    if m:
        return round((int(m.group(1)) * 12 + int(m.group(2))) * 2.54, 1)
    return None

def parse_reach_cm(val):
    """'72\"' -> 182.88, '--' -> None"""
    if not val or str(val).strip() in ("--", ""):
        return None
    m = re.match(r"(\d+(?:\.\d+)?)", str(val))
    if m:
        return round(float(m.group(1)) * 2.54, 1)
    return None

def parse_weight_lbs(val):
    """'155 lbs.' -> 155, '--' -> None"""
    if not val or str(val).strip() in ("--", ""):
        return None
    m = re.match(r"(\d+)", str(val))
    return int(m.group(1)) if m else None

def parse_date(val):
    """'Jul 13, 1978' -> '1978-07-13', bad values -> None"""
    if not val or str(val).strip() in ("--", ""):
        return None
    try:
        return pd.to_datetime(val).date()
    except Exception:
        return None

def parse_of(val):
    """'14 of 20' -> (14, 20), '0' or bad -> (int, None)"""
    if not val or str(val).strip() in ("--", ""):
        return None, None
    s = str(val).strip()
    m = re.match(r"(\d+)\s+of\s+(\d+)", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m2 = re.match(r"(\d+)", s)
    if m2:
        return int(m2.group(1)), None
    return None, None

def parse_ctrl_sec(val):
    """'1:13' -> 73, '--' -> None"""
    if not val or str(val).strip() in ("--", ""):
        return None
    m = re.match(r"(\d+):(\d+)", str(val))
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None

def clean(val):
    """Strip whitespace from strings, return None for nullish values."""
    if val is None:
        return None
    s = str(val).strip()
    return s if s and s != "nan" else None

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS fighters (
    id          SERIAL PRIMARY KEY,
    url         TEXT UNIQUE NOT NULL,
    first_name  TEXT,
    last_name   TEXT,
    nickname    TEXT,
    height_cm   NUMERIC,
    weight_lbs  INTEGER,
    reach_cm    NUMERIC,
    stance      TEXT,
    dob         DATE
);

CREATE TABLE IF NOT EXISTS events (
    id          SERIAL PRIMARY KEY,
    url         TEXT UNIQUE NOT NULL,
    name        TEXT NOT NULL,
    event_date  DATE,
    location    TEXT
);

CREATE TABLE IF NOT EXISTS fights (
    id              SERIAL PRIMARY KEY,
    url             TEXT UNIQUE NOT NULL,
    event_id        INTEGER REFERENCES events(id),
    fighter_1_id    INTEGER REFERENCES fighters(id),
    fighter_2_id    INTEGER REFERENCES fighters(id),
    winner_id       INTEGER REFERENCES fighters(id),
    weightclass     TEXT,
    is_title_fight  BOOLEAN DEFAULT FALSE,
    method          TEXT,
    method_detail   TEXT,
    round           INTEGER,
    time            TEXT,
    time_format     TEXT,
    referee         TEXT
);

CREATE TABLE IF NOT EXISTS fight_stats (
    id                      SERIAL PRIMARY KEY,
    fight_id                INTEGER REFERENCES fights(id),
    fighter_id              INTEGER REFERENCES fighters(id),
    round                   INTEGER,
    knockdowns              INTEGER,
    sig_str_landed          INTEGER,
    sig_str_attempted       INTEGER,
    total_str_landed        INTEGER,
    total_str_attempted     INTEGER,
    td_landed               INTEGER,
    td_attempted            INTEGER,
    sub_attempts            INTEGER,
    reversals               INTEGER,
    ctrl_time_sec           INTEGER,
    head_landed             INTEGER,
    head_attempted          INTEGER,
    body_landed             INTEGER,
    body_attempted          INTEGER,
    leg_landed              INTEGER,
    leg_attempted           INTEGER,
    distance_landed         INTEGER,
    distance_attempted      INTEGER,
    clinch_landed           INTEGER,
    clinch_attempted        INTEGER,
    ground_landed           INTEGER,
    ground_attempted        INTEGER
);
"""

# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

def load_fighters(cur):
    print("Loading fighters...")
    details = pd.read_csv(os.path.join(DATA_DIR, "ufc_fighter_details.csv"))
    tott    = pd.read_csv(os.path.join(DATA_DIR, "ufc_fighter_tott.csv"))

    # Normalise URL for joining
    details["URL"] = details["URL"].str.strip()
    tott["URL"]    = tott["URL"].str.strip()

    df = details.merge(tott, on="URL", how="left")

    rows = []
    for _, r in df.iterrows():
        rows.append((
            clean(r["URL"]),
            clean(r["FIRST"]),
            clean(r["LAST"]),
            clean(r.get("NICKNAME")),
            parse_height_cm(r.get("HEIGHT")),
            parse_weight_lbs(r.get("WEIGHT")),
            parse_reach_cm(r.get("REACH")),
            clean(r.get("STANCE")),
            parse_date(r.get("DOB")),
        ))

    execute_values(cur, """
        INSERT INTO fighters (url, first_name, last_name, nickname, height_cm, weight_lbs, reach_cm, stance, dob)
        VALUES %s ON CONFLICT (url) DO NOTHING
    """, rows)
    print(f"  {len(rows)} fighters inserted")


def load_events(cur):
    print("Loading events...")
    df = pd.read_csv(os.path.join(DATA_DIR, "ufc_event_details.csv"))
    df["URL"] = df["URL"].str.strip()

    rows = []
    for _, r in df.iterrows():
        rows.append((
            clean(r["URL"]),
            clean(r["EVENT"]),
            parse_date(r.get("DATE")),
            clean(r.get("LOCATION")),
        ))

    execute_values(cur, """
        INSERT INTO events (url, name, event_date, location)
        VALUES %s ON CONFLICT (url) DO NOTHING
    """, rows)
    print(f"  {len(rows)} events inserted")


def load_fights(cur):
    print("Loading fights...")
    df = pd.read_csv(os.path.join(DATA_DIR, "ufc_fight_results.csv"))
    df["URL"]   = df["URL"].str.strip()
    df["EVENT"] = df["EVENT"].str.strip()

    # Build lookups
    cur.execute("SELECT name, id FROM events")
    event_lookup = {name.strip(): eid for name, eid in cur.fetchall()}

    cur.execute("SELECT first_name || ' ' || last_name, id, url FROM fighters")
    name_lookup = {}
    for full_name, fid, url in cur.fetchall():
        if full_name:
            name_lookup[full_name.strip().lower()] = fid

    def resolve_fighter(name):
        return name_lookup.get(name.strip().lower())

    rows = []
    skipped = 0
    for _, r in df.iterrows():
        bout = clean(r["BOUT"])
        if not bout or " vs. " not in bout:
            skipped += 1
            continue

        parts = bout.split(" vs. ", 1)
        f1_name, f2_name = parts[0].strip(), parts[1].strip()
        f1_id = resolve_fighter(f1_name)
        f2_id = resolve_fighter(f2_name)

        outcome = clean(r["OUTCOME"])
        if outcome == "W/L":
            winner_id = f1_id
        elif outcome == "L/W":
            winner_id = f2_id
        else:
            winner_id = None  # Draw or NC

        weightclass = clean(r.get("WEIGHTCLASS", ""))
        is_title = bool(weightclass and "championship" in weightclass.lower())

        method_raw = clean(r.get("METHOD", ""))
        detail_raw = clean(r.get("DETAILS", ""))

        event_id = event_lookup.get(clean(r["EVENT"]))

        rows.append((
            clean(r["URL"]),
            event_id,
            f1_id,
            f2_id,
            winner_id,
            weightclass,
            is_title,
            method_raw,
            detail_raw,
            r.get("ROUND") if pd.notna(r.get("ROUND")) else None,
            clean(r.get("TIME")),
            clean(r.get("TIME FORMAT")),
            clean(r.get("REFEREE")),
        ))

    execute_values(cur, """
        INSERT INTO fights (url, event_id, fighter_1_id, fighter_2_id, winner_id,
                            weightclass, is_title_fight, method, method_detail,
                            round, time, time_format, referee)
        VALUES %s ON CONFLICT (url) DO NOTHING
    """, rows)
    print(f"  {len(rows)} fights inserted, {skipped} skipped")


def load_fight_stats(cur):
    print("Loading fight stats...")
    df = pd.read_csv(os.path.join(DATA_DIR, "ufc_fight_stats.csv"))
    df["EVENT"] = df["EVENT"].str.strip()
    df["BOUT"]  = df["BOUT"].str.strip()

    # Build fight lookup: (event_name, bout_string) -> fight_id
    cur.execute("""
        SELECT e.name, f.url, f.id,
               fi1.first_name || ' ' || fi1.last_name,
               fi2.first_name || ' ' || fi2.last_name
        FROM fights f
        JOIN events e ON e.id = f.event_id
        JOIN fighters fi1 ON fi1.id = f.fighter_1_id
        JOIN fighters fi2 ON fi2.id = f.fighter_2_id
    """)
    fight_lookup = {}
    for event_name, fight_url, fight_id, f1_name, f2_name in cur.fetchall():
        bout_key = f"{f1_name} vs. {f2_name}".lower()
        fight_lookup[(event_name.strip().lower(), bout_key)] = fight_id

    cur.execute("SELECT first_name || ' ' || last_name, id FROM fighters")
    name_lookup = {name.strip().lower(): fid for name, fid in cur.fetchall() if name}

    rows = []
    skipped = 0
    for _, r in df.iterrows():
        event_key  = clean(r["EVENT"]).lower() if clean(r["EVENT"]) else ""
        bout_raw   = clean(r["BOUT"]) or ""
        bout_key   = bout_raw.lower()
        fighter_name = clean(r["FIGHTER"]) or ""

        fight_id   = fight_lookup.get((event_key, bout_key))
        fighter_id = name_lookup.get(fighter_name.lower())

        if not fight_id or not fighter_id:
            skipped += 1
            continue

        round_num = None
        round_raw = clean(r.get("ROUND", ""))
        if round_raw:
            m = re.search(r"(\d+)", round_raw)
            if m:
                round_num = int(m.group(1))

        def of(col):
            return parse_of(r.get(col))

        sig_l, sig_a       = of("SIG.STR.")
        tot_l, tot_a       = of("TOTAL STR.")
        td_l,  td_a        = of("TD")
        head_l, head_a     = of("HEAD")
        body_l, body_a     = of("BODY")
        leg_l,  leg_a      = of("LEG")
        dist_l, dist_a     = of("DISTANCE")
        clinch_l, clinch_a = of("CLINCH")
        grnd_l, grnd_a     = of("GROUND")

        kd   = parse_of(r.get("KD"))[0]
        suba = parse_of(r.get("SUB.ATT"))[0]
        rev  = parse_of(r.get("REV."))[0]
        ctrl = parse_ctrl_sec(r.get("CTRL"))

        rows.append((
            fight_id, fighter_id, round_num,
            kd,
            sig_l, sig_a,
            tot_l, tot_a,
            td_l, td_a,
            suba, rev, ctrl,
            head_l, head_a,
            body_l, body_a,
            leg_l, leg_a,
            dist_l, dist_a,
            clinch_l, clinch_a,
            grnd_l, grnd_a,
        ))

    execute_values(cur, """
        INSERT INTO fight_stats (
            fight_id, fighter_id, round,
            knockdowns,
            sig_str_landed, sig_str_attempted,
            total_str_landed, total_str_attempted,
            td_landed, td_attempted,
            sub_attempts, reversals, ctrl_time_sec,
            head_landed, head_attempted,
            body_landed, body_attempted,
            leg_landed, leg_attempted,
            distance_landed, distance_attempted,
            clinch_landed, clinch_attempted,
            ground_landed, ground_attempted
        ) VALUES %s
    """, rows)
    print(f"  {len(rows)} stat rows inserted, {skipped} skipped")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print(f"Connecting to database...")
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = False
    cur = conn.cursor()

    try:
        print("Creating schema...")
        cur.execute(SCHEMA)
        conn.commit()

        load_fighters(cur)
        conn.commit()

        load_events(cur)
        conn.commit()

        load_fights(cur)
        conn.commit()

        load_fight_stats(cur)
        conn.commit()

        print("\nDone. All data loaded successfully.")
    except Exception as e:
        conn.rollback()
        print(f"\nERROR: {e}")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
