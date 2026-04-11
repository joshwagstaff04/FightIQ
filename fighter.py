import os
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# SQL — aggregate per-fight totals, then average across career
# ---------------------------------------------------------------------------
# Step 1: sum round-by-round stats into per-fight totals
# Step 2: compute exact fight duration from (rounds completed - 1)*5min + final round time
# Step 3: divide all counting stats by fight duration -> rate stats
# Step 4: average rate stats across all UFC fights -> career profile
# Step 5: surface context flags (last fight outcome/method, ufc_fights count)

FIGHTER_QUERY = """
WITH fight_totals AS (
    -- Sum all round rows into per-fight totals per fighter
    SELECT
        fs.fighter_id,
        fs.fight_id,
        SUM(fs.sig_str_landed)      AS sig_str_landed,
        SUM(fs.sig_str_attempted)   AS sig_str_attempted,
        SUM(fs.td_landed)           AS td_landed,
        SUM(fs.td_attempted)        AS td_attempted,
        SUM(fs.ctrl_time_sec)       AS ctrl_time_sec,
        SUM(fs.sub_attempts)        AS sub_attempts,
        SUM(fs.ground_landed)       AS ground_landed,
        SUM(fs.ground_attempted)    AS ground_attempted,
        SUM(fs.knockdowns)          AS knockdowns
    FROM fight_stats fs
    GROUP BY fs.fighter_id, fs.fight_id
),
fight_duration AS (
    -- Exact fight time in minutes: (round-1)*5 + time within final round
    SELECT
        id AS fight_id,
        winner_id,
        method,
        (
            (round - 1) * 5.0
            + EXTRACT(EPOCH FROM time::interval) / 60.0
        ) AS duration_min
    FROM fights
    WHERE round IS NOT NULL AND time IS NOT NULL
),
per_fight AS (
    -- Rate stats per fight (divided by duration)
    SELECT
        ft.fighter_id,
        ft.fight_id,
        fd.duration_min,
        fd.method,
        CASE WHEN fd.winner_id = ft.fighter_id THEN 'W' ELSE 'L' END AS outcome,

        -- Volume rates (per minute)
        ft.sig_str_landed::float      / NULLIF(fd.duration_min, 0) AS sig_str_pm,
        ft.td_landed::float           / NULLIF(fd.duration_min, 0) AS td_pm,
        ft.ctrl_time_sec::float / 60.0                             AS ctrl_min,

        -- Accuracy (landed / attempted)
        ft.sig_str_landed::float  / NULLIF(ft.sig_str_attempted, 0) AS sig_str_acc,
        ft.td_landed::float       / NULLIF(ft.td_attempted, 0)      AS td_acc,
        ft.ground_landed::float   / NULLIF(ft.ground_attempted, 0)  AS ground_acc,

        -- Raw counts per fight
        ft.sub_attempts                                              AS sub_attempts,
        ft.knockdowns                                                AS knockdowns,
        ft.sig_str_landed                                            AS sig_str_landed
    FROM fight_totals ft
    JOIN fight_duration fd ON fd.fight_id = ft.fight_id
),
career AS (
    -- Average rate stats across all UFC fights
    SELECT
        fighter_id,
        COUNT(*)                        AS ufc_fights,
        AVG(sig_str_pm)                 AS avg_sig_str_pm,
        AVG(sig_str_acc)                AS avg_sig_str_acc,
        AVG(td_pm)                      AS avg_td_pm,
        AVG(td_acc)                     AS avg_td_acc,
        AVG(ctrl_min)                   AS avg_ctrl_min,
        AVG(ground_acc)                 AS avg_ground_acc,
        AVG(sub_attempts)               AS avg_sub_attempts,
        AVG(knockdowns)                 AS avg_knockdowns,
        -- Finish rate: % of fights ended by KO or Sub
        AVG(CASE WHEN method ILIKE '%KO%' OR method ILIKE '%submission%' THEN 1.0 ELSE 0.0 END) AS finish_rate
    FROM per_fight
    GROUP BY fighter_id
),
last_fight AS (
    -- Most recent fight outcome and method per fighter
    SELECT DISTINCT ON (pf.fighter_id)
        pf.fighter_id,
        pf.outcome   AS last_outcome,
        pf.method    AS last_method
    FROM per_fight pf
    JOIN fights fi ON fi.id = pf.fight_id
    JOIN events ev ON ev.id = fi.event_id
    ORDER BY pf.fighter_id, ev.event_date DESC
)
SELECT
    f.id,
    f.first_name,
    f.last_name,
    f.stance,
    f.weight_lbs,
    f.reach_cm,
    c.ufc_fights,
    c.avg_sig_str_pm,
    c.avg_sig_str_acc,
    c.avg_td_pm,
    c.avg_td_acc,
    c.avg_ctrl_min,
    c.avg_ground_acc,
    c.avg_sub_attempts,
    c.avg_knockdowns,
    c.finish_rate,
    lf.last_outcome,
    lf.last_method
FROM fighters f
JOIN career c ON c.fighter_id = f.id
LEFT JOIN last_fight lf ON lf.fighter_id = f.id
"""

# ---------------------------------------------------------------------------
# Fighter class
# ---------------------------------------------------------------------------

class Fighter:
    """
    One fighter profile — career-averaged rate stats + percentile scores.
    Scores are computed at load time against the full UFC population.
    Context flags (last fight outcome/method) are surfaced but not scored.
    """

    LOW_CONFIDENCE_THRESHOLD = 5  # Decision 001

    def __init__(self, row: dict, norms: dict):
        self.id          = row["id"]
        self.first_name  = row["first_name"]
        self.last_name   = row["last_name"]
        self.name        = f"{row['first_name']} {row['last_name']}"
        self.stance      = row["stance"]
        self.weight_lbs  = row["weight_lbs"]
        self.reach_cm    = row["reach_cm"]
        self.ufc_fights  = row["ufc_fights"]

        # Raw rate stats
        self.sig_str_per_min    = _round(row["avg_sig_str_pm"])
        self.sig_str_accuracy   = _pct(row["avg_sig_str_acc"])
        self.td_per_min         = _round(row["avg_td_pm"])
        self.td_accuracy        = _pct(row["avg_td_acc"])
        self.ctrl_min_per_fight = _round(row["avg_ctrl_min"])
        self.sub_attempts       = _round(row["avg_sub_attempts"])
        self.knockdowns         = _round(row["avg_knockdowns"])
        self.finish_rate        = _pct(row["finish_rate"])

        # Context flags (Decision 002 — not scores)
        self.last_outcome = row["last_outcome"]
        self.last_method  = row["last_method"]

        # Percentile scores vs UFC population
        self.striking_volume   = _percentile(row["avg_sig_str_pm"],   norms["avg_sig_str_pm"])
        self.striking_accuracy = _percentile(row["avg_sig_str_acc"],  norms["avg_sig_str_acc"])
        self.grappling_score   = _percentile(
            _composite(row, ["avg_td_pm", "avg_td_acc"], [0.6, 0.4]),
            norms["grappling_composite"]
        )
        self.control_score     = _percentile(
            _composite(row, ["avg_ctrl_min", "avg_ground_acc"], [0.7, 0.3]),
            norms["control_composite"]
        )
        self.submission_score  = _percentile(row["avg_sub_attempts"], norms["avg_sub_attempts"])
        self.finish_rate_score = _percentile(row["finish_rate"],      norms["finish_rate"])

    @property
    def low_confidence(self) -> bool:
        return self.ufc_fights < self.LOW_CONFIDENCE_THRESHOLD

    def summary(self) -> str:
        conf = " ⚠ LOW CONFIDENCE" if self.low_confidence else ""
        return (
            f"{self.name}{conf}\n"
            f"  UFC fights      : {self.ufc_fights}\n"
            f"  Stance          : {self.stance or '—'}\n"
            f"  Weight          : {self.weight_lbs or '—'} lbs\n"
            f"\n"
            f"  --- Scores (percentile vs UFC population) ---\n"
            f"  Striking volume : {self.striking_volume}\n"
            f"  Striking acc    : {self.striking_accuracy}\n"
            f"  Grappling       : {self.grappling_score}\n"
            f"  Control         : {self.control_score}\n"
            f"  Submission      : {self.submission_score}\n"
            f"  Finish rate     : {self.finish_rate_score}\n"
            f"\n"
            f"  --- Context flags ---\n"
            f"  Last fight      : {self.last_outcome} via {self.last_method}\n"
        )

    def __repr__(self):
        return (
            f"<Fighter {self.name} | "
            f"Str: {self.striking_volume}/{self.striking_accuracy} | "
            f"Grap: {self.grappling_score} | Ctrl: {self.control_score} | "
            f"Sub: {self.submission_score} | UFC: {self.ufc_fights}>"
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _round(val, n=2):
    return round(float(val), n) if val is not None else None

def _pct(val):
    if val is None:
        return None
    return round(float(val) * 100, 1)

def _composite(row: dict, keys: list, weights: list):
    """Weighted sum of normalized stats. Returns None if all values missing."""
    total, w_total = 0.0, 0.0
    for key, w in zip(keys, weights):
        val = row.get(key)
        if val is not None:
            total += float(val) * w
            w_total += w
    return total / w_total if w_total > 0 else None

def _percentile(val, population: list):
    """Rank val against population, return 0-100 percentile."""
    if val is None or not population:
        return None
    below = sum(1 for v in population if v <= val)
    return round((below / len(population)) * 100)


# ---------------------------------------------------------------------------
# Loader — builds all Fighter objects from DB
# ---------------------------------------------------------------------------

def load_fighters(conn):
    """
    Returns dict of fighter_id -> Fighter.
    Runs one aggregation query, computes population norms, instantiates all fighters.
    """
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(FIGHTER_QUERY)
    rows = cur.fetchall()
    cur.close()

    if not rows:
        return {}

    # Precompute composites for norm building
    processed = []
    for r in rows:
        r = dict(r)
        r["grappling_composite"] = _composite(r, ["avg_td_pm", "avg_td_acc"], [0.6, 0.4])
        r["control_composite"]   = _composite(r, ["avg_ctrl_min", "avg_ground_acc"], [0.7, 0.3])
        processed.append(r)

    # Population norms — full list of values per stat for percentile ranking
    def pop(key):
        return [r[key] for r in processed if r.get(key) is not None]

    norms = {
        "avg_sig_str_pm":      pop("avg_sig_str_pm"),
        "avg_sig_str_acc":     pop("avg_sig_str_acc"),
        "avg_sub_attempts":    pop("avg_sub_attempts"),
        "finish_rate":         pop("finish_rate"),
        "grappling_composite": pop("grappling_composite"),
        "control_composite":   pop("control_composite"),
    }

    fighters = {}
    for r in processed:
        f = Fighter(r, norms)
        fighters[f.id] = f

    print(f"Loaded {len(fighters)} fighters ({sum(1 for f in fighters.values() if f.low_confidence)} low confidence)")
    return fighters


def find(fighters: dict, name: str):
    """Case-insensitive name search."""
    name_lower = name.lower()
    for f in fighters.values():
        if f.name.lower() == name_lower:
            return f
    return None


# ---------------------------------------------------------------------------
# Main — smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    conn = psycopg2.connect(os.getenv("DATABASE_URL"))
    fighters = load_fighters(conn)
    conn.close()

    test_names = ["Islam Makhachev", "Dustin Poirier", "Max Holloway", "Jon Jones"]
    for name in test_names:
        f = find(fighters, name)
        if f:
            print(f.summary())
        else:
            print(f"{name} not found\n")
